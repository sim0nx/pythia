"""Service accounts and API keys."""

import datetime as dt
import enum
import uuid
from typing import Any

import sqlalchemy as sa
from sqlalchemy import orm

from backend.db.base import Base, UUIDPrimaryKeyMixin, enum_column, utcnow


class ServiceAccountStatus(enum.StrEnum):
  """Whether the service account's keys work.

  Attributes:
    ACTIVE: Its keys work.
    DISABLED: Its keys are refused.
  """

  ACTIVE = 'active'
  DISABLED = 'disabled'


class ServiceAccount(UUIDPrimaryKeyMixin, Base):
  """A non-human principal for automation (e.g. CI uploads); acts only through API keys.

  Attributes:
    name: Unique name.
    description: What it is used for.
    status: Disabled accounts' keys stop working.
    created_by: The user who created it.
    created_at: When it was created.
    last_seen_at: Last authenticated request.
  """

  __tablename__ = 'service_account'

  name: orm.Mapped[str] = orm.mapped_column(sa.String(64), unique=True)
  description: orm.Mapped[str] = orm.mapped_column(sa.String(500), default='')
  status: orm.Mapped[ServiceAccountStatus] = orm.mapped_column(enum_column(ServiceAccountStatus, 'service_account_status'), default=ServiceAccountStatus.ACTIVE)
  created_by: orm.Mapped[uuid.UUID | None] = orm.mapped_column(sa.ForeignKey('user.id', ondelete='SET NULL'))
  created_at: orm.Mapped[dt.datetime] = orm.mapped_column(default=utcnow)
  last_seen_at: orm.Mapped[dt.datetime | None]


class ApiKey(UUIDPrimaryKeyMixin, Base):
  """An API key owned by a user or a service account; only the SHA-256 of its secret part is stored.

  Attributes:
    key_id: Public part of the token (`pyt_<key_id>_<secret>`), shown in the UI to identify the key.
    secret_hash: SHA-256 of the secret part.
    owner_user_id: The owning user, if any.
    owner_service_account_id: The owning service account, if any.
    name: Label given by the owner.
    permissions: Optional restriction to a subset of the owner's global permissions (list of values); None = all of the owner's.
    projects: Optional restriction to projects (normalized names, also of projects not created yet); None = every
      project the owner may act on.
    expires_at: End of validity; None = never expires.
    created_at: When it was created.
    last_used_at: Last use (written at most once a minute).
    last_used_ip: Client address of the last use.
    revoked_at: When it was revoked.
  """

  __tablename__ = 'api_key'
  __table_args__ = (sa.CheckConstraint('(owner_user_id IS NULL) != (owner_service_account_id IS NULL)', name='exactly_one_owner'),)

  key_id: orm.Mapped[str] = orm.mapped_column(sa.String(16), unique=True)
  secret_hash: orm.Mapped[str] = orm.mapped_column(sa.String(64))
  owner_user_id: orm.Mapped[uuid.UUID | None] = orm.mapped_column(sa.ForeignKey('user.id', ondelete='CASCADE'), index=True)
  owner_service_account_id: orm.Mapped[uuid.UUID | None] = orm.mapped_column(sa.ForeignKey('service_account.id', ondelete='CASCADE'), index=True)
  name: orm.Mapped[str] = orm.mapped_column(sa.String(100))
  permissions: orm.Mapped[Any] = orm.mapped_column(sa.JSON, nullable=True)
  projects: orm.Mapped[Any] = orm.mapped_column(sa.JSON, nullable=True)
  expires_at: orm.Mapped[dt.datetime | None]
  created_at: orm.Mapped[dt.datetime] = orm.mapped_column(default=utcnow)
  last_used_at: orm.Mapped[dt.datetime | None]
  last_used_ip: orm.Mapped[str | None] = orm.mapped_column(sa.String(45))
  revoked_at: orm.Mapped[dt.datetime | None]
