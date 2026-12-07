"""Upstream cache: project pages, the files they list (and whether they are stored locally), OSV advisories."""

import datetime as dt
import uuid
from typing import Any

import sqlalchemy as sa
from sqlalchemy import orm

from backend.db.base import Base, UUIDPrimaryKeyMixin


class UpstreamProject(UUIDPrimaryKeyMixin, Base):
  """The last known upstream page of a project (also "not found", to avoid asking again within the TTL).

  Attributes:
    normalized_name: The project, unique.
    found: Whether upstream has the project.
    page: Parsed page (name, status, versions, files with absolute upstream URLs); None if not found.
    etag: ETag of the last response, for conditional requests.
    fetched_at: Last successful contact with upstream for this project (start of the TTL).
    last_requested_at: Last time a client asked for the page.
    pinned: Exempt from cache eviction (D5).
    status: Upstream status marker of the stored page (active, archived, quarantined, deprecated).
    latest_version: Newest final release on the stored page (newest pre-release if there is none).
  """

  __tablename__ = 'upstream_project'

  normalized_name: orm.Mapped[str] = orm.mapped_column(sa.String(200), unique=True)
  found: orm.Mapped[bool]
  page: orm.Mapped[Any] = orm.mapped_column(sa.JSON, nullable=True)
  etag: orm.Mapped[str | None] = orm.mapped_column(sa.String(500))
  fetched_at: orm.Mapped[dt.datetime]
  last_requested_at: orm.Mapped[dt.datetime | None]
  pinned: orm.Mapped[bool] = orm.mapped_column(default=False, server_default=sa.false())
  status: orm.Mapped[str | None] = orm.mapped_column(sa.String(20))
  latest_version: orm.Mapped[str | None] = orm.mapped_column(sa.String(100))


class UpstreamFile(UUIDPrimaryKeyMixin, Base):
  """A file listed by an upstream page; `cached_at` is set once it is stored under `data/cache/`.

  Attributes:
    project_id: The upstream project.
    filename: Filename.
    sha256: SHA-256 announced by upstream (verified before the file is stored, D3).
    version: Version parsed from the filename (None if it cannot be parsed).
    url: Upstream download URL.
    upload_time: Upload time announced by upstream.
    metadata_sha256: SHA-256 of the core metadata file, if upstream serves one.
    has_metadata: Upstream serves a core metadata file (also without a hash).
    provenance_url: Upstream provenance document (PEP 740), if any.
    cached_at: When the file was stored locally; None = not yet.
    cached_size: Size of the stored file.
    last_download_at: Last download by a client (eviction, phase 5).
    yanked: Yanked upstream.
    yanked_reason: Reason given for the yank.
    requires_python: Requires-Python announced by upstream.
    analysed_at: When `pythia cache analyse` read the file's core metadata (D77); None = not yet.
    license: License group (D81): SPDX expression, SPDX id from a classifier, short License field, or `Unknown`.
    license_raw: The declared values (`expression`, `license`, `classifiers`).
    summary: Summary from the core metadata.
    requires: Dependencies from Requires-Dist (`name`, `optional` = only with an extra).
  """

  __tablename__ = 'upstream_file'
  __table_args__ = (sa.UniqueConstraint('sha256', 'filename'),)

  project_id: orm.Mapped[uuid.UUID] = orm.mapped_column(sa.ForeignKey('upstream_project.id', ondelete='CASCADE'), index=True)
  filename: orm.Mapped[str] = orm.mapped_column(sa.String(255))
  sha256: orm.Mapped[str] = orm.mapped_column(sa.String(64))
  version: orm.Mapped[str | None] = orm.mapped_column(sa.String(100))
  url: orm.Mapped[str] = orm.mapped_column(sa.String(2000))
  upload_time: orm.Mapped[dt.datetime | None]
  metadata_sha256: orm.Mapped[str | None] = orm.mapped_column(sa.String(64))
  has_metadata: orm.Mapped[bool] = orm.mapped_column(default=False, server_default=sa.false())
  provenance_url: orm.Mapped[str | None] = orm.mapped_column(sa.String(2000))
  cached_at: orm.Mapped[dt.datetime | None]
  cached_size: orm.Mapped[int | None] = orm.mapped_column(sa.BigInteger)
  last_download_at: orm.Mapped[dt.datetime | None]
  yanked: orm.Mapped[bool] = orm.mapped_column(default=False, server_default=sa.false())
  yanked_reason: orm.Mapped[str | None] = orm.mapped_column(sa.String(1000))
  requires_python: orm.Mapped[str | None] = orm.mapped_column(sa.String(500))
  analysed_at: orm.Mapped[dt.datetime | None]
  license: orm.Mapped[str | None] = orm.mapped_column(sa.String(200))
  license_raw: orm.Mapped[Any] = orm.mapped_column(sa.JSON, nullable=True)
  summary: orm.Mapped[str | None] = orm.mapped_column(sa.String(1000))
  requires: orm.Mapped[Any] = orm.mapped_column(sa.JSON, nullable=True)


class OsvAdvisory(Base):
  """An OSV advisory of the PyPI ecosystem (imported by `pythia osv refresh`).

  Attributes:
    id: OSV id (e.g. `GHSA-...`, `PYSEC-...`, `MAL-...`).
    summary: Short summary.
    aliases: Other ids (CVE, ...).
    modified: Last modification upstream.
    malicious: A `MAL-*` advisory (malicious package, D57).
    affected: Affected packages and versions.
  """

  __tablename__ = 'osv_advisory'

  id: orm.Mapped[str] = orm.mapped_column(sa.String(100), primary_key=True)
  summary: orm.Mapped[str | None] = orm.mapped_column(sa.String(1000))
  aliases: orm.Mapped[Any] = orm.mapped_column(sa.JSON)
  modified: orm.Mapped[dt.datetime | None]
  malicious: orm.Mapped[bool] = orm.mapped_column(default=False)

  affected: orm.Mapped[list['OsvAffected']] = orm.relationship(back_populates='advisory', cascade='all, delete-orphan', passive_deletes=True, lazy='raise')


class OsvAffected(Base):
  """Versions of one package affected by an advisory.

  Attributes:
    id: Row id.
    advisory_id: The advisory.
    normalized_name: The package.
    versions: Explicitly listed affected versions.
    ranges: ECOSYSTEM ranges as OSV events (`introduced`, `fixed`, `last_affected`).
    advisory: The advisory.
  """

  __tablename__ = 'osv_affected'

  id: orm.Mapped[int] = orm.mapped_column(primary_key=True, autoincrement=True)
  advisory_id: orm.Mapped[str] = orm.mapped_column(sa.ForeignKey('osv_advisory.id', ondelete='CASCADE'), index=True)
  normalized_name: orm.Mapped[str] = orm.mapped_column(sa.String(200), index=True)
  versions: orm.Mapped[Any] = orm.mapped_column(sa.JSON)
  ranges: orm.Mapped[Any] = orm.mapped_column(sa.JSON)

  advisory: orm.Mapped[OsvAdvisory] = orm.relationship(back_populates='affected', lazy='raise')
