"""Simple Repository API (`/simple/`): local projects, else the upstream page (pass-through, D2), rewritten to `/files/cache/`."""

import re
import urllib.parse

import fastapi
from packaging.version import Version

from backend.api import state as app_state
from backend.api.problems import Problem
from backend.api.reader import IndexReader
from backend.db.engine import DbSession
from backend.db.models import ProjectStatus
from backend.index import names, negotiation
from backend.index import simple as render
from backend.services import projects as project_service
from backend.upstream import cache as upstream_cache
from backend.upstream import config as upstream_config
from backend.upstream.client import UpstreamUnavailableError

router = fastapi.APIRouter(include_in_schema=False)

FILES_PREFIX = '/files/local'
CACHE_PREFIX = '/files/cache'
# says that upstream could not be reached and an older copy of the page is served (offline mode, D4)
STALE_HEADER = 'X-Pythia-Upstream'


def _content_type(request: fastapi.Request) -> str:
  chosen = negotiation.choose(request.headers.get('accept'), request.query_params.get('format'))
  if chosen is None:
    raise Problem(406, 'Not acceptable', f'supported: {", ".join(negotiation.SUPPORTED)}', headers={'Vary': 'Accept'})
  return chosen


def _response(body: str, content_type: str, headers: dict[str, str] | None = None) -> fastapi.Response:
  media_type = content_type if content_type == negotiation.JSON_V1 else f'{content_type}; charset=utf-8'
  return fastapi.Response(body, media_type=media_type, headers={'Vary': 'Accept', 'Cache-Control': 'max-age=0, must-revalidate'} | (headers or {}))


# distribution filenames rarely need quoting; quote() is the slow part of a page with thousands of files
_URL_SAFE = re.compile(r'^[A-Za-z0-9._~-]+$')


def _cache_url(project: str, sha256: str, filename: str) -> str:
  name = filename if _URL_SAFE.match(filename) is not None else urllib.parse.quote(filename)
  return f'{CACHE_PREFIX}/{project}/{sha256[:2]}/{sha256}/{name}'


async def _upstream_detail(request: fastapi.Request, session: DbSession, name: str, content_type: str) -> fastapi.Response:
  config = await upstream_config.cached_config(app_state.settings_cache(request))
  if not config.enabled:
    raise Problem(404, 'Project not found')
  policy = await upstream_config.cached_policy(app_state.settings_cache(request))
  reason = policy.block_reason(name)
  if reason is not None:
    raise Problem(403, 'Blocked by policy', f'upstream project {name!r} is {reason} of this index')
  try:
    result = await upstream_cache.lookup(session, app_state.upstream(request), config, name)
  except UpstreamUnavailableError as exc:
    raise Problem(503, 'Upstream unavailable', 'the upstream index cannot be reached and no copy of this page is stored') from exc
  app_state.downloads(request).page_requested(name)  # last request (written by the statistics flush, no write here)
  if not result.found or result.row is None:
    raise Problem(404, 'Project not found')
  view = await upstream_cache.page_view(session, result.row, policy)
  base = str(request.base_url).rstrip('/')
  entries = []
  for item in view.files:
    entry = item.entry
    sha256 = entry['hashes']['sha256']
    url = _cache_url(view.name, sha256, entry['filename'])
    entries.append(
      render.SimpleFile(
        filename=entry['filename'],
        url=url,
        sha256=sha256,
        size=entry['size'],
        upload_time=entry['upload_time'],
        requires_python=entry['requires_python'],
        metadata_sha256=entry['metadata_sha256'],
        has_metadata=entry['has_metadata'],
        yanked=entry['yanked'],
        provenance_url=f'{base}{url}.provenance' if entry['provenance'] is not None else None,
        other_hashes={key: value for key, value in entry['hashes'].items() if key != 'sha256'},
      )
    )
  detail = render.SimpleProject(name=view.name, status=view.status, status_reason=view.status_reason, versions=view.versions, files=entries)
  return _response(render.project_detail(detail, content_type), content_type, {STALE_HEADER: 'stale'} if result.stale else None)


@router.get('/simple/')
async def project_list(request: fastapi.Request, session: DbSession, _reader: IndexReader) -> fastapi.Response:
  """All local projects (D20).

  Args:
    request: The current request.
    session: The database session.
    _reader: Read access check.

  Returns:
    HTML or JSON, as negotiated.
  """
  content_type = _content_type(request)
  projects = await project_service.list_projects(session)
  return _response(render.project_list([(project.name, project.normalized_name) for project in projects], content_type), content_type)


@router.get('/simple/{project}/')
async def project_detail(project: str, request: fastapi.Request, session: DbSession, _reader: IndexReader) -> fastapi.Response:
  """One local project's files; other spellings of the name redirect to the normalized URL.

  Args:
    project: The project name as requested.
    request: The current request.
    session: The database session.
    _reader: Read access check.

  Returns:
    HTML or JSON, as negotiated, or a redirect.
  """
  normalized = names.normalize(project)
  if project != normalized:
    query = f'?{request.url.query}' if request.url.query else ''
    return fastapi.responses.RedirectResponse(f'/simple/{normalized}/{query}', status_code=301)
  content_type = _content_type(request)
  row = await project_service.find_project(session, normalized)
  if row is None:
    return await _upstream_detail(request, session, normalized, content_type)
  releases = await project_service.releases_of(session, row)
  by_id = {release.id: release for release in releases}
  files = [] if row.status == ProjectStatus.QUARANTINED else await project_service.files_of(session, list(by_id))
  files.sort(key=lambda item: (Version(by_id[item.release_id].version), item.filename))
  entries = [
    render.SimpleFile(
      filename=item.filename,
      url=f'{FILES_PREFIX}/{item.storage_key}',
      sha256=item.sha256,
      size=item.size,
      upload_time=item.uploaded_at,
      requires_python=item.requires_python,
      metadata_sha256=item.metadata_sha256,
      yanked=(by_id[item.release_id].yanked_reason or True) if by_id[item.release_id].yanked else False,
    )
    for item in files
  ]
  detail = render.SimpleProject(
    name=row.normalized_name,
    status=row.status.value,
    status_reason=row.status_reason,
    versions=[release.version for release in releases],
    files=entries,
  )
  return _response(render.project_detail(detail, content_type), content_type)
