"""Operations: download statistics, retention, cache eviction, audit log, prune, proxy-served files."""

import asyncio
import datetime as dt
import hashlib
import pathlib
import uuid
from typing import Any

import fastapi
import httpx2
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend import cli
from backend.api import cache_files
from backend.auth.permissions import BuiltinRole
from backend.db.base import utcnow
from backend.db.models import (
  AuditEvent,
  AuthMethod,
  CacheTrafficDaily,
  DistributionFile,
  DownloadDaily,
  Project,
  Release,
  SessionState,
  UpstreamFile,
  UpstreamProject,
  UserSession,
)
from backend.services import downloads, eviction, retention, stored_files
from backend.services.downloads import DownloadCounter
from backend.settings import IndexSettings, ReadMode, ServerSettings, Settings
from backend.storage.filesystem import FileSystemStorage
from tests.conftest import make_key, make_user
from tests.dists import bearer, upload, wheel
from tests.fake_upstream import FakeFile, FakeUpstream

pytestmark = pytest.mark.anyio

JSON = {'Accept': 'application/vnd.pypi.simple.v1+json'}
OLD = dt.datetime(2020, 1, 1, tzinfo=dt.UTC)
NOW = dt.datetime(2026, 6, 1, tzinfo=dt.UTC)


async def flush(app: fastapi.FastAPI) -> None:
  while cache_files._tasks:  # downloads from upstream finish in the background
    await asyncio.gather(*cache_files._tasks)
  counter = app.state.downloads
  assert isinstance(counter, DownloadCounter)
  await counter.flush()


async def file_urls(client: httpx2.AsyncClient, project: str) -> dict[str, str]:
  response = await client.get(f'/simple/{project}/', headers=JSON)
  assert response.status_code == 200, response.text
  return {item['filename']: item['url'] for item in response.json()['files']}


@pytest.fixture
async def owner_key(db: AsyncSession) -> str:
  return await make_key(db, await make_user(db, 'owner@example.org', BuiltinRole.PUBLISHER))


@pytest.fixture
async def admin_key(db: AsyncSession) -> str:
  return await make_key(db, await make_user(db, 'root@example.org', BuiltinRole.ADMIN))


async def publish(client: httpx2.AsyncClient, token: str, project: str, *versions: str) -> None:
  for version in versions:
    response = await upload(client, token, wheel(project, version))
    assert response.status_code == 200, response.text


@pytest.fixture(autouse=True)
def cached_upstream(upstream: FakeUpstream) -> FakeUpstream:
  upstream.add('requests', FakeFile('requests-1.0-py3-none-any.whl', b'r' * 1000, OLD), FakeFile('requests-2.0-py3-none-any.whl', b'R' * 2000, OLD))
  upstream.add('numpy', FakeFile('numpy-1.0-py3-none-any.whl', b'n' * 3000, OLD))
  return upstream


async def fill_cache(client: httpx2.AsyncClient, app: fastapi.FastAPI) -> None:
  for project in ('requests', 'numpy'):
    for url in (await file_urls(client, project)).values():
      assert (await client.get(url)).status_code == 200
  await flush(app)


# --- download statistics (D61) ---------------------------------------------------------------------------------------


async def test_local_and_cached_downloads_are_counted(*, app: fastapi.FastAPI, client: httpx2.AsyncClient, db: AsyncSession, owner_key: str) -> None:
  await publish(client, owner_key, 'mine', '1.0')
  url = (await file_urls(client, 'mine'))['mine-1.0-py3-none-any.whl']
  for _ in range(2):
    assert (await client.get(url)).status_code == 200
  await client.head(url)
  await client.get(url + '.metadata')
  cached = (await file_urls(client, 'requests'))['requests-1.0-py3-none-any.whl']
  await client.get(cached)  # miss
  await client.get(cached)  # hit

  await flush(app)

  rows = {(row.source, row.project, row.filename): row.downloads for row in await db.scalars(sa.select(DownloadDaily))}
  assert rows == {('local', 'mine', 'mine-1.0-py3-none-any.whl'): 2, ('cache', 'requests', 'requests-1.0-py3-none-any.whl'): 2}
  traffic = await db.scalar(sa.select(CacheTrafficDaily))
  assert traffic is not None
  assert (traffic.hits, traffic.misses, traffic.upstream_bytes) == (1, 1, 1000)
  last = await db.scalar(sa.select(DistributionFile.last_download_at))
  assert last is not None

  await client.get(url)
  await flush(app)
  assert await db.scalar(sa.select(DownloadDaily.downloads).where(DownloadDaily.source == 'local').execution_options(populate_existing=True)) == 3


async def test_statistics_api(app: fastapi.FastAPI, client: httpx2.AsyncClient, owner_key: str) -> None:
  await publish(client, owner_key, 'mine', '1.0', '2.0')
  for url in (await file_urls(client, 'mine')).values():
    await client.get(url)
  await fill_cache(client, app)

  assert (await client.get('/api/v1/stats/overview')).status_code == 401
  overview = (await client.get('/api/v1/stats/overview?days=7', headers=bearer(owner_key))).json()

  assert overview['contents'] == {'projects': 1, 'releases': 2, 'files': 2, 'bytes': overview['contents']['bytes'], 'cached_files': 3, 'cached_bytes': 6000}
  assert len(overview['downloads']) == 7
  assert (overview['downloads'][-1]['local'], overview['downloads'][-1]['cache']) == (2, 3)
  assert overview['traffic'][-1] == {'day': overview['traffic'][-1]['day'], 'hits': 0, 'misses': 3, 'upstream_bytes': 6000}
  assert overview['top_projects'][:2] == [{'source': 'local', 'project': 'mine', 'downloads': 2}, {'source': 'cache', 'project': 'requests', 'downloads': 2}]

  assert (await client.get('/api/v1/stats/projects/Mine')).status_code == 401  # signed in only, also in public read mode
  project = (await client.get('/api/v1/stats/projects/Mine', headers=bearer(owner_key))).json()
  assert (project['project'], project['total'], len(project['downloads'])) == ('mine', 2, 30)
  assert sorted(item['filename'] for item in project['files']) == ['mine-1.0-py3-none-any.whl', 'mine-2.0-py3-none-any.whl']


# --- retention (D58, D59) --------------------------------------------------------------------------------------------


def usage(version: str, *, uploaded_days: int, downloaded_days: int | None = None) -> retention.ReleaseUsage:
  downloaded = NOW - dt.timedelta(days=downloaded_days) if downloaded_days is not None else None
  return retention.ReleaseUsage(uuid.uuid4(), version, NOW - dt.timedelta(days=uploaded_days), downloaded, 2, 100)


RELEASES = [
  usage('1.0', uploaded_days=400),
  usage('1.1', uploaded_days=300, downloaded_days=1),
  usage('2.0rc1', uploaded_days=200),
  usage('2.0', uploaded_days=100, downloaded_days=50),
  usage('10.0', uploaded_days=1),
]


@pytest.mark.parametrize(
  ('rules', 'deleted'),
  [
    ({}, []),
    ({'keep_versions': 2}, ['1.0', '1.1', '2.0rc1']),  # PEP 440 order: 10.0 > 2.0 > 2.0rc1
    ({'unused_days': 30}, ['1.0', '2.0rc1', '2.0']),
    ({'max_age_days': 250}, ['1.0', '1.1']),
    ({'keep_versions': 1, 'unused_days': 30, 'max_age_days': 150}, ['1.0', '2.0rc1']),
    ({'keep_versions': 10}, []),
  ],
)
def test_retention_plan(rules: dict[str, int], deleted: list[str]) -> None:
  candidates = retention.plan('demo', RELEASES, retention.RetentionRules(**rules), NOW)

  assert [item.version for item in candidates] == deleted
  assert all(len(item.reasons) == len(rules) for item in candidates)


async def age_releases(db: AsyncSession, project: str, days: dict[str, int]) -> None:
  for version, age in days.items():
    await db.execute(
      sa.update(Release)
      .where(Release.version == version, Release.project_id == sa.select(Project.id).where(Project.normalized_name == project).scalar_subquery())
      .values(created_at=utcnow() - dt.timedelta(days=age))
    )
  await db.commit()


async def test_retention_default_and_project_overrides(
  *, app: fastapi.FastAPI, client: httpx2.AsyncClient, db: AsyncSession, owner_key: str, admin_key: str
) -> None:
  await publish(client, owner_key, 'alpha', '1.0', '2.0', '3.0')
  await publish(client, owner_key, 'beta', '1.0', '2.0')
  other = await make_key(db, await make_user(db, 'other@example.org', BuiltinRole.PUBLISHER))
  storage = app.state.storage

  assert (await client.put('/api/v1/settings/retention', json={'keep_versions': 1}, headers=bearer(owner_key))).status_code == 403
  saved = await client.put('/api/v1/settings/retention', json={'keep_versions': 1}, headers=bearer(admin_key))
  assert saved.json() == {'keep_versions': 1, 'unused_days': None, 'max_age_days': None}
  preview = (await client.post('/api/v1/retention/preview', headers=bearer(admin_key))).json()
  assert [(item['project'], item['version']) for item in preview['releases']] == [('alpha', '1.0'), ('alpha', '2.0'), ('beta', '1.0')]
  assert preview['files'] == 3
  tried = (await client.post('/api/v1/retention/preview', json={'keep_versions': 2}, headers=bearer(admin_key))).json()
  assert [item['version'] for item in tried['releases']] == ['1.0']

  assert (await client.get('/api/v1/projects/beta/retention', headers=bearer(other))).status_code == 403
  turned_off = await client.put('/api/v1/projects/beta/retention', json={'mode': 'off'}, headers=bearer(owner_key))
  assert turned_off.json()['effective'] == {'keep_versions': None, 'unused_days': None, 'max_age_days': None}
  custom = await client.put('/api/v1/projects/alpha/retention', json={'mode': 'custom', 'rules': {'keep_versions': 2}}, headers=bearer(owner_key))
  assert (custom.json()['mode'], custom.json()['defaults']['keep_versions'], custom.json()['effective']['keep_versions']) == ('custom', 1, 2)
  project_preview = await client.post('/api/v1/projects/alpha/retention/preview', json={'mode': 'default'}, headers=bearer(owner_key))
  assert [item['version'] for item in project_preview.json()['releases']] == ['1.0', '2.0']

  old_file = await db.scalar(sa.select(DistributionFile).where(DistributionFile.filename == 'alpha-1.0-py3-none-any.whl'))
  assert old_file is not None
  old_key = old_file.storage_key
  ran = (await client.post('/api/v1/retention/run', headers=bearer(admin_key))).json()

  assert [(item['project'], item['version'], item['reasons']) for item in ran['releases']] == [('alpha', '1.0', ['superseded'])]
  assert not storage.exists(old_key)
  assert sorted(await file_urls(client, 'alpha')) == ['alpha-2.0-py3-none-any.whl', 'alpha-3.0-py3-none-any.whl']
  assert len(await file_urls(client, 'beta')) == 2
  event = await db.scalar(sa.select(AuditEvent).where(AuditEvent.action == 'retention.run_all'))
  assert event is not None
  assert event.details['releases'] == ['alpha 1.0']


async def test_retention_unused_and_cli(
  *,
  app: fastapi.FastAPI,
  client: httpx2.AsyncClient,
  db: AsyncSession,
  settings: Settings,
  owner_key: str,
  monkeypatch: pytest.MonkeyPatch,
  capsys: pytest.CaptureFixture[str],
) -> None:
  await publish(client, owner_key, 'gamma', '1.0', '2.0')
  await age_releases(db, 'gamma', {'1.0': 100, '2.0': 100})
  await client.get((await file_urls(client, 'gamma'))['gamma-2.0-py3-none-any.whl'])
  await flush(app)
  await client.put('/api/v1/projects/gamma/retention', json={'mode': 'custom', 'rules': {'unused_days': 30}}, headers=bearer(owner_key))
  monkeypatch.setattr('backend.settings.get_settings', lambda: settings)

  assert await cli._retention_async(None, dry_run=True) == 0
  assert 'would delete gamma 1.0' in capsys.readouterr().out
  assert len(await file_urls(client, 'gamma')) == 2
  assert await cli._retention_async(['gamma'], dry_run=False) == 0

  assert 'deleted gamma 1.0 (1 files' in capsys.readouterr().out
  assert sorted(await file_urls(client, 'gamma')) == ['gamma-2.0-py3-none-any.whl']  # downloaded recently: kept
  assert await db.scalar(sa.select(AuditEvent.actor_type).where(AuditEvent.action == 'retention.apply')) == 'system'
  assert await cli._retention_async(['nope'], dry_run=False) == 1


# --- cache eviction (D5) ---------------------------------------------------------------------------------------------


def cached(name: str, size: int, last_used_days: int, *, pinned: bool = False, project: str = 'p') -> eviction.CachedFile:
  return eviction.CachedFile(uuid.uuid4(), project, name, 'a' * 64, size, NOW - dt.timedelta(days=500), NOW - dt.timedelta(days=last_used_days), pinned)


def test_eviction_plan() -> None:
  files = [
    cached('a', 3 * eviction.MB, 40),
    cached('b', 2 * eviction.MB, 10),
    cached('c', 1 * eviction.MB, 5),
    cached('pinned', 4 * eviction.MB, 400, pinned=True),
  ]

  by_size = eviction.plan(files, eviction.EvictionRules(max_size_mb=6), NOW)
  by_age = eviction.plan(files, eviction.EvictionRules(unused_days=30), NOW)
  both = eviction.plan(files, eviction.EvictionRules(max_size_mb=5, unused_days=30), NOW)

  assert [(item.filename, reasons) for item, reasons in by_size] == [('a', ['size']), ('b', ['size'])]  # pinned counts, is kept
  assert [(item.filename, reasons) for item, reasons in by_age] == [('a', ['unused'])]
  assert [(item.filename, reasons) for item, reasons in both] == [('a', ['unused']), ('b', ['size'])]
  assert eviction.plan(files, eviction.EvictionRules(), NOW) == []


async def test_page_requests_are_recorded(*, app: fastapi.FastAPI, client: httpx2.AsyncClient, admin_key: str) -> None:
  before = utcnow()
  await file_urls(client, 'requests')  # first request: the page is fetched from upstream
  await flush(app)
  overview = (await client.get('/api/v1/cache', headers=bearer(admin_key))).json()
  first = {item['name']: item['last_requested_at'] for item in overview['projects']}['requests']
  assert first is not None
  assert dt.datetime.fromisoformat(first) >= before

  await file_urls(client, 'requests')  # served from the stored page
  await flush(app)
  overview = (await client.get('/api/v1/cache', headers=bearer(admin_key))).json()
  assert {item['name']: item['last_requested_at'] for item in overview['projects']}['requests'] > first


async def test_cache_administration(
  *, app: fastapi.FastAPI, client: httpx2.AsyncClient, db: AsyncSession, admin_key: str, owner_key: str, upstream: FakeUpstream
) -> None:
  await fill_cache(client, app)
  storage = app.state.cache_storage
  stale = sa.or_(UpstreamFile.filename.startswith('requests-1.0'), UpstreamFile.filename.startswith('numpy'))
  await db.execute(sa.update(UpstreamFile).where(stale).values(last_download_at=utcnow() - dt.timedelta(days=60)))
  await db.commit()

  assert (await client.get('/api/v1/cache', headers=bearer(owner_key))).status_code == 403
  overview = (await client.get('/api/v1/cache', headers=bearer(admin_key))).json()
  assert (overview['files'], overview['bytes']) == (3, 6000)
  assert [(item['name'], item['files'], item['bytes']) for item in overview['projects']] == [('numpy', 1, 3000), ('requests', 2, 3000)]

  assert (await client.put('/api/v1/settings/cache-eviction', json={'unused_days': 30}, headers=bearer(admin_key))).status_code == 200
  assert (await client.put('/api/v1/cache/projects/numpy/pin', json={'pinned': True}, headers=bearer(admin_key))).json() == {'pinned': True}
  tried = (await client.post('/api/v1/cache/eviction/preview', json={'unused_days': 30}, headers=bearer(admin_key))).json()
  assert [item['filename'] for item in tried['files']] == ['requests-1.0-py3-none-any.whl']  # numpy is as old, but pinned
  ran = (await client.post('/api/v1/cache/eviction/run', headers=bearer(admin_key))).json()

  assert ([item['filename'] for item in ran['files']], ran['bytes']) == (['requests-1.0-py3-none-any.whl'], 1000)
  sha = hashlib.sha256(b'r' * 1000).hexdigest()
  assert not storage.exists(f'{sha[:2]}/{sha}/requests-1.0-py3-none-any.whl')
  url = (await file_urls(client, 'requests'))['requests-1.0-py3-none-any.whl']
  assert (await client.get(url)).content == b'r' * 1000  # fetched again
  assert len(upstream.file_requests('requests-1.0-py3-none-any.whl')) == 2

  purged = await client.delete('/api/v1/cache/projects/numpy', headers=bearer(admin_key))
  assert purged.json() == {'files': 1}
  assert (await client.delete('/api/v1/cache/projects/unknown', headers=bearer(admin_key))).status_code == 404
  await file_urls(client, 'numpy')
  assert len(upstream.page_requests('numpy')) == 2  # page refetched after the purge


async def test_cache_evict_cli(
  *,
  app: fastapi.FastAPI,
  client: httpx2.AsyncClient,
  db: AsyncSession,
  settings: Settings,
  monkeypatch: pytest.MonkeyPatch,
  capsys: pytest.CaptureFixture[str],
) -> None:
  await fill_cache(client, app)
  await eviction.store_rules(db, eviction.EvictionRules(unused_days=30))
  await db.execute(sa.update(UpstreamFile).values(last_download_at=utcnow() - dt.timedelta(days=60)))
  await db.commit()
  monkeypatch.setattr('backend.settings.get_settings', lambda: settings)

  assert await cli._cache_evict_async(dry_run=True) == 0
  assert '3 files (6000 bytes) would be evicted' in capsys.readouterr().out
  assert await cli._cache_evict_async(dry_run=False) == 0

  assert '3 files (6000 bytes) evicted' in capsys.readouterr().out
  # only requested files have a row (D74): evicted files lose theirs
  assert await db.scalar(sa.select(sa.func.count()).select_from(UpstreamFile)) == 0
  assert not any(path.is_file() for path in settings.storage.cache_path.rglob('*.whl'))


# --- audit log and prune ---------------------------------------------------------------------------------------------


async def test_audit_log_api(client: httpx2.AsyncClient, admin_key: str, owner_key: str) -> None:
  await client.put('/api/v1/settings/retention', json={'max_age_days': 10}, headers=bearer(admin_key))
  await client.put('/api/v1/settings/retention', json={'max_age_days': 10}, headers=bearer(owner_key))  # refused, audited

  assert (await client.get('/api/v1/audit', headers=bearer(owner_key))).status_code == 403
  page = (await client.get('/api/v1/audit?action=retention.&limit=1', headers=bearer(admin_key))).json()
  failures = (await client.get('/api/v1/audit?success=false&actor=OWNER', headers=bearer(admin_key))).json()

  assert (page['total'], len(page['items'])) == (2, 1)
  assert page['items'][0]['actor_label'] == 'owner@example.org'  # newest first
  assert [item['action'] for item in failures['items']] == ['retention.put_defaults']
  assert (await client.get('/api/v1/audit?limit=0', headers=bearer(admin_key))).status_code == 422


async def test_prune(
  *,
  client: httpx2.AsyncClient,
  db: AsyncSession,
  settings: Settings,
  monkeypatch: pytest.MonkeyPatch,
  capsys: pytest.CaptureFixture[str],
) -> None:
  user = await make_user(db, 'someone@example.org')
  long_ago = utcnow() - dt.timedelta(days=1000)
  db.add(AuditEvent(at=long_ago, actor_type='system', action='old.event', success=True, details={}))
  db.add(DownloadDaily(day=long_ago.date(), source='local', project='x', filename='x-1.0.tar.gz', downloads=1))
  db.add(UserSession(user_id=user.id, token_hash='0' * 64, expires_at=long_ago, state=SessionState.ACTIVE, auth_method=AuthMethod.PASSWORD, csrf_token='x'))  # noqa: S106
  await db.commit()
  await file_urls(client, 'requests')
  await file_urls(client, 'numpy')
  await db.execute(sa.update(UpstreamProject).values(last_requested_at=long_ago, fetched_at=long_ago))
  await db.execute(sa.update(UpstreamProject).where(UpstreamProject.normalized_name == 'numpy').values(pinned=True))
  await db.commit()
  monkeypatch.setattr('backend.settings.get_settings', lambda: settings)

  assert await cli._prune_async() == 0

  out = capsys.readouterr().out
  assert 'download_statistics: 1' in out
  assert 'upstream_project: 1' in out
  assert 'sessions: 1' in out
  assert await db.scalar(sa.select(sa.func.count()).select_from(AuditEvent).where(AuditEvent.action == 'old.event')) == 0
  assert await db.scalar(sa.select(UpstreamProject.normalized_name)) == 'numpy'  # pinned: kept


async def test_prune_deletes_documents_of_files_never_downloaded(
  *, client: httpx2.AsyncClient, db: AsyncSession, settings: Settings, monkeypatch: pytest.MonkeyPatch, upstream: FakeUpstream
) -> None:
  upstream.add('demo', FakeFile('demo-1.0-py3-none-any.whl', b'wheel', OLD, metadata=b'Metadata-Version: 2.1\nName: demo\nVersion: 1.0\n'))
  url = (await file_urls(client, 'demo'))['demo-1.0-py3-none-any.whl']
  assert (await client.get(f'{url}.metadata')).status_code == 200
  stored = settings.storage.cache_path / f'{url.removeprefix("/files/cache/demo/")}.metadata'
  assert stored.is_file()
  await db.execute(sa.update(UpstreamProject).values(last_requested_at=None, fetched_at=utcnow() - dt.timedelta(days=1000)))
  await db.commit()
  monkeypatch.setattr('backend.settings.get_settings', lambda: settings)

  assert await cli._prune_async() == 0

  assert not stored.exists()


async def test_file_uploaded_again_during_its_deletion_is_kept(client: httpx2.AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> None:
  token = await make_key(db, await make_user(db, 'owner@example.org', BuiltinRole.ADMIN))
  dist = wheel('demo', '1.0')
  assert (await upload(client, token, dist)).status_code == 200
  delete_unreferenced = stored_files.delete_unreferenced

  async def upload_first(*args: Any) -> None:  # the rows are gone, the stored files not yet
    assert (await upload(client, token, dist)).status_code == 200
    await delete_unreferenced(*args)

  monkeypatch.setattr(stored_files, 'delete_unreferenced', upload_first)

  assert (await client.delete('/api/v1/projects/demo/releases/1.0', headers=bearer(token))).status_code == 204

  listed = (await client.get('/simple/demo/', headers={'Accept': 'application/vnd.pypi.simple.v1+json'})).json()['files'][0]
  assert (await client.get(listed['url'])).content == dist[1]
  assert (await client.get(f'{listed["url"]}.metadata')).status_code == 200


async def test_deletion_waits_for_an_upload_of_the_same_file(app: fastapi.FastAPI, db: AsyncSession, tmp_path: pathlib.Path) -> None:
  storage = FileSystemStorage(tmp_path / 'store')
  key = f'aa/{"a" * 64}/demo-1.0-py3-none-any.whl'
  storage.write_bytes(key, b'x')
  await stored_files.lock_file(db, 'a' * 64)  # an upload that has not committed yet

  async with app.state.database.session() as other:
    deletion = asyncio.create_task(stored_files.delete_unreferenced(other, storage, [key]))
    await asyncio.sleep(0.3)
    assert storage.exists(key)
    await db.commit()
    await deletion

  assert not storage.exists(key)


# --- proxy-served files (D18) ----------------------------------------------------------------------------------------


async def test_proxy_served_files(app: fastapi.FastAPI, client: httpx2.AsyncClient, settings: Settings, owner_key: str) -> None:
  await publish(client, owner_key, 'mine', '1.0')
  local = (await file_urls(client, 'mine'))['mine-1.0-py3-none-any.whl']
  upstream_url = (await file_urls(client, 'requests'))['requests-1.0-py3-none-any.whl']
  app.state.settings = settings.model_copy(update={'server': ServerSettings(public_files_url='/files-direct/')})

  redirected = await client.get(local)
  first = await client.get(upstream_url)  # not cached yet: streamed
  second = await client.get(upstream_url)
  metadata = await client.get(local + '.metadata')

  assert (redirected.status_code, redirected.headers['location']) == (302, '/files-direct/local' + local.removeprefix('/files/local'))
  assert (first.status_code, first.content) == (200, b'r' * 1000)
  assert (second.status_code, second.headers['location']) == (302, '/files-direct/cache' + upstream_url.removeprefix('/files/cache/requests'))
  assert metadata.status_code == 302
  await flush(app)
  assert await app.state.downloads.flush() is None
  app.state.settings = settings.model_copy(
    update={'server': ServerSettings(public_files_url='https://cdn.example.org/p'), 'index': IndexSettings(read_mode=ReadMode.AUTHENTICATED)}
  )
  assert (await client.get(local, headers=bearer(owner_key))).status_code == 200  # authenticated mode: the app serves


def test_public_files_url_is_checked() -> None:
  with pytest.raises(ValueError, match='absolute path'):
    ServerSettings(public_files_url='files')
  with pytest.raises(ValueError, match='query'):
    ServerSettings(public_files_url='/files?x')
  assert ServerSettings(public_files_url='https://cdn.example.org/p/').public_files_url == 'https://cdn.example.org/p'


async def test_flush_writes_rows_in_a_fixed_order(db: AsyncSession) -> None:
  """Workers buffer the same rows in different orders; written unsorted, concurrent flushes deadlocked on PostgreSQL."""
  written: list[tuple[str, object]] = []

  class Session:
    def get_bind(self) -> object:
      return db.get_bind()

    async def execute(self, statement: sa.Executable) -> None:
      assert isinstance(statement, sa.Insert | sa.Update)
      assert isinstance(statement.table, sa.Table)
      params = statement.compile().params
      key = params.get('filename') or params.get('normalized_name_1') or params.get('id_1') or params.get('day')
      written.append((statement.table.name, key))

  counter = DownloadCounter(None)  # ty: ignore[invalid-argument-type]
  first, second = uuid.UUID(int=1), uuid.UUID(int=2)
  for name in ('zz', 'aa', 'mm'):
    counter.record('cache', name, f'{name}-1.0-py3-none-any.whl')
    counter.page_requested(name)
  counter.record('local', 'pp', 'pp-1.0.tar.gz', local_file_id=second)
  counter.record('local', 'pp', 'pp-1.0.tar.gz', local_file_id=first)
  counter.cache_hit()
  session = Session()
  await downloads._write(session, counter._counts, counter._traffic, counter._latest)  # ty: ignore[invalid-argument-type]
  await downloads._write_requests(session, counter._pages)  # ty: ignore[invalid-argument-type]
  assert [table for table, _ in written] == ['download_daily'] * 4 + ['cache_traffic_daily'] + ['distribution_file'] * 2 + ['upstream_project'] * 3
  assert [key for _, key in written[:4]] == ['aa-1.0-py3-none-any.whl', 'mm-1.0-py3-none-any.whl', 'zz-1.0-py3-none-any.whl', 'pp-1.0.tar.gz']
  assert [key for _, key in written[5:7]] == [first, second]
  assert [key for _, key in written[7:]] == ['aa', 'mm', 'zz']
