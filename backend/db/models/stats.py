"""Download statistics (D61): counts only, per day; no per-client data."""

import datetime as dt

import sqlalchemy as sa
from sqlalchemy import orm

from backend.db.base import Base


class DownloadDaily(Base):
  """Downloads of one distribution file on one day.

  Attributes:
    day: The day (UTC).
    source: `local` (uploaded) or `cache` (upstream).
    project: Normalized project name.
    filename: The distribution file.
    downloads: Number of downloads.
  """

  __tablename__ = 'download_daily'

  day: orm.Mapped[dt.date] = orm.mapped_column(primary_key=True)
  source: orm.Mapped[str] = orm.mapped_column(sa.String(8), primary_key=True)
  project: orm.Mapped[str] = orm.mapped_column(sa.String(200), primary_key=True)
  filename: orm.Mapped[str] = orm.mapped_column(sa.String(255), primary_key=True)
  downloads: orm.Mapped[int] = orm.mapped_column(default=0)


class CacheTrafficDaily(Base):
  """Upstream cache traffic on one day.

  Attributes:
    day: The day (UTC).
    hits: Downloads served from the cache.
    misses: Downloads fetched from upstream.
    upstream_bytes: Bytes of files fetched from upstream.
  """

  __tablename__ = 'cache_traffic_daily'

  day: orm.Mapped[dt.date] = orm.mapped_column(primary_key=True)
  hits: orm.Mapped[int] = orm.mapped_column(default=0)
  misses: orm.Mapped[int] = orm.mapped_column(default=0)
  upstream_bytes: orm.Mapped[int] = orm.mapped_column(sa.BigInteger, default=0)
