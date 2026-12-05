"""Cache analysis (D77-D81): license grouping, the `pythia cache analyse` job and the usage report of the cache page."""

import datetime as dt
import pathlib

import fastapi
import httpx2
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend import cli
from backend.auth.permissions import BuiltinRole
from backend.db.base import utcnow
from backend.db.models import UpstreamFile, UpstreamProject
from backend.services import cache_analysis
from backend.settings import DatabaseSettings, Settings, StorageSettings
from backend.upstream import licenses, osv
from tests.conftest import make_key, make_user, migrate
from tests.dists import bearer, core_metadata, wheel
from tests.fake_upstream import FakeFile, FakeUpstream
from tests.test_operations import file_urls, flush

pytestmark = pytest.mark.anyio

OLD = dt.datetime(2020, 1, 1, tzinfo=dt.UTC)
MIT = 'Classifier: License :: OSI Approved :: MIT License\n'


@pytest.mark.parametrize(
  ('expression', 'declared', 'classifiers', 'expected'),
  [
    ('Apache-2.0 OR MIT', 'whatever', ['License :: OSI Approved :: MIT License'], 'Apache-2.0 OR MIT'),
    (None, 'MIT', ['License :: OSI Approved :: BSD License'], 'BSD'),
    (None, None, ['License :: OSI Approved :: MIT License', 'License :: OSI Approved :: Apache Software License'], 'Apache-2.0 OR MIT'),
    (None, 'MIT License', [], 'MIT License'),
    (None, 'Copyright (c) 2024 Someone\n\nPermission is hereby granted...', [], licenses.UNKNOWN),
    (None, 'UNKNOWN', [], licenses.UNKNOWN),
    (None, None, ['License :: Other/Proprietary License'], licenses.UNKNOWN),
    ('  ', None, [], licenses.UNKNOWN),
  ],
)
def test_license_group(expression: str | None, declared: str | None, classifiers: list[str], expected: str) -> None:
  assert licenses.group(expression, declared, classifiers) == expected


def test_facts_from_core_metadata() -> None:
  text = core_metadata(
    'alpha',
    '1.0',
    extra=MIT + 'Requires-Dist: Beta>=1\nRequires-Dist: gamma; extra == "fast"\nRequires-Dist: beta[x]; python_version < "3.14"\nRequires-Dist: not valid !!\n',
  )
  found = cache_analysis.facts(text.encode())
  assert found.license == 'MIT'
  assert found.summary == 'The alpha project'
  assert found.requires == [
    {'name': 'beta', 'optional': False, 'requirement': 'Beta>=1'},
    {'name': 'gamma', 'optional': True, 'requirement': 'gamma; extra == "fast"'},
    {'name': 'beta', 'optional': False, 'requirement': 'beta[x]; python_version < "3.14"'},
  ]
  assert found.license_raw == {'expression': None, 'license': None, 'classifiers': ['License :: OSI Approved :: MIT License']}


@pytest.fixture
async def admin_key(db: AsyncSession) -> str:
  return await make_key(db, await make_user(db, 'root@example.org', BuiltinRole.ADMIN))


@pytest.fixture(autouse=True)
def projects(upstream: FakeUpstream) -> FakeUpstream:
  def dist(name: str, version: str, extra: str = '', **options: object) -> FakeFile:
    filename, content = wheel(name, version, metadata=core_metadata(name, version, extra=extra))
    return FakeFile(filename, content, OLD, **options)  # ty: ignore[invalid-argument-type]

  upstream.add(
    'alpha',
    dist('alpha', '1.0', MIT + 'Requires-Dist: beta\n', yanked='broken'),
    dist('alpha', '2.0', MIT + 'Requires-Dist: beta\n'),
  )
  upstream.add('beta', dist('beta', '1.0', 'License-Expression: Apache-2.0\n'))
  upstream.add('gamma', dist('gamma', '1.0', metadata=core_metadata('gamma', '1.0', extra='License: Zlib\n').encode()))
  return upstream


async def download(client: httpx2.AsyncClient, project: str, filename: str, times: int = 1) -> None:
  url = (await file_urls(client, project))[filename]
  for _ in range(times):
    assert (await client.get(url)).status_code == 200


async def analyse(app: fastapi.FastAPI, db: AsyncSession) -> cache_analysis.AnalysisResult:
  return await cache_analysis.analyse(db, app.state.cache_storage, utcnow())


async def test_analysis_and_report(app: fastapi.FastAPI, client: httpx2.AsyncClient, db: AsyncSession, admin_key: str) -> None:
  await download(client, 'alpha', 'alpha-1.0-py3-none-any.whl', times=3)
  await download(client, 'beta', 'beta-1.0-py3-none-any.whl')
  metadata_only = (await file_urls(client, 'gamma'))['gamma-1.0-py3-none-any.whl'] + '.metadata'
  assert (await client.get(metadata_only)).status_code == 200  # resolved, never downloaded: not "in use"
  await flush(app)
  await osv.replace_all(
    db,
    iter(
      [
        parsed
        for parsed in (
          osv.parse_advisory({'id': 'GHSA-old', 'summary': 'bad', 'affected': [{'package': {'ecosystem': 'PyPI', 'name': 'alpha'}, 'versions': ['1.0']}]}),
          osv.parse_advisory({'id': 'GHSA-new', 'affected': [{'package': {'ecosystem': 'PyPI', 'name': 'alpha'}, 'versions': ['2.0']}]}),
        )
        if parsed is not None
      ]
    ),
  )
  await db.commit()

  before = (await client.get('/api/v1/cache', headers=bearer(admin_key))).json()
  alpha = {item['name']: item for item in before['projects']}['alpha']
  assert (alpha['pending'], alpha['licenses']) == (1, [])

  result = await analyse(app, db)
  assert result.analysed == 2  # the two downloaded wheels; gamma was only resolved (its .metadata), it is not in use
  assert (await analyse(app, db)).analysed == 0  # once only
  again = await cache_analysis.analyse(db, app.state.cache_storage, utcnow(), again=True)
  assert (again.analysed, again.projects) == (2, 3)
  assert sorted((filename, found.license) for filename, found in again.files) == [
    ('alpha-1.0-py3-none-any.whl', 'MIT'),
    ('beta-1.0-py3-none-any.whl', 'Apache-2.0'),
  ]

  overview = {item['name']: item for item in (await client.get('/api/v1/cache', headers=bearer(admin_key))).json()['projects']}
  alpha, beta = overview['alpha'], overview['beta']
  assert alpha['versions'] == ['1.0']
  assert (alpha['licenses'], alpha['pending'], alpha['requests'], alpha['yanked']) == (['MIT'], 0, 3, 1)
  assert (alpha['latest_version'], alpha['outdated'], alpha['status']) == ('2.0', True, 'active')
  assert (alpha['advisories'], alpha['malicious']) == (1, False)
  assert (beta['licenses'], beta['outdated'], beta['advisories']) == (['Apache-2.0'], False, 0)
  assert (overview['gamma']['versions'], overview['gamma']['licenses']) == ([], [])

  report = (await client.get('/api/v1/cache/projects/Alpha', headers=bearer(admin_key))).json()
  [version] = report['versions']
  assert (version['version'], version['requests'], version['yanked'], version['licenses']) == ('1.0', 3, True, ['MIT'])
  assert version['summary'] == 'The alpha project'
  assert [item['id'] for item in version['advisories']] == ['GHSA-old']
  assert version['files'][0]['yanked_reason'] == 'broken'
  assert report['dependencies'] == [{'name': 'beta', 'optional': False, 'cached': True}]
  beta_report = (await client.get('/api/v1/cache/projects/beta', headers=bearer(admin_key))).json()
  assert beta_report['dependents'] == [{'name': 'alpha', 'optional': False, 'cached': True}]
  assert (await client.get('/api/v1/cache/projects/nothing', headers=bearer(admin_key))).status_code == 404


async def test_each_file_is_analysed_once(app: fastapi.FastAPI, client: httpx2.AsyncClient, db: AsyncSession) -> None:
  """Files never downloaded (also rows left by older versions, which listed every file of a page) are never looked
  at; a cached file whose data is gone is marked as analysed all the same."""
  await download(client, 'beta', 'beta-1.0-py3-none-any.whl')
  await file_urls(client, 'alpha')
  row = await db.scalar(sa.select(UpstreamFile))
  assert row is not None
  project_id = row.project_id
  db.add(UpstreamFile(project_id=project_id, filename='legacy-1.0.tar.gz', sha256='f' * 64, url='https://example.org/x'))
  await db.commit()
  sha = row.sha256
  app.state.cache_storage.path(f'{sha[:2]}/{sha}/{row.filename}').unlink()  # removed by hand
  first = await analyse(app, db)
  assert [(filename, found.license) for filename, found in first.files] == [('beta-1.0-py3-none-any.whl', licenses.UNKNOWN)]
  assert (await analyse(app, db)).analysed == 0
  assert (await analyse(app, db)).analysed == 0


async def test_projects_stored_before_the_status_columns_are_completed(app: fastapi.FastAPI, client: httpx2.AsyncClient, db: AsyncSession) -> None:
  await file_urls(client, 'alpha')
  await db.execute(sa.update(UpstreamProject).values(status=None, latest_version=None))
  await db.commit()
  assert (await analyse(app, db)).projects == 1
  db.expire_all()
  row = await db.scalar(sa.select(UpstreamProject))
  assert row is not None
  assert (row.status, row.latest_version) == ('active', '2.0')


def test_cli(db_url: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: pathlib.Path) -> None:
  migrate(db_url)
  monkeypatch.setattr('backend.settings.get_settings', lambda: Settings(database=DatabaseSettings(url=db_url), storage=StorageSettings(path=tmp_path)))
  assert cli.main(['cache', 'analyse']) == 0
  assert capsys.readouterr().out == '0 files analysed, 0 projects completed\n'
  assert cli.main(['cache', 'analyse', '--again', '--verbose']) == 0
  assert capsys.readouterr().out == '0 files analysed, 0 projects completed\n'


def stamp(name: str) -> sa.BindParameter[dt.datetime]:
  return sa.bindparam(name, type_=sa.DateTime(timezone=True))


def test_migration_drops_rows_of_files_never_downloaded(db_url: str) -> None:
  migrate(db_url, '0006')
  engine = sa.create_engine(db_url.replace('postgresql://', 'postgresql+psycopg://', 1))
  now = utcnow()
  with engine.begin() as connection:
    connection.execute(
      sa.text("INSERT INTO upstream_project (id, normalized_name, found, fetched_at, pinned) VALUES (:id, 'demo', true, :now, false)").bindparams(stamp('now')),
      {'id': 'a' * 32, 'now': now},
    )
    for index, cached in enumerate((now, None, None)):
      connection.execute(
        sa.text(
          'INSERT INTO upstream_file (id, project_id, filename, sha256, url, yanked, cached_at, analysed_at) '
          "VALUES (:id, :project, :filename, :sha, 'https://example.org/x', false, :cached, :now)"
        ).bindparams(stamp('cached'), stamp('now')),
        {'id': f'{index}' * 32, 'project': 'a' * 32, 'filename': f'demo-{index}.0.tar.gz', 'sha': f'{index}' * 64, 'cached': cached, 'now': now},
      )
  migrate(db_url)
  with engine.connect() as connection:
    rows = connection.execute(sa.text('SELECT filename, analysed_at FROM upstream_file')).all()
  engine.dispose()
  assert [(filename, analysed) for filename, analysed in rows] == [('demo-0.0.tar.gz', None)]
