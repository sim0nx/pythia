"""Simple Repository API (`/simple/`): local projects, else the upstream page (pass-through, D2), rewritten to `/files/cache/`.

Also `/packages/<filename>` when `index.legacy_packages_urls` is on: file URLs of other index servers (e.g. in lock
files made against an index that ran at the same address before), redirected to the file's URL as the project page
lists it.
"""

import re
import urllib.parse

import fastapi
from packaging.utils import InvalidSdistFilename, InvalidWheelFilename, parse_sdist_filename, parse_wheel_filename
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
from backend.upstream.cache import PageView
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


async def _upstream_view(request: fastapi.Request, session: DbSession, name: str) -> tuple[PageView, bool]:
  """The upstream project page as served (policies applied) and whether it is a stale copy.

  Args:
    request: The current request.
    session: The database session.
    name: Normalized project name.

  Returns:
    The page after policies, and True when upstream was down and a stored copy is used.

  Raises:
    Problem: 404 when upstream is off or has no such project, 403 when a policy blocks it, 503 when upstream is down
      and no copy is stored.
  """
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
  return await upstream_cache.page_view(session, result.row, policy), result.stale


async def _upstream_detail(request: fastapi.Request, session: DbSession, name: str, content_type: str) -> fastapi.Response:
  view, stale = await _upstream_view(request, session, name)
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
  return _response(render.project_detail(detail, content_type), content_type, {STALE_HEADER: 'stale'} if stale else None)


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


def _project_of(filename: str) -> str | None:
  """The normalized project name of a distribution filename.

  Args:
    filename: A wheel or sdist filename.

  Returns:
    The name, or None when the filename is not one of a wheel or sdist.
  """
  try:
    name = parse_wheel_filename(filename)[0] if filename.endswith('.whl') else parse_sdist_filename(filename)[0]
  except (InvalidWheelFilename, InvalidSdistFilename):
    return None
  return names.normalize(name)


def _legacy_packages_urls(request: fastapi.Request) -> None:
  """Answer 404 below `/packages/` unless `index.legacy_packages_urls` is on (checked before read access).

  Args:
    request: The current request.

  Raises:
    Problem: 404 when the setting is off.
  """
  if not app_state.settings(request).index.legacy_packages_urls:
    raise Problem(404, 'Not Found')


@router.api_route('/packages/{path:path}', methods=['GET', 'HEAD'], dependencies=[fastapi.Depends(_legacy_packages_urls)])
async def legacy_file(path: str, request: fastapi.Request, session: DbSession, _reader: IndexReader) -> fastapi.Response:
  """Redirect a `/packages/[<folders>/]<filename>` URL of another index server to the file's URL in this index.

  Only with `index.legacy_packages_urls` on; otherwise the path is a 404 (still never the web UI page).

  The file is looked up on its project's page, so the same rules apply as there: a local project shadows upstream,
  quarantined projects and files hidden by a policy are not found. A 302, not a 301: a filename may be reused.

  Args:
    path: The path below `/packages/`; its last segment is the filename.
    request: The current request.
    session: The database session.
    _reader: Read access check.

  Returns:
    A redirect to `/files/local/...` or `/files/cache/...`.

  Raises:
    Problem: 404 for unknown files; 403 and 503 as for the upstream project page.
  """
  filename = path.rsplit('/', 1)[-1]
  project = _project_of(filename)
  if project is None:
    raise Problem(404, 'File not found')
  url = None
  row = await project_service.find_project(session, project)
  if row is None:
    view, _stale = await _upstream_view(request, session, project)
    url = next((_cache_url(view.name, item.entry['hashes']['sha256'], filename) for item in view.files if item.entry['filename'] == filename), None)
  elif row.status != ProjectStatus.QUARANTINED:
    releases = await project_service.releases_of(session, row)
    files = await project_service.files_of(session, [release.id for release in releases])
    url = next((f'{FILES_PREFIX}/{item.storage_key}' for item in files if item.filename == filename), None)
  if url is None:
    raise Problem(404, 'File not found')
  return fastapi.responses.RedirectResponse(url, status_code=302)
