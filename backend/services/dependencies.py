"""Dependency tree of a local release for one target environment (D82-D85), resolved like an installer would.

The target is a Python version, an operating system and the release's extras (D83). Requirements whose markers do
not apply to it are listed apart, not resolved. Every project gets one version satisfying all the ranges asking for
it, as pip and uv do (D84): a local project's releases first (they shadow upstream, as on the index), else the newest
matching version already in the cache, else the newest matching upstream version (Requires-Python and yanks
honoured, policies applied as for clients). When no version satisfies every range, the project is marked as a conflict
with the ranges and who asks for them.

Missing data is fetched like an install would (D85): upstream pages not stored yet, and the core metadata
(`.metadata`) of the chosen versions, stored in the cache next to the files. Distributions themselves are never
downloaded; a version whose only source of metadata is an sdist without `.metadata` stays "requirements unknown".
"""

import asyncio
import dataclasses
import hashlib
import hmac
import logging
from collections import defaultdict
from typing import Any, Literal

import pydantic
import sqlalchemy as sa
from packaging.markers import InvalidMarker
from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version
from sqlalchemy import orm
from sqlalchemy.ext.asyncio import AsyncSession

from backend.db.engine import Database
from backend.db.models import Project, Release, UpstreamFile, UpstreamProject
from backend.index import names
from backend.services import cache_analysis
from backend.services.cache_report import Advisory
from backend.storage.filesystem import FileSystemStorage
from backend.upstream import cache as upstream_cache
from backend.upstream import licenses, osv
from backend.upstream.client import UpstreamClient, UpstreamUnavailableError
from backend.upstream.config import UpstreamConfig, UpstreamPolicy

logger = logging.getLogger(__name__)

PYTHONS = ('3.10', '3.11', '3.12', '3.13', '3.14', '3.15')
Platform = Literal['linux', 'macos', 'windows']
Source = Literal['root', 'local', 'cache', 'upstream', 'unresolved']
Reason = Literal['conflict', 'no_match', 'requires_python', 'not_found', 'blocked', 'unavailable']

# marker values per operating system (64-bit; machine names as the platforms report them)
_PLATFORMS: dict[str, dict[str, str]] = {
  'linux': {'sys_platform': 'linux', 'platform_system': 'Linux', 'os_name': 'posix', 'platform_machine': 'x86_64'},
  'macos': {'sys_platform': 'darwin', 'platform_system': 'Darwin', 'os_name': 'posix', 'platform_machine': 'arm64'},
  'windows': {'sys_platform': 'win32', 'platform_system': 'Windows', 'os_name': 'nt', 'platform_machine': 'AMD64'},
}
# wheel platform tags that fit an operating system (to pick the file whose metadata is read)
_WHEEL_TAGS = {'linux': ('linux',), 'macos': ('macosx',), 'windows': ('win',)}
MAX_PROJECTS = 500
MAX_ROUNDS = 40
CONCURRENCY = 8


@dataclasses.dataclass(frozen=True)
class Target:
  """The environment requirements are evaluated for (D83).

  Attributes:
    python: Python version (`3.13`).
    platform: Operating system.
    extras: Extras of the root release that are switched on (normalized).
  """

  python: str
  platform: Platform
  extras: frozenset[str]

  @property
  def full_version(self) -> str:
    """A full Python version for `python_full_version` and Requires-Python (the newest patch release).

    Returns:
      The version.
    """
    return f'{self.python}.99'

  def environment(self, extra: str) -> dict[str, str]:
    """Marker environment.

    Args:
      extra: The extra being evaluated ('' for none).

    Returns:
      The environment.
    """
    return {
      'python_version': self.python,
      'python_full_version': self.full_version,
      'implementation_name': 'cpython',
      'implementation_version': self.full_version,
      'platform_python_implementation': 'CPython',
      'platform_release': '',
      'platform_version': '',
      'extra': extra,
      **_PLATFORMS[self.platform],
    }

  def allows_python(self, requires_python: str | None) -> bool:
    """Whether a Requires-Python value admits the target (unparsable values admit it, as installers do).

    Args:
      requires_python: The value.

    Returns:
      True if admitted.
    """
    if requires_python is None or not requires_python.strip():
      return True
    try:
      return SpecifierSet(requires_python).contains(self.full_version, prereleases=True)
    except InvalidSpecifier:
      return True


def default_python(requires_python: str | None) -> str:
  """The newest offered Python version a release supports.

  Args:
    requires_python: The release's Requires-Python.

  Returns:
    The version (the newest offered one if none fits).
  """
  for python in reversed(PYTHONS):
    if Target(python, 'linux', frozenset()).allows_python(requires_python):
      return python
  return PYTHONS[-1]


# --- report ----------------------------------------------------------------------------------------------------------


class DependencyConstraint(pydantic.BaseModel):
  """A range asked for by a parent.

  Attributes:
    parent: The parent project.
    parent_version: Its chosen version.
    requirement: The Requires-Dist line as written.
    specifier: The version range ('' for any).
  """

  parent: str
  parent_version: str | None
  requirement: str
  specifier: str


class DependencyNode(pydantic.BaseModel):
  """A project in the resolved tree.

  Attributes:
    name: Normalized name.
    version: Chosen version (None when unresolved).
    source: Where the version comes from: the release itself (`root`), a local project, a version already cached, an
      upstream version not cached yet, or nothing (`unresolved`).
    reason: Why it is unresolved, or `conflict` / `requires_python` details for a resolved node (see `Reason`).
    depth: Shortest distance from the root.
    extras: Extras asked for by its parents.
    constraints: The ranges asking for it.
    requirements_known: Its dependencies could be read.
    license: License group (D81).
    summary: Summary.
    requires_python: Requires-Python of the chosen version.
    yanked: The chosen version is yanked (only chosen when nothing else matches).
    latest_version: Newest release available.
    outdated: A newer release exists.
    advisories: OSV advisories affecting the chosen version.
  """

  name: str
  version: str | None
  source: Source
  reason: Reason | None
  depth: int
  extras: list[str]
  constraints: list[DependencyConstraint]
  requirements_known: bool
  license: str | None
  summary: str | None
  requires_python: str | None
  yanked: bool
  latest_version: str | None
  outdated: bool
  advisories: list[Advisory]


class DependencyEdge(pydantic.BaseModel):
  """A dependency between two nodes.

  Attributes:
    parent: The requiring project.
    child: The required project.
    requirement: The Requires-Dist line.
    extra: The parent's extra that brings it in, if any.
  """

  parent: str
  child: str
  requirement: str
  extra: str | None


class SkippedRequirement(pydantic.BaseModel):
  """A requirement whose marker does not apply to the target.

  Attributes:
    parent: The requiring project.
    requirement: The Requires-Dist line.
  """

  parent: str
  requirement: str


class DependencyReport(pydantic.BaseModel):
  """The dependency tree of a release.

  Attributes:
    name: The project (normalized).
    version: The release.
    versions: All releases of the project, newest first.
    extras: Extras the release declares.
    requires_python: The release's Requires-Python.
    pythons: Python versions offered as targets.
    python: The target Python version.
    platform: The target operating system.
    selected_extras: The extras switched on.
    nodes: The projects, the root first, then by depth and name.
    edges: The dependencies.
    skipped: Requirements not for this target.
    complete: Resolution settled (False if it stopped at a limit; the tree is then a best effort).
  """

  name: str
  version: str
  versions: list[str]
  extras: list[str]
  requires_python: str | None
  pythons: list[str]
  python: str
  platform: Platform
  selected_extras: list[str]
  nodes: list[DependencyNode]
  edges: list[DependencyEdge]
  skipped: list[SkippedRequirement]
  complete: bool


# --- data per project and version ------------------------------------------------------------------------------------


@dataclasses.dataclass
class _Facts:
  requires: list[str] | None
  license: str | None = None
  summary: str | None = None


@dataclasses.dataclass
class _Version:
  text: str
  parsed: Version
  yanked: bool
  requires_python: str | None
  files: list[dict[str, Any]] = dataclasses.field(default_factory=list)
  facts: _Facts | None = None  # local releases: known at once


@dataclasses.dataclass
class _Project:
  source: Literal['local', 'upstream']
  versions: dict[str, _Version]  # by version text
  cached: set[str] = dataclasses.field(default_factory=set)
  latest: str | None = None
  reason: Reason | None = None


def _version(text: str) -> Version | None:
  try:
    return Version(text)
  except InvalidVersion:
    return None


def _requirement(line: str) -> Requirement | None:
  try:
    return Requirement(line)
  except InvalidRequirement:
    return None


def _local_facts(core_metadata: dict[str, Any]) -> _Facts:
  classifiers = list(core_metadata.get('classifiers') or [])
  return _Facts(
    requires=list(core_metadata.get('requires_dist') or []),
    license=licenses.group(core_metadata.get('license_expression'), core_metadata.get('license'), classifiers),
    summary=core_metadata.get('summary'),
  )


def _file_rank(entry: dict[str, Any], platform: str) -> int:
  filename = str(entry['filename'])
  if not filename.endswith('.whl'):
    return 3 if entry.get('has_metadata') else 9
  if not entry.get('has_metadata'):
    return 9
  tag = filename[:-4].rsplit('-', 1)[-1]
  if tag == 'any':
    return 0
  return 1 if any(part in tag for part in _WHEEL_TAGS[platform]) else 2


class _Resolver:
  def __init__(
    self, *, database: Database, storage: FileSystemStorage, client: UpstreamClient, config: UpstreamConfig, policy: UpstreamPolicy, target: Target
  ) -> None:
    self.database = database
    self.storage = storage
    self.client = client
    self.config = config
    self.policy = policy
    self.target = target
    self.projects: dict[str, _Project] = {}
    self.facts: dict[tuple[str, str], _Facts] = {}
    self.semaphore = asyncio.Semaphore(CONCURRENCY)

  # --- loading ---------------------------------------------------------------------------------------------------------

  async def load_project(self, name: str) -> None:
    async with self.semaphore, self.database.session() as session:
      self.projects[name] = await self._project(session, name)

  async def _project(self, session: AsyncSession, name: str) -> _Project:
    local = await session.scalar(sa.select(Project).where(Project.normalized_name == name))
    if local is not None:
      releases = await session.scalars(sa.select(Release).where(Release.project_id == local.id))
      versions = {
        release.version: _Version(release.version, parsed, release.yanked, release.requires_python, facts=_local_facts(release.core_metadata or {}))
        for release in releases
        if (parsed := _version(release.version)) is not None
      }
      newest = max((item for item in versions.values() if not item.yanked), key=lambda item: item.parsed, default=None)
      return _Project('local', versions, latest=newest.text if newest else None)
    if not self.config.enabled:
      return _Project('upstream', {}, reason='unavailable')
    if self.policy.block_reason(name) is not None:
      return _Project('upstream', {}, reason='blocked')
    try:
      found = await upstream_cache.lookup(session, self.client, self.config, name)
    except UpstreamUnavailableError:
      return _Project('upstream', {}, reason='unavailable')
    if found.row is None or not found.found:
      return _Project('upstream', {}, reason='not_found')
    view = await upstream_cache.page_view(session, found.row, self.policy)
    by_version: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for file in view.files:
      if file.version is not None:
        by_version[file.version].append(file.entry)
    versions: dict[str, _Version] = {}
    for text, files in by_version.items():
      parsed = _version(text)
      if parsed is None:
        continue
      requires_python = next((entry['requires_python'] for entry in files if entry.get('requires_python')), None)
      versions[text] = _Version(text, parsed, all(entry['yanked'] is not False for entry in files), requires_python, files)
    cached_query = sa.select(UpstreamFile.version).where(UpstreamFile.project_id == found.row.id, UpstreamFile.cached_at.is_not(None)).distinct()
    cached = {version for version in await session.scalars(cached_query) if version is not None}
    return _Project('upstream', versions, cached=cached, latest=found.row.latest_version)

  async def load_facts(self, name: str, version: _Version) -> None:
    async with self.semaphore:
      self.facts[name, version.text] = await self._upstream_facts(name, version)

  async def _upstream_facts(self, name: str, version: _Version) -> _Facts:
    files = sorted(version.files, key=lambda entry: _file_rank(entry, self.target.platform))
    # anything already on disk (a cached file or its .metadata) first: no request at all
    for entry in files:
      found = await asyncio.to_thread(cache_analysis.local_facts, self.storage, entry['hashes']['sha256'], entry['filename'])
      if found is not None and found is not cache_analysis.UNREADABLE:
        return _from_file(found)
    entry = next((item for item in files if item.get('has_metadata')), None)
    if entry is None:
      return _Facts(requires=None)
    sha256, filename = entry['hashes']['sha256'], entry['filename']
    try:
      data = await self.client.get_bytes(self.config, f'{entry["url"]}.metadata')
    except UpstreamUnavailableError as exc:
      logger.info('metadata of %s not fetched: %s', filename, exc)
      return _Facts(requires=None)
    expected = entry.get('metadata_sha256')
    if expected is not None and not hmac.compare_digest(hashlib.sha256(data).hexdigest(), expected):
      logger.error('hash mismatch for the metadata of %s from upstream; not cached', filename)
      return _Facts(requires=None)
    await asyncio.to_thread(self.storage.write_bytes, f'{sha256[:2]}/{sha256}/{filename}.metadata', data)
    # cached like an install's request would: the file gets its row (D74)
    async with self.database.session() as session:
      project = await session.scalar(sa.select(UpstreamProject).options(orm.defer(UpstreamProject.page)).where(UpstreamProject.normalized_name == name))
      if project is not None:
        await upstream_cache.file_row(session, project, sha256, filename)
        await session.commit()
    try:
      return _from_file(cache_analysis.facts(data))
    except ValueError:
      return _Facts(requires=None)

  def facts_of(self, name: str, version: str) -> _Facts | None:
    project = self.projects.get(name)
    if project is None or version not in project.versions:
      return None
    known = project.versions[version].facts
    return known if known is not None else self.facts.get((name, version))

  # --- choosing ----------------------------------------------------------------------------------------------------

  def choose(self, name: str, constraints: list[tuple[DependencyConstraint, Requirement]]) -> tuple[str | None, Reason | None]:
    project = self.projects[name]
    if project.reason is not None:
      return None, project.reason
    if not project.versions:
      return None, 'not_found'
    specifiers = [requirement.specifier for _constraint, requirement in constraints]
    combined = SpecifierSet(','.join(str(item) for item in specifiers if str(item)))
    every = sorted(project.versions.values(), key=lambda item: item.parsed)
    fitting = [item for item in every if self.target.allows_python(item.requires_python)]

    def matching(candidates: list[_Version]) -> list[_Version]:
      allowed = {str(version) for version in combined.filter([item.parsed for item in candidates])}
      return [item for item in candidates if str(item.parsed) in allowed]

    found = matching([item for item in fitting if not item.yanked]) or matching([item for item in fitting if item.yanked])
    if not found:
      if matching(every):
        return None, 'requires_python'
      alone = all(any(True for _ in specifier.filter([item.parsed for item in every])) for specifier in specifiers)
      return None, 'conflict' if alone and len(specifiers) > 1 else 'no_match'
    cached = [item for item in found if item.text in project.cached]
    return max(cached or found, key=lambda item: item.parsed).text, None


def _from_file(found: cache_analysis.FileFacts) -> _Facts:
  return _Facts(requires=[str(item['requirement']) for item in found.requires if item.get('requirement')], license=found.license, summary=found.summary)


@dataclasses.dataclass
class _Walk:
  depth: dict[str, int] = dataclasses.field(default_factory=dict)
  extras: dict[str, set[str]] = dataclasses.field(default_factory=lambda: defaultdict(set))
  constraints: dict[str, list[tuple[DependencyConstraint, Requirement]]] = dataclasses.field(default_factory=lambda: defaultdict(list))
  edges: dict[tuple[str, str, str], DependencyEdge] = dataclasses.field(default_factory=dict)
  skipped: dict[tuple[str, str], SkippedRequirement] = dataclasses.field(default_factory=dict)


# the extra under which a requirement applies ('' without one), None if it does not apply to the target
def _applies(requirement: Requirement, target: Target, extras: set[str]) -> str | None:
  if requirement.marker is None:
    return ''
  for extra in ['', *sorted(extras)]:
    try:
      if requirement.marker.evaluate(target.environment(extra)):
        return extra
    except (InvalidMarker, ValueError, TypeError):
      return None
  return None


# follow the requirements of the chosen versions from the root (breadth first; a node is visited again when its
# requested extras grow)
def _walk(resolver: _Resolver, root: str, root_version: str, root_facts: _Facts, chosen: dict[str, str | None]) -> _Walk:
  walk = _Walk()
  walk.depth[root] = 0
  walk.extras[root] = set(resolver.target.extras)
  queue: list[str] = [root]
  seen_extras: dict[str, frozenset[str]] = {}
  while queue:
    name = queue.pop(0)
    extras = frozenset(walk.extras[name])
    if seen_extras.get(name) == extras:
      continue
    seen_extras[name] = extras
    version = root_version if name == root else chosen.get(name)
    facts = root_facts if name == root else (resolver.facts_of(name, version) if version is not None else None)
    if facts is None or facts.requires is None:
      continue
    for line in facts.requires:
      requirement = _requirement(line)
      if requirement is None:
        continue
      extra = _applies(requirement, resolver.target, set(extras))
      if extra is None:
        walk.skipped[name, line] = SkippedRequirement(parent=name, requirement=line)
        continue
      child = names.normalize(requirement.name)
      if child not in walk.depth and len(walk.depth) >= MAX_PROJECTS:
        continue
      walk.depth.setdefault(child, walk.depth[name] + 1)
      walk.constraints[child].append(
        (DependencyConstraint(parent=name, parent_version=version, requirement=line, specifier=str(requirement.specifier)), requirement)
      )
      walk.edges[name, child, line] = DependencyEdge(parent=name, child=child, requirement=line, extra=extra or None)
      grown = {names.normalize(item) for item in requirement.extras} - walk.extras[child]
      walk.extras[child] |= grown
      if child not in seen_extras or grown:
        queue.append(child)
  return walk


async def resolve(
  database: Database,
  storage: FileSystemStorage,
  client: UpstreamClient,
  config: UpstreamConfig,
  policy: UpstreamPolicy,
  *,
  project: Project,
  release: Release,
  versions: list[str],
  target: Target,
) -> DependencyReport:
  """Resolve the dependency tree of a local release.

  Args:
    database: The database (each concurrent lookup uses a session of its own).
    storage: The cache storage (fetched `.metadata` files are kept there).
    client: The upstream client.
    config: Upstream configuration.
    policy: Upstream policies.
    project: The local project.
    release: The release.
    versions: All releases of the project, newest first.
    target: The target environment.

  Returns:
    The report.
  """
  resolver = _Resolver(database=database, storage=storage, client=client, config=config, policy=policy, target=target)
  root = project.normalized_name
  root_facts = _local_facts(release.core_metadata or {})
  parsed_root = _version(release.version)
  resolver.projects[root] = _Project(
    'local', {release.version: _Version(release.version, parsed_root or Version('0'), release.yanked, release.requires_python, facts=root_facts)}
  )
  chosen: dict[str, str | None] = {}
  reasons: dict[str, Reason | None] = {}
  complete = False
  walk = _Walk()
  for _round in range(MAX_ROUNDS):
    walk = _walk(resolver, root, release.version, root_facts, chosen)
    missing = [name for name in walk.depth if name not in resolver.projects]
    if missing:
      await asyncio.gather(*(resolver.load_project(name) for name in missing))
    changed = False
    for name in walk.depth:
      if name == root:
        continue
      choice = resolver.choose(name, walk.constraints[name])
      if (chosen.get(name), reasons.get(name)) != choice or name not in chosen:
        chosen[name], reasons[name] = choice
        changed = True
    pending = [
      (name, resolver.projects[name].versions[version])
      for name, version in chosen.items()
      if version is not None and name in walk.depth and resolver.facts_of(name, version) is None
    ]
    if pending:
      await asyncio.gather(*(resolver.load_facts(name, item) for name, item in pending))
    if not missing and not changed and not pending:
      complete = True
      break
  return await _report(resolver, walk, root=root, release=release, versions=versions, chosen=chosen, reasons=reasons, complete=complete)


async def _report(
  resolver: _Resolver,
  walk: _Walk,
  *,
  root: str,
  release: Release,
  versions: list[str],
  chosen: dict[str, str | None],
  reasons: dict[str, Reason | None],
  complete: bool,
) -> DependencyReport:
  async with resolver.database.session() as session:
    advisories = await osv.advisories_for_many(session, sorted(walk.depth))
  target = resolver.target
  nodes: list[DependencyNode] = []
  for name in sorted(walk.depth, key=lambda item: (walk.depth[item], item)):
    project = resolver.projects.get(name)
    version = release.version if name == root else chosen.get(name)
    reason = reasons.get(name)
    if name == root and walk.constraints[name]:
      # a dependency asks for the release itself (a cycle): does the release satisfy it?
      parsed = _version(release.version)
      if parsed is not None and not all(requirement.specifier.contains(parsed, prereleases=True) for _c, requirement in walk.constraints[name]):
        reason = 'conflict'
    item = project.versions.get(version) if project is not None and version is not None else None
    facts = resolver.facts_of(name, version) if version is not None else None
    latest = project.latest if project is not None else None
    source: Source = (
      'root'
      if name == root
      else 'unresolved'
      if item is None or project is None
      else project.source
      if project.source == 'local'
      else 'cache'
      if version in project.cached
      else 'upstream'
    )
    outdated = False
    if item is not None and latest is not None and (parsed_latest := _version(latest)) is not None:
      outdated = parsed_latest > item.parsed
    nodes.append(
      DependencyNode(
        name=name,
        version=version if item is not None else None,
        source=source,
        reason=reason,
        depth=walk.depth[name],
        extras=sorted(walk.extras[name]) if name != root else sorted(target.extras),
        constraints=[constraint for constraint, _requirement in walk.constraints[name]],
        requirements_known=facts is not None and facts.requires is not None,
        license=facts.license if facts is not None else None,
        summary=facts.summary if facts is not None else None,
        requires_python=item.requires_python if item is not None else None,
        yanked=item.yanked if item is not None else False,
        latest_version=latest,
        outdated=outdated,
        advisories=[
          Advisory(id=advisory.id, summary=advisory.summary, aliases=advisory.aliases, malicious=advisory.malicious)
          for advisory in advisories.get(name, [])
          if version is not None and advisory.affects(version)
        ]
        if source not in {'root', 'local'}
        else [],
      )
    )
  return DependencyReport(
    name=root,
    version=release.version,
    versions=versions,
    extras=sorted({names.normalize(extra) for extra in (release.core_metadata or {}).get('provides_extra') or []}),
    requires_python=release.requires_python,
    pythons=list(PYTHONS),
    python=target.python,
    platform=target.platform,
    selected_extras=sorted(target.extras),
    nodes=nodes,
    edges=sorted(walk.edges.values(), key=lambda edge: (edge.parent, edge.child, edge.requirement)),
    skipped=sorted(walk.skipped.values(), key=lambda item: (item.parent, item.requirement)),
    complete=complete,
  )
