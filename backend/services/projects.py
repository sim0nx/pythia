"""Local projects: access rules (project roles, D32), lookups and management (status, yank, delete, members)."""

import dataclasses
import enum
import uuid

import sqlalchemy as sa
from packaging.utils import canonicalize_version
from packaging.version import InvalidVersion, Version
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.problems import Problem
from backend.auth.permissions import PROJECT_ACTIONS, GlobalPermission, ProjectAction, ProjectRole
from backend.auth.principal import Principal, PrincipalKind
from backend.db.base import utcnow
from backend.db.models import (
  DistributionFile,
  Group,
  GroupMember,
  Project,
  ProjectMember,
  ProjectStatus,
  Release,
  ServiceAccount,
  ServiceAccountStatus,
  User,
  UserStatus,
)
from backend.index import names
from backend.upstream import cache as upstream_cache
from backend.upstream import config as upstream_config
from backend.upstream.client import UpstreamClient, UpstreamUnavailableError

ALL_ACTIONS = frozenset(ProjectAction)


# --- access ----------------------------------------------------------------------------------------------------------


async def project_role(session: AsyncSession, principal: Principal, project: Project) -> ProjectRole | None:
  """The strongest project role the principal holds, directly or through a group.

  Args:
    session: The database session.
    principal: The caller.
    project: The project.

  Returns:
    Owner, maintainer or None.
  """
  if principal.kind == PrincipalKind.USER:
    direct = ProjectMember.user_id == principal.id
    groups = sa.select(GroupMember.group_id).where(GroupMember.user_id == principal.id)
  elif principal.kind == PrincipalKind.SERVICE_ACCOUNT:
    direct = ProjectMember.service_account_id == principal.id
    groups = sa.select(GroupMember.group_id).where(GroupMember.service_account_id == principal.id)
  else:
    return None
  roles = set(
    (
      await session.scalars(sa.select(ProjectMember.role).where(ProjectMember.project_id == project.id, sa.or_(direct, ProjectMember.group_id.in_(groups))))
    ).all()
  )
  if ProjectRole.OWNER in roles:
    return ProjectRole.OWNER
  return ProjectRole.MAINTAINER if roles else None


async def roles_of(session: AsyncSession, principal: Principal) -> dict[uuid.UUID, ProjectRole]:
  """The strongest project role per project the principal holds, directly or through a group.

  Args:
    session: The database session.
    principal: The caller.

  Returns:
    Project id -> role.
  """
  if principal.kind == PrincipalKind.USER:
    direct = ProjectMember.user_id == principal.id
    groups = sa.select(GroupMember.group_id).where(GroupMember.user_id == principal.id)
  elif principal.kind == PrincipalKind.SERVICE_ACCOUNT:
    direct = ProjectMember.service_account_id == principal.id
    groups = sa.select(GroupMember.group_id).where(GroupMember.service_account_id == principal.id)
  else:
    return {}
  result: dict[uuid.UUID, ProjectRole] = {}
  for project_id, role in await session.execute(
    sa.select(ProjectMember.project_id, ProjectMember.role).where(sa.or_(direct, ProjectMember.group_id.in_(groups)))
  ):
    if result.get(project_id) != ProjectRole.OWNER:
      result[project_id] = role
  return result


@dataclasses.dataclass(frozen=True)
class MemberCandidate:
  """Someone who can be made a project member.

  Attributes:
    kind: user, service_account or group.
    id: Their id.
    label: E-mail and name, or the name.
  """

  kind: str
  id: uuid.UUID
  label: str


async def member_candidates(session: AsyncSession, query: str, limit: int = 10) -> list[MemberCandidate]:
  """Active users, active service accounts and groups whose e-mail or name contains `query`.

  Args:
    session: The database session.
    query: Text to find (case-insensitive).
    limit: Maximum results per kind.

  Returns:
    The candidates.
  """
  needle = query.lower()
  users = await session.scalars(
    sa.select(User)
    .where(
      User.status == UserStatus.ACTIVE,
      sa.or_(sa.func.lower(User.email).contains(needle, autoescape=True), sa.func.lower(User.full_name).contains(needle, autoescape=True)),
    )
    .order_by(User.email)
    .limit(limit)
  )
  accounts = await session.scalars(
    sa.select(ServiceAccount)
    .where(ServiceAccount.status == ServiceAccountStatus.ACTIVE, sa.func.lower(ServiceAccount.name).contains(needle, autoescape=True))
    .order_by(ServiceAccount.name)
    .limit(limit)
  )
  groups = await session.scalars(sa.select(Group).where(sa.func.lower(Group.name).contains(needle, autoescape=True)).order_by(Group.name).limit(limit))
  return [
    *(MemberCandidate('user', user.id, f'{user.full_name} <{user.email}>') for user in users),
    *(MemberCandidate('service_account', account.id, account.name) for account in accounts),
    *(MemberCandidate('group', group.id, group.name) for group in groups),
  ]


async def allowed_actions(session: AsyncSession, principal: Principal, project: Project) -> frozenset[ProjectAction]:
  """What the principal may do on a project: project role, `project.manage_any` / `project.upload_any`, limited by an API key's projects.

  Args:
    session: The database session.
    principal: The caller.
    project: The project.

  Returns:
    The allowed actions.
  """
  if not principal.covers(project.normalized_name):
    return frozenset()
  if principal.has(GlobalPermission.PROJECT_MANAGE_ANY):
    return ALL_ACTIONS
  role = await project_role(session, principal, project)
  actions: frozenset[ProjectAction] = PROJECT_ACTIONS[role] if role is not None else frozenset()
  if principal.has(GlobalPermission.PROJECT_UPLOAD_ANY):
    actions |= {ProjectAction.UPLOAD}
  return actions


async def ensure_can(session: AsyncSession, principal: Principal, project: Project, action: ProjectAction) -> None:
  """Refuse unless the principal may perform `action` on the project.

  Args:
    session: The database session.
    principal: The caller.
    project: The project.
    action: The action.

  Raises:
    Problem: 403 if not allowed.
  """
  if action not in await allowed_actions(session, principal, project):
    raise Problem(403, 'Permission denied', f'not allowed to {action.value} on project {project.name!r}')


# --- lookups ---------------------------------------------------------------------------------------------------------


async def find_project(session: AsyncSession, name: str) -> Project | None:
  """A project by any spelling of its name.

  Args:
    session: The database session.
    name: The name (normalized here).

  Returns:
    The project or None.
  """
  normalized = names.normalize(name)
  if not names.is_valid(normalized):  # cannot exist (PostgreSQL would refuse a NUL byte with an error)
    return None
  return await session.scalar(sa.select(Project).where(Project.normalized_name == normalized))


async def get_project(session: AsyncSession, name: str) -> Project:
  """A project by name, or 404.

  Args:
    session: The database session.
    name: The name.

  Returns:
    The project.

  Raises:
    Problem: 404 if there is no such local project.
  """
  project = await find_project(session, name)
  if project is None:
    raise Problem(404, 'Project not found')
  return project


async def list_projects(session: AsyncSession) -> list[Project]:
  """All local projects, by normalized name.

  Args:
    session: The database session.

  Returns:
    The projects.
  """
  return list((await session.scalars(sa.select(Project).order_by(Project.normalized_name))).all())


async def releases_of(session: AsyncSession, project: Project) -> list[Release]:
  """Releases of a project, oldest version first.

  Args:
    session: The database session.
    project: The project.

  Returns:
    The releases.
  """
  releases = list((await session.scalars(sa.select(Release).where(Release.project_id == project.id))).all())
  return sorted(releases, key=lambda release: Version(release.version))


async def files_of(session: AsyncSession, release_ids: list[uuid.UUID]) -> list[DistributionFile]:
  """Files of the given releases, by filename.

  Args:
    session: The database session.
    release_ids: The releases.

  Returns:
    The files.
  """
  if not release_ids:
    return []
  query = sa.select(DistributionFile).where(DistributionFile.release_id.in_(release_ids)).order_by(DistributionFile.filename)
  return list((await session.scalars(query)).all())


async def get_release(session: AsyncSession, project: Project, version: str) -> Release:
  """A release by any spelling of its version (1.0 == 1.0.0).

  Args:
    session: The database session.
    project: The project.
    version: The version.

  Returns:
    The release.

  Raises:
    Problem: 404 if there is no such release.
  """
  try:
    canonical = canonicalize_version(Version(version))
  except InvalidVersion:
    raise Problem(404, 'Release not found') from None
  release = await session.scalar(sa.select(Release).where(Release.project_id == project.id, Release.canonical_version == canonical))
  if release is None:
    raise Problem(404, 'Release not found')
  return release


async def get_file(session: AsyncSession, project: Project, filename: str) -> DistributionFile:
  """A file of a project by filename.

  Args:
    session: The database session.
    project: The project.
    filename: The filename.

  Returns:
    The file.

  Raises:
    Problem: 404 if the project has no such file.
  """
  row = await session.scalar(
    sa.select(DistributionFile).join(Release).where(Release.project_id == project.id, DistributionFile.filename == filename),
  )
  if row is None:
    raise Problem(404, 'File not found')
  return row


# --- management ------------------------------------------------------------------------------------------------------


def _owner_member(principal: Principal) -> ProjectMember | None:
  if principal.kind == PrincipalKind.USER:
    return ProjectMember(role=ProjectRole.OWNER, user_id=principal.id)
  # a service account that may upload everywhere (shared CI) does not become a member of the projects it creates
  if principal.kind == PrincipalKind.SERVICE_ACCOUNT and not principal.has(GlobalPermission.PROJECT_UPLOAD_ANY):
    return ProjectMember(role=ProjectRole.OWNER, service_account_id=principal.id)
  return None


async def _ensure_free_upstream(session: AsyncSession, principal: Principal, upstream: UpstreamClient, name: str, normalized: str) -> None:
  # D23: a name that exists upstream needs project.claim; D53: if upstream cannot tell, refuse (fail closed)
  if principal.has(GlobalPermission.PROJECT_CLAIM):
    return
  config = await upstream_config.load_config(session)
  if not config.enabled:
    return
  try:
    exists = await upstream_cache.exists_upstream(session, upstream, config, normalized)
  except UpstreamUnavailableError:
    raise Problem(503, 'Upstream unavailable', 'cannot check whether the name exists upstream; retry later') from None
  if exists:
    raise Problem(403, 'Name exists upstream', f'{name!r} exists on the upstream index; creating it here needs the project.claim permission')


async def create_project(session: AsyncSession, principal: Principal, name: str, upstream: UpstreamClient) -> Project:
  """Create a local project (also an empty pre-registration); the creator becomes its owner (D19).

  Except a service account holding `project.upload_any`: it gets no membership (people are added as owners later).

  A name that exists upstream needs `project.claim` (D23); if upstream cannot be asked, creation is refused (D53).

  Args:
    session: The database session.
    principal: The caller (needs `project.create`, and an API key must cover the name).
    name: The display name.
    upstream: The upstream client (name check).

  Returns:
    The project.

  Raises:
    Problem: 403 without permission or for a name taken upstream, 409 if it exists, 422 for an invalid name,
      503 if upstream cannot be asked.
  """
  if not names.is_valid(name):
    raise Problem(422, 'Invalid project name', f'{name!r} is not a valid project name')
  normalized = names.normalize(name)
  if not principal.has(GlobalPermission.PROJECT_CREATE) or not principal.covers(normalized):
    raise Problem(403, 'Permission denied', f'not allowed to create project {name!r}')
  if await find_project(session, normalized) is not None:
    raise Problem(409, 'Project exists', f'project {name!r} exists')
  await _ensure_free_upstream(session, principal, upstream, name, normalized)
  project = Project(name=name, normalized_name=normalized, created_by_label=principal.label)
  session.add(project)
  await session.flush()
  owner = _owner_member(principal)
  if owner is not None:
    owner.project_id = project.id
    session.add(owner)
    await session.flush()
  return project


def set_status(project: Project, status: ProjectStatus, reason: str | None) -> None:
  """Set the project status marker (PEP 792).

  Args:
    project: The project.
    status: The new status.
    reason: Optional reason (cleared for `active`).
  """
  project.status = status
  project.status_reason = reason if status != ProjectStatus.ACTIVE else None
  project.updated_at = utcnow()


def set_yanked(release: Release, *, yanked: bool, reason: str | None) -> None:
  """Yank or unyank a release (PEP 592).

  Args:
    release: The release.
    yanked: New state.
    reason: Optional reason (cleared when unyanking).
  """
  release.yanked = yanked
  release.yanked_reason = reason if yanked else None


def _storage_keys(files: list[DistributionFile]) -> list[str]:
  keys = []
  for row in files:
    keys.append(row.storage_key)
    if row.metadata_sha256 is not None:
      keys.append(f'{row.storage_key}.metadata')
  return keys


async def delete_project(session: AsyncSession, project: Project) -> list[str]:
  """Delete a project with all releases and files; its name is free again (D49).

  Args:
    session: The database session.
    project: The project.

  Returns:
    Storage keys to delete once the transaction is committed.
  """
  releases = await releases_of(session, project)
  keys = _storage_keys(await files_of(session, [release.id for release in releases]))
  await session.execute(sa.delete(Project).where(Project.id == project.id))
  return keys


async def delete_release(session: AsyncSession, release: Release) -> list[str]:
  """Delete a release and its files.

  Args:
    session: The database session.
    release: The release.

  Returns:
    Storage keys to delete once the transaction is committed.
  """
  keys = _storage_keys(await files_of(session, [release.id]))
  await session.execute(sa.delete(Release).where(Release.id == release.id))
  return keys


async def delete_file(session: AsyncSession, row: DistributionFile) -> list[str]:
  """Delete one file; a release left without files is deleted too. The filename may be uploaded again (D48).

  Args:
    session: The database session.
    row: The file.

  Returns:
    Storage keys to delete once the transaction is committed.
  """
  keys = _storage_keys([row])
  release_id = row.release_id
  await session.execute(sa.delete(DistributionFile).where(DistributionFile.id == row.id))
  remaining = await session.scalar(sa.select(sa.func.count()).select_from(DistributionFile).where(DistributionFile.release_id == release_id))
  if remaining == 0:
    await session.execute(sa.delete(Release).where(Release.id == release_id))
  return keys


# --- members ---------------------------------------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class MemberView:
  """A project member with a label for display.

  Attributes:
    member: The membership row.
    kind: `user`, `service_account` or `group`.
    label: E-mail, service account name or group name.
    name: Display name: the user's full name (the e-mail if it is empty), else the label.
    email: The user's e-mail address; None for service accounts and groups.
  """

  member: ProjectMember
  kind: str
  label: str
  name: str
  email: str | None = None


async def members_of(session: AsyncSession, project: Project) -> list[MemberView]:
  """Members of a project: owners first, then by label.

  Args:
    session: The database session.
    project: The project.

  Returns:
    The members.
  """
  query = (
    sa.select(ProjectMember, User.email, User.full_name, ServiceAccount.name, Group.name)
    .outerjoin(User, ProjectMember.user_id == User.id)
    .outerjoin(ServiceAccount, ProjectMember.service_account_id == ServiceAccount.id)
    .outerjoin(Group, ProjectMember.group_id == Group.id)
    .where(ProjectMember.project_id == project.id)
  )
  views = []
  for member, email, full_name, account, group in (await session.execute(query)).all():
    if member.user_id is not None:
      views.append(MemberView(member, 'user', email, (full_name or '').strip() or email, email))
    elif member.service_account_id is not None:
      views.append(MemberView(member, 'service_account', account, account))
    else:
      views.append(MemberView(member, 'group', group, group))
  return sorted(views, key=lambda view: (view.member.role != ProjectRole.OWNER, view.label.lower()))


async def add_member(
  session: AsyncSession,
  project: Project,
  role: ProjectRole,
  *,
  user_id: uuid.UUID | None = None,
  service_account_id: uuid.UUID | None = None,
  group_id: uuid.UUID | None = None,
) -> ProjectMember:
  """Grant a project role to a user, service account or group (exactly one).

  Args:
    session: The database session.
    project: The project.
    role: Owner or maintainer.
    user_id: The user.
    service_account_id: The service account.
    group_id: The group.

  Returns:
    The membership.

  Raises:
    Problem: 404 for an unknown subject, 409 if it is already a member, 422 unless exactly one subject is given.
  """
  given = [value for value in (user_id, service_account_id, group_id) if value is not None]
  if len(given) != 1:
    raise Problem(422, 'Invalid member', 'give exactly one of user_id, service_account_id, group_id')
  model, column = (
    (User, ProjectMember.user_id)
    if user_id is not None
    else (ServiceAccount, ProjectMember.service_account_id)
    if service_account_id is not None
    else (Group, ProjectMember.group_id)
  )
  if await session.get(model, given[0]) is None:
    raise Problem(404, 'Member not found')
  if await session.scalar(sa.select(ProjectMember.id).where(ProjectMember.project_id == project.id, column == given[0])) is not None:
    raise Problem(409, 'Already a member', 'change the existing membership instead')
  member = ProjectMember(project_id=project.id, role=role, user_id=user_id, service_account_id=service_account_id, group_id=group_id)
  session.add(member)
  await session.flush()
  return member


async def get_member(session: AsyncSession, project: Project, member_id: uuid.UUID) -> ProjectMember:
  """A membership of the project.

  Args:
    session: The database session.
    project: The project.
    member_id: The membership id.

  Returns:
    The membership.

  Raises:
    Problem: 404 if the project has no such membership.
  """
  member = await session.get(ProjectMember, member_id)
  if member is None or member.project_id != project.id:
    raise Problem(404, 'Member not found')
  return member


async def _ensure_other_owner(session: AsyncSession, project: Project, member: ProjectMember) -> None:
  # a project always keeps an owner that is a user or a group (D32); service accounts do not count
  others = await session.scalar(
    sa.select(sa.func.count())
    .select_from(ProjectMember)
    .where(
      ProjectMember.project_id == project.id,
      ProjectMember.role == ProjectRole.OWNER,
      ProjectMember.id != member.id,
      sa.or_(ProjectMember.user_id.is_not(None), ProjectMember.group_id.is_not(None)),
    ),
  )
  if others == 0:
    raise Problem(409, 'Last owner', 'a project needs at least one owner (a user or a group)')


async def change_member_role(session: AsyncSession, project: Project, member: ProjectMember, role: ProjectRole) -> None:
  """Change a member's role; the last owner cannot be demoted.

  Args:
    session: The database session.
    project: The project.
    member: The membership.
    role: The new role.
  """
  if member.role == ProjectRole.OWNER and role != ProjectRole.OWNER and member.service_account_id is None:
    await _ensure_other_owner(session, project, member)
  member.role = role


async def remove_member(session: AsyncSession, project: Project, member: ProjectMember) -> None:
  """Remove a member; the last owner cannot be removed.

  Args:
    session: The database session.
    project: The project.
    member: The membership.
  """
  if member.role == ProjectRole.OWNER and member.service_account_id is None:
    await _ensure_other_owner(session, project, member)
  await session.delete(member)
  await session.flush()


class GrantOutcome(enum.StrEnum):
  """What a bulk grant did on one project.

  Attributes:
    ADDED: The subject became a member with the role.
    CHANGED: The subject was a member with another role; it holds the new one now.
    UNCHANGED: The subject held the role already.
    REFUSED: The role was not changed (the subject is the project's last owner).
  """

  ADDED = 'added'
  CHANGED = 'changed'
  UNCHANGED = 'unchanged'
  REFUSED = 'refused'


async def grant_role(
  session: AsyncSession,
  project: Project,
  role: ProjectRole,
  *,
  user_id: uuid.UUID | None = None,
  service_account_id: uuid.UUID | None = None,
  group_id: uuid.UUID | None = None,
) -> GrantOutcome:
  """Make a user, service account or group (exactly one) hold a project role, adding or changing the membership.

  Args:
    session: The database session.
    project: The project.
    role: Owner or maintainer.
    user_id: The user.
    service_account_id: The service account.
    group_id: The group.

  Returns:
    What was done; REFUSED when demoting the last owner (nothing changed).
  """
  column, subject = (
    (ProjectMember.user_id, user_id)
    if user_id is not None
    else (ProjectMember.service_account_id, service_account_id)
    if service_account_id is not None
    else (ProjectMember.group_id, group_id)
  )
  member = await session.scalar(sa.select(ProjectMember).where(ProjectMember.project_id == project.id, column == subject)) if subject is not None else None
  if member is None:
    await add_member(session, project, role, user_id=user_id, service_account_id=service_account_id, group_id=group_id)
    return GrantOutcome.ADDED
  if member.role == role:
    return GrantOutcome.UNCHANGED
  try:
    await change_member_role(session, project, member, role)
  except Problem:
    return GrantOutcome.REFUSED
  await session.flush()
  return GrantOutcome.CHANGED
