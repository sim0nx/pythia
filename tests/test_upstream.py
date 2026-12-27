"""Upstream pass-through: page cache, offline mode, file cache, name check, policies, settings, OSV."""

import asyncio
import datetime as dt
import hashlib
import io
import json
import pathlib
import zipfile
from collections.abc import MutableMapping
from typing import Any, cast

import anyio
import fastapi
import httpx2
import pytest
import sqlalchemy as sa
import sqlalchemy.event
from sqlalchemy.ext.asyncio import AsyncSession

from backend import cli
from backend.api import cache_files
from backend.auth.permissions import BuiltinRole
from backend.db.base import utcnow
from backend.db.models import OsvAdvisory, OsvAffected, UpstreamFile, UpstreamProject
from backend.settings import DatabaseSettings, Settings
from backend.upstream import cache as upstream_cache
from backend.upstream import config as upstream_config
from backend.upstream import osv, pages
from backend.upstream.client import PageResult, UpstreamClient
from tests.conftest import make_key, make_user, migrate
from tests.dists import basic, bearer, upload, wheel
from tests.fake_upstream import FILES, INDEX, FakeFile, FakeUpstream

pytestmark = pytest.mark.anyio

JSON = {'Accept': 'application/vnd.pypi.simple.v1+json'}
OLD = dt.datetime(2020, 1, 1, tzinfo=dt.UTC)


def files_of(version: str, *, uploaded: dt.datetime | None = OLD, **extra: Any) -> list[FakeFile]:
  return [
    FakeFile(
      f'requests-{version}-py3-none-any.whl',
      f'wheel {version}'.encode(),
      uploaded,
      metadata=f'Metadata-Version: 2.1\nName: requests\nVersion: {version}\n'.encode(),
      **extra,
    ),
    FakeFile(f'requests-{version}.tar.gz', f'sdist {version}'.encode(), uploaded),
  ]


@pytest.fixture
def requests_upstream(upstream: FakeUpstream) -> FakeUpstream:
  upstream.add('requests', *files_of('2.31.0'), *files_of('2.32.0', yanked='broken'))
  return upstream


async def page(client: httpx2.AsyncClient, name: str = 'requests', **headers: str) -> dict[str, Any]:
  response = await client.get(f'/simple/{name}/', headers=JSON | headers)
  assert response.status_code == 200, response.text
  return response.json()


async def set_config(app: fastapi.FastAPI, db: AsyncSession, **changes: Any) -> None:
  config = await upstream_config.load_config(db)
  await upstream_config.store_config(db, config.model_copy(update=changes))
  await db.commit()
  await app.state.settings_cache.changed()


async def set_policy(app: fastapi.FastAPI, db: AsyncSession, **changes: Any) -> None:
  await upstream_config.store_policy(db, upstream_config.UpstreamPolicy(**changes))
  await db.commit()
  await app.state.settings_cache.changed()


# --- pages -----------------------------------------------------------------------------------------------------------


async def test_pass_through_page_is_rewritten_to_the_cache(client: httpx2.AsyncClient, requests_upstream: FakeUpstream) -> None:
  data = await page(client)

  assert (data['name'], data['versions'], data['project-status']) == ('requests', ['2.31.0', '2.32.0'], {'status': 'active'})
  first = data['files'][0]
  sha = hashlib.sha256(b'wheel 2.31.0').hexdigest()
  assert first['url'] == f'/files/cache/requests/{sha[:2]}/{sha}/requests-2.31.0-py3-none-any.whl'
  assert first['hashes'] == {'sha256': sha}
  assert first['upload-time'] == '2020-01-01T00:00:00.000000Z'
  assert first['core-metadata'] == {'sha256': hashlib.sha256(b'Metadata-Version: 2.1\nName: requests\nVersion: 2.31.0\n').hexdigest()}
  assert [item['yanked'] for item in data['files']] == [False, False, 'broken', False]
  assert len(requests_upstream.requests) == 1

  html = await client.get('/simple/Requests/', follow_redirects=True, headers={'Accept': 'text/html'})
  assert f'href="/files/cache/requests/{sha[:2]}/{sha}/requests-2.31.0-py3-none-any.whl#sha256={sha}"' in html.text
  assert len(requests_upstream.requests) == 1  # served from the stored page within the TTL


@pytest.mark.parametrize('name', ['a' * 201, 'foo%00bar', 'foo%3Fx', '%C3%A9', 'foo%0A'])
async def test_invalid_names_are_not_found_without_asking_upstream(client: httpx2.AsyncClient, upstream: FakeUpstream, db: AsyncSession, name: str) -> None:
  for path in (f'/simple/{name}/', f'/api/v1/projects/{name}', f'/api/v1/upstream/projects/{name}', f'/files/cache/{name}/aa/{"a" * 64}/x-1.0.tar.gz'):
    assert (await client.get(path, headers=JSON, follow_redirects=True)).status_code == 404, path

  assert upstream.requests == []
  assert await db.scalar(sa.select(sa.func.count()).select_from(UpstreamProject)) == 0


@pytest.mark.usefixtures('requests_upstream')
async def test_file_urls_with_nul_are_not_found(client: httpx2.AsyncClient) -> None:
  await page(client)

  for path in ('/files/cache/requests/aa/aa/x%00.whl', '/files/local/aa/aa/x%00.whl', '/files/local/aa/aa%00/x.whl'):
    assert (await client.get(path)).status_code == 404, path


async def test_revalidation_after_ttl_uses_etag(app: fastapi.FastAPI, client: httpx2.AsyncClient, requests_upstream: FakeUpstream, db: AsyncSession) -> None:
  await set_config(app, db, page_ttl_seconds=0)
  await page(client)

  await page(client)

  second = requests_upstream.page_requests('requests')[1]
  assert second.headers['if-none-match'].startswith('"')
  requests_upstream.projects['requests'].files.extend(files_of('2.33.0'))
  assert (await page(client))['versions'][-1] == '2.33.0'


async def test_unknown_upstream_project_is_404_and_remembered(client: httpx2.AsyncClient, upstream: FakeUpstream, db: AsyncSession) -> None:
  assert (await client.get('/simple/nothing/', headers=JSON)).status_code == 404
  assert (await client.get('/simple/nothing/', headers=JSON)).status_code == 404

  assert len(upstream.page_requests('nothing')) == 1
  row = await db.scalar(sa.select(UpstreamProject))
  assert row is not None
  assert (row.normalized_name, row.found) == ('nothing', False)


async def test_offline_mode_serves_stale_pages(app: fastapi.FastAPI, client: httpx2.AsyncClient, requests_upstream: FakeUpstream, db: AsyncSession) -> None:
  await set_config(app, db, page_ttl_seconds=0)
  await page(client)
  requests_upstream.down = True

  response = await client.get('/simple/requests/', headers=JSON)

  assert response.status_code == 200
  assert response.headers['x-pythia-upstream'] == 'stale'
  assert (await client.get('/simple/never-seen/', headers=JSON)).status_code == 503


async def test_html_only_upstream(client: httpx2.AsyncClient, requests_upstream: FakeUpstream) -> None:
  requests_upstream.html_only = True

  data = await page(client)

  assert [item['filename'] for item in data['files']] == [item.filename for item in requests_upstream.projects['requests'].files]  # no-hash file left out
  assert [item['yanked'] for item in data['files']] == [False, False, 'broken', False]
  assert 'upload-time' not in data['files'][0]


async def test_local_project_shadows_upstream(client: httpx2.AsyncClient, requests_upstream: FakeUpstream, db: AsyncSession) -> None:
  admin_key = await make_key(db, await make_user(db, 'root@example.org', BuiltinRole.ADMIN))  # admin holds project.claim
  assert (await upload(client, admin_key, wheel('requests', '0.1'))).status_code == 200
  requests_upstream.requests.clear()

  data = await page(client)

  assert [item['filename'] for item in data['files']] == ['requests-0.1-py3-none-any.whl']
  assert requests_upstream.requests == []


async def test_disabled_upstream(app: fastapi.FastAPI, client: httpx2.AsyncClient, requests_upstream: FakeUpstream, db: AsyncSession) -> None:
  await set_config(app, db, enabled=False)

  assert (await client.get('/simple/requests/', headers=JSON)).status_code == 404
  assert requests_upstream.requests == []


async def test_status_markers_are_mirrored(app: fastapi.FastAPI, client: httpx2.AsyncClient, upstream: FakeUpstream, db: AsyncSession) -> None:
  project = upstream.add('evil', FakeFile('evil-1.0.tar.gz', b'evil', OLD), status='deprecated', status_reason='old')
  await set_config(app, db, page_ttl_seconds=0)
  url = (await page(client, 'evil'))['files'][0]['url']
  assert (await page(client, 'evil'))['project-status'] == {'status': 'deprecated', 'reason': 'old'}
  assert (await client.get(url)).status_code == 200  # cached now

  project.status, project.status_reason = 'quarantined', 'malware'
  data = await page(client, 'evil')

  assert (data['project-status'], data['files']) == ({'status': 'quarantined', 'reason': 'malware'}, [])
  assert (await client.get(url)).status_code == 404  # also the cached copy (D54)


@pytest.mark.usefixtures('requests_upstream', 'legacy_packages_urls')
async def test_packages_url_redirects_to_the_cached_file(app: fastapi.FastAPI, client: httpx2.AsyncClient, db: AsyncSession) -> None:
  # no page fetched before: the redirect fetches it
  response = await client.get('/packages/requests-2.31.0-py3-none-any.whl')

  digest = hashlib.sha256(b'wheel 2.31.0').hexdigest()
  assert (response.status_code, response.headers['location']) == (302, f'/files/cache/requests/{digest[:2]}/{digest}/requests-2.31.0-py3-none-any.whl')
  assert (await client.get(response.headers['location'])).content == b'wheel 2.31.0'
  assert (await client.get('/packages/requests-9.9.9.tar.gz')).status_code == 404
  assert (await client.get('/packages/unknown-1.0.tar.gz')).status_code == 404

  await set_policy(app, db, deny=['requests'])
  assert (await client.get('/packages/requests-2.31.0.tar.gz')).status_code == 403


@pytest.mark.usefixtures('legacy_packages_urls')
async def test_packages_url_follows_the_page_rules(client: httpx2.AsyncClient, app: fastapi.FastAPI, upstream: FakeUpstream, db: AsyncSession) -> None:
  upstream.add('requests', *files_of('2.31.0'), *files_of('2.32.0', uploaded=utcnow()))
  await set_policy(app, db, min_age_days=7)

  assert (await client.get('/packages/requests-2.31.0.tar.gz')).status_code == 302
  assert (await client.get('/packages/requests-2.32.0.tar.gz')).status_code == 404  # hidden by the minimum age

  admin_key = await make_key(db, await make_user(db, 'root@example.org', BuiltinRole.ADMIN))
  assert (await upload(client, admin_key, wheel('requests', '0.1'))).status_code == 200
  assert (await client.get('/packages/requests-2.31.0.tar.gz')).status_code == 404  # the local project shadows upstream
  assert (await client.get('/packages/requests-0.1-py3-none-any.whl')).headers['location'].startswith('/files/local/')


def wheels(name: str, count: int) -> list[FakeFile]:
  return [FakeFile(f'{name}-1.{number}-py3-none-any.whl', f'{name} {number}'.encode(), OLD) for number in range(count)]


def count_statements(app: fastapi.FastAPI) -> list[str]:
  statements: list[str] = []

  def record(_conn: object, _cursor: object, statement: str, *_args: object) -> None:
    statements.append(statement)

  sqlalchemy.event.listen(app.state.database.engine.sync_engine, 'before_cursor_execute', record)
  return statements


def file_writes(statements: list[str]) -> list[str]:
  return [statement for statement in statements if statement.lstrip().upper().startswith(('INSERT', 'UPDATE')) and 'upstream_file' in statement]


async def test_only_requested_files_are_stored(app: fastapi.FastAPI, client: httpx2.AsyncClient, upstream: FakeUpstream, db: AsyncSession) -> None:
  # D74: a page lists every file of every version; storing a row for each made cold pulls slow (and SQLite lock up)
  upstream.add('big', *wheels('big', 1500))
  statements = count_statements(app)

  files = {item['filename']: item['url'] for item in (await page(client, 'big'))['files']}

  assert len(files) == 1500
  assert file_writes(statements) == []
  assert len(statements) < 20, len(statements)
  assert await db.scalar(sa.select(sa.func.count()).select_from(UpstreamFile)) == 0

  assert (await client.get(files['big-1.7-py3-none-any.whl'])).content == b'big 7'
  stored = (await db.execute(sa.select(UpstreamFile.version, UpstreamFile.upload_time, UpstreamFile.cached_size))).all()
  assert stored == [('1.7', OLD, 5)]

  # a refresh touches only the files requested before
  await set_config(app, db, page_ttl_seconds=0)
  upstream.projects['big'].files.append(FakeFile('big-2.0-py3-none-any.whl', b'big 2.0', OLD))
  statements.clear()
  assert len((await page(client, 'big'))['files']) == 1501
  assert file_writes(statements) == []
  assert await db.scalar(sa.select(sa.func.count()).select_from(UpstreamFile)) == 1


async def test_file_urls_name_their_project(client: httpx2.AsyncClient, upstream: FakeUpstream, db: AsyncSession) -> None:
  shared = FakeFile('old-1.0-py3-none-any.whl', b'shared', OLD)
  upstream.add('old', shared)
  old_url = (await page(client, 'old'))['files'][0]['url']
  assert (await client.get(old_url)).status_code == 200
  upstream.add('new', shared, FakeFile('new-1.0-py3-none-any.whl', b'new', OLD))
  new_files = {item['filename']: item['url'] for item in (await page(client, 'new'))['files']}
  sha = hashlib.sha256(b'new').hexdigest()

  # a project's URL serves only files its own page lists; unknown projects, other spellings and the old form are 404
  assert (await client.get(f'/files/cache/old/{sha[:2]}/{sha}/new-1.0-py3-none-any.whl')).status_code == 404
  assert (await client.get(f'/files/cache/nothing/{sha[:2]}/{sha}/new-1.0-py3-none-any.whl')).status_code == 404
  assert (await client.get(new_files['new-1.0-py3-none-any.whl'].replace('/new/', '/New/'))).status_code == 404
  assert (await client.get(f'/files/cache/{sha[:2]}/{sha}/new-1.0-py3-none-any.whl')).status_code == 404

  # a file listed by another project's page too (renamed projects) belongs to the project it was last requested for
  assert (await client.get(new_files['old-1.0-py3-none-any.whl'])).content == b'shared'
  owners = dict((await db.execute(sa.select(UpstreamFile.filename, UpstreamProject.normalized_name).join(UpstreamProject))).all())
  assert owners == {'old-1.0-py3-none-any.whl': 'new'}


async def test_no_transaction_is_open_while_upstream_is_asked(db: AsyncSession) -> None:
  # a write flushed earlier in the request (e.g. an API key's last use) must not hold the lock during network I/O
  open_during_fetch: list[bool] = []

  class Probe:
    async def fetch_page(self, _config: object, _name: str, _etag: str | None = None) -> PageResult:
      open_during_fetch.append(db.in_transaction())
      return PageResult('not_found')

  db.add(UpstreamProject(normalized_name='earlier', found=False, fetched_at=utcnow()))
  await db.flush()
  config = await upstream_config.load_config(db)

  result = await upstream_cache.lookup(db, cast('UpstreamClient', Probe()), config, 'probe')

  assert open_during_fetch == [False]
  assert not result.found
  assert await db.scalar(sa.select(sa.func.count()).select_from(UpstreamProject)) == 2


async def test_requests_waiting_for_a_page_fetch_hold_no_connection(app: fastapi.FastAPI) -> None:
  # requests for one stale page wait for the request that fetches it; each holding a pooled connection meanwhile ran
  # the pool dry in production (QueuePool limit reached, every other request timed out)
  database = app.state.database
  checked_out = 0

  def checkout(*_args: object) -> None:
    nonlocal checked_out
    checked_out += 1

  def checkin(*_args: object) -> None:
    nonlocal checked_out
    checked_out -= 1

  sqlalchemy.event.listen(database.engine.sync_engine, 'checkout', checkout)
  sqlalchemy.event.listen(database.engine.sync_engine, 'checkin', checkin)
  fetching, release = asyncio.Event(), asyncio.Event()
  fetches = 0

  class Slow:
    async def fetch_page(self, _config: object, _name: str, _etag: str | None = None) -> PageResult:
      nonlocal fetches
      fetches += 1
      fetching.set()
      await release.wait()
      return PageResult('not_found')

  async with database.session() as session:
    config = await upstream_config.load_config(session)

  async def lookup() -> upstream_cache.Lookup:
    async with database.session() as session:
      return await upstream_cache.lookup(session, cast('UpstreamClient', Slow()), config, 'slow')

  try:
    tasks = [asyncio.create_task(lookup()) for _ in range(6)]
    await fetching.wait()
    lock = upstream_cache._locks['slow']
    with anyio.fail_after(5):
      while len(lock._waiters or ()) < 5:  # noqa: ASYNC110  # until the other five wait for the fetch (a lock has no event)
        await asyncio.sleep(0.01)
    assert checked_out == 0
    release.set()
    results = await asyncio.gather(*tasks)
  finally:
    release.set()
    sqlalchemy.event.remove(database.engine.sync_engine, 'checkout', checkout)
    sqlalchemy.event.remove(database.engine.sync_engine, 'checkin', checkin)

  assert fetches == 1
  assert all(not result.found for result in results)


# --- files -----------------------------------------------------------------------------------------------------------


async def test_files_are_fetched_once_and_cached(client: httpx2.AsyncClient, requests_upstream: FakeUpstream, db: AsyncSession) -> None:
  item = (await page(client))['files'][0]

  first = await client.get(item['url'])
  assert first.content == b'wheel 2.31.0'
  requests_upstream.down = True
  second = await client.get(item['url'])

  assert second.content == b'wheel 2.31.0'
  assert len(requests_upstream.file_requests('requests-2.31.0-py3-none-any.whl')) == 1
  assert second.headers['cache-control'] == 'public, max-age=31536000, immutable'
  row = await db.scalar(sa.select(UpstreamFile).where(UpstreamFile.filename == item['filename']).execution_options(populate_existing=True))
  assert row is not None
  assert (row.cached_size, row.cached_at is not None, row.last_download_at is not None) == (12, True, True)
  assert (await client.head(item['url'])).status_code == 200


async def test_hash_mismatch_is_not_cached(client: httpx2.AsyncClient, upstream: FakeUpstream, db: AsyncSession) -> None:
  upstream.add('bad', FakeFile('bad-1.0.tar.gz', b'good bytes', OLD, corrupt=True))
  url = (await page(client, 'bad'))['files'][0]['url']

  # the bytes went out while they arrived; at the mismatch the response is broken off, never ended as complete
  for _ in range(2):
    with pytest.raises(ConnectionAbortedError):
      await client.get(url)

  assert len(upstream.file_requests('bad-1.0.tar.gz')) == 2
  row = await db.scalar(sa.select(UpstreamFile).execution_options(populate_existing=True))
  assert row is not None
  assert row.cached_at is None


async def test_encoded_upstream_files_are_passed_on_decoded(client: httpx2.AsyncClient, upstream: FakeUpstream) -> None:
  content = b'sdist bytes ' * 100
  upstream.add('zipped', FakeFile('zipped-1.0.tar.gz', content, OLD, gzip=True))
  url = (await page(client, 'zipped'))['files'][0]['url']
  first = await client.get(url)
  assert first.content == content
  assert first.headers.get('content-length') in {None, str(len(content))}  # never the encoded length
  assert (await client.get(url)).content == content  # cached: the decoded file, hash verified


async def test_metadata_and_provenance(client: httpx2.AsyncClient, upstream: FakeUpstream) -> None:
  metadata = b'Metadata-Version: 2.1\nName: attested\nVersion: 1.0\n'
  provenance = json.dumps({'version': 1, 'attestation_bundles': []}).encode()
  upstream.add('attested', FakeFile('attested-1.0-py3-none-any.whl', b'w', OLD, metadata=metadata, provenance=provenance))
  entry = (await page(client, 'attested'))['files'][0]

  assert entry['provenance'] == f'https://testserver{entry["url"]}.provenance'
  assert (await client.get(entry['url'] + '.metadata')).content == metadata
  assert (await client.get(entry['url'] + '.provenance')).content == provenance
  upstream.down = True
  assert (await client.get(entry['url'] + '.metadata')).content == metadata  # cached
  assert (await client.get(entry['url'].replace('attested-1.0', 'other-1.0'))).status_code == 404


async def test_metadata_not_listed_upstream_is_not_asked_for(client: httpx2.AsyncClient, upstream: FakeUpstream) -> None:
  upstream.add('plain', FakeFile('plain-1.0-py3-none-any.whl', b'w', OLD))
  entry = (await page(client, 'plain'))['files'][0]
  assert 'core-metadata' not in entry or entry['core-metadata'] is False

  assert (await client.get(entry['url'] + '.metadata')).status_code == 404  # was 502 after asking upstream
  assert not [request for request in upstream.requests if str(request.url).endswith('.metadata')]


async def test_a_client_leaving_does_not_stop_the_download(
  app: fastapi.FastAPI, client: httpx2.AsyncClient, requests_upstream: FakeUpstream, db: AsyncSession
) -> None:
  # uv closes the connection once it has Content-Length bytes; the server then cancels the response (found end to end)
  url = (await page(client))['files'][0]['url']
  started = anyio.Event()
  requested = False
  messages: list[MutableMapping[str, Any]] = []

  async def receive() -> dict[str, Any]:
    nonlocal requested
    if not requested:
      requested = True
      return {'type': 'http.request', 'body': b'', 'more_body': False}
    await started.wait()
    return {'type': 'http.disconnect'}

  async def send(message: MutableMapping[str, Any]) -> None:
    messages.append(message)
    if message['type'] == 'http.response.start':
      started.set()

  scope = {
    'type': 'http', 'asgi': {'version': '3.0', 'spec_version': '2.3'}, 'http_version': '1.1', 'method': 'GET', 'scheme': 'https', 'path': url,
    'raw_path': url.encode(), 'query_string': b'', 'root_path': '', 'headers': [(b'host', b'testserver')], 'client': ('127.0.0.1', 1), 'server': ('testserver', 443),
  }  # fmt: skip
  with anyio.fail_after(5):
    await app(scope, receive, send)
    while cache_files._tasks:
      await asyncio.gather(*cache_files._tasks)
    again = await client.get(url)  # before the fix: waited forever on the abandoned download

  assert messages[0]['status'] == 200
  assert again.content == b'wheel 2.31.0'
  assert len(requests_upstream.file_requests('requests-2.31.0-py3-none-any.whl')) == 1
  row = await db.scalar(sa.select(UpstreamFile).where(UpstreamFile.cached_at.is_not(None)).execution_options(populate_existing=True))
  assert row is not None


async def test_upstream_file_failure(client: httpx2.AsyncClient, requests_upstream: FakeUpstream) -> None:
  url = (await page(client))['files'][0]['url']
  requests_upstream.down = True

  assert (await client.get(url)).status_code == 502


# --- name check (D23, D53) -------------------------------------------------------------------------------------------


async def test_names_taken_upstream_need_claim(client: httpx2.AsyncClient, requests_upstream: FakeUpstream, db: AsyncSession) -> None:
  publisher = await make_key(db, await make_user(db, 'pub@example.org', BuiltinRole.PUBLISHER))

  refused = await upload(client, publisher, wheel('requests', '0.1'))
  pre_registration = await client.post('/api/v1/projects', json={'name': 'Requests'}, headers=bearer(publisher))

  assert (refused.status_code, pre_registration.status_code) == (403, 403)
  assert 'project.claim' in refused.text
  assert (await upload(client, publisher, wheel('fresh', '0.1'))).status_code == 200
  assert requests_upstream.page_requests('fresh')


async def test_name_check_fails_closed(app: fastapi.FastAPI, client: httpx2.AsyncClient, upstream: FakeUpstream, db: AsyncSession) -> None:
  publisher = await make_key(db, await make_user(db, 'pub@example.org', BuiltinRole.PUBLISHER))
  admin = await make_key(db, await make_user(db, 'root@example.org', BuiltinRole.ADMIN))
  upstream.down = True

  assert (await upload(client, publisher, wheel('fresh', '0.1'))).status_code == 503
  assert (await upload(client, admin, wheel('fresh', '0.1'))).status_code == 200  # project.claim needs no check
  await set_config(app, db, enabled=False)
  assert (await upload(client, publisher, wheel('other', '0.1'))).status_code == 200


# --- policies --------------------------------------------------------------------------------------------------------


async def test_allow_and_deny_lists(app: fastapi.FastAPI, client: httpx2.AsyncClient, requests_upstream: FakeUpstream, db: AsyncSession) -> None:
  url = (await page(client))['files'][0]['url']
  await set_policy(app, db, deny=['Req*'])

  blocked = await client.get('/simple/requests/', headers=JSON)
  assert blocked.status_code == 403
  assert 'deny list' in blocked.json()['detail']
  assert (await client.get(url)).status_code == 403

  await set_policy(app, db, allow=['numpy', 'requests'])
  assert (await client.get('/simple/requests/', headers=JSON)).status_code == 200
  requests_upstream.add('flask')
  assert (await client.get('/simple/flask/', headers=JSON)).status_code == 403


async def test_minimum_release_age(app: fastapi.FastAPI, client: httpx2.AsyncClient, upstream: FakeUpstream, db: AsyncSession) -> None:
  now = utcnow()
  upstream.add(
    'requests',
    *files_of('2.31.0'),
    *files_of('2.32.0', uploaded=now - dt.timedelta(days=1)),
    FakeFile('requests-2.30.0.tar.gz', b'unknown age', None),
  )
  await set_policy(app, db, min_age_days=7)

  data = await page(client)

  assert sorted(item['filename'] for item in data['files']) == ['requests-2.30.0.tar.gz', 'requests-2.31.0-py3-none-any.whl', 'requests-2.31.0.tar.gz']
  assert data['versions'] == ['2.30.0', '2.31.0']
  young = hashlib.sha256(b'sdist 2.32.0').hexdigest()
  assert (await client.get(f'/files/cache/requests/{young[:2]}/{young}/requests-2.32.0.tar.gz')).status_code == 403


def osv_export(*documents: dict[str, Any]) -> bytes:
  buffer = io.BytesIO()
  with zipfile.ZipFile(buffer, 'w') as archive:
    for document in documents:
      archive.writestr(f'{document["id"]}.json', json.dumps(document))
    archive.writestr('README.txt', 'not an advisory')
  return buffer.getvalue()


ADVISORIES = (
  {
    'id': 'MAL-2024-1',
    'summary': 'Malicious code in requests',
    'modified': '2024-01-01T00:00:00Z',
    'affected': [{'package': {'ecosystem': 'PyPI', 'name': 'Requests'}, 'versions': ['2.32.0']}],
  },
  {
    'id': 'GHSA-xxxx',
    'summary': 'A bug',
    'aliases': ['CVE-2024-1'],
    'modified': '2024-02-01T00:00:00Z',
    'affected': [
      {'package': {'ecosystem': 'PyPI', 'name': 'requests'}, 'ranges': [{'type': 'ECOSYSTEM', 'events': [{'introduced': '0'}, {'fixed': '2.32.0'}]}]}
    ],
  },
  {'id': 'GHSA-npm', 'affected': [{'package': {'ecosystem': 'npm', 'name': 'requests'}, 'versions': ['1.0']}]},
  {'id': 'GHSA-gone', 'withdrawn': '2024-03-01T00:00:00Z', 'affected': [{'package': {'ecosystem': 'PyPI', 'name': 'requests'}, 'versions': ['2.31.0']}]},
)


def test_osv_refresh_imports_pypi_advisories(db_url: str, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
  migrate(db_url)
  monkeypatch.setattr('backend.settings.get_settings', lambda: Settings(database=DatabaseSettings(url=db_url)))
  export = tmp_path / 'all.zip'
  export.write_bytes(osv_export(*ADVISORIES))

  assert cli.main(['osv', 'refresh', '--file', str(export)]) == 0
  assert 'stored 2 OSV advisories' in capsys.readouterr().out
  assert cli.main(['osv', 'refresh', '--file', str(export)]) == 0  # replaces, no duplicates
  assert cli.main(['osv', 'refresh', '--file', str(tmp_path / 'missing.zip')]) == 1


async def import_advisories(db: AsyncSession) -> None:
  await osv.replace_all(db, osv.read_export(io.BytesIO(osv_export(*ADVISORIES))))
  await db.commit()


@pytest.mark.usefixtures('requests_upstream')
async def test_hide_malicious_releases(app: fastapi.FastAPI, client: httpx2.AsyncClient, db: AsyncSession) -> None:
  await import_advisories(db)
  assert await db.scalar(sa.select(sa.func.count()).select_from(OsvAdvisory)) == 2
  assert await db.scalar(sa.select(sa.func.count()).select_from(OsvAffected)) == 2

  assert (await page(client))['versions'] == ['2.31.0', '2.32.0']  # hiding is off by default
  await set_policy(app, db, hide_malicious=True)
  data = await page(client)

  assert data['versions'] == ['2.31.0']  # GHSA-xxxx affects 2.31.0 but only MAL-* hides (D57)
  view = (await client.get('/api/v1/upstream/projects/requests')).json()
  assert [(item['version'], item['advisories'], item['hidden']) for item in view['versions']] == [
    ('2.31.0', ['GHSA-xxxx'], False),
    ('2.32.0', ['MAL-2024-1'], True),
  ]
  assert [(item['id'], item['malicious']) for item in view['advisories']] == [('GHSA-xxxx', False), ('MAL-2024-1', True)]


@pytest.mark.parametrize(
  ('events', 'version', 'affected'),
  [
    ([{'introduced': '0'}, {'fixed': '2.0'}], '1.9', True),
    ([{'introduced': '0'}, {'fixed': '2.0'}], '2.0', False),
    ([{'introduced': '1.0'}, {'last_affected': '1.5'}], '1.5', True),
    ([{'introduced': '1.0'}, {'last_affected': '1.5'}], '0.9', False),
    ([{'introduced': '1.0'}], '9.0', True),
    ([{'introduced': '1.0'}, {'fixed': '1.1'}, {'introduced': '2.0'}, {'fixed': '2.1'}], '2.0.5', True),
    ([{'introduced': '1.0'}, {'fixed': '1.1'}, {'introduced': '2.0'}, {'fixed': '2.1'}], '1.5', False),
  ],
)
def test_osv_ranges(events: list[dict[str, str]], version: str, *, affected: bool) -> None:
  advisory = osv.Affecting(id='X', summary=None, aliases=[], malicious=False, versions=frozenset(), ranges=[events])

  assert advisory.affects(version) is affected


# --- settings --------------------------------------------------------------------------------------------------------


async def test_upstream_settings_api_and_credentials(client: httpx2.AsyncClient, requests_upstream: FakeUpstream, db: AsyncSession) -> None:
  admin = await make_key(db, await make_user(db, 'root@example.org', BuiltinRole.ADMIN))
  plain = await make_key(db, await make_user(db, 'plain@example.org'))

  assert (await client.get('/api/v1/settings/upstream', headers=bearer(plain))).status_code == 403
  saved = await client.put('/api/v1/settings/upstream', json={'url': INDEX, 'username': 'mirror', 'password': 'upstream-secret'}, headers=bearer(admin))
  assert saved.status_code == 200, saved.text
  assert saved.json()['has_password'] is True
  assert 'upstream-secret' not in saved.text
  stored = await upstream_config.load_config(db)
  assert stored.password_encrypted is not None
  assert 'upstream-secret' not in stored.password_encrypted

  url = (await page(client))['files'][0]['url']
  await client.get(url)
  page_request = requests_upstream.page_requests('requests')[0]
  file_request = requests_upstream.file_requests('requests-2.31.0-py3-none-any.whl')[0]
  assert page_request.headers['authorization'] == basic('upstream-secret', username='mirror')['Authorization']
  assert 'authorization' not in file_request.headers  # files live on another origin
  assert FILES.startswith('https://files.example.org')

  kept = await client.put('/api/v1/settings/upstream', json={'url': 'https://mirror.example.org/simple', 'username': 'mirror'}, headers=bearer(admin))
  assert (kept.json()['url'], kept.json()['has_password']) == ('https://mirror.example.org/simple/', True)
  cleared = await client.put('/api/v1/settings/upstream', json={'username': 'mirror', 'clear_password': True}, headers=bearer(admin))
  assert cleared.json()['has_password'] is False
  assert (await client.put('/api/v1/settings/upstream', json={'url': 'ftp://x'}, headers=bearer(admin))).status_code == 422


async def test_policy_api(client: httpx2.AsyncClient, db: AsyncSession) -> None:
  admin = await make_key(db, await make_user(db, 'root@example.org', BuiltinRole.ADMIN))

  saved = await client.put('/api/v1/settings/upstream-policy', json={'deny': ['Evil_Pkg*', 'Bad.Thing'], 'min_age_days': 3}, headers=bearer(admin))

  assert saved.json() == {'allow': [], 'deny': ['bad-thing', 'evil-pkg*'], 'min_age_days': 3, 'hide_malicious': False}
  assert (await client.put('/api/v1/settings/upstream-policy', json={'unknown': 1}, headers=bearer(admin))).status_code == 422


def test_page_parsing_resolves_relative_urls() -> None:
  body = json.dumps({'files': [{'filename': 'x-1.0.tar.gz', 'url': '../../packages/x-1.0.tar.gz#frag', 'hashes': {'sha256': 'A' * 64}}]}).encode()

  parsed = pages.parse_json(body, 'https://index.example/simple/x/', 'x')

  assert parsed['files'][0]['url'] == 'https://index.example/packages/x-1.0.tar.gz'
  assert parsed['files'][0]['hashes'] == {'sha256': 'a' * 64}
  assert parsed['versions'] == ['1.0']
  assert (pages.version_of('Foo-1.0.zip'), pages.version_of('foo-2.0-py3-none-any.whl'), pages.version_of('README')) == ('1.0', '2.0', None)


async def test_oversized_pages_are_refused(client: httpx2.AsyncClient, upstream: FakeUpstream, monkeypatch: pytest.MonkeyPatch) -> None:
  upstream.add('huge', *(FakeFile(f'huge-{index}.0.tar.gz', b'x', OLD) for index in range(50)))
  monkeypatch.setattr('backend.upstream.client.MAX_PAGE_BYTES', 1000)
  assert (await client.get('/simple/huge/', headers=JSON)).status_code == 503
