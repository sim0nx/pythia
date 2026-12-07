"""`pythia import` (folder of distributions, disk dates) and bulk project role grants (CLI and API)."""

import asyncio
import datetime as dt
import os
import pathlib
from collections.abc import Callable, Coroutine
from typing import Any

import httpx2
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.permissions import BuiltinRole, ProjectRole
from backend.cli import main
from backend.db.engine import Database
from backend.db.models import AuditEvent, DistributionFile, Group, Project, ProjectMember, Release
from backend.services import imports
from backend.settings import Settings
from backend.upstream.client import UpstreamClient
from tests.conftest import make_service_account, make_user, migrate
from tests.dists import core_metadata, sdist, wheel
from tests.fake_upstream import FakeFile, FakeUpstream
from tests.test_auth import csrf, logged_in

OLD = dt.datetime(2021, 3, 4, 5, 6, tzinfo=dt.UTC)


@pytest.fixture
def cli(settings: Settings, upstream: FakeUpstream, monkeypatch: pytest.MonkeyPatch) -> Settings:
  """CLI commands run against the test settings (migrated database) and the fake upstream."""
  migrate(settings.database.url)
  monkeypatch.setattr('backend.settings.get_settings', lambda: settings)
  monkeypatch.setattr('backend.upstream.client.UpstreamClient', lambda secretbox: UpstreamClient(secretbox, transport=httpx2.MockTransport(upstream.handle)))
  return settings


def run[T](settings: Settings, work: Callable[[AsyncSession], Coroutine[Any, Any, T]]) -> T:
  async def go() -> T:
    database = Database(settings.database.url)
    try:
      async with database.session() as session:
        result = await work(session)
        await session.commit()
        return result
    finally:
      await database.dispose()

  return asyncio.run(go())


def put(folder: pathlib.Path, dist: tuple[str, bytes], date: dt.datetime = OLD) -> pathlib.Path:
  path = folder / dist[0]
  path.parent.mkdir(parents=True, exist_ok=True)
  path.write_bytes(dist[1])
  os.utime(path, (date.timestamp(), date.timestamp()))
  return path


async def _files(session: AsyncSession) -> dict[str, dt.datetime]:
  return {row.filename: row.uploaded_at for row in (await session.scalars(sa.select(DistributionFile))).all()}


def test_import_uploads_valid_files_with_their_disk_date(cli: Settings, tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]) -> None:
  folder = tmp_path / 'old-index'
  put(folder, wheel('demo', '1.0'))
  put(folder / 'demo', sdist('demo', '1.0'), OLD + dt.timedelta(days=1))
  put(folder / 'other', wheel('other', '2.0'), OLD + dt.timedelta(days=30))
  put(folder, wheel('broken', '1.0', metadata=core_metadata('broken', '1.0', extra='License-File: LICENSE\n', metadata_version='2.1')))
  put(folder, ('notes.txt', b'not a distribution'))
  put(folder, ('.hidden.whl', b'skipped'))

  assert main(['import', str(folder)]) == 3  # some files were rejected
  out = capsys.readouterr().out

  assert 'imported demo-1.0-py3-none-any.whl (2021-03-04 05:06)' in out
  assert 'rejected broken-1.0-py3-none-any.whl: Invalid distribution' in out
  assert 'rejected notes.txt: Invalid distribution: Invalid file extension' in out
  assert '.hidden' not in out
  assert '3 imported, 0 present, 2 rejected' in out

  async def check(session: AsyncSession) -> None:
    assert await _files(session) == {
      'demo-1.0-py3-none-any.whl': OLD,
      'demo-1.0.tar.gz': OLD + dt.timedelta(days=1),
      'other-2.0-py3-none-any.whl': OLD + dt.timedelta(days=30),
    }
    demo = await session.scalar(sa.select(Project).where(Project.normalized_name == 'demo'))
    assert demo is not None
    assert demo.created_at == OLD
    release = await session.scalar(sa.select(Release).where(Release.project_id == demo.id))
    assert release is not None
    assert release.created_at == OLD
    assert await session.scalar(sa.select(sa.func.count()).select_from(ProjectMember)) == 0  # members come from `projects grant`
    event = await session.scalar(sa.select(AuditEvent).where(AuditEvent.action == 'projects.import'))
    assert event is not None
    assert event.details is not None
    assert event.details['imported'] == 3

  run(cli, check)
  assert (cli.storage.local_path).is_dir()


def test_import_again_only_corrects_dates(cli: Settings, tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]) -> None:
  folder = tmp_path / 'old-index'
  path = put(folder, wheel('demo', '1.0'), OLD + dt.timedelta(days=10))
  assert main(['import', str(folder)]) == 0

  os.utime(path, (OLD.timestamp(), OLD.timestamp()))  # older copy found: the date moves back, never forward
  assert main(['import', str(folder)]) == 0
  assert 'present demo-1.0-py3-none-any.whl (2021-03-04 05:06)' in capsys.readouterr().out
  put(folder, wheel('demo', '1.0'), OLD + dt.timedelta(days=99))
  assert main(['import', str(folder)]) == 0
  assert run(cli, _files) == {'demo-1.0-py3-none-any.whl': OLD}

  put(folder, wheel('demo', '1.0', tag='py3-none-any', metadata=core_metadata('demo', '1.0', extra='Keywords: changed\n')))
  assert main(['import', str(folder)]) == 3
  assert 'rejected demo-1.0-py3-none-any.whl: File already exists: demo-1.0-py3-none-any.whl exists with different content' in capsys.readouterr().out


def test_import_rejects_names_taken_upstream_unless_claimed(
  cli: Settings, upstream: FakeUpstream, tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
  upstream.add('requests', FakeFile('requests-1.0-py3-none-any.whl', b'x'))
  folder = tmp_path / 'old-index'
  put(folder, wheel('requests', '0.1'))

  assert main(['import', str(folder)]) == 3
  assert 'rejected requests-0.1-py3-none-any.whl: Name exists upstream' in capsys.readouterr().out
  assert run(cli, _files) == {}

  assert main(['import', '--claim', str(folder)]) == 0
  assert run(cli, _files) == {'requests-0.1-py3-none-any.whl': OLD}


def test_import_dry_run_changes_nothing(cli: Settings, tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]) -> None:
  folder = tmp_path / 'old-index'
  put(folder, wheel('demo', '1.0'))

  assert main(['import', '--dry-run', str(folder)]) == 0
  assert '1 imported, 0 present, 0 rejected (dry run: nothing changed)' in capsys.readouterr().out
  assert run(cli, _files) == {}
  assert not cli.storage.local_path.exists() or not any(cli.storage.local_path.rglob('*.whl'))
  assert main(['import', str(tmp_path / 'missing')]) == 1


def test_disk_date_is_the_earlier_of_birth_and_modification(tmp_path: pathlib.Path) -> None:
  path = put(tmp_path, ('file.whl', b'x'))
  assert imports.disk_date(path) == OLD  # modification time older than the copy's birth time
  os.utime(path)
  assert imports.disk_date(path) > OLD


async def _project(session: AsyncSession, name: str, *members: tuple[ProjectRole, dict[str, Any]]) -> Project:
  project = Project(name=name, normalized_name=name)
  session.add(project)
  await session.flush()
  for role, subject in members:
    session.add(ProjectMember(project_id=project.id, role=role, **subject))
  await session.flush()
  return project


def test_projects_grant(cli: Settings, capsys: pytest.CaptureFixture[str]) -> None:
  async def seed(session: AsyncSession) -> None:
    alice = await make_user(session, 'alice@example.org')
    group = Group(name='team', description='')
    session.add(group)
    await session.flush()
    await _project(session, 'one')
    await _project(session, 'two', (ProjectRole.MAINTAINER, {'group_id': group.id}))
    await _project(session, 'three', (ProjectRole.OWNER, {'group_id': group.id}), (ProjectRole.OWNER, {'user_id': alice.id}))
    await _project(session, 'four', (ProjectRole.OWNER, {'group_id': group.id}))
    await make_service_account(session, 'ci')

  run(cli, seed)

  assert main(['projects', 'grant', '--group', 'team', '--role', 'owner', '--all', '--dry-run']) == 0
  assert '1 added, 1 changed, 2 unchanged, 0 refused (dry run: nothing changed)' in capsys.readouterr().out
  assert main(['projects', 'grant', '--group', 'team', '--role', 'owner', '--all']) == 0
  assert '1 added, 1 changed, 2 unchanged, 0 refused' in capsys.readouterr().out

  # demoting: the last owner (a user or group) is kept
  assert main(['projects', 'grant', '--group', 'team', '--role', 'maintainer', 'three', 'four']) == 0
  out = capsys.readouterr().out
  assert 'changed three' in out
  assert 'refused four (last owner, not demoted)' in out

  assert main(['projects', 'grant', '--user', 'alice@example.org', '--role', 'maintainer', 'one']) == 0
  assert main(['projects', 'grant', '--service-account', 'ci', '--role', 'maintainer', 'one']) == 0
  assert main(['projects', 'grant', '--user', 'nobody@example.org', '--role', 'owner', '--all']) == 1
  assert main(['projects', 'grant', '--group', 'team', '--role', 'owner', 'missing']) == 1
  assert main(['projects', 'grant', '--group', 'team', '--role', 'owner']) == 2
  assert main(['projects', 'grant', '--group', 'team', '--role', 'owner', '--all', 'one']) == 2

  async def roles(session: AsyncSession) -> dict[str, list[str]]:
    query = sa.select(Project.name, ProjectMember.role).join(ProjectMember, ProjectMember.project_id == Project.id)
    result: dict[str, list[str]] = {}
    for name, role in (await session.execute(query)).all():
      result.setdefault(name, []).append(role.value)
    return {name: sorted(values) for name, values in result.items()}

  assert run(cli, roles) == {'one': ['maintainer', 'maintainer', 'owner'], 'two': ['owner'], 'three': ['maintainer', 'owner'], 'four': ['owner']}


@pytest.mark.anyio
async def test_bulk_grant_api(client: httpx2.AsyncClient, db: AsyncSession) -> None:
  await make_user(db, 'root@example.org', BuiltinRole.ADMIN)
  user = await make_user(db, 'user@example.org', BuiltinRole.PUBLISHER)
  group = Group(name='team', description='')
  db.add(group)
  await db.flush()
  await _project(db, 'one')
  await _project(db, 'two', (ProjectRole.OWNER, {'group_id': group.id}))
  await db.commit()

  body = {'role': 'owner', 'user_id': str(user.id), 'all_projects': True}
  token = (await logged_in(client, 'user@example.org'))['csrf_token']
  assert (await client.post('/api/v1/projects/-/grant', json=body, headers=csrf(token))).status_code == 403
  token = (await logged_in(client, 'root@example.org'))['csrf_token']
  granted = await client.post('/api/v1/projects/-/grant', json=body, headers=csrf(token))
  assert granted.status_code == 200, granted.text
  assert granted.json() == [{'project': 'one', 'outcome': 'added'}, {'project': 'two', 'outcome': 'added'}]

  demote = {'role': 'maintainer', 'group_id': str(group.id), 'projects': ['two']}
  changed = await client.post('/api/v1/projects/-/grant', json=demote, headers=csrf(token))
  assert changed.json() == [{'project': 'two', 'outcome': 'changed'}]  # the user is an owner now

  assert (await client.post('/api/v1/projects/-/grant', json={'role': 'owner', 'group_id': str(group.id)}, headers=csrf(token))).status_code == 422
  missing = {'role': 'owner', 'group_id': str(group.id), 'projects': ['nope']}
  assert (await client.post('/api/v1/projects/-/grant', json=missing, headers=csrf(token))).status_code == 404
  event = await db.scalar(sa.select(AuditEvent).where(AuditEvent.action == 'projects.grant_role').order_by(AuditEvent.at.desc()).limit(1))
  assert event is not None
