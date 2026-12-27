"""Local projects: catalogue (readable like the index, D8) and management (D11) by project role (D32)."""

import datetime as dt
import uuid
from typing import Annotated, Any

import fastapi
import pydantic

from backend.api import state as app_state
from backend.api.problems import Problem
from backend.api.reader import IndexViewer
from backend.api.v1.deletion import delete_local_after_commit
from backend.api.v1.schemas import Strict
from backend.auth.permissions import GlobalPermission, ProjectAction, ProjectRole
from backend.auth.principal import CurrentPrincipal, Principal, require
from backend.db.engine import DbSession
from backend.db.models import DistributionFile, PackageType, Project, ProjectStatus, Release
from backend.index import names
from backend.services import dependencies
from backend.services import projects as project_service
from backend.upstream import config as upstream_config

router = fastapi.APIRouter(prefix='/projects', tags=['projects'])

ProjectManager = Annotated[Principal, fastapi.Depends(require(GlobalPermission.PROJECT_MANAGE_ANY))]
ProjectName = Annotated[str, pydantic.StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Reason = Annotated[str, pydantic.StringConstraints(strip_whitespace=True, max_length=500)]


class ProjectSummary(pydantic.BaseModel):
  """A project in the list.

  Attributes:
    name: Display name.
    normalized_name: Normalized name (used in URLs).
    status: Project status marker.
    latest_version: Newest non-yanked version (newest version if all are yanked), if any.
    summary: Summary of that version.
    updated_at: Last upload or status change.
  """

  name: str
  normalized_name: str
  status: ProjectStatus
  latest_version: str | None
  summary: str | None
  updated_at: dt.datetime


class ReleaseSummary(pydantic.BaseModel):
  """A release in a project's history.

  Attributes:
    version: The version.
    yanked: Whether it is yanked.
    yanked_reason: Reason, if given.
    summary: Summary.
    created_at: First upload.
  """

  version: str
  yanked: bool
  yanked_reason: str | None
  summary: str | None
  created_at: dt.datetime

  @classmethod
  def of(cls, release: Release) -> 'ReleaseSummary':
    """Build from a model.

    Args:
      release: The release.

    Returns:
      The summary.
    """
    return cls(version=release.version, yanked=release.yanked, yanked_reason=release.yanked_reason, summary=release.summary, created_at=release.created_at)


class ProjectOut(pydantic.BaseModel):
  """A project with its release history.

  Attributes:
    id: The project.
    name: Display name.
    normalized_name: Normalized name.
    status: Project status marker.
    status_reason: Reason, if given.
    created_at: Creation.
    updated_at: Last upload or status change.
    releases: Releases, newest first.
    my_actions: What the caller may do on the project.
  """

  id: uuid.UUID
  name: str
  normalized_name: str
  status: ProjectStatus
  status_reason: str | None
  created_at: dt.datetime
  updated_at: dt.datetime
  releases: list[ReleaseSummary]
  my_actions: list[ProjectAction]


class FileOut(pydantic.BaseModel):
  """A distribution file.

  Attributes:
    filename: The filename.
    packagetype: Wheel or sdist.
    python_version: Python tag of the upload.
    requires_python: Requires-Python.
    size: Size in bytes.
    sha256: SHA-256.
    blake2b_256: BLAKE2b-256.
    has_metadata: A core metadata file is served.
    url: Download URL.
    uploaded_at: Upload time.
    uploaded_by: Uploader's e-mail or name.
    uploaded_via: Upload client.
  """

  filename: str
  packagetype: PackageType
  python_version: str
  requires_python: str | None
  size: int
  sha256: str
  blake2b_256: str
  has_metadata: bool
  url: str
  uploaded_at: dt.datetime
  uploaded_by: str | None
  uploaded_via: str | None

  @classmethod
  def of(cls, row: DistributionFile) -> 'FileOut':
    """Build from a model.

    Args:
      row: The file.

    Returns:
      The file.
    """
    return cls(
      filename=row.filename,
      packagetype=row.packagetype,
      python_version=row.python_version,
      requires_python=row.requires_python,
      size=row.size,
      sha256=row.sha256,
      blake2b_256=row.blake2b_256,
      has_metadata=row.metadata_sha256 is not None,
      url=f'/files/local/{row.storage_key}',
      uploaded_at=row.uploaded_at,
      uploaded_by=row.uploaded_by_label,
      uploaded_via=row.uploaded_via,
    )


class ReleaseOut(ReleaseSummary):
  """A release with metadata, README and files.

  Attributes:
    requires_python: Requires-Python.
    keywords: Keywords.
    metadata_version: Metadata-Version.
    core_metadata: Parsed core metadata (without the description).
    readme_html: Rendered, sanitized README.
    files: Files (empty for quarantined projects).
  """

  requires_python: str | None
  keywords: str | None
  metadata_version: str
  core_metadata: dict[str, Any]
  readme_html: str | None
  files: list[FileOut]


class ProjectCreate(Strict):
  """Create (pre-register) an empty project.

  Attributes:
    name: The name.
  """

  name: ProjectName


class StatusUpdate(Strict):
  """Change the project status.

  Attributes:
    status: The new status.
    reason: Optional reason.
  """

  status: ProjectStatus
  reason: Reason | None = None


class YankRequest(Strict):
  """Yank a release.

  Attributes:
    reason: Optional reason shown to installers.
  """

  reason: Reason | None = None


class ProjectMemberOut(pydantic.BaseModel):
  """A project member.

  Attributes:
    id: The membership.
    role: Owner or maintainer.
    kind: `user`, `service_account` or `group`.
    subject_id: The user, service account or group.
    label: E-mail, service account name or group name.
    name: Display name: a user's full name, else the label.
    email: A user's e-mail address (for a mail link); None for service accounts and groups.
  """

  id: uuid.UUID
  role: ProjectRole
  kind: str
  subject_id: uuid.UUID
  label: str
  name: str
  email: str | None

  @classmethod
  def of(cls, view: project_service.MemberView) -> 'ProjectMemberOut':
    """Build from a member view.

    Args:
      view: The member.

    Returns:
      The member.
    """
    member = view.member
    subject = member.user_id or member.service_account_id or member.group_id
    assert subject is not None  # noqa: S101  # guaranteed by the table's CHECK constraint
    return cls(id=member.id, role=member.role, kind=view.kind, subject_id=subject, label=view.label, name=view.name, email=view.email)


class MemberCreate(Strict):
  """Grant a project role to exactly one user, service account or group.

  Attributes:
    role: Owner or maintainer.
    user_id: The user.
    service_account_id: The service account.
    group_id: The group.
  """

  role: ProjectRole
  user_id: uuid.UUID | None = None
  service_account_id: uuid.UUID | None = None
  group_id: uuid.UUID | None = None


class BulkGrant(MemberCreate):
  """Grant a project role on many projects to exactly one user, service account or group (migrations).

  Attributes:
    projects: The projects (names); empty with `all_projects`.
    all_projects: Every local project.
  """

  projects: list[ProjectName] = pydantic.Field(default_factory=list, max_length=10000)
  all_projects: bool = False


class GrantResult(pydantic.BaseModel):
  """What a bulk grant did on one project.

  Attributes:
    project: The project's name.
    outcome: Added, changed, unchanged or refused (the subject is the last owner and would be demoted).
  """

  project: str
  outcome: project_service.GrantOutcome


class MemberCandidateOut(pydantic.BaseModel):
  """Someone who can be made a member.

  Attributes:
    kind: user, service_account or group.
    id: Their id (use as user_id, service_account_id or group_id).
    label: E-mail and name, or the name.
  """

  kind: str
  id: uuid.UUID
  label: str


class MemberUpdate(Strict):
  """Change a member's role.

  Attributes:
    role: The new role.
  """

  role: ProjectRole


async def summary_of(session: DbSession, project: Project) -> ProjectSummary:
  """The list entry of a project.

  Args:
    session: The database session.
    project: The project.

  Returns:
    The summary.
  """
  latest = _latest(await project_service.releases_of(session, project))
  return ProjectSummary(
    name=project.name,
    normalized_name=project.normalized_name,
    status=project.status,
    latest_version=latest.version if latest is not None else None,
    summary=latest.summary if latest is not None else None,
    updated_at=project.updated_at,
  )


def _latest(releases: list[Release]) -> Release | None:
  usable = [release for release in releases if not release.yanked] or releases
  return usable[-1] if usable else None


async def _actions(session: DbSession, principal: Principal | None, project: Project) -> list[ProjectAction]:
  if principal is None or principal.restriction is not None:
    return []
  return sorted(await project_service.allowed_actions(session, principal, project))


async def _project_out(session: DbSession, principal: Principal | None, project: Project) -> ProjectOut:
  releases = await project_service.releases_of(session, project)
  return ProjectOut(
    id=project.id,
    name=project.name,
    normalized_name=project.normalized_name,
    status=project.status,
    status_reason=project.status_reason,
    created_at=project.created_at,
    updated_at=project.updated_at,
    releases=[ReleaseSummary.of(release) for release in reversed(releases)],
    my_actions=await _actions(session, principal, project),
  )


async def _managed(session: DbSession, principal: Principal, name: str, action: ProjectAction) -> Project:
  project = await project_service.get_project(session, name)
  await project_service.ensure_can(session, principal, project, action)
  return project


async def _delete_after_commit(request: fastapi.Request, session: DbSession, keys: list[str]) -> None:
  await delete_local_after_commit(session, app_state.storage(request), keys)


# --- catalogue -------------------------------------------------------------------------------------------------------


@router.get('')
async def list_projects(session: DbSession, _viewer: IndexViewer) -> list[ProjectSummary]:
  """All local projects.

  Args:
    session: The database session.
    _viewer: Read access check.

  Returns:
    The projects.
  """
  return [await summary_of(session, project) for project in await project_service.list_projects(session)]


@router.post('', status_code=201)
async def create_project(body: ProjectCreate, request: fastapi.Request, session: DbSession, principal: CurrentPrincipal) -> ProjectOut:
  """Pre-register an empty project (needs `project.create`, and `project.claim` for names that exist upstream).

  The caller becomes its owner.

  Args:
    body: The name.
    request: The current request.
    session: The database session.
    principal: The caller.

  Returns:
    The project.
  """
  project = await project_service.create_project(session, principal, body.name, app_state.upstream(request))
  return await _project_out(session, principal, project)


@router.get('/{project}')
async def get_project(project: str, session: DbSession, viewer: IndexViewer) -> ProjectOut:
  """A project with its releases.

  Args:
    project: The name (any spelling).
    session: The database session.
    viewer: The caller, if identified.

  Returns:
    The project.
  """
  return await _project_out(session, viewer, await project_service.get_project(session, project))


@router.get('/{project}/releases/{version}')
async def get_release(project: str, version: str, session: DbSession, _viewer: IndexViewer) -> ReleaseOut:
  """A release with metadata, README and files.

  Args:
    project: The name.
    version: The version (any spelling).
    session: The database session.
    _viewer: Read access check.

  Returns:
    The release.
  """
  row = await project_service.get_project(session, project)
  release = await project_service.get_release(session, row, version)
  files = [] if row.status == ProjectStatus.QUARANTINED else await project_service.files_of(session, [release.id])
  summary = ReleaseSummary.of(release)
  return ReleaseOut(
    **summary.model_dump(),
    requires_python=release.requires_python,
    keywords=release.keywords,
    metadata_version=release.metadata_version,
    core_metadata=release.core_metadata,
    readme_html=release.readme_html,
    files=[FileOut.of(item) for item in files],
  )


@router.get('/{project}/dependencies')
async def get_dependencies(
  project: str,
  *,
  request: fastapi.Request,
  session: DbSession,
  _principal: CurrentPrincipal,
  version: str | None = None,
  python: str | None = None,
  platform: dependencies.Platform = 'linux',
  extra: Annotated[list[str] | None, fastapi.Query()] = None,
) -> dependencies.DependencyReport:
  """The dependency tree of a release for a target environment (D82-D85).

  Missing upstream pages and the core metadata of chosen versions are fetched and cached, as an install would; one
  request may cause hundreds of upstream requests, so only signed-in callers may ask (owner, 2026-12-05).

  Args:
    project: The name.
    request: The current request.
    session: The database session.
    _principal: A signed-in user or API key.
    version: The release (default: the newest one not yanked).
    python: Target Python version (default: the newest the release supports).
    platform: Target operating system.
    extra: Extras of the release to switch on (repeatable).

  Returns:
    The tree.

  Raises:
    Problem: 404 unknown project or release, 422 unknown Python version or extra.
  """
  row = await project_service.get_project(session, project)
  releases = await project_service.releases_of(session, row)
  if version is not None:
    release = await project_service.get_release(session, row, version)
  else:
    latest = _latest(releases)
    if latest is None:
      raise Problem(404, 'Release not found', 'the project has no releases yet')
    release = latest
  if python is not None and python not in dependencies.PYTHONS:
    raise Problem(422, 'Unknown Python version', f'choose one of {", ".join(dependencies.PYTHONS)}')
  declared = {names.normalize(item) for item in (release.core_metadata or {}).get('provides_extra') or []}
  selected = frozenset(names.normalize(item) for item in extra or [])
  if selected - declared:
    raise Problem(422, 'Unknown extra', f'{release.version} declares no extra {", ".join(sorted(selected - declared))}')
  target = dependencies.Target(python or dependencies.default_python(release.requires_python), platform, selected)
  cache = app_state.settings_cache(request)
  # the resolver opens sessions of its own (concurrent lookups); nothing of this request may hold a write lock meanwhile
  await session.commit()
  return await dependencies.resolve(
    app_state.database(request),
    app_state.cache_storage(request),
    app_state.upstream(request),
    await upstream_config.cached_config(cache),
    await upstream_config.cached_policy(cache),
    project=row,
    release=release,
    versions=[item.version for item in reversed(releases)],
    target=target,
  )


# --- management ------------------------------------------------------------------------------------------------------


@router.put('/{project}/status')
async def set_status(project: str, body: StatusUpdate, session: DbSession, principal: CurrentPrincipal) -> ProjectOut:
  """Set the project status (owners): archived and quarantined refuse uploads, quarantined hides files.

  Args:
    project: The name.
    body: Status and reason.
    session: The database session.
    principal: The caller.

  Returns:
    The project.
  """
  row = await _managed(session, principal, project, ProjectAction.STATUS)
  project_service.set_status(row, body.status, body.reason)
  return await _project_out(session, principal, row)


@router.delete('/{project}', status_code=204)
async def delete_project(project: str, request: fastapi.Request, session: DbSession, principal: CurrentPrincipal) -> None:
  """Delete a project with all its files (owners); the name passes through to upstream again (D49).

  Args:
    project: The name.
    request: The current request.
    session: The database session.
    principal: The caller.
  """
  row = await _managed(session, principal, project, ProjectAction.DELETE)
  await _delete_after_commit(request, session, await project_service.delete_project(session, row))


@router.put('/{project}/releases/{version}/yank')
async def yank_release(project: str, version: str, body: YankRequest, session: DbSession, principal: CurrentPrincipal) -> ReleaseSummary:
  """Yank a release (owners and maintainers).

  Args:
    project: The name.
    version: The version.
    body: Optional reason.
    session: The database session.
    principal: The caller.

  Returns:
    The release.
  """
  row = await _managed(session, principal, project, ProjectAction.YANK)
  release = await project_service.get_release(session, row, version)
  project_service.set_yanked(release, yanked=True, reason=body.reason or None)
  return ReleaseSummary.of(release)


@router.delete('/{project}/releases/{version}/yank')
async def unyank_release(project: str, version: str, session: DbSession, principal: CurrentPrincipal) -> ReleaseSummary:
  """Unyank a release (owners and maintainers).

  Args:
    project: The name.
    version: The version.
    session: The database session.
    principal: The caller.

  Returns:
    The release.
  """
  row = await _managed(session, principal, project, ProjectAction.YANK)
  release = await project_service.get_release(session, row, version)
  project_service.set_yanked(release, yanked=False, reason=None)
  return ReleaseSummary.of(release)


@router.delete('/{project}/releases/{version}', status_code=204)
async def delete_release(project: str, version: str, request: fastapi.Request, session: DbSession, principal: CurrentPrincipal) -> None:
  """Delete a release and its files (owners).

  Args:
    project: The name.
    version: The version.
    request: The current request.
    session: The database session.
    principal: The caller.
  """
  row = await _managed(session, principal, project, ProjectAction.DELETE)
  release = await project_service.get_release(session, row, version)
  await _delete_after_commit(request, session, await project_service.delete_release(session, release))


@router.delete('/{project}/files/{filename}', status_code=204)
async def delete_file(project: str, filename: str, request: fastapi.Request, session: DbSession, principal: CurrentPrincipal) -> None:
  """Delete one file (owners); its filename may be uploaded again (D48).

  Args:
    project: The name.
    filename: The filename.
    request: The current request.
    session: The database session.
    principal: The caller.
  """
  row = await _managed(session, principal, project, ProjectAction.DELETE)
  item = await project_service.get_file(session, row, filename)
  await _delete_after_commit(request, session, await project_service.delete_file(session, item))


# --- members ---------------------------------------------------------------------------------------------------------


@router.get('/{project}/member-candidates')
async def member_candidates(
  project: str, session: DbSession, principal: CurrentPrincipal, q: Annotated[str, fastapi.Query(min_length=2, max_length=100)]
) -> list[MemberCandidateOut]:
  """Find users, service accounts and groups to add as members (owners).

  Args:
    project: The name.
    session: The database session.
    principal: The caller.
    q: Part of an e-mail address or name (at least 2 characters).

  Returns:
    Up to 10 of each kind.
  """
  await _managed(session, principal, project, ProjectAction.MEMBERS)
  return [MemberCandidateOut(kind=item.kind, id=item.id, label=item.label) for item in await project_service.member_candidates(session, q)]


@router.get('/{project}/members')
async def list_members(project: str, session: DbSession, _viewer: IndexViewer) -> list[ProjectMemberOut]:
  """Owners and maintainers (users, service accounts, groups).

  Args:
    project: The name.
    session: The database session.
    _viewer: Read access check.

  Returns:
    The members, owners first.
  """
  row = await project_service.get_project(session, project)
  return [ProjectMemberOut.of(view) for view in await project_service.members_of(session, row)]


async def _member_out(session: DbSession, project: Project, member_id: uuid.UUID) -> ProjectMemberOut:
  views = await project_service.members_of(session, project)
  return next(ProjectMemberOut.of(view) for view in views if view.member.id == member_id)


@router.post('/{project}/members', status_code=201)
async def add_member(project: str, body: MemberCreate, session: DbSession, principal: CurrentPrincipal) -> ProjectMemberOut:
  """Grant a project role (owners).

  Args:
    project: The name.
    body: Role and member.
    session: The database session.
    principal: The caller.

  Returns:
    The member.
  """
  row = await _managed(session, principal, project, ProjectAction.MEMBERS)
  member = await project_service.add_member(session, row, body.role, user_id=body.user_id, service_account_id=body.service_account_id, group_id=body.group_id)
  return await _member_out(session, row, member.id)


@router.patch('/{project}/members/{member_id}')
async def change_member(project: str, member_id: uuid.UUID, body: MemberUpdate, session: DbSession, principal: CurrentPrincipal) -> ProjectMemberOut:
  """Change a member's role (owners); the last owner cannot be demoted.

  Args:
    project: The name.
    member_id: The membership.
    body: The new role.
    session: The database session.
    principal: The caller.

  Returns:
    The member.
  """
  row = await _managed(session, principal, project, ProjectAction.MEMBERS)
  member = await project_service.get_member(session, row, member_id)
  await project_service.change_member_role(session, row, member, body.role)
  await session.flush()
  return await _member_out(session, row, member.id)


@router.delete('/{project}/members/{member_id}', status_code=204)
async def remove_member(project: str, member_id: uuid.UUID, session: DbSession, principal: CurrentPrincipal) -> None:
  """Remove a member (owners); the last owner cannot be removed.

  Args:
    project: The name.
    member_id: The membership.
    session: The database session.
    principal: The caller.
  """
  row = await _managed(session, principal, project, ProjectAction.MEMBERS)
  await project_service.remove_member(session, row, await project_service.get_member(session, row, member_id))


@router.post('/-/grant')
async def grant_role(body: BulkGrant, request: fastapi.Request, session: DbSession, _manager: ProjectManager) -> list[GrantResult]:
  """Grant a project role on many projects at once (`project.manage_any`); existing members get the new role.

  Args:
    body: Role, member and projects.
    request: The current request.
    session: The database session.
    _manager: Permission check.

  Returns:
    The outcome per project.

  Raises:
    Problem: 422 unless either projects or all_projects is given, 404 for an unknown project or member.
  """
  if body.all_projects == bool(body.projects):
    raise Problem(422, 'Invalid request', 'give either projects or all_projects')
  selected = await project_service.list_projects(session) if body.all_projects else [await project_service.get_project(session, name) for name in body.projects]
  results = [
    GrantResult(
      project=project.name,
      outcome=await project_service.grant_role(
        session, project, body.role, user_id=body.user_id, service_account_id=body.service_account_id, group_id=body.group_id
      ),
    )
    for project in selected
  ]
  counts = {outcome.value: sum(1 for item in results if item.outcome == outcome) for outcome in project_service.GrantOutcome}
  request.state.audit_details = {
    'role': body.role.value,
    **body.model_dump(include={'user_id', 'service_account_id', 'group_id'}, mode='json', exclude_none=True),
    **counts,
  }
  return results
