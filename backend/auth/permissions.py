"""Permission model: global permissions granted via roles, plus per-project roles (owner, maintainer)."""

import enum


class GlobalPermission(enum.StrEnum):
  """Permissions granted through roles.

  Attributes:
    ADMIN: Implies every other permission.
    PROJECT_CREATE: Create new local projects.
    PROJECT_CLAIM: Create a local project whose name exists upstream.
    PROJECT_MANAGE_ANY: Owner rights on every project.
    PROJECT_UPLOAD_ANY: Upload to every project (e.g. a shared CI service account), nothing else.
    CACHE_MANAGE: Eviction, pins, purge.
    POLICY_MANAGE: Upstream allow/deny, minimum age, OSV.
    USER_MANAGE: Users, roles, groups, service accounts.
    AUDIT_READ: Read the audit log.
  """

  ADMIN = 'admin'
  PROJECT_CREATE = 'project.create'
  PROJECT_CLAIM = 'project.claim'
  PROJECT_MANAGE_ANY = 'project.manage_any'
  PROJECT_UPLOAD_ANY = 'project.upload_any'
  CACHE_MANAGE = 'cache.manage'
  POLICY_MANAGE = 'policy.manage'
  USER_MANAGE = 'user.manage'
  AUDIT_READ = 'audit.read'


ALL_GLOBAL_PERMISSIONS = frozenset(GlobalPermission)


def expand(permissions: frozenset[GlobalPermission] | set[GlobalPermission]) -> frozenset[GlobalPermission]:
  """Effective permissions: `admin` implies all global permissions.

  Args:
    permissions: Permissions as granted.

  Returns:
    The effective permissions.
  """
  if GlobalPermission.ADMIN in permissions:
    return ALL_GLOBAL_PERMISSIONS
  return frozenset(permissions)


class BuiltinRole(enum.StrEnum):
  """Roles created by the migrations; they cannot be deleted or renamed.

  Attributes:
    ADMIN: Every permission.
    PUBLISHER: May create new local projects.
    USER: No global permissions (project roles only).
    UPLOADER: May create new projects and upload to every project (shared CI service accounts).
  """

  ADMIN = 'admin'
  PUBLISHER = 'publisher'
  USER = 'user'
  UPLOADER = 'uploader'


BUILTIN_ROLE_PERMISSIONS: dict[BuiltinRole, frozenset[GlobalPermission]] = {
  BuiltinRole.ADMIN: frozenset({GlobalPermission.ADMIN}),
  BuiltinRole.PUBLISHER: frozenset({GlobalPermission.PROJECT_CREATE}),
  BuiltinRole.USER: frozenset(),
  BuiltinRole.UPLOADER: frozenset({GlobalPermission.PROJECT_CREATE, GlobalPermission.PROJECT_UPLOAD_ANY}),
}
BUILTIN_ROLE_DESCRIPTIONS: dict[BuiltinRole, str] = {
  BuiltinRole.ADMIN: 'Everything',
  BuiltinRole.PUBLISHER: 'Create new projects',
  BuiltinRole.USER: 'Read the index (project access comes from project roles)',
  BuiltinRole.UPLOADER: 'Create new projects and upload to every project (e.g. a shared CI service account)',
}


class ProjectRole(enum.StrEnum):
  """Roles on one project (D32), held by users, service accounts and groups.

  Attributes:
    OWNER: Everything on the project: upload, yank, delete, status, members.
    MAINTAINER: Upload and yank.
  """

  OWNER = 'owner'
  MAINTAINER = 'maintainer'


class ProjectAction(enum.StrEnum):
  """What can be done on a project; `PROJECT_ACTIONS` says which role allows it.

  Attributes:
    UPLOAD: Upload files to new or existing releases.
    YANK: Yank and unyank releases.
    DELETE: Delete files, releases or the project.
    STATUS: Change the project status.
    MEMBERS: Add, change and remove members.
  """

  UPLOAD = 'upload'
  YANK = 'yank'
  DELETE = 'delete'
  STATUS = 'status'
  MEMBERS = 'members'


PROJECT_ACTIONS: dict[ProjectRole, frozenset[ProjectAction]] = {
  ProjectRole.OWNER: frozenset(ProjectAction),
  ProjectRole.MAINTAINER: frozenset({ProjectAction.UPLOAD, ProjectAction.YANK}),
}
