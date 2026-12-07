"""Simple Repository API: negotiation, HTML/JSON serialization, redirects, read modes, files."""

import re
from typing import Any

import fastapi
import httpx2
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.permissions import BuiltinRole
from backend.db.models import Project, ProjectStatus, Release
from backend.index import negotiation
from backend.index.negotiation import HTML_V1, JSON_V1, TEXT_HTML
from backend.settings import IndexSettings, ReadMode, Settings
from tests.conftest import make_key, make_user
from tests.dists import basic, bearer, core_metadata, upload, wheel

pytestmark = pytest.mark.anyio

UPLOAD_TIME = re.compile(r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}Z$')


# --- negotiation -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
  ('accept', 'format_', 'expected'),
  [
    (None, None, JSON_V1),
    ('', None, JSON_V1),
    ('*/*', None, JSON_V1),
    ('text/html', None, TEXT_HTML),
    ('text/*', None, TEXT_HTML),
    ('application/vnd.pypi.simple.v1+html', None, HTML_V1),
    ('application/vnd.pypi.simple.latest+html', None, HTML_V1),
    ('application/vnd.pypi.simple.latest+json', None, JSON_V1),
    # what pip sends
    ('application/vnd.pypi.simple.v1+json, application/vnd.pypi.simple.v1+html; q=0.1, text/html; q=0.01', None, JSON_V1),
    ('application/vnd.pypi.simple.v1+json; q=0.2, text/html', None, TEXT_HTML),
    ('application/vnd.pypi.simple.v1+json; q=0, */*', None, HTML_V1),
    ('application/xml', None, None),
    ('application/vnd.pypi.simple.v2+json', None, None),
    ('text/html', 'application/vnd.pypi.simple.v1+json', JSON_V1),
    (None, 'text/html', TEXT_HTML),
    (None, 'application/json', None),
  ],
)
def test_negotiation(accept: str | None, format_: str | None, expected: str | None) -> None:
  assert negotiation.choose(accept, format_) == expected


# --- pages -----------------------------------------------------------------------------------------------------------


@pytest.fixture
async def token(db: AsyncSession) -> str:
  return await make_key(db, await make_user(db, 'pub@example.org', BuiltinRole.PUBLISHER))


@pytest.fixture
async def published(client: httpx2.AsyncClient, token: str) -> str:
  for dist in (
    wheel('Demo_Pkg', '1.0', metadata=core_metadata('Demo_Pkg', '1.0', extra='Requires-Python: >=3.10,<4\n')),
    wheel('Demo_Pkg', '2.0', metadata=core_metadata('Demo_Pkg', '2.0')),
  ):
    response = await upload(client, token, dist)
    assert response.status_code == 200, response.text
  return token


async def json_page(client: httpx2.AsyncClient, path: str, **headers: str) -> dict[str, Any]:
  response = await client.get(path, headers={'Accept': JSON_V1} | headers)
  assert response.status_code == 200, response.text
  assert response.headers['content-type'] == JSON_V1
  assert 'Accept' in [item.strip() for item in response.headers['vary'].split(',')]  # plus Accept-Encoding when compressed (D76)
  return response.json()


@pytest.mark.usefixtures('published')
async def test_root_lists_local_projects(client: httpx2.AsyncClient) -> None:
  assert await json_page(client, '/simple/') == {'meta': {'api-version': '1.4'}, 'projects': [{'name': 'Demo_Pkg'}]}

  html = await client.get('/simple/', headers={'Accept': 'text/html'})
  assert html.headers['content-type'] == 'text/html; charset=utf-8'
  assert '<meta name="pypi:repository-version" content="1.4">' in html.text
  assert '<a href="/simple/demo-pkg/">Demo_Pkg</a>' in html.text


@pytest.mark.usefixtures('published')
async def test_project_json(client: httpx2.AsyncClient) -> None:
  page = await json_page(client, '/simple/demo-pkg/')

  assert (page['meta'], page['name'], page['versions'], page['project-status']) == ({'api-version': '1.4'}, 'demo-pkg', ['1.0', '2.0'], {'status': 'active'})
  first, second = page['files']
  assert first['filename'] == 'Demo_Pkg-1.0-py3-none-any.whl'
  assert first['url'] == f'/files/local/{first["hashes"]["sha256"][:2]}/{first["hashes"]["sha256"]}/{first["filename"]}'
  assert first['requires-python'] == '>=3.10,<4'
  assert 'requires-python' not in second
  assert first['yanked'] is False
  assert first['core-metadata'] == first['dist-info-metadata']
  assert first['size'] > 0
  assert UPLOAD_TIME.match(first['upload-time'])


@pytest.mark.usefixtures('published')
async def test_project_html(client: httpx2.AsyncClient) -> None:
  response = await client.get('/simple/demo-pkg/', headers={'Accept': HTML_V1})

  assert response.headers['content-type'] == f'{HTML_V1}; charset=utf-8'
  page = await json_page(client, '/simple/demo-pkg/')
  first = page['files'][0]
  sha = first['hashes']['sha256']
  meta = first['core-metadata']['sha256']
  assert (
    f'<a href="{first["url"]}#sha256={sha}" data-requires-python="&gt;=3.10,&lt;4" data-core-metadata="sha256={meta}" '
    f'data-dist-info-metadata="sha256={meta}">Demo_Pkg-1.0-py3-none-any.whl</a>'
  ) in response.text


async def test_yanked_and_status_markers(client: httpx2.AsyncClient, published: str, db: AsyncSession) -> None:
  yank = await client.put('/api/v1/projects/demo-pkg/releases/1.0/yank', json={'reason': 'broken <build>'}, headers=bearer(published))
  assert yank.status_code == 200, yank.text
  await client.put('/api/v1/projects/demo-pkg/releases/2.0/yank', json={}, headers=bearer(published))
  status = await client.put('/api/v1/projects/demo-pkg/status', json={'status': 'deprecated', 'reason': 'use x'}, headers=bearer(published))
  assert status.status_code == 200, status.text

  page = await json_page(client, '/simple/demo-pkg/')
  assert [item['yanked'] for item in page['files']] == ['broken <build>', True]
  assert page['project-status'] == {'status': 'deprecated', 'reason': 'use x'}
  html = (await client.get('/simple/demo-pkg/?format=text/html')).text
  assert 'data-yanked="broken &lt;build&gt;"' in html
  assert 'data-yanked=""' in html
  assert '<meta name="pypi:project-status" content="deprecated">' in html
  assert '<meta name="pypi:project-status-reason" content="use x">' in html
  assert db is not None


async def test_quarantined_project_serves_no_files(client: httpx2.AsyncClient, published: str, db: AsyncSession) -> None:
  url = (await json_page(client, '/simple/demo-pkg/'))['files'][0]['url']
  project = await db.scalar(sa.select(Project))
  assert project is not None
  project.status = ProjectStatus.QUARANTINED
  await db.commit()

  page = await json_page(client, '/simple/demo-pkg/')

  assert page['files'] == []
  assert page['versions'] == ['1.0', '2.0']
  assert (await client.get(url)).status_code == 404
  assert published


@pytest.mark.usefixtures('published')
async def test_redirects(client: httpx2.AsyncClient) -> None:
  other_spelling = await client.get('/simple/Demo.Pkg/?format=text/html')
  assert other_spelling.status_code == 301
  assert other_spelling.headers['location'] == '/simple/demo-pkg/?format=text/html'

  no_slash = await client.get('/simple/demo-pkg')
  assert no_slash.status_code in {301, 307, 308}
  assert no_slash.headers['location'].endswith('/simple/demo-pkg/')
  assert (await client.get('/simple')).headers['location'].endswith('/simple/')


@pytest.mark.usefixtures('published')
async def test_not_acceptable_and_unknown(client: httpx2.AsyncClient) -> None:
  refused = await client.get('/simple/demo-pkg/', headers={'Accept': 'application/xml'})
  assert refused.status_code == 406
  assert refused.headers['content-type'] == 'application/problem+json'

  assert (await client.get('/simple/nothing-here/')).status_code == 404


@pytest.mark.usefixtures('published')
async def test_files_and_metadata(client: httpx2.AsyncClient) -> None:
  item = (await json_page(client, '/simple/demo-pkg/'))['files'][0]
  url, sha = item['url'], item['hashes']['sha256']

  download = await client.get(url)
  assert download.status_code == 200
  assert download.headers['cache-control'] == 'public, max-age=31536000, immutable'
  assert (await client.head(url)).status_code == 200
  assert (await client.get(url.replace(sha[:2], 'zz', 1))).status_code == 404
  assert (await client.get(url.replace('Demo_Pkg-1.0', 'Demo_Pkg-9.0'))).status_code == 404
  assert (await client.get(f'/files/local/{sha[:2]}/{sha}/..%2F..%2Fsecret')).status_code == 404


async def test_authenticated_read_mode(app: fastapi.FastAPI, client: httpx2.AsyncClient, settings: Settings, published: str, db: AsyncSession) -> None:
  url = (await json_page(client, '/simple/demo-pkg/'))['files'][0]['url']
  app.state.settings = settings.model_copy(update={'index': IndexSettings(read_mode=ReadMode.AUTHENTICATED)})
  reader = await make_key(db, await make_user(db, 'reader@example.org', BuiltinRole.USER))

  anonymous = await client.get('/simple/demo-pkg/')
  assert anonymous.status_code == 401
  assert anonymous.headers['www-authenticate'] == 'Basic realm="pythia"'
  assert (await client.get('/simple/demo-pkg/', headers=basic('wrong'))).status_code == 401
  assert (await client.get('/simple/demo-pkg/', headers=basic(reader, username='anything'))).status_code == 200
  assert (await client.get(url)).status_code == 401
  download = await client.get(url, headers=basic(reader))
  assert download.status_code == 200
  assert download.headers['cache-control'].startswith('private')
  assert published


async def test_restricted_callers_do_not_read_in_authenticated_mode(
  app: fastapi.FastAPI, client: httpx2.AsyncClient, settings: Settings, published: str, db: AsyncSession
) -> None:
  user = await make_user(db, 'pending@example.org', BuiltinRole.USER)
  key = await make_key(db, user)
  user.must_change_password = True  # e.g. the one-time password of `pythia create-admin`
  await db.commit()

  # public mode: anyone reads anyway
  assert (await client.get('/simple/demo-pkg/', headers=basic(key))).status_code == 200
  app.state.settings = settings.model_copy(update={'index': IndexSettings(read_mode=ReadMode.AUTHENTICATED)})
  refused = await client.get('/simple/demo-pkg/', headers=basic(key))
  assert refused.status_code == 403
  assert refused.json()['restriction'] == 'password_change'
  assert published


# --- /packages/<filename> (file URLs of other index servers) ---------------------------------------------------------


@pytest.mark.usefixtures('legacy_packages_urls')
async def test_packages_url_redirects_to_the_file(client: httpx2.AsyncClient, published: str, db: AsyncSession) -> None:
  files = {item['filename']: item['url'] for item in (await json_page(client, '/simple/demo-pkg/'))['files']}
  url = files['Demo_Pkg-2.0-py3-none-any.whl']

  for path in ('/packages/Demo_Pkg-2.0-py3-none-any.whl', '/packages/d/Demo_Pkg-2.0-py3-none-any.whl'):
    response = await client.get(path)
    assert (response.status_code, response.headers['location']) == (302, url)
  assert (await client.head('/packages/Demo_Pkg-2.0-py3-none-any.whl')).status_code == 302
  assert (await client.get('/packages/Demo_Pkg-2.0-py3-none-any.whl', follow_redirects=True)).status_code == 200
  assert (await client.get('/packages/Demo_Pkg-3.0-py3-none-any.whl')).status_code == 404
  assert (await client.get('/packages/not-a-distribution.txt')).status_code == 404

  project = await db.scalar(sa.select(Project))
  assert project is not None
  project.status = ProjectStatus.QUARANTINED
  await db.commit()
  assert (await client.get('/packages/Demo_Pkg-2.0-py3-none-any.whl')).status_code == 404
  assert published


async def test_packages_urls_are_off_by_default(app: fastapi.FastAPI, client: httpx2.AsyncClient, settings: Settings, published: str) -> None:
  assert not settings.index.legacy_packages_urls
  for method in ('GET', 'HEAD'):
    assert (await client.request(method, '/packages/Demo_Pkg-1.0-py3-none-any.whl')).status_code == 404

  # 404 before the read access check: an anonymous client learns nothing more than with the setting on
  app.state.settings = settings.model_copy(update={'index': IndexSettings(read_mode=ReadMode.AUTHENTICATED)})
  assert (await client.get('/packages/Demo_Pkg-1.0-py3-none-any.whl')).status_code == 404
  assert published


async def test_packages_url_needs_read_access(app: fastapi.FastAPI, client: httpx2.AsyncClient, settings: Settings, published: str, db: AsyncSession) -> None:
  app.state.settings = settings.model_copy(update={'index': IndexSettings(read_mode=ReadMode.AUTHENTICATED, legacy_packages_urls=True)})
  reader = await make_key(db, await make_user(db, 'reader@example.org', BuiltinRole.USER))

  assert (await client.get('/packages/Demo_Pkg-1.0-py3-none-any.whl')).status_code == 401
  assert (await client.get('/packages/Demo_Pkg-1.0-py3-none-any.whl', headers=basic(reader))).status_code == 302
  assert published


async def test_release_spelling(client: httpx2.AsyncClient, published: str, db: AsyncSession) -> None:
  assert (await client.get('/api/v1/projects/demo-pkg/releases/1.0.0')).json()['version'] == '1.0'
  assert (await client.get('/api/v1/projects/demo-pkg/releases/not-a-version')).status_code == 404
  assert len((await db.scalars(sa.select(Release))).all()) == 2
  assert published
