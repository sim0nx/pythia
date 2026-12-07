"""All models; importing this package registers every table on `Base.metadata` (Alembic autogenerate relies on it)."""

from backend.db.models.api import ApiKey, ServiceAccount, ServiceAccountRole, ServiceAccountStatus
from backend.db.models.audit import AuditEvent
from backend.db.models.auth import AuthMethod, LoginThrottle, RecoveryCode, SessionState, TotpCredential, UserSession, WebAuthnCredential
from backend.db.models.oidc import LinkedVia, OidcIdentity, OidcLoginState, OidcPurpose, OidcRoleMapping
from backend.db.models.project import DistributionFile, PackageType, Project, ProjectMember, ProjectStatus, Release
from backend.db.models.setting import Setting
from backend.db.models.stats import CacheTrafficDaily, DownloadDaily
from backend.db.models.upstream import OsvAdvisory, OsvAffected, UpstreamFile, UpstreamProject
from backend.db.models.user import Group, GroupMember, Role, RolePermission, RoleSource, User, UserRole, UserStatus

__all__ = [
  'ApiKey',
  'AuditEvent',
  'AuthMethod',
  'CacheTrafficDaily',
  'DistributionFile',
  'DownloadDaily',
  'Group',
  'GroupMember',
  'LinkedVia',
  'LoginThrottle',
  'OidcIdentity',
  'OidcLoginState',
  'OidcPurpose',
  'OidcRoleMapping',
  'OsvAdvisory',
  'OsvAffected',
  'PackageType',
  'Project',
  'ProjectMember',
  'ProjectStatus',
  'RecoveryCode',
  'Release',
  'Role',
  'RolePermission',
  'RoleSource',
  'ServiceAccount',
  'ServiceAccountRole',
  'ServiceAccountStatus',
  'SessionState',
  'Setting',
  'TotpCredential',
  'UpstreamFile',
  'UpstreamProject',
  'User',
  'UserRole',
  'UserSession',
  'UserStatus',
  'WebAuthnCredential',
]
