"""Cached upstream files: `/files/cache/<project>/<sha256[:2]>/<sha256>/<filename>` (+ `.metadata`, `.provenance`).

Only what clients request is stored (D74): a file's row is created from its project's stored page on the first request.

On first request a file is streamed from upstream to the client while written to `data/cache/`; it is kept only if its
SHA-256 matches the one upstream announced (D3). Concurrent requests for the same file wait for that download.
"""

import asyncio
import contextlib
import dataclasses
import datetime as dt
import hashlib
import hmac
import logging
import uuid
from collections.abc import AsyncIterator

import fastapi
import httpx2
import sqlalchemy as sa
from sqlalchemy import orm

from backend.api import state as app_state
from backend.api.files import public_location
from backend.api.problems import Problem
from backend.api.reader import IndexReader
from backend.db.base import utcnow
from backend.db.engine import DbSession
from backend.db.models import UpstreamFile, UpstreamProject
from backend.index import names
from backend.services.downloads import CACHE, DownloadCounter
from backend.services.stored_files import METADATA_SUFFIX
from backend.settings import ReadMode
from backend.storage.filesystem import FileSystemStorage, PendingWrite
from backend.upstream import cache as upstream_cache
from backend.upstream import config as upstream_config
from backend.upstream.client import UpstreamClient, UpstreamUnavailableError
from backend.upstream.config import UpstreamConfig

logger = logging.getLogger(__name__)

router = fastapi.APIRouter(include_in_schema=False)

PROVENANCE_SUFFIX = '.provenance'
DOWNLOAD_TOUCH_INTERVAL = dt.timedelta(hours=1)
QUEUE_CHUNKS = 16
# downloads in progress in this process: later requests for the same file wait, then serve it from disk
_downloads: dict[str, asyncio.Event] = {}
_tasks: set[asyncio.Task[None]] = set()


def _headers(request: fastapi.Request) -> dict[str, str]:
  public = app_state.settings(request).index.read_mode == ReadMode.PUBLIC
  return {'Cache-Control': f'{"public" if public else "private"}, max-age=31536000, immutable'}


async def _record_cached(request: fastapi.Request, row_id: uuid.UUID, size: int) -> None:
  async with app_state.database(request).session() as session:
    now = utcnow()
    await session.execute(sa.update(UpstreamFile).where(UpstreamFile.id == row_id).values(cached_at=now, cached_size=size, last_download_at=now))
    await session.commit()


class _Download:
  """One upstream download in progress: it runs as its own task, so a client that leaves does not cancel it.

  The client is fed through a small queue; once it is gone, the download goes on to fill the cache.
  """

  def __init__(self) -> None:
    self.queue: asyncio.Queue[bytes | Exception | None] = asyncio.Queue(maxsize=QUEUE_CHUNKS)
    self.listening = True

  async def send(self, item: bytes | Exception | None) -> None:
    if self.listening:
      await self.queue.put(item)

  def leave(self) -> None:
    self.listening = False
    self._drain()

  def abort(self) -> None:
    """End the client's response at once (the download stopped without saying so, e.g. it was cancelled)."""
    if self.listening:
      self._drain()
      self.queue.put_nowait(ConnectionAbortedError('upstream download aborted'))

  def _drain(self) -> None:
    while not self.queue.empty():  # also unblocks a producer waiting on a full queue
      self.queue.get_nowait()


@dataclasses.dataclass(frozen=True)
class _Target:
  key: str
  row_id: uuid.UUID
  filename: str
  sha256: str


async def _download(
  request: fastapi.Request,
  download: _Download,
  pending: PendingWrite,
  response: httpx2.Response,
  stack: contextlib.AsyncExitStack,
  *,
  target: _Target,
  counter: DownloadCounter,
) -> None:
  event = _downloads[target.key]
  digest = hashlib.sha256()
  size = 0
  stored = ended = False
  try:
    async for chunk in response.aiter_bytes():
      digest.update(chunk)
      size += len(chunk)
      await asyncio.to_thread(pending.write, chunk)
      await download.send(chunk)
    counter.upstream_bytes(size)
    if not hmac.compare_digest(digest.hexdigest(), target.sha256):
      # the client's response is broken off (not ended normally), so it never takes the bytes for a complete file
      logger.error('hash mismatch for %s from upstream (expected %s, got %s); not cached', target.filename, target.sha256, digest.hexdigest())
      return
    await asyncio.to_thread(pending.commit)
    stored = True
    await _record_cached(request, target.row_id, size)
    ended = True
    await download.send(None)
  except Exception as exc:  # noqa: BLE001  # the task has no caller: log, tell the client, end
    logger.warning('upstream download of %s failed: %s', target.filename, exc)
  finally:
    # synchronous first: a cancelled task must still release the waiters
    if not stored:
      pending.discard()
    _downloads.pop(target.key, None)
    event.set()
    if not ended:
      download.abort()
    await stack.aclose()


async def _stream_and_store(
  request: fastapi.Request, storage: FileSystemStorage, client: UpstreamClient, config: UpstreamConfig, *, row: UpstreamFile, key: str
) -> fastapi.Response:
  event = _downloads[key] = asyncio.Event()
  stack = contextlib.AsyncExitStack()
  try:
    response = await stack.enter_async_context(client.stream(config, row.url))
    pending = await asyncio.to_thread(storage.begin, key)
  except Exception as exc:
    await stack.aclose()
    _downloads.pop(key, None)
    event.set()
    if not isinstance(exc, UpstreamUnavailableError):
      raise
    logger.warning('upstream download of %s failed: %s', row.filename, exc)
    raise Problem(502, 'Upstream download failed', str(exc)) from exc
  download = _Download()
  target = _Target(key, row.id, row.filename, row.sha256)
  task = asyncio.create_task(_download(request, download, pending, response, stack, target=target, counter=app_state.downloads(request)))
  _tasks.add(task)
  task.add_done_callback(_tasks.discard)

  async def body() -> AsyncIterator[bytes]:
    try:
      while (item := await download.queue.get()) is not None:
        if isinstance(item, Exception):
          raise item
        yield item
    finally:
      download.leave()

  headers = _headers(request)
  # the body is passed on decoded: upstream's length is only right if it sent the file without a content encoding
  if response.headers.get('content-length') is not None and response.headers.get('content-encoding', 'identity') == 'identity':
    headers['Content-Length'] = response.headers['content-length']
  return fastapi.responses.StreamingResponse(body(), media_type='application/octet-stream', headers=headers)


async def _small_document(storage: FileSystemStorage, client: UpstreamClient, config: UpstreamConfig, *, key: str, url: str, sha256: str | None) -> None:
  try:
    data = await client.get_bytes(config, url)
  except UpstreamUnavailableError as exc:
    raise Problem(502, 'Upstream download failed', str(exc)) from exc
  if sha256 is not None and not hmac.compare_digest(hashlib.sha256(data).hexdigest(), sha256):
    logger.error('hash mismatch for %s from upstream; not cached', url)
    raise Problem(502, 'Upstream download failed', 'hash mismatch')
  await asyncio.to_thread(storage.write_bytes, key, data)


@router.api_route('/files/cache/{name}/{prefix}/{sha256}/{filename}', methods=['GET', 'HEAD'])
async def cached_file(
  name: str, prefix: str, sha256: str, filename: str, *, request: fastapi.Request, session: DbSession, _reader: IndexReader
) -> fastapi.Response:
  """Serve an upstream file (or its core metadata / provenance), fetching and caching it on first use.

  Policies apply here too: blocked projects (403), quarantined upstream projects (404, D54), hidden releases (403).

  Args:
    name: Normalized name of the upstream project whose page lists the file.
    prefix: First two characters of the digest.
    sha256: SHA-256 of the distribution file.
    filename: The filename, optionally with `.metadata` or `.provenance`.
    request: The current request.
    session: The database session.
    _reader: Read access check.

  Returns:
    The file.

  Raises:
    Problem: 403 blocked, 404 unknown, 502 upstream failure.
  """
  if prefix != sha256[:2] or name != names.normalize(name) or not names.is_valid(name) or '\x00' in sha256 + filename:
    raise Problem(404, 'File not found')
  suffix = METADATA_SUFFIX if filename.endswith(METADATA_SUFFIX) else PROVENANCE_SUFFIX if filename.endswith(PROVENANCE_SUFFIX) else ''
  base = filename.removesuffix(suffix) if suffix else filename
  config = await upstream_config.cached_config(app_state.settings_cache(request))
  if not config.enabled:
    raise Problem(404, 'File not found')
  # the page (megabytes for big projects) is not loaded here: only its status, and the entry when the row is created
  found = (
    await session.execute(
      sa.select(UpstreamProject, UpstreamProject.page['status'].as_string())
      .options(orm.defer(UpstreamProject.page))
      .where(UpstreamProject.normalized_name == name, UpstreamProject.found.is_(True))
    )
  ).first()
  if found is None:
    raise Problem(404, 'File not found')
  project, status = found
  policy = await upstream_config.cached_policy(app_state.settings_cache(request))
  reason = policy.block_reason(project.normalized_name)
  if reason is not None:
    raise Problem(403, 'Blocked by policy', f'upstream project {project.normalized_name!r} is {reason} of this index')
  if status == 'quarantined':
    raise Problem(404, 'File not found')
  row = await upstream_cache.file_row(session, project, sha256, base)
  if row is None:
    raise Problem(404, 'File not found')
  malicious = await upstream_cache.malicious_advisories(session, policy, project.normalized_name)
  if upstream_cache.file_hidden(row.version, row.upload_time, policy, malicious, utcnow()):
    raise Problem(403, 'Blocked by policy', f'{base} is hidden by the policies of this index')

  storage = app_state.cache_storage(request)
  client = app_state.upstream(request)
  key = f'{sha256[:2]}/{sha256}/{base}{suffix}'
  if suffix:
    if not await asyncio.to_thread(storage.exists, key):
      # only what upstream lists: asking it for a document it does not have would answer 502 instead of 404
      if (suffix == PROVENANCE_SUFFIX and row.provenance_url is None) or (suffix == METADATA_SUFFIX and not row.has_metadata):
        raise Problem(404, 'File not found')
      # a pooled connection must never wait for upstream: the pool is small and every other request needs it too
      await session.commit()
      url = row.provenance_url if suffix == PROVENANCE_SUFFIX and row.provenance_url is not None else f'{row.url}{METADATA_SUFFIX}'
      await _small_document(storage, client, config, key=key, url=url, sha256=row.metadata_sha256 if suffix == METADATA_SUFFIX else None)
    location = public_location(app_state.settings(request), 'cache', key)
    if location is not None:
      return fastapi.responses.RedirectResponse(location, status_code=302)
    media_type = 'application/json' if suffix == PROVENANCE_SUFFIX else 'application/octet-stream'
    return fastapi.responses.FileResponse(storage.path(key), media_type=media_type, headers=_headers(request))

  waiting = _downloads.get(key)
  if waiting is not None:
    await session.commit()  # release the connection while another request downloads the file
    await waiting.wait()
  counter = app_state.downloads(request)
  if await asyncio.to_thread(storage.exists, key):
    now = utcnow()
    if row.last_download_at is None or now - row.last_download_at >= DOWNLOAD_TOUCH_INTERVAL:
      row.last_download_at = now
    if request.method == 'GET':
      counter.record(CACHE, project.normalized_name, base)
      counter.cache_hit()
    location = public_location(app_state.settings(request), 'cache', key)
    if location is not None:
      return fastapi.responses.RedirectResponse(location, status_code=302)
    return fastapi.responses.FileResponse(storage.path(key), media_type='application/octet-stream', headers=_headers(request))
  if request.method == 'HEAD':
    return fastapi.Response(status_code=200, media_type='application/octet-stream', headers=_headers(request))
  # the response streams after this handler returned: end the request's transaction now
  await session.commit()
  counter.record(CACHE, project.normalized_name, base)
  counter.cache_miss()
  return await _stream_and_store(request, storage, client, config, row=row, key=key)
