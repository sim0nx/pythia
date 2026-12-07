"""Backend support for the web UI: instance facts, UI settings (D36) and the CSP, search (D38), "your projects",
member candidates, and the per-worker settings cache (D64)."""

import asyncio
import pathlib
import uuid

import fastapi
import httpx2
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app import create_app
from backend.auth.permissions import BuiltinRole
from backend.auth.principal import Principal, authenticate
from backend.db.engine import Database
from backend.services import stored_settings
from backend.services.settings_cache import SettingsCache, is_postgresql
from backend.settings import ServerSettings, Settings, UiSettings
from tests.conftest import ORIGIN, make_key, make_service_account, make_user, migrate
from tests.dists import bearer, core_metadata, upload, wheel
from tests.test_spa import INDEX

pytestmark = pytest.mark.anyio


async def test_instance_facts(app: fastapi.FastAPI, client: httpx2.AsyncClient, settings: Settings) -> None:
  facts = (await client.get('/api/v1/instance')).json()
  assert (facts['index_url'], facts['upload_url'], facts['read_mode']) == ('https://testserver/simple/', 'https://testserver/legacy/', 'public')

  app.state.settings = settings.model_copy(update={'server': ServerSettings(public_url='https://pypi.example.org/')})
  assert (await client.get('/api/v1/instance')).json()['index_url'] == 'https://pypi.example.org/simple/'


async def test_external_images_switch_the_csp(settings: Settings, tmp_path: pathlib.Path, db_url: str) -> None:
  dist = tmp_path / 'dist'
  (dist / 'assets').mkdir(parents=True)
  (dist / 'index.html').write_text(INDEX, encoding='utf-8')
  migrate(db_url)
  app = create_app(settings.model_copy(update={'ui': UiSettings(dist_path=dist)}))
  async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=ORIGIN) as client:
    async with app.state.database.session() as session:
      admin = await make_key(session, await make_user(session, 'root@example.org', BuiltinRole.ADMIN))
      user = await make_key(session, await make_user(session, 'user@example.org'))
    assert "img-src 'self';" in (await client.get('/')).headers['content-security-policy']
    assert (await client.get('/api/v1/instance')).json()['allow_external_images'] is False
    assert (await client.put('/api/v1/settings/ui', json={'allow_external_images': True}, headers=bearer(user))).status_code == 403
    saved = await client.put('/api/v1/settings/ui', json={'allow_external_images': True}, headers=bearer(admin))

    assert saved.json() == {'allow_external_images': True}
    assert "img-src 'self' https:;" in (await client.get('/project/x/')).headers['content-security-policy']
    assert (await client.get('/api/v1/instance')).json()['allow_external_images'] is True
    assert (await client.get('/api/v1/settings/ui', headers=bearer(admin))).json() == {'allow_external_images': True}
    assert (await client.put('/api/v1/settings/ui', json={'other': 1}, headers=bearer(admin))).status_code == 422
  await app.state.database.dispose()


async def publish(
  client: httpx2.AsyncClient, token: str, name: str, version: str, *, summary: str, classifiers: tuple[str, ...] = (), keywords: str = ''
) -> None:
  extra = ''.join(f'Classifier: {item}\n' for item in classifiers) + (f'Keywords: {keywords}\n' if keywords else '')
  text = core_metadata(name, version, extra=extra).replace(f'Summary: The {name} project', f'Summary: {summary}')
  response = await upload(client, token, wheel(name, version, metadata=text))
  assert response.status_code == 200, response.text


async def test_search(client: httpx2.AsyncClient, db: AsyncSession) -> None:
  key = await make_key(db, await make_user(db, 'pub@example.org', BuiltinRole.PUBLISHER))
  django = 'Framework :: Django :: 5.2'
  await publish(client, key, 'web-tools', '1.0', summary='Helpers for the web', classifiers=(django, 'License :: OSI Approved :: MIT License'))
  await publish(client, key, 'web', '2.0', summary='The web framework', classifiers=(django,))
  await publish(client, key, 'tools-web-extra', '0.1', summary='More', keywords='spider,crawler')
  await publish(client, key, 'crawly', '3.0', summary='Fetches pages from the WEB')

  relevance = (await client.get('/api/v1/search?q=Web')).json()
  by_name = (await client.get('/api/v1/search?q=web&o=name')).json()
  filtered = (await client.get('/api/v1/search', params={'q': 'web', 'c': 'Framework :: Django'})).json()
  keyword = (await client.get('/api/v1/search?q=crawler')).json()
  everything = (await client.get('/api/v1/search?o=updated')).json()

  assert [hit['normalized_name'] for hit in relevance['hits']] == ['web', 'web-tools', 'tools-web-extra', 'crawly']  # exact, prefix, substring, summary
  assert relevance['hits'][0] | {'updated_at': None} == {
    'name': 'web',
    'normalized_name': 'web',
    'version': '2.0',
    'summary': 'The web framework',
    'status': 'active',
    'updated_at': None,
  }
  assert [hit['normalized_name'] for hit in by_name['hits']] == ['crawly', 'tools-web-extra', 'web', 'web-tools']
  assert [hit['normalized_name'] for hit in filtered['hits']] == ['web', 'web-tools']
  assert relevance['classifiers'][0] == {'classifier': django, 'count': 2}
  assert [hit['normalized_name'] for hit in keyword['hits']] == ['tools-web-extra']
  assert (everything['total'], everything['pages'], everything['hits'][0]['normalized_name']) == (4, 1, 'crawly')
  assert (await client.get('/api/v1/search?o=random')).status_code == 422


async def test_search_pages_and_yanked_latest(client: httpx2.AsyncClient, db: AsyncSession) -> None:
  key = await make_key(db, await make_user(db, 'pub@example.org', BuiltinRole.PUBLISHER))
  for number in range(25):
    await publish(client, key, f'pkg{number:02d}', '1.0', summary='x')
  await publish(client, key, 'pkg00', '2.0', summary='newer but yanked')
  await client.put('/api/v1/projects/pkg00/releases/2.0/yank', json={}, headers=bearer(key))

  second = (await client.get('/api/v1/search?q=pkg&o=name&page=2')).json()
  first = (await client.get('/api/v1/search?q=pkg00')).json()

  assert (second['total'], second['page'], second['pages'], len(second['hits'])) == (25, 2, 2, 5)
  assert (first['hits'][0]['version'], first['hits'][0]['summary']) == ('1.0', 'x')  # latest non-yanked
  assert (await client.get('/api/v1/search?q=pkg&page=99')).json()['page'] == 2


async def test_my_projects_and_member_candidates(app: fastapi.FastAPI, client: httpx2.AsyncClient, db: AsyncSession) -> None:
  owner = await make_user(db, 'owner@example.org', BuiltinRole.PUBLISHER)
  key = await make_key(db, owner)
  await make_user(db, 'ann.smith@example.org')
  await make_service_account(db, 'smith-ci')
  await publish(client, key, 'alpha', '1.0', summary='A')
  await publish(client, key, 'beta', '1.0', summary='B')
  other = await make_key(db, await make_user(db, 'other@example.org', BuiltinRole.PUBLISHER))

  candidates = (await client.get('/api/v1/projects/alpha/member-candidates?q=SMITH', headers=bearer(key))).json()
  assert [(item['kind'], item['label']) for item in candidates] == [('user', 'Ann.Smith <ann.smith@example.org>'), ('service_account', 'smith-ci')]
  assert (await client.get('/api/v1/projects/alpha/member-candidates?q=smith', headers=bearer(other))).status_code == 403
  assert (await client.get('/api/v1/projects/alpha/member-candidates?q=s', headers=bearer(key))).status_code == 422
  user_id = candidates[0]['id']
  assert (await client.post('/api/v1/projects/beta/members', json={'role': 'maintainer', 'user_id': user_id}, headers=bearer(key))).status_code == 201

  assert (await client.get('/api/v1/me/projects', headers=bearer(key))).status_code == 403  # browser sessions only
  principal = Principal.for_user(owner.id, owner.email, owner.global_permissions, session_id=uuid.uuid4())  # a browser session
  app.dependency_overrides[authenticate] = lambda: principal
  mine = (await client.get('/api/v1/me/projects')).json()
  assert [(item['normalized_name'], item['role'], item['latest_version']) for item in mine] == [('alpha', 'owner', '1.0'), ('beta', 'owner', '1.0')]


# --- settings cache (D64) --------------------------------------------------------------------------------------------


async def test_settings_cache_follows_other_workers(db_url: str, tmp_path: pathlib.Path) -> None:
  migrate(db_url)
  database = Database(db_url)
  stamp = tmp_path / '.settings-stamp'
  saving = SettingsCache(database, stamp, check_seconds=0)
  other = SettingsCache(database, stamp, check_seconds=0)
  slow = SettingsCache(database, stamp, check_seconds=3600)
  try:
    assert await other.get('ui') == {}
    assert await slow.get('ui') == {}
    async with database.session() as session:
      await stored_settings.store(session, 'ui', {'allow_external_images': True})
      await session.commit()
    await saving.changed()

    assert await saving.get('ui') == {'allow_external_images': True}
    assert await other.get('ui') == {'allow_external_images': True}
    if not is_postgresql(database):
      assert stamp.is_file()
      assert await slow.get('ui') == {}  # checks the stamp at most once an hour
  finally:
    await database.dispose()


async def test_postgresql_listener_reloads_on_notify(db_url: str, tmp_path: pathlib.Path) -> None:
  database = Database(db_url)
  if not is_postgresql(database):
    await database.dispose()
    pytest.skip('LISTEN/NOTIFY needs PostgreSQL')
  migrate(db_url)
  cache = SettingsCache(database, tmp_path / 'unused', check_seconds=3600)
  listener = asyncio.create_task(cache.listen())
  try:
    for _ in range(100):
      if cache._listening:
        break
      await asyncio.sleep(0.05)
    assert await cache.get('ui') == {}
    async with database.session() as session:  # another worker saves; no changed() here
      await stored_settings.store(session, 'ui', {'allow_external_images': True})
      await session.commit()
    for _ in range(100):
      if await cache.get('ui') == {'allow_external_images': True}:
        break
      await asyncio.sleep(0.05)
    assert await cache.get('ui') == {'allow_external_images': True}
  finally:
    listener.cancel()
    await asyncio.gather(listener, return_exceptions=True)
    await database.dispose()
