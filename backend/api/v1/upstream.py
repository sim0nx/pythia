"""Upstream connection (admin), policies (`policy.manage`), and the view of an upstream project with OSV data."""

import datetime as dt
from typing import Annotated

import fastapi
import pydantic

from backend.api import state as app_state
from backend.api.problems import Problem
from backend.api.reader import IndexViewer
from backend.api.v1.schemas import Strict
from backend.auth.permissions import GlobalPermission
from backend.auth.principal import Principal, require
from backend.db.base import utcnow
from backend.db.engine import DbSession
from backend.index import names
from backend.upstream import cache as upstream_cache
from backend.upstream import config as upstream_config
from backend.upstream import osv, pages
from backend.upstream.client import UpstreamUnavailableError

router = fastapi.APIRouter(tags=['upstream'])

Admin = Annotated[Principal, fastapi.Depends(require(GlobalPermission.ADMIN))]
PolicyManager = Annotated[Principal, fastapi.Depends(require(GlobalPermission.POLICY_MANAGE))]
CacheManager = Annotated[Principal, fastapi.Depends(require(GlobalPermission.CACHE_MANAGE))]


class UpstreamOut(pydantic.BaseModel):
  """The upstream connection (the password is never returned).

  Attributes:
    enabled: Pass-through on.
    url: Simple API root of the upstream index.
    username: HTTP Basic user.
    has_password: A password is stored.
    proxy: Outbound HTTP proxy.
    timeout_seconds: Request timeout.
    page_ttl_seconds: Page freshness.
  """

  enabled: bool
  url: str
  username: str | None
  has_password: bool
  proxy: str | None
  timeout_seconds: float
  page_ttl_seconds: int

  @classmethod
  def of(cls, config: upstream_config.UpstreamConfig) -> 'UpstreamOut':
    """Build from the stored configuration.

    Args:
      config: The configuration.

    Returns:
      The API representation.
    """
    return cls(has_password=config.password_encrypted is not None, **config.model_dump(exclude={'password_encrypted'}))


class UpstreamIn(Strict):
  """Change the upstream connection.

  Attributes:
    enabled: Pass-through on.
    url: Simple API root of the upstream index.
    username: HTTP Basic user (None = no credentials).
    password: New password; omit to keep the stored one.
    clear_password: Remove the stored password.
    proxy: Outbound HTTP proxy URL.
    timeout_seconds: Request timeout.
    page_ttl_seconds: Page freshness.
  """

  enabled: bool = True
  url: str = upstream_config.DEFAULT_URL
  username: Annotated[str, pydantic.StringConstraints(min_length=1, max_length=200)] | None = None
  password: Annotated[str, pydantic.StringConstraints(min_length=1, max_length=1000)] | None = None
  clear_password: bool = False
  proxy: Annotated[str, pydantic.StringConstraints(pattern=r'^(https?|socks5h?)://')] | None = None
  timeout_seconds: float = 30
  page_ttl_seconds: int = 600


@router.get('/settings/upstream')
async def get_upstream(session: DbSession, _admin: Admin) -> UpstreamOut:
  """The upstream connection.

  Args:
    session: The database session.
    _admin: An admin.

  Returns:
    The settings.
  """
  return UpstreamOut.of(await upstream_config.load_config(session))


@router.put('/settings/upstream')
async def set_upstream(body: UpstreamIn, request: fastapi.Request, session: DbSession, _admin: Admin) -> UpstreamOut:
  """Change the upstream connection; the password is stored encrypted with the master key.

  Args:
    body: The new settings.
    request: The current request.
    session: The database session.
    _admin: An admin.

  Returns:
    The settings.

  Raises:
    Problem: 422 for invalid values.
  """
  current = await upstream_config.load_config(session)
  if body.password is not None:
    encrypted = app_state.secretbox(request).encrypt(body.password.encode(), context=upstream_config.PASSWORD_CONTEXT)
  else:
    encrypted = None if body.clear_password or body.username is None else current.password_encrypted
  try:
    config = upstream_config.UpstreamConfig(**body.model_dump(exclude={'password', 'clear_password'}), password_encrypted=encrypted)
  except pydantic.ValidationError as exc:
    raise Problem(422, 'Invalid settings', '; '.join(error['msg'] for error in exc.errors())) from None
  await upstream_config.store_config(session, config)
  await session.commit()
  await app_state.settings_cache(request).changed()
  return UpstreamOut.of(config)


@router.get('/settings/upstream-policy')
async def get_policy(session: DbSession, _manager: PolicyManager) -> upstream_config.UpstreamPolicy:
  """The upstream policies.

  Args:
    session: The database session.
    _manager: A policy manager.

  Returns:
    The policies.
  """
  return await upstream_config.load_policy(session)


@router.put('/settings/upstream-policy')
async def set_policy(
  body: upstream_config.UpstreamPolicy, request: fastapi.Request, session: DbSession, _manager: PolicyManager
) -> upstream_config.UpstreamPolicy:
  """Change the upstream policies (patterns are stored normalized).

  Args:
    body: The new policies.
    request: The current request.
    session: The database session.
    _manager: A policy manager.

  Returns:
    The policies.
  """
  await upstream_config.store_policy(session, body)
  await session.commit()
  await app_state.settings_cache(request).changed()
  return body


class AdvisoryOut(pydantic.BaseModel):
  """An OSV advisory.

  Attributes:
    id: OSV id.
    summary: Summary.
    aliases: Other ids.
    malicious: A `MAL-*` advisory.
  """

  id: str
  summary: str | None
  aliases: list[str]
  malicious: bool


class UpstreamVersionOut(pydantic.BaseModel):
  """A version of an upstream project.

  Attributes:
    version: The version.
    advisories: Ids of advisories affecting it.
    hidden: Hidden by a policy (minimum age, malicious).
  """

  version: str
  advisories: list[str]
  hidden: bool


class UpstreamProjectOut(pydantic.BaseModel):
  """What pythia knows about an upstream project.

  Attributes:
    name: Normalized name.
    blocked: Why the allow/deny policy blocks it, if it does.
    status: Upstream status marker.
    status_reason: Reason.
    fetched_at: Last successful contact with upstream.
    stale: Upstream was unreachable; the stored page is older than the TTL.
    versions: Versions, oldest first, with advisories.
    advisories: Advisories naming the project.
  """

  name: str
  blocked: str | None
  status: str
  status_reason: str | None
  fetched_at: dt.datetime
  stale: bool
  versions: list[UpstreamVersionOut]
  advisories: list[AdvisoryOut]


@router.get('/upstream/projects/{project}')
async def get_upstream_project(project: str, request: fastapi.Request, session: DbSession, _viewer: IndexViewer) -> UpstreamProjectOut:
  """An upstream project with its versions and OSV advisories (fetched from upstream if not stored or outdated).

  Args:
    project: The name.
    request: The current request.
    session: The database session.
    _viewer: Read access check.

  Returns:
    The project.

  Raises:
    Problem: 404 if upstream does not have it, 503 if upstream cannot be reached and nothing is stored.
  """
  name = names.normalize(project)
  config = await upstream_config.load_config(session)
  if not config.enabled:
    raise Problem(404, 'Project not found')
  policy = await upstream_config.load_policy(session)
  try:
    result = await upstream_cache.lookup(session, app_state.upstream(request), config, name)
  except UpstreamUnavailableError as exc:
    raise Problem(503, 'Upstream unavailable') from exc
  if not result.found or result.row is None:
    raise Problem(404, 'Project not found')
  page = result.row.page
  advisories = await osv.advisories_for(session, name)
  malicious = [advisory for advisory in advisories if advisory.malicious] if policy.hide_malicious else []
  now = utcnow()
  uploads: dict[str, list[dt.datetime | None]] = {}
  for entry in map(pages.current, page['files']):
    version = entry['version']
    if version is not None:
      uploads.setdefault(version, []).append(pages.upload_time(entry['upload_time']))
  versions = [
    UpstreamVersionOut(
      version=version,
      advisories=[advisory.id for advisory in advisories if advisory.affects(version)],
      hidden=bool(uploads.get(version)) and all(upstream_cache.file_hidden(version, uploaded, policy, malicious, now) for uploaded in uploads.get(version, [])),
    )
    for version in page['versions']
  ]
  return UpstreamProjectOut(
    name=name,
    blocked=policy.block_reason(name),
    status=page['status'],
    status_reason=page['status_reason'],
    fetched_at=result.row.fetched_at,
    stale=result.stale,
    versions=versions,
    advisories=[AdvisoryOut(id=item.id, summary=item.summary, aliases=item.aliases, malicious=item.malicious) for item in advisories],
  )


@router.post('/upstream/projects/{project}/refresh', status_code=204)
async def refresh_upstream_project(project: str, request: fastapi.Request, session: DbSession, _manager: CacheManager) -> None:
  """Ask upstream for a project's page now, ignoring the TTL.

  Args:
    project: The name.
    request: The current request.
    session: The database session.
    _manager: A cache manager.

  Raises:
    Problem: 503 if upstream cannot be reached.
  """
  name = names.normalize(project)
  config = await upstream_config.load_config(session)
  try:
    result = await upstream_cache.lookup(session, app_state.upstream(request), config.model_copy(update={'page_ttl_seconds': 0}), name)
  except UpstreamUnavailableError as exc:
    raise Problem(503, 'Upstream unavailable') from exc
  if result.stale:
    raise Problem(503, 'Upstream unavailable', 'the stored page was kept')
