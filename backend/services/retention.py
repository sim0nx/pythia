"""Retention for local releases (D58, D59).

Three optional rules; a release is deleted (with all its files) only when **every** rule that is set agrees:

- `keep_versions`: the release is not among the newest N versions of its project (PEP 440 order);
- `unused_days`: none of its files was downloaded for N days (never downloaded: counted from the upload);
- `max_age_days`: it was uploaded more than N days ago.

No rule set means keep forever. Admins set the global default; project owners may use it, set their own rules or
turn retention off for their project. `plan` is a pure function; `apply` deletes the releases.
"""

import dataclasses
import datetime as dt
import enum
import logging
import uuid
from typing import Annotated

import pydantic
import sqlalchemy as sa
from packaging.version import Version
from sqlalchemy.ext.asyncio import AsyncSession

from backend.db.models import DistributionFile, Project, Release
from backend.services import projects as project_service
from backend.services import stored_settings

logger = logging.getLogger(__name__)

SETTING = 'retention'
Days = Annotated[int, pydantic.Field(ge=1, le=36500)]


class RetentionRules(pydantic.BaseModel):
  """A set of rules; None = rule not set.

  Attributes:
    model_config: Unknown fields are refused.
    keep_versions: Keep the newest N versions.
    unused_days: Delete only releases not downloaded for N days.
    max_age_days: Delete only releases uploaded more than N days ago.
  """

  model_config = pydantic.ConfigDict(extra='forbid')

  keep_versions: Annotated[int, pydantic.Field(ge=1, le=10000)] | None = None
  unused_days: Days | None = None
  max_age_days: Days | None = None

  @property
  def active(self) -> bool:
    """True if at least one rule is set.

    Returns:
      Whether the rules can delete anything.
    """
    return any(value is not None for value in (self.keep_versions, self.unused_days, self.max_age_days))


class RetentionMode(enum.StrEnum):
  """How a project takes part in retention.

  Attributes:
    DEFAULT: The global default rules apply.
    CUSTOM: The project's own rules apply.
    OFF: Nothing is deleted.
  """

  DEFAULT = 'default'
  CUSTOM = 'custom'
  OFF = 'off'


class ProjectRetention(pydantic.BaseModel):
  """The retention setting of one project.

  Attributes:
    model_config: Unknown fields are refused.
    mode: Default, custom or off.
    rules: The project's own rules (used with `custom` only).
  """

  model_config = pydantic.ConfigDict(extra='forbid')

  mode: RetentionMode = RetentionMode.DEFAULT
  rules: RetentionRules = RetentionRules()


class RetentionReason(enum.StrEnum):
  """Why a rule lets a release go (every set rule contributes one).

  Attributes:
    SUPERSEDED: Not among the newest versions.
    UNUSED: Not downloaded for the configured time.
    OLD: Uploaded longer ago than allowed.
  """

  SUPERSEDED = 'superseded'
  UNUSED = 'unused'
  OLD = 'old'


@dataclasses.dataclass(frozen=True)
class ReleaseUsage:
  """What the rules look at for one release.

  Attributes:
    release_id: The release.
    version: Its version.
    uploaded_at: When it was created.
    last_download_at: Latest download of any of its files.
    files: Number of files.
    size: Bytes of its files.
  """

  release_id: uuid.UUID
  version: str
  uploaded_at: dt.datetime
  last_download_at: dt.datetime | None
  files: int
  size: int


class RetentionCandidate(pydantic.BaseModel):
  """A release the rules delete, and why.

  Attributes:
    project: Project name.
    version: The release.
    files: Number of files.
    size: Bytes freed.
    uploaded_at: When it was created.
    last_download_at: Latest download of any of its files.
    reasons: Why (one per rule that is set).
  """

  project: str
  version: str
  files: int
  size: int
  uploaded_at: dt.datetime
  last_download_at: dt.datetime | None
  reasons: list[RetentionReason]


def plan(project: str, releases: list[ReleaseUsage], rules: RetentionRules, now: dt.datetime) -> list[RetentionCandidate]:
  """The releases the rules delete (pure: no I/O), oldest version first.

  Args:
    project: Project name (for the result).
    releases: The project's releases.
    rules: The rules.
    now: Current time.

  Returns:
    The candidates.
  """
  if not rules.active:
    return []
  ordered = sorted(releases, key=lambda item: Version(item.version), reverse=True)
  kept = {item.release_id for item in ordered[: rules.keep_versions]} if rules.keep_versions is not None else set()
  result = []
  for item in reversed(ordered):
    reasons = []
    if rules.keep_versions is not None:
      if item.release_id in kept:
        continue
      reasons.append(RetentionReason.SUPERSEDED)
    if rules.unused_days is not None:
      if (item.last_download_at or item.uploaded_at) > now - dt.timedelta(days=rules.unused_days):
        continue
      reasons.append(RetentionReason.UNUSED)
    if rules.max_age_days is not None:
      if item.uploaded_at > now - dt.timedelta(days=rules.max_age_days):
        continue
      reasons.append(RetentionReason.OLD)
    result.append(
      RetentionCandidate(
        project=project,
        version=item.version,
        files=item.files,
        size=item.size,
        uploaded_at=item.uploaded_at,
        last_download_at=item.last_download_at,
        reasons=reasons,
      )
    )
  return result


async def load_defaults(session: AsyncSession) -> RetentionRules:
  """The global default rules (none set = keep forever).

  Args:
    session: The database session.

  Returns:
    The rules.
  """
  return RetentionRules.model_validate(await stored_settings.load(session, SETTING))


async def store_defaults(session: AsyncSession, rules: RetentionRules) -> None:
  """Save the global default rules.

  Args:
    session: The database session.
    rules: The rules.
  """
  await stored_settings.store(session, SETTING, rules.model_dump(mode='json'))


def project_setting(project: Project) -> ProjectRetention:
  """The retention setting stored on a project.

  Args:
    project: The project.

  Returns:
    The setting (default mode if none is stored).
  """
  return ProjectRetention.model_validate(project.retention) if isinstance(project.retention, dict) else ProjectRetention()


def set_project_setting(project: Project, value: ProjectRetention) -> None:
  """Store the retention setting on a project.

  Args:
    project: The project.
    value: The setting.
  """
  project.retention = None if value.mode == RetentionMode.DEFAULT else value.model_dump(mode='json')


def effective_rules(project: Project, defaults: RetentionRules) -> RetentionRules:
  """The rules that apply to a project.

  Args:
    project: The project.
    defaults: The global default rules.

  Returns:
    The rules (empty when retention is off for the project).
  """
  setting = project_setting(project)
  if setting.mode == RetentionMode.OFF:
    return RetentionRules()
  return setting.rules if setting.mode == RetentionMode.CUSTOM else defaults


async def usage(session: AsyncSession, project: Project) -> list[ReleaseUsage]:
  """The releases of a project with their sizes and last downloads.

  Args:
    session: The database session.
    project: The project.

  Returns:
    One entry per release.
  """
  query = (
    sa.select(
      Release.id,
      Release.version,
      Release.created_at,
      sa.func.max(DistributionFile.last_download_at),
      sa.func.count(DistributionFile.id),
      sa.func.coalesce(sa.func.sum(DistributionFile.size), 0),
    )
    .outerjoin(DistributionFile, DistributionFile.release_id == Release.id)
    .where(Release.project_id == project.id)
    .group_by(Release.id, Release.version, Release.created_at)
  )
  return [ReleaseUsage(row[0], row[1], row[2], row[3], int(row[4]), int(row[5])) for row in await session.execute(query)]


async def preview(session: AsyncSession, project: Project, now: dt.datetime, rules: RetentionRules | None = None) -> list[RetentionCandidate]:
  """What the rules (default: those in effect for the project) would delete now.

  Args:
    session: The database session.
    project: The project.
    now: Current time.
    rules: Rules to try instead of the ones in effect.

  Returns:
    The candidates.
  """
  if rules is None:
    rules = effective_rules(project, await load_defaults(session))
  return plan(project.name, await usage(session, project), rules, now)


async def preview_all(session: AsyncSession, now: dt.datetime, defaults: RetentionRules | None = None) -> list[RetentionCandidate]:
  """What retention would delete now in every project.

  Args:
    session: The database session.
    now: Current time.
    defaults: Global default rules to try instead of the stored ones (projects with own rules or off keep theirs).

  Returns:
    The candidates, by project.
  """
  defaults = defaults if defaults is not None else await load_defaults(session)
  result = []
  for project in await project_service.list_projects(session):
    rules = effective_rules(project, defaults)
    if rules.active:
      result.extend(plan(project.name, await usage(session, project), rules, now))
  return result


async def apply(session: AsyncSession, projects: list[Project], now: dt.datetime) -> tuple[list[RetentionCandidate], list[str]]:
  """Delete what the rules in effect allow (in the caller's transaction).

  Args:
    session: The database session.
    projects: The projects to process.
    now: Current time.

  Returns:
    The deleted releases and the storage keys to delete once the transaction is committed.
  """
  defaults = await load_defaults(session)
  removed: list[RetentionCandidate] = []
  keys: list[str] = []
  for project in projects:
    rules = effective_rules(project, defaults)
    if not rules.active:
      continue
    for candidate in plan(project.name, await usage(session, project), rules, now):
      release = await project_service.get_release(session, project, candidate.version)
      keys.extend(await project_service.delete_release(session, release))
      removed.append(candidate)
      logger.info('retention deleted %s %s (%s)', project.name, candidate.version, ', '.join(candidate.reasons))
  return removed, keys
