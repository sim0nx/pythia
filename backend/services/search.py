"""Project search (D38): substring match on name, summary and keywords of each project's latest release.

Ranking for `relevance`: exact name, then name prefix, then name substring, then summary/keyword matches; ties by
last update. Classifier filters match a classifier or any classifier below it (`Framework :: Django` also matches
`Framework :: Django :: 5.2`). Done in Python over the latest releases: a private index holds few enough projects.
"""

import collections
import dataclasses
import datetime as dt
import enum
import uuid
from typing import Any

import sqlalchemy as sa
from packaging.version import Version
from sqlalchemy import orm
from sqlalchemy.ext.asyncio import AsyncSession

from backend.db.models import Project, ProjectStatus, Release
from backend.index import names

PAGE_SIZE = 20
MAX_FACETS = 100


class Order(enum.StrEnum):
  """Result order.

  Attributes:
    RELEVANCE: Best name match first.
    UPDATED: Most recently updated first.
    NAME: Alphabetical.
  """

  RELEVANCE = 'relevance'
  UPDATED = 'updated'
  NAME = 'name'


@dataclasses.dataclass(frozen=True)
class Hit:
  """A matching project.

  Attributes:
    name: Display name.
    normalized_name: Normalized name.
    version: Latest version (non-yanked if any).
    summary: Its summary.
    status: Project status.
    updated_at: Upload time of that release.
    classifiers: Its classifiers.
  """

  name: str
  normalized_name: str
  version: str | None
  summary: str | None
  status: ProjectStatus
  updated_at: dt.datetime
  classifiers: tuple[str, ...]


@dataclasses.dataclass(frozen=True)
class Results:
  """A page of results.

  Attributes:
    total: Matching projects.
    page: Page number (1-based).
    pages: Number of pages.
    hits: The projects on this page.
    classifiers: Classifiers of all matching projects with their counts (for filters), most common first.
  """

  total: int
  page: int
  pages: int
  hits: list[Hit]
  classifiers: list[tuple[str, int]]


def _classifiers(core_metadata: Any) -> tuple[str, ...]:
  values = core_metadata.get('classifiers') if isinstance(core_metadata, dict) else None
  return tuple(str(item) for item in values) if isinstance(values, list) else ()


def _rank(hit: Hit, keywords: str, query: str) -> int | None:
  if not query:
    return 0
  wanted = names.normalize(query)
  if hit.normalized_name == wanted:
    return 0
  if hit.normalized_name.startswith(wanted):
    return 1
  if wanted in hit.normalized_name:
    return 2
  text = f'{hit.summary or ""} {keywords}'.lower()
  return 3 if query.lower() in text else None


def _matches_filters(hit: Hit, filters: list[str]) -> bool:
  return all(any(item == wanted or item.startswith(f'{wanted} :: ') for item in hit.classifiers) for wanted in filters)


async def _latest(session: AsyncSession) -> dict[uuid.UUID, uuid.UUID]:
  rows = (await session.execute(sa.select(Release.id, Release.project_id, Release.version, Release.yanked))).all()
  best: dict[uuid.UUID, tuple[bool, Version, uuid.UUID]] = {}
  for release_id, project_id, version, yanked in rows:
    key = (not yanked, Version(version), release_id)
    if project_id not in best or key[:2] > best[project_id][:2]:
      best[project_id] = key
  return {project_id: value[2] for project_id, value in best.items()}


async def search(session: AsyncSession, query: str, filters: list[str], order: Order, page: int) -> Results:
  """Search local projects.

  Args:
    session: The database session.
    query: Text to find (empty = every project).
    filters: Classifiers every result must have.
    order: Result order.
    page: Page number (1-based).

  Returns:
    The page.
  """
  latest = await _latest(session)
  releases = (
    {
      row.id: row
      for row in await session.scalars(
        sa.select(Release)
        .where(Release.id.in_(list(latest.values())))
        .options(orm.load_only(Release.version, Release.summary, Release.keywords, Release.core_metadata, Release.created_at))
      )
    }
    if latest
    else {}
  )
  ranked: list[tuple[int, Hit]] = []
  for project in await session.scalars(sa.select(Project)):
    release = releases.get(latest.get(project.id, uuid.UUID(int=0)))
    hit = Hit(
      name=project.name,
      normalized_name=project.normalized_name,
      version=release.version if release is not None else None,
      summary=release.summary if release is not None else None,
      status=project.status,
      updated_at=release.created_at if release is not None else project.created_at,
      classifiers=_classifiers(release.core_metadata) if release is not None else (),
    )
    rank = _rank(hit, (release.keywords or '') if release is not None else '', query.strip())
    if rank is not None and _matches_filters(hit, filters):
      ranked.append((rank, hit))
  if order == Order.NAME:
    ranked.sort(key=lambda item: item[1].normalized_name)
  elif order == Order.UPDATED:
    ranked.sort(key=lambda item: item[1].updated_at, reverse=True)
  else:
    ranked.sort(key=lambda item: (item[0], -item[1].updated_at.timestamp(), item[1].normalized_name))
  counts = collections.Counter(classifier for _, hit in ranked for classifier in hit.classifiers)
  pages = max(1, -(-len(ranked) // PAGE_SIZE))
  page = min(max(page, 1), pages)
  hits = [hit for _, hit in ranked[(page - 1) * PAGE_SIZE : page * PAGE_SIZE]]
  facets = sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:MAX_FACETS]
  return Results(total=len(ranked), page=page, pages=pages, hits=hits, classifiers=facets)
