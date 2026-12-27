"""Retention of local releases (D58, D59): global default (admin) and per-project settings (owners), preview, run-now."""

from typing import Annotated

import fastapi
import pydantic

from backend.api import state as app_state
from backend.api.v1.deletion import delete_local_after_commit
from backend.auth.permissions import GlobalPermission, ProjectAction
from backend.auth.principal import CurrentPrincipal, Principal, require
from backend.db.base import utcnow
from backend.db.engine import DbSession
from backend.db.models import Project
from backend.services import projects as project_service
from backend.services import retention
from backend.services.retention import ProjectRetention, RetentionCandidate, RetentionMode, RetentionRules

router = fastapi.APIRouter(tags=['retention'])

Admin = Annotated[Principal, fastapi.Depends(require(GlobalPermission.ADMIN))]


class RetentionResult(pydantic.BaseModel):
  """Releases that a preview would delete, or that a run deleted.

  Attributes:
    releases: The releases, by project, oldest version first.
    files: Number of files.
    bytes: Bytes freed.
  """

  releases: list[RetentionCandidate]
  files: int
  bytes: int

  @classmethod
  def of(cls, releases: list[RetentionCandidate]) -> 'RetentionResult':
    """Summarise candidates.

    Args:
      releases: The candidates.

    Returns:
      The result.
    """
    return cls(releases=releases, files=sum(item.files for item in releases), bytes=sum(item.size for item in releases))


class ProjectRetentionOut(pydantic.BaseModel):
  """The retention setting of a project.

  Attributes:
    mode: default, custom or off.
    rules: The project's own rules (used with `custom`).
    defaults: The global default rules.
    effective: The rules in effect.
  """

  mode: RetentionMode
  rules: RetentionRules
  defaults: RetentionRules
  effective: RetentionRules


def _audit(request: fastapi.Request, result: RetentionResult) -> None:
  request.state.audit_details = {'releases': [f'{item.project} {item.version}' for item in result.releases], 'bytes': result.bytes}


# --- global default (admin) ------------------------------------------------------------------------------------------


@router.get('/settings/retention')
async def get_defaults(session: DbSession, _admin: Admin) -> RetentionRules:
  """The global default rules.

  Args:
    session: The database session.
    _admin: Requires admin.

  Returns:
    The rules.
  """
  return await retention.load_defaults(session)


@router.put('/settings/retention')
async def put_defaults(body: RetentionRules, request: fastapi.Request, session: DbSession, _admin: Admin) -> RetentionRules:
  """Change the global default rules (projects with their own rules or retention off are not affected).

  Args:
    body: The rules.
    request: The current request.
    session: The database session.
    _admin: Requires admin.

  Returns:
    The stored rules.
  """
  await retention.store_defaults(session, body)
  await session.commit()
  await app_state.settings_cache(request).changed()
  return body


@router.post('/retention/preview')
async def preview_all(session: DbSession, _admin: Admin, body: RetentionRules | None = None) -> RetentionResult:
  """What retention would delete now in every project.

  Args:
    session: The database session.
    _admin: Requires admin.
    body: Default rules to try instead of the stored ones.

  Returns:
    The releases.
  """
  return RetentionResult.of(await retention.preview_all(session, utcnow(), body))


@router.post('/retention/run')
async def run_all(request: fastapi.Request, session: DbSession, _admin: Admin) -> RetentionResult:
  """Apply retention to every project now.

  Args:
    request: The current request.
    session: The database session.
    _admin: Requires admin.

  Returns:
    The deleted releases.
  """
  removed, keys = await retention.apply(session, await project_service.list_projects(session), utcnow())
  result = RetentionResult.of(removed)
  _audit(request, result)
  await delete_local_after_commit(session, app_state.storage(request), keys)
  return result


# --- per project (owners) --------------------------------------------------------------------------------------------


async def _owned(session: DbSession, principal: Principal, name: str) -> Project:
  project = await project_service.get_project(session, name)
  await project_service.ensure_can(session, principal, project, ProjectAction.DELETE)
  return project


async def _project_out(session: DbSession, project: Project) -> ProjectRetentionOut:
  setting = retention.project_setting(project)
  defaults = await retention.load_defaults(session)
  return ProjectRetentionOut(mode=setting.mode, rules=setting.rules, defaults=defaults, effective=retention.effective_rules(project, defaults))


@router.get('/projects/{project}/retention')
async def get_project_retention(project: str, session: DbSession, principal: CurrentPrincipal) -> ProjectRetentionOut:
  """The retention setting of a project (owners).

  Args:
    project: The name.
    session: The database session.
    principal: The caller.

  Returns:
    The setting.
  """
  return await _project_out(session, await _owned(session, principal, project))


@router.put('/projects/{project}/retention')
async def put_project_retention(project: str, body: ProjectRetention, session: DbSession, principal: CurrentPrincipal) -> ProjectRetentionOut:
  """Use the default, set own rules or turn retention off for a project (owners).

  Args:
    project: The name.
    body: The setting.
    session: The database session.
    principal: The caller.

  Returns:
    The stored setting.
  """
  row = await _owned(session, principal, project)
  retention.set_project_setting(row, body)
  await session.commit()
  return await _project_out(session, row)


@router.post('/projects/{project}/retention/preview')
async def preview_project(project: str, session: DbSession, principal: CurrentPrincipal, body: ProjectRetention | None = None) -> RetentionResult:
  """What retention would delete now in a project (owners).

  Args:
    project: The name.
    session: The database session.
    principal: The caller.
    body: A setting to try instead of the stored one.

  Returns:
    The releases.
  """
  row = await _owned(session, principal, project)
  rules = None
  if body is not None:
    defaults = await retention.load_defaults(session)
    rules = RetentionRules() if body.mode == RetentionMode.OFF else body.rules if body.mode == RetentionMode.CUSTOM else defaults
  return RetentionResult.of(await retention.preview(session, row, utcnow(), rules))


@router.post('/projects/{project}/retention/run')
async def run_project(project: str, request: fastapi.Request, session: DbSession, principal: CurrentPrincipal) -> RetentionResult:
  """Apply retention to a project now (owners).

  Args:
    project: The name.
    request: The current request.
    session: The database session.
    principal: The caller.

  Returns:
    The deleted releases.
  """
  row = await _owned(session, principal, project)
  removed, keys = await retention.apply(session, [row], utcnow())
  result = RetentionResult.of(removed)
  _audit(request, result)
  await delete_local_after_commit(session, app_state.storage(request), keys)
  return result
