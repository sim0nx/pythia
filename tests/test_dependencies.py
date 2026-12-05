"""Dependency tree of local releases (D82-D85): markers per target, one version per project, conflicts, fetching."""

from typing import Any

import fastapi
import httpx2
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.permissions import BuiltinRole
from backend.services import dependencies
from tests.conftest import make_key, make_user
from tests.dists import bearer, core_metadata, upload, wheel
from tests.fake_upstream import FakeFile, FakeUpstream
from tests.test_operations import OLD, file_urls, flush

pytestmark = pytest.mark.anyio


def dist(name: str, version: str, requires: str = '', *, metadata: bool = True, **options: object) -> FakeFile:
  text = core_metadata(name, version, extra=f'License-Expression: MIT\n{requires}')
  filename, content = wheel(name, version, metadata=text)
  return FakeFile(filename, content, OLD, metadata=text.encode() if metadata else None, **options)  # ty: ignore[invalid-argument-type]


@pytest.fixture(autouse=True)
def projects(upstream: FakeUpstream) -> FakeUpstream:
  upstream.add(
    'alpha',
    dist('alpha', '1.0', 'Requires-Dist: beta>=1\n'),
    dist('alpha', '2.0', 'Requires-Dist: beta>=2\n'),
    dist('alpha', '3.0', 'Requires-Dist: beta>=2\n', requires_python='>=3.99'),
    dist('alpha', '4.0', yanked='broken'),
  )
  upstream.add('beta', dist('beta', '1.0'), dist('beta', '2.0'), dist('beta', '3.0rc1'))
  upstream.add('gamma', dist('gamma', '1.0', 'Requires-Dist: epsilon; extra == "fast"\nProvides-Extra: fast\n'))
  upstream.add('epsilon', dist('epsilon', '1.0', metadata=False))
  upstream.add('windows-only', dist('windows-only', '1.0'))
  return upstream


@pytest.fixture
async def token(db: AsyncSession) -> str:
  return await make_key(db, await make_user(db, 'owner@example.org', BuiltinRole.PUBLISHER))


async def release(client: httpx2.AsyncClient, token: str, name: str, version: str, requires: str) -> None:
  text = core_metadata(name, version, extra=requires)
  response = await upload(client, token, wheel(name, version, metadata=text))
  assert response.status_code == 200, response.text


APP = (
  'Requires-Dist: alpha>=1\n'
  'Requires-Dist: windows-only; sys_platform == "win32"\n'
  'Requires-Dist: gamma[fast]>=1; extra == "speed"\n'
  'Requires-Dist: missing; python_version < "3.11"\n'
  'Provides-Extra: speed\n'
)


async def tree(client: httpx2.AsyncClient, token: str, project: str = 'app', **params: str | list[str]) -> dict[str, Any]:
  response = await client.get(f'/api/v1/projects/{project}/dependencies', params=params, headers=bearer(token))
  assert response.status_code == 200, response.text
  return response.json()


def by_name(report: dict[str, Any]) -> dict[str, dict[str, Any]]:
  return {node['name']: node for node in report['nodes']}


async def test_target_markers_and_newest_versions(client: httpx2.AsyncClient, token: str, upstream: FakeUpstream) -> None:
  await release(client, token, 'app', '1.0', APP)
  report = await tree(client, token)
  assert (report['version'], report['python'], report['platform'], report['extras']) == ('1.0', dependencies.PYTHONS[-1], 'linux', ['speed'])
  assert report['complete']
  nodes = by_name(report)
  assert list(nodes) == ['app', 'alpha', 'beta']
  # alpha 3.0 needs a newer Python, 4.0 is yanked; beta 3.0rc1 is a pre-release nobody asked for
  assert (nodes['alpha']['version'], nodes['alpha']['source'], nodes['alpha']['license']) == ('2.0', 'upstream', 'MIT')
  assert (nodes['alpha']['latest_version'], nodes['alpha']['outdated']) == ('4.0', True)
  assert nodes['beta']['version'] == '2.0'
  assert [(item['parent'], item['specifier']) for item in nodes['beta']['constraints']] == [('alpha', '>=2')]
  assert sorted(item['requirement'] for item in report['skipped']) == [
    'gamma[fast]>=1; extra == "speed"',
    'missing; python_version < "3.11"',
    'windows-only; sys_platform == "win32"',
  ]
  # only the core metadata of the chosen versions was fetched, never a distribution
  assert [str(request.url).rsplit('/', 1)[-1] for request in upstream.requests if 'files' in str(request.url)] == [
    'alpha-2.0-py3-none-any.whl.metadata',
    'beta-2.0-py3-none-any.whl.metadata',
  ]
  asked = len(upstream.requests)
  await tree(client, token)
  assert len(upstream.requests) == asked  # pages fresh, metadata stored: nothing asked again


async def test_other_target(client: httpx2.AsyncClient, token: str) -> None:
  await release(client, token, 'app', '1.0', APP)
  report = await tree(client, token, python='3.10', platform='windows', extra=['speed'])
  nodes = by_name(report)
  assert set(nodes) == {'app', 'alpha', 'beta', 'windows-only', 'gamma', 'epsilon', 'missing'}
  assert (nodes['gamma']['extras'], nodes['epsilon']['depth']) == (['fast'], 2)
  assert nodes['epsilon']['requirements_known'] is False  # no .metadata upstream; the wheel is never downloaded
  assert (nodes['missing']['source'], nodes['missing']['reason']) == ('unresolved', 'not_found')
  assert {(edge['parent'], edge['child'], edge['extra']) for edge in report['edges']} >= {('app', 'gamma', 'speed'), ('gamma', 'epsilon', 'fast')}
  assert report['skipped'] == []


async def test_cached_versions_are_preferred(app: fastapi.FastAPI, client: httpx2.AsyncClient, token: str) -> None:
  url = (await file_urls(client, 'alpha'))['alpha-1.0-py3-none-any.whl']
  assert (await client.get(url)).status_code == 200
  await flush(app)
  await release(client, token, 'app', '1.0', APP)
  nodes = by_name(await tree(client, token))
  assert (nodes['alpha']['version'], nodes['alpha']['source']) == ('1.0', 'cache')
  assert nodes['beta']['version'] == '2.0'  # alpha 1.0 asks for beta>=1: the newest


async def test_conflicts_name_the_parents(client: httpx2.AsyncClient, token: str) -> None:
  await release(client, token, 'clash', '1.0', 'Requires-Dist: alpha>=2\nRequires-Dist: beta<2\n')
  report = await tree(client, token, project='clash')
  beta = by_name(report)['beta']
  assert (beta['version'], beta['source'], beta['reason']) == (None, 'unresolved', 'conflict')
  assert sorted((item['parent'], item['specifier']) for item in beta['constraints']) == [('alpha', '>=2'), ('clash', '<2')]


async def test_local_dependencies_and_cycles(client: httpx2.AsyncClient, token: str) -> None:
  await release(client, token, 'lib', '1.0', 'Requires-Dist: app>=2\n')
  await release(client, token, 'lib', '2.0', 'Requires-Dist: app>=1\n')
  await release(client, token, 'app', '1.0', 'Requires-Dist: lib\n')
  await release(client, token, 'app', '2.0', 'Requires-Dist: lib<2\n')
  nodes = by_name(await tree(client, token, version='1.0'))
  assert (nodes['lib']['version'], nodes['lib']['source'], nodes['app']['reason']) == ('2.0', 'local', None)
  # app 2.0 -> lib 1.0 -> app>=2: the cycle is satisfied by the release itself
  nodes = by_name(await tree(client, token))
  assert (nodes['app']['source'], nodes['app']['version'], nodes['app']['reason'], nodes['lib']['version']) == ('root', '2.0', None, '1.0')
  assert [item['parent'] for item in nodes['app']['constraints']] == ['lib']


async def test_errors(client: httpx2.AsyncClient, token: str) -> None:
  await release(client, token, 'app', '1.0', APP)
  url = '/api/v1/projects/app/dependencies'
  assert (await client.get(url, params={'python': '2.7'}, headers=bearer(token))).status_code == 422
  assert (await client.get(url, params={'extra': 'nope'}, headers=bearer(token))).status_code == 422
  assert (await client.get(url, params={'version': '9'}, headers=bearer(token))).status_code == 404
  assert (await client.get('/api/v1/projects/nothing/dependencies', headers=bearer(token))).status_code == 404
  assert (await client.get(url)).status_code == 401  # one request can fan out to hundreds upstream: signed-in only


def test_default_python() -> None:
  assert dependencies.default_python(None) == dependencies.PYTHONS[-1]
  assert dependencies.default_python('<3.12') == '3.11'
  assert dependencies.default_python('>=4') == dependencies.PYTHONS[-1]
