"""OSV vulnerability data of the PyPI ecosystem: bulk import (`pythia osv refresh`) and version matching."""

import dataclasses
import datetime as dt
import json
import logging
import zipfile
from collections.abc import Iterator
from typing import Any, BinaryIO

import pydantic
import sqlalchemy as sa
from packaging.version import InvalidVersion, Version
from sqlalchemy.ext.asyncio import AsyncSession

from backend.db.models import OsvAdvisory, OsvAffected
from backend.index import names

logger = logging.getLogger(__name__)

EXPORT_URL = 'https://osv-vulnerabilities.storage.googleapis.com/PyPI/all.zip'
MALICIOUS_PREFIX = 'MAL-'
BATCH = 1000


def _timestamp(value: object) -> dt.datetime | None:
  if not isinstance(value, str):
    return None
  try:
    parsed = dt.datetime.fromisoformat(value)
  except ValueError:
    return None
  return parsed.replace(tzinfo=dt.UTC) if parsed.tzinfo is None else parsed.astimezone(dt.UTC)


def _ecosystem_ranges(affected: dict[str, Any]) -> list[list[dict[str, str]]]:
  return [
    [{str(key): str(value) for key, value in event.items()} for event in entry['events'] if isinstance(event, dict)]
    for entry in affected.get('ranges') or []
    if isinstance(entry, dict) and entry.get('type') == 'ECOSYSTEM' and isinstance(entry.get('events'), list)
  ]


def parse_advisory(data: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]] | None:
  """Advisory and affected rows of one OSV document (PyPI packages only).

  Args:
    data: The OSV JSON document.

  Returns:
    (advisory row, affected rows), or None for withdrawn or irrelevant documents.
  """
  advisory_id = data.get('id')
  if not isinstance(advisory_id, str) or data.get('withdrawn'):
    return None
  affected_rows = []
  for affected in data.get('affected') or []:
    package = affected.get('package') if isinstance(affected, dict) else None
    if not isinstance(package, dict) or package.get('ecosystem') != 'PyPI' or not isinstance(package.get('name'), str):
      continue
    versions = [str(version) for version in affected.get('versions') or []]
    affected_rows.append(
      {'advisory_id': advisory_id, 'normalized_name': names.normalize(package['name']), 'versions': versions, 'ranges': _ecosystem_ranges(affected)}
    )
  if not affected_rows:
    return None
  summary = data.get('summary')
  aliases = data.get('aliases')
  advisory = {
    'id': advisory_id,
    'summary': summary[:1000] if isinstance(summary, str) else None,
    'aliases': [str(alias) for alias in aliases] if isinstance(aliases, list) else [],
    'modified': _timestamp(data.get('modified')),
    'malicious': advisory_id.startswith(MALICIOUS_PREFIX),
  }
  return advisory, affected_rows


def read_export(source: BinaryIO) -> Iterator[tuple[dict[str, Any], list[dict[str, Any]]]]:
  """Advisories of an OSV ecosystem export (`all.zip`: one JSON document per advisory).

  Args:
    source: The zip file.

  Yields:
    (advisory row, affected rows).
  """
  with zipfile.ZipFile(source) as archive:
    for info in archive.infolist():
      if not info.filename.endswith('.json'):
        continue
      try:
        data = json.loads(archive.read(info))
      except ValueError:
        logger.warning('OSV export: %s is not valid JSON; skipped', info.filename)
        continue
      if isinstance(data, dict) and (parsed := parse_advisory(data)) is not None:
        yield parsed


async def replace_all(session: AsyncSession, advisories: Iterator[tuple[dict[str, Any], list[dict[str, Any]]]]) -> int:
  """Replace the stored advisories with a new set (in the caller's transaction).

  Args:
    session: The database session.
    advisories: (advisory row, affected rows) pairs.

  Returns:
    The number of advisories stored.
  """
  await session.execute(sa.delete(OsvAffected))
  await session.execute(sa.delete(OsvAdvisory))
  count = 0
  advisory_rows: list[dict[str, Any]] = []
  affected_rows: list[dict[str, Any]] = []

  async def flush() -> None:
    if advisory_rows:
      await session.execute(sa.insert(OsvAdvisory), advisory_rows)
      await session.execute(sa.insert(OsvAffected), affected_rows)
    advisory_rows.clear()
    affected_rows.clear()

  for advisory, affected in advisories:
    advisory_rows.append(advisory)
    affected_rows.extend(affected)
    count += 1
    if len(advisory_rows) >= BATCH:
      await flush()
  await flush()
  return count


def _parse(version: str) -> Version | None:
  try:
    return Version(version)
  except InvalidVersion:
    return None


def _in_range(version: Version, events: list[dict[str, str]]) -> bool:
  # OSV ECOSYSTEM ranges: events in order; `introduced` opens an interval, `fixed` (exclusive) or `last_affected`
  # (inclusive) closes it; an interval without an end is open
  start: Version | None = None
  opened = False
  for event in events:
    if 'introduced' in event:
      value = event['introduced']
      start = None if value == '0' else _parse(value)
      opened = value == '0' or start is not None
    elif opened and ('fixed' in event or 'last_affected' in event):
      end = _parse(event.get('fixed') or event.get('last_affected') or '')
      after_start = start is None or version >= start
      before_end = end is not None and (version < end if 'fixed' in event else version <= end)
      if after_start and before_end:
        return True
      opened = False
  return opened and (start is None or version >= start)


@dataclasses.dataclass(frozen=True)
class Affecting:
  """An advisory affecting a project, with its version data.

  Attributes:
    id: Advisory id.
    summary: Summary.
    aliases: Other ids.
    malicious: A `MAL-*` advisory.
    versions: Explicitly listed versions.
    ranges: ECOSYSTEM ranges.
  """

  id: str
  summary: str | None
  aliases: list[str]
  malicious: bool
  versions: frozenset[str]
  ranges: list[list[dict[str, str]]]

  def affects(self, version: str) -> bool:
    """Whether a version is affected.

    Args:
      version: The version (any spelling).

    Returns:
      True if listed or inside a range.
    """
    parsed = _parse(version)
    if version in self.versions or (parsed is not None and any(_parse(item) == parsed for item in self.versions)):
      return True
    return parsed is not None and any(_in_range(parsed, events) for events in self.ranges)


class Advisory(pydantic.BaseModel):
  """An OSV advisory as the API shows it.

  Attributes:
    id: OSV id.
    summary: Summary.
    aliases: Other ids (CVE, ...).
    malicious: A `MAL-*` advisory.
  """

  id: str
  summary: str | None
  aliases: list[str]
  malicious: bool

  @classmethod
  def of(cls, advisory: Affecting) -> 'Advisory':
    """The API view of a stored advisory.

    Args:
      advisory: The advisory.

    Returns:
      The view.
    """
    return cls(id=advisory.id, summary=advisory.summary, aliases=advisory.aliases, malicious=advisory.malicious)


async def advisories_for(session: AsyncSession, normalized_name: str) -> list[Affecting]:
  """Advisories that name a project.

  Args:
    session: The database session.
    normalized_name: The project.

  Returns:
    The advisories, by id.
  """
  return (await advisories_for_many(session, [normalized_name])).get(normalized_name, [])


async def advisories_for_many(session: AsyncSession, normalized_names: list[str]) -> dict[str, list[Affecting]]:
  """Advisories of several projects at once.

  Args:
    session: The database session.
    normalized_names: The projects.

  Returns:
    The advisories by project (projects without any are left out), each list by id.
  """
  found: dict[str, list[Affecting]] = {}
  for start in range(0, len(normalized_names), 500):
    query = (
      sa.select(OsvAffected, OsvAdvisory)
      .join(OsvAdvisory, OsvAffected.advisory_id == OsvAdvisory.id)
      .where(OsvAffected.normalized_name.in_(normalized_names[start : start + 500]))
      .order_by(OsvAdvisory.id)
    )
    for affected, advisory in (await session.execute(query)).all():
      found.setdefault(affected.normalized_name, []).append(
        Affecting(
          id=advisory.id,
          summary=advisory.summary,
          aliases=list(advisory.aliases or []),
          malicious=advisory.malicious,
          versions=frozenset(affected.versions or []),
          ranges=list(affected.ranges or []),
        )
      )
  return found
