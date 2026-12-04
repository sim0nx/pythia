"""Every route must refuse anonymous callers unless it is explicitly public.

A new endpoint that forgets its permission dependency makes this test fail.
"""

import re

import fastapi
import httpx2
import pytest
from fastapi.routing import APIRoute, iter_route_contexts

from backend.settings import IndexSettings, ReadMode, Settings

pytestmark = pytest.mark.anyio

# (method, path template) of routes that anonymous callers may use; everything else must answer 401/403/404/405
PUBLIC = {
  ('GET', '/healthz'),
  ('GET', '/api/v1/instance'),
  ('POST', '/api/v1/auth/login'),
  ('GET', '/api/v1/auth/providers'),
  ('GET', '/api/v1/auth/oidc/login'),
  ('GET', '/api/v1/auth/oidc/callback'),
}
# reading the index: anonymous in public read mode only; in authenticated mode they must answer 401
INDEX_READ = {
  ('GET', '/simple/'),
  ('GET', '/simple/{project}/'),
  ('GET', '/files/local/{prefix}/{sha256}/{filename}'),
  ('HEAD', '/files/local/{prefix}/{sha256}/{filename}'),
  ('GET', '/files/cache/{prefix}/{sha256}/{filename}'),
  ('HEAD', '/files/cache/{prefix}/{sha256}/{filename}'),
  ('GET', '/api/v1/upstream/projects/{project}'),
  ('GET', '/api/v1/stats/projects/{project}'),
  ('GET', '/api/v1/search'),
  ('GET', '/api/v1/projects'),
  ('GET', '/api/v1/projects/{project}'),
  ('GET', '/api/v1/projects/{project}/releases/{version}'),
  ('GET', '/api/v1/projects/{project}/members'),
}
REFUSED_STATUSES = {401, 403, 404, 405}
PLACEHOLDERS: dict[str, str] = {}
UUID_PARAM = re.compile(r'_id$|^id$')


def _concrete(path: str) -> str:
  def value(match: re.Match[str]) -> str:
    name = match.group(1).split(':')[0]
    if name in PLACEHOLDERS:
      return PLACEHOLDERS[name]
    return '00000000-0000-0000-0000-000000000000' if UUID_PARAM.search(name) else 'tools'

  return re.sub(r'\{([^}]+)\}', value, path)


def _routes(app: fastapi.FastAPI) -> list[tuple[str, str]]:
  # route contexts resolve the prefixes of included routers to the effective paths
  return sorted(
    (method, context.path)
    for context in iter_route_contexts(app.routes)
    if isinstance(context.original_route, APIRoute) and context.path is not None
    for method in (context.methods or ())
  )


async def _unprotected(app: fastapi.FastAPI, client: httpx2.AsyncClient, *, public_read: bool = True) -> list[str]:
  found = []
  for method, path in _routes(app):
    if (method, path) in PUBLIC or path.startswith('/{'):  # the SPA catch-all serves the (public) web UI shell
      continue
    if public_read and (method, path) in INDEX_READ:
      continue
    response = await client.request(method, _concrete(path))
    refused = {401} if (method, path) in INDEX_READ else REFUSED_STATUSES
    if response.status_code not in refused:
      found.append(f'{method} {path} -> {response.status_code}')
  return found


async def test_every_non_public_route_refuses_anonymous_callers(app: fastapi.FastAPI, client: httpx2.AsyncClient) -> None:
  assert len(_routes(app)) > 40  # sanity: the matrix really covers the API

  assert await _unprotected(app, client) == []


async def test_authenticated_read_mode_refuses_anonymous_index_reads(app: fastapi.FastAPI, client: httpx2.AsyncClient, settings: Settings) -> None:
  app.state.settings = settings.model_copy(update={'index': IndexSettings(read_mode=ReadMode.AUTHENTICATED)})

  assert await _unprotected(app, client, public_read=False) == []
  assert (await client.get('/simple/')).headers['www-authenticate'] == 'Basic realm="pythia"'


async def test_the_matrix_catches_an_unprotected_route(app: fastapi.FastAPI, client: httpx2.AsyncClient) -> None:
  router = fastapi.APIRouter()

  @router.delete('/api/v1/forgotten/{item_id}')
  def forgotten(item_id: str) -> dict[str, str]:
    return {'deleted': item_id}

  app.include_router(router)

  assert await _unprotected(app, client) == ['DELETE /api/v1/forgotten/{item_id} -> 200']


def test_public_routes_still_exist(app: fastapi.FastAPI) -> None:
  assert set(_routes(app)) >= PUBLIC | INDEX_READ
