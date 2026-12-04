"""Local projects, their releases and distribution files, and project members."""

import datetime as dt
import enum
import uuid
from typing import Any

import sqlalchemy as sa
from sqlalchemy import orm

from backend.auth.permissions import ProjectRole
from backend.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin, enum_column, utcnow


class ProjectStatus(enum.StrEnum):
  """Project status markers (PEP 792).

  Attributes:
    ACTIVE: Normal.
    ARCHIVED: No more uploads; files stay available.
    QUARANTINED: No uploads and no files served.
    DEPRECATED: Warning only.
  """

  ACTIVE = 'active'
  ARCHIVED = 'archived'
  QUARANTINED = 'quarantined'
  DEPRECATED = 'deprecated'


class PackageType(enum.StrEnum):
  """Kind of distribution.

  Attributes:
    WHEEL: A wheel (`bdist_wheel`).
    SDIST: A source distribution (`.tar.gz`).
  """

  WHEEL = 'bdist_wheel'
  SDIST = 'sdist'


class Project(UUIDPrimaryKeyMixin, TimestampMixin, Base):
  """A local project; it shadows the upstream project of the same normalized name (D2).

  Attributes:
    name: Display name (as in the first upload's metadata or as pre-registered).
    normalized_name: PEP 503 normalized name, unique.
    status: Project status marker.
    status_reason: Optional reason shown with the status.
    created_by_label: Who created it (e-mail or service account name; kept when the account is deleted).
    retention: Retention override of the project (D58): None = the global default; otherwise
      `{'mode': 'off'}` or `{'mode': 'custom', 'keep_versions': .., 'unused_days': .., 'max_age_days': ..}`.
    releases: Releases of the project.
    members: Users, service accounts and groups holding a project role.
  """

  __tablename__ = 'project'

  name: orm.Mapped[str] = orm.mapped_column(sa.String(200))
  normalized_name: orm.Mapped[str] = orm.mapped_column(sa.String(200), unique=True)
  status: orm.Mapped[ProjectStatus] = orm.mapped_column(enum_column(ProjectStatus, 'project_status'), default=ProjectStatus.ACTIVE)
  status_reason: orm.Mapped[str | None] = orm.mapped_column(sa.String(500))
  created_by_label: orm.Mapped[str | None] = orm.mapped_column(sa.String(320))
  retention: orm.Mapped[Any] = orm.mapped_column(sa.JSON, nullable=True)

  releases: orm.Mapped[list['Release']] = orm.relationship(back_populates='project', cascade='all, delete-orphan', passive_deletes=True, lazy='raise')
  members: orm.Mapped[list['ProjectMember']] = orm.relationship(back_populates='project', cascade='all, delete-orphan', passive_deletes=True, lazy='raise')


class Release(UUIDPrimaryKeyMixin, Base):
  """One version of a project; metadata comes from the first file uploaded for it.

  Attributes:
    project_id: The project.
    version: The version as written in the metadata.
    canonical_version: `packaging` canonical form, unique per project (1.0 and 1.0.0 are the same release).
    yanked: Yanked releases are skipped by installers unless pinned (PEP 592).
    yanked_reason: Optional reason.
    summary: One-line summary.
    requires_python: Requires-Python specifier.
    keywords: Keywords (comma-separated as in the metadata).
    metadata_version: Metadata-Version of the stored core metadata.
    core_metadata: Parsed core metadata (JSON, as `packaging`'s raw metadata).
    description_content_type: Content type of the description (README).
    readme_html: README rendered and sanitized at upload (D35); None if there is no description.
    created_at: Upload time of the first file.
    project: The project.
    files: Distribution files of the release.
  """

  __tablename__ = 'release'
  __table_args__ = (sa.UniqueConstraint('project_id', 'canonical_version'),)

  project_id: orm.Mapped[uuid.UUID] = orm.mapped_column(sa.ForeignKey('project.id', ondelete='CASCADE'))
  version: orm.Mapped[str] = orm.mapped_column(sa.String(100))
  canonical_version: orm.Mapped[str] = orm.mapped_column(sa.String(100))
  yanked: orm.Mapped[bool] = orm.mapped_column(default=False)
  yanked_reason: orm.Mapped[str | None] = orm.mapped_column(sa.String(500))
  summary: orm.Mapped[str | None] = orm.mapped_column(sa.String(512))
  requires_python: orm.Mapped[str | None] = orm.mapped_column(sa.String(200))
  keywords: orm.Mapped[str | None] = orm.mapped_column(sa.String(1000))
  metadata_version: orm.Mapped[str] = orm.mapped_column(sa.String(10))
  core_metadata: orm.Mapped[Any] = orm.mapped_column(sa.JSON)
  description_content_type: orm.Mapped[str | None] = orm.mapped_column(sa.String(200))
  readme_html: orm.Mapped[str | None] = orm.mapped_column(sa.Text)
  created_at: orm.Mapped[dt.datetime] = orm.mapped_column(default=utcnow)

  project: orm.Mapped[Project] = orm.relationship(back_populates='releases', lazy='raise')
  files: orm.Mapped[list['DistributionFile']] = orm.relationship(back_populates='release', cascade='all, delete-orphan', passive_deletes=True, lazy='raise')


class DistributionFile(UUIDPrimaryKeyMixin, Base):
  """An uploaded wheel or sdist, stored content-addressed under `<sha256[:2]>/<sha256>/<filename>`.

  Attributes:
    release_id: The release.
    filename: File name, unique while the file exists (D13; reusable after deletion, D48).
    packagetype: Wheel or sdist.
    python_version: The `pyversion` of the upload (e.g. `py3`, `source`).
    requires_python: Requires-Python of this file's metadata.
    size: Size in bytes.
    sha256: SHA-256 hex digest.
    blake2b_256: BLAKE2b-256 hex digest.
    metadata_sha256: SHA-256 of the extracted core metadata file (`<filename>.metadata`); None if there is none (D29).
    uploaded_at: Upload time.
    uploaded_by_user_id: Uploading user, if any (cleared when the user is deleted).
    uploaded_by_service_account_id: Uploading service account, if any.
    uploaded_by_label: Uploader's e-mail or name (kept when the account is deleted).
    uploaded_via: The upload client's User-Agent.
    last_download_at: Last download (written by the statistics flush; None = never downloaded).
    release: The release.
  """

  __tablename__ = 'distribution_file'

  release_id: orm.Mapped[uuid.UUID] = orm.mapped_column(sa.ForeignKey('release.id', ondelete='CASCADE'), index=True)
  filename: orm.Mapped[str] = orm.mapped_column(sa.String(255), unique=True)
  packagetype: orm.Mapped[PackageType] = orm.mapped_column(enum_column(PackageType, 'package_type'))
  python_version: orm.Mapped[str] = orm.mapped_column(sa.String(100))
  requires_python: orm.Mapped[str | None] = orm.mapped_column(sa.String(200))
  size: orm.Mapped[int] = orm.mapped_column(sa.BigInteger)
  sha256: orm.Mapped[str] = orm.mapped_column(sa.String(64), index=True)
  blake2b_256: orm.Mapped[str] = orm.mapped_column(sa.String(64))
  metadata_sha256: orm.Mapped[str | None] = orm.mapped_column(sa.String(64))
  uploaded_at: orm.Mapped[dt.datetime] = orm.mapped_column(default=utcnow)
  uploaded_by_user_id: orm.Mapped[uuid.UUID | None] = orm.mapped_column(sa.ForeignKey('user.id', ondelete='SET NULL'), index=True)
  uploaded_by_service_account_id: orm.Mapped[uuid.UUID | None] = orm.mapped_column(sa.ForeignKey('service_account.id', ondelete='SET NULL'), index=True)
  uploaded_by_label: orm.Mapped[str | None] = orm.mapped_column(sa.String(320))
  uploaded_via: orm.Mapped[str | None] = orm.mapped_column(sa.String(300))
  last_download_at: orm.Mapped[dt.datetime | None]

  release: orm.Mapped[Release] = orm.relationship(back_populates='files', lazy='raise')

  @property
  def storage_key(self) -> str:
    """Path of the file below the storage root (also the tail of its URL).

    Returns:
      `<sha256[:2]>/<sha256>/<filename>`.
    """
    return f'{self.sha256[:2]}/{self.sha256}/{self.filename}'


class ProjectMember(UUIDPrimaryKeyMixin, Base):
  """A project role held by a user, a service account or a group (exactly one).

  Attributes:
    project_id: The project.
    role: Owner or maintainer.
    user_id: The member, if a user.
    service_account_id: The member, if a service account.
    group_id: The member, if a group (the role applies to all group members).
    created_at: When the role was granted.
    project: The project.
  """

  __tablename__ = 'project_member'
  __table_args__ = (
    sa.CheckConstraint(
      '(CASE WHEN user_id IS NULL THEN 0 ELSE 1 END) + (CASE WHEN service_account_id IS NULL THEN 0 ELSE 1 END)'
      ' + (CASE WHEN group_id IS NULL THEN 0 ELSE 1 END) = 1',
      name='exactly_one_member',
    ),
    sa.UniqueConstraint('project_id', 'user_id'),
    sa.UniqueConstraint('project_id', 'service_account_id'),
    sa.UniqueConstraint('project_id', 'group_id'),
  )

  project_id: orm.Mapped[uuid.UUID] = orm.mapped_column(sa.ForeignKey('project.id', ondelete='CASCADE'))
  role: orm.Mapped[ProjectRole] = orm.mapped_column(enum_column(ProjectRole, 'project_role'))
  user_id: orm.Mapped[uuid.UUID | None] = orm.mapped_column(sa.ForeignKey('user.id', ondelete='CASCADE'), index=True)
  service_account_id: orm.Mapped[uuid.UUID | None] = orm.mapped_column(sa.ForeignKey('service_account.id', ondelete='CASCADE'), index=True)
  group_id: orm.Mapped[uuid.UUID | None] = orm.mapped_column(sa.ForeignKey('user_group.id', ondelete='CASCADE'), index=True)
  created_at: orm.Mapped[dt.datetime] = orm.mapped_column(default=utcnow)

  project: orm.Mapped[Project] = orm.relationship(back_populates='members', lazy='raise')
