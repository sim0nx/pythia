"""Project catalogue and management through the REST API: roles, yank, status, delete, members, key scopes."""

import pathlib

import fastapi
import httpx2
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.permissions import BuiltinRole, ProjectRole
from backend.db.models import Group, GroupMember, Project, ProjectMember, User
from backend.storage.filesystem import FileSystemStorage
from tests.conftest import make_key, make_service_account, make_user
from tests.dists import bearer, core_metadata, sdist, upload, wheel
from tests.test_auth import csrf, logged_in

pytestmark = pytest.mark.anyio


class Team:
  """An owner and a maintainer of project `demo` (1.0 wheel + sdist, 2.0 wheel), and an outsider."""

  def __init__(self, owner: User, owner_key: str, maintainer: User, maintainer_key: str, outsider_key: str) -> None:
    self.owner = owner
    self.owner_key = owner_key
    self.maintainer = maintainer
    self.maintainer_key = maintainer_key
    self.outsider_key = outsider_key


@pytest.fixture
async def team(client: httpx2.AsyncClient, db: AsyncSession) -> Team:
  owner = await make_user(db, 'owner@example.org', BuiltinRole.PUBLISHER)
  owner_key = await make_key(db, owner)
  readme = core_metadata('demo', '1.0', extra='Description-Content-Type: text/x-rst\n', description='Title\n=====\n\nHello *world*.\n')
  for dist in (wheel(metadata=readme), sdist(), wheel(version='2.0')):
    assert (await upload(client, owner_key, dist)).status_code == 200
  maintainer = await make_user(db, 'maint@example.org')
  project = await db.scalar(sa.select(Project))
  assert project is not None
  db.add(ProjectMember(project_id=project.id, role=ProjectRole.MAINTAINER, user_id=maintainer.id))
  await db.commit()
  outsider_key = await make_key(db, await make_user(db, 'out@example.org', BuiltinRole.PUBLISHER))
  return Team(owner, owner_key, maintainer, await make_key(db, maintainer), outsider_key)


def storage_root(app: fastapi.FastAPI) -> pathlib.Path:
  storage = app.state.storage
  assert isinstance(storage, FileSystemStorage)
  return storage.root


def stored_files(app: fastapi.FastAPI) -> list[str]:
  root = storage_root(app)
  return sorted(path.name for path in root.rglob('*') if path.is_file() and '.tmp' not in path.parts)


# --- catalogue -------------------------------------------------------------------------------------------------------


async def test_catalogue_is_readable_anonymously_in_public_mode(client: httpx2.AsyncClient, team: Team) -> None:
  listing = (await client.get('/api/v1/projects')).json()
  assert [(item['name'], item['latest_version'], item['summary']) for item in listing] == [('demo', '2.0', 'The demo project')]

  project = (await client.get('/api/v1/projects/Demo')).json()
  assert [release['version'] for release in project['releases']] == ['2.0', '1.0']
  assert project['my_actions'] == []

  release = (await client.get('/api/v1/projects/demo/releases/1.0')).json()
  assert [item['filename'] for item in release['files']] == ['demo-1.0-py3-none-any.whl', 'demo-1.0.tar.gz']
  assert '<em>world</em>' in release['readme_html']
  assert release['core_metadata']['name'] == 'demo'
  assert release['files'][0]['uploaded_by'] == 'owner@example.org'
  assert team.owner_key


async def test_my_actions_follow_the_role(client: httpx2.AsyncClient, team: Team) -> None:
  owner = (await client.get('/api/v1/projects/demo', headers=bearer(team.owner_key))).json()
  maintainer = (await client.get('/api/v1/projects/demo', headers=bearer(team.maintainer_key))).json()

  assert owner['my_actions'] == ['delete', 'members', 'status', 'upload', 'yank']
  assert maintainer['my_actions'] == ['upload', 'yank']


# --- yank, status, delete --------------------------------------------------------------------------------------------


async def test_maintainer_yanks_but_cannot_delete(client: httpx2.AsyncClient, team: Team) -> None:
  yanked = await client.put('/api/v1/projects/demo/releases/1.0/yank', json={'reason': 'bad'}, headers=bearer(team.maintainer_key))
  assert (yanked.status_code, yanked.json()['yanked'], yanked.json()['yanked_reason']) == (200, True, 'bad')
  unyanked = await client.request('DELETE', '/api/v1/projects/demo/releases/1.0/yank', headers=bearer(team.maintainer_key))
  assert (unyanked.json()['yanked'], unyanked.json()['yanked_reason']) == (False, None)

  assert (await client.delete('/api/v1/projects/demo/releases/1.0', headers=bearer(team.maintainer_key))).status_code == 403
  assert (await client.put('/api/v1/projects/demo/status', json={'status': 'archived'}, headers=bearer(team.maintainer_key))).status_code == 403
  assert (await client.put('/api/v1/projects/demo/releases/1.0/yank', json={}, headers=bearer(team.outsider_key))).status_code == 403


async def test_anonymous_cannot_manage(client: httpx2.AsyncClient, team: Team) -> None:
  assert (await client.put('/api/v1/projects/demo/releases/1.0/yank', json={})).status_code == 401
  assert team.owner_key


async def test_owner_deletes_files_releases_and_the_project(app: fastapi.FastAPI, client: httpx2.AsyncClient, team: Team, db: AsyncSession) -> None:
  headers = bearer(team.owner_key)
  assert 'demo-1.0.tar.gz' in stored_files(app)

  assert (await client.delete('/api/v1/projects/demo/files/demo-1.0.tar.gz', headers=headers)).status_code == 204
  assert 'demo-1.0.tar.gz' not in stored_files(app)
  assert (await client.delete('/api/v1/projects/demo/files/demo-1.0.tar.gz', headers=headers)).status_code == 404

  # deleting the last file of a release deletes the release
  assert (await client.delete('/api/v1/projects/demo/files/demo-1.0-py3-none-any.whl', headers=headers)).status_code == 204
  assert [release['version'] for release in (await client.get('/api/v1/projects/demo')).json()['releases']] == ['2.0']

  assert (await client.delete('/api/v1/projects/demo/releases/2.0', headers=headers)).status_code == 204
  assert stored_files(app) == []

  assert (await client.delete('/api/v1/projects/demo', headers=headers)).status_code == 204
  assert (await client.get('/simple/demo/')).status_code == 404
  assert await db.scalar(sa.select(sa.func.count()).select_from(Project)) == 0
  # the name is free again (D49): another publisher may create it
  assert (await upload(client, team.outsider_key, wheel())).status_code == 200


async def test_delete_project_removes_files_and_empty_folders(app: fastapi.FastAPI, client: httpx2.AsyncClient, team: Team) -> None:
  assert (await client.delete('/api/v1/projects/demo', headers=bearer(team.owner_key))).status_code == 204

  assert stored_files(app) == []
  assert [path for path in storage_root(app).iterdir() if path.name != '.tmp'] == []


async def test_status_change(client: httpx2.AsyncClient, team: Team) -> None:
  response = await client.put('/api/v1/projects/demo/status', json={'status': 'archived', 'reason': 'done'}, headers=bearer(team.owner_key))
  assert (response.json()['status'], response.json()['status_reason']) == ('archived', 'done')

  assert (await upload(client, team.owner_key, wheel(version='3.0'))).status_code == 400
  active = await client.put('/api/v1/projects/demo/status', json={'status': 'active', 'reason': 'ignored'}, headers=bearer(team.owner_key))
  assert active.json()['status_reason'] is None


# --- pre-registration ------------------------------------------------------------------------------------------------


async def test_pre_registration(client: httpx2.AsyncClient, db: AsyncSession) -> None:
  publisher = await make_key(db, await make_user(db, 'pub@example.org', BuiltinRole.PUBLISHER))
  plain = await make_key(db, await make_user(db, 'plain@example.org'))

  created = await client.post('/api/v1/projects', json={'name': 'Fresh.Name'}, headers=bearer(publisher))
  assert created.status_code == 201
  assert (created.json()['normalized_name'], created.json()['releases'], created.json()['my_actions'][0]) == ('fresh-name', [], 'delete')
  assert (await client.post('/api/v1/projects', json={'name': 'fresh_name'}, headers=bearer(publisher))).status_code == 409
  assert (await client.post('/api/v1/projects', json={'name': '-bad-'}, headers=bearer(publisher))).status_code == 422
  assert (await client.post('/api/v1/projects', json={'name': 'other'}, headers=bearer(plain))).status_code == 403
  assert (await client.get('/simple/fresh-name/', headers={'Accept': 'application/vnd.pypi.simple.v1+json'})).json()['files'] == []


# --- members ---------------------------------------------------------------------------------------------------------


async def test_members(client: httpx2.AsyncClient, team: Team, db: AsyncSession) -> None:
  headers = bearer(team.owner_key)
  account = await make_service_account(db, 'ci')
  group = Group(name='team')
  db.add(group)
  await db.commit()

  listed = (await client.get('/api/v1/projects/demo/members')).json()
  assert [(item['role'], item['kind'], item['label']) for item in listed] == [
    ('owner', 'user', 'owner@example.org'),
    ('maintainer', 'user', 'maint@example.org'),
  ]
  # display names for the project page: a user's full name with the address for a mail link
  assert [(item['name'], item['email']) for item in listed] == [('Owner', 'owner@example.org'), ('Maint', 'maint@example.org')]

  added = await client.post('/api/v1/projects/demo/members', json={'role': 'maintainer', 'service_account_id': str(account.id)}, headers=headers)
  assert (added.status_code, added.json()['kind'], added.json()['label']) == (201, 'service_account', 'ci')
  assert (added.json()['name'], added.json()['email']) == ('ci', None)
  group_owner = await client.post('/api/v1/projects/demo/members', json={'role': 'owner', 'group_id': str(group.id)}, headers=headers)
  assert group_owner.status_code == 201
  duplicate = await client.post('/api/v1/projects/demo/members', json={'role': 'owner', 'group_id': str(group.id)}, headers=headers)
  assert duplicate.status_code == 409
  both = await client.post('/api/v1/projects/demo/members', json={'role': 'owner', 'group_id': str(group.id), 'user_id': str(team.owner.id)}, headers=headers)
  assert both.status_code == 422
  unknown = await client.post('/api/v1/projects/demo/members', json={'role': 'owner', 'user_id': str(account.id)}, headers=headers)
  assert unknown.status_code == 404

  # maintainers cannot manage members
  maintainer_try = await client.post(
    '/api/v1/projects/demo/members', json={'role': 'owner', 'user_id': str(team.maintainer.id)}, headers=bearer(team.maintainer_key)
  )
  assert maintainer_try.status_code == 403

  owner_id = listed[0]['id']
  # the group is another owner, so the user may step down; then the group is the last owner
  assert (await client.patch(f'/api/v1/projects/demo/members/{owner_id}', json={'role': 'maintainer'}, headers=headers)).status_code == 200
  assert (await client.request('DELETE', f'/api/v1/projects/demo/members/{group_owner.json()["id"]}', headers=headers)).status_code == 403  # no longer an owner


async def test_last_owner_cannot_leave(client: httpx2.AsyncClient, team: Team, db: AsyncSession) -> None:
  headers = bearer(team.owner_key)
  owner_id = (await client.get('/api/v1/projects/demo/members')).json()[0]['id']
  account = await make_service_account(db, 'ci')
  # a service account owner does not count as the remaining owner
  added = await client.post('/api/v1/projects/demo/members', json={'role': 'owner', 'service_account_id': str(account.id)}, headers=headers)
  assert added.status_code == 201

  demote = await client.patch(f'/api/v1/projects/demo/members/{owner_id}', json={'role': 'maintainer'}, headers=headers)
  remove = await client.request('DELETE', f'/api/v1/projects/demo/members/{owner_id}', headers=headers)

  assert (demote.status_code, remove.status_code) == (409, 409)


async def test_group_owner_grants_owner_rights(client: httpx2.AsyncClient, team: Team, db: AsyncSession) -> None:
  member = await make_user(db, 'grouped@example.org')
  group = Group(name='owners')
  db.add(group)
  await db.flush()
  db.add(GroupMember(group_id=group.id, user_id=member.id))
  await db.commit()
  response = await client.post('/api/v1/projects/demo/members', json={'role': 'owner', 'group_id': str(group.id)}, headers=bearer(team.owner_key))
  assert response.status_code == 201

  key = await make_key(db, member)

  assert (await client.put('/api/v1/projects/demo/status', json={'status': 'deprecated'}, headers=bearer(key))).status_code == 200


# --- key scopes ------------------------------------------------------------------------------------------------------


async def test_key_scope_limits_management(client: httpx2.AsyncClient, team: Team, db: AsyncSession) -> None:
  scoped = await make_key(db, team.owner, projects=['something-else'])

  assert (await client.put('/api/v1/projects/demo/releases/1.0/yank', json={}, headers=bearer(scoped))).status_code == 403
  assert (await client.get('/api/v1/projects/demo', headers=bearer(scoped))).json()['my_actions'] == []


async def test_project_limited_key_drops_global_rights(client: httpx2.AsyncClient, db: AsyncSession) -> None:
  # D86: of the global rights only project.create / project.upload_any remain, bound to the key's projects
  admin = await make_user(db, 'root@example.org', BuiltinRole.ADMIN)
  scoped = await make_key(db, admin, projects=['new-pkg'])
  unlimited = await make_key(db, admin)

  for path in ('/api/v1/users', '/api/v1/roles', '/api/v1/settings/upstream', '/api/v1/audit'):
    assert (await client.get(path, headers=bearer(scoped))).status_code == 403, path
    assert (await client.get(path, headers=bearer(unlimited))).status_code == 200, path
  grant = {'role': 'owner', 'user_id': str(admin.id), 'all_projects': True}
  assert (await client.post('/api/v1/projects/-/grant', json=grant, headers=bearer(scoped))).status_code == 403

  # creating and uploading within the limit still works, outside it not
  assert (await upload(client, scoped, wheel('new-pkg', '1.0'))).status_code == 200
  assert (await upload(client, scoped, wheel('other-pkg', '1.0'))).status_code == 403


async def test_key_scope_is_validated_and_listed(client: httpx2.AsyncClient, db: AsyncSession) -> None:
  await make_user(db, 'keys@example.org', BuiltinRole.PUBLISHER)
  token = (await logged_in(client, 'keys@example.org'))['csrf_token']

  created = await client.post('/api/v1/me/api-keys', json={'name': 'ci', 'projects': ['Demo_Pkg', 'demo.pkg', 'other']}, headers=csrf(token))
  assert created.status_code == 201, created.text
  assert created.json()['projects'] == ['demo-pkg', 'other']
  assert (await client.post('/api/v1/me/api-keys', json={'name': 'x', 'projects': []}, headers=csrf(token))).status_code == 422
  assert (await client.post('/api/v1/me/api-keys', json={'name': 'x', 'projects': ['-bad-']}, headers=csrf(token))).status_code == 422
