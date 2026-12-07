"""Response compression (D76): zstd or gzip for text responses as negotiated, never for package files."""

import dataclasses
import gzip
import pathlib

import anyio
import httpx2
import pytest
import zstandard
from starlette.responses import FileResponse
from starlette.types import Message, Receive, Scope, Send

from backend.api.compression import CompressionMiddleware, preferred_encoding
from tests.fake_upstream import FakeFile, FakeUpstream

pytestmark = pytest.mark.anyio

JSON = {'Accept': 'application/vnd.pypi.simple.v1+json'}


@pytest.mark.parametrize(
  ('header', 'expected'),
  [
    ('gzip, deflate, zstd', 'zstd'),  # uv
    ('gzip, deflate', 'gzip'),  # pip
    ('gzip, deflate, br, zstd', 'zstd'),  # browsers
    ('zstd;q=0, gzip', 'gzip'),
    ('GZIP;q=0.5', 'gzip'),
    ('*', 'zstd'),
    ('*;q=0', None),
    ('identity', None),
    ('br', None),
    ('', None),
    ('gzip;q=bad', None),
  ],
)
def test_preferred_encoding(header: str, expected: str | None) -> None:
  assert preferred_encoding(header) == expected


@pytest.fixture(autouse=True)
def big_project(upstream: FakeUpstream) -> FakeUpstream:
  files = [FakeFile(f'big-1.{minor}-py3-none-any.whl', b'x' * 2000) for minor in range(40)]
  upstream.add('big', *files)
  return upstream


@dataclasses.dataclass(frozen=True)
class Raw:
  status_code: int
  headers: httpx2.Headers
  content: bytes


async def raw_get(client: httpx2.AsyncClient, url: str, accept_encoding: str) -> Raw:
  """A GET whose body is returned as sent (the test client would decode it)."""
  request = client.build_request('GET', url, headers=JSON | {'Accept-Encoding': accept_encoding})
  response = await client.send(request, stream=True)
  body = b''.join([chunk async for chunk in response.aiter_raw()])
  await response.aclose()
  return Raw(response.status_code, response.headers, body)


async def test_pages_are_compressed_as_negotiated(client: httpx2.AsyncClient) -> None:
  plain = await raw_get(client, '/simple/big/', 'identity')
  assert plain.headers.get('content-encoding') is None
  assert len(plain.content) > 1024

  zstd = await raw_get(client, '/simple/big/', 'gzip, deflate, zstd')
  assert zstd.headers['content-encoding'] == 'zstd'
  assert 'Accept-Encoding' in zstd.headers['vary']
  assert zstandard.ZstdDecompressor().decompressobj().decompress(zstd.content) == plain.content
  assert len(zstd.content) < len(plain.content) / 4

  gz = await raw_get(client, '/simple/big/', 'gzip, deflate')
  assert gz.headers['content-encoding'] == 'gzip'
  assert gzip.decompress(gz.content) == plain.content
  assert int(gz.headers['content-length']) == len(gz.content)


async def test_package_files_and_small_answers_are_not_compressed(client: httpx2.AsyncClient) -> None:
  listing = (await client.get('/simple/big/', headers=JSON)).json()
  url = listing['files'][0]['url']
  wheel = await raw_get(client, url, 'gzip, deflate, zstd')
  assert wheel.status_code == 200
  assert wheel.headers.get('content-encoding') is None
  assert wheel.content == b'x' * 2000

  health = await raw_get(client, '/healthz', 'gzip, deflate, zstd')
  assert health.headers.get('content-encoding') is None  # below the minimum size


async def test_core_metadata_is_compressed(client: httpx2.AsyncClient, upstream: FakeUpstream) -> None:
  text = 'Metadata-Version: 2.4\nName: meta\nVersion: 1.0\n' + 'Requires-Dist: something-long-enough\n' * 80
  upstream.add('meta', FakeFile('meta-1.0-py3-none-any.whl', b'm' * 3000, metadata=text.encode()))
  url = (await client.get('/simple/meta/', headers=JSON)).json()['files'][0]['url']
  metadata = await raw_get(client, f'{url}.metadata', 'gzip, deflate, zstd')
  assert metadata.status_code == 200
  assert metadata.headers['content-encoding'] == 'zstd'
  assert zstandard.ZstdDecompressor().decompressobj().decompress(metadata.content) == text.encode()
  wheel = await raw_get(client, url, 'gzip, deflate, zstd')
  assert wheel.headers.get('content-encoding') is None


async def test_file_responses_are_compressed_although_the_server_offers_pathsend(tmp_path: pathlib.Path) -> None:
  """granian offers `http.response.pathsend`: a FileResponse would bypass the middleware with it."""
  (tmp_path / 'app.js').write_text('console.log("pythia");\n' * 200)
  (tmp_path / 'demo.whl').write_bytes(b'w' * 5000)
  sent: list[Message] = []

  async def file_app(scope: Scope, receive: Receive, send: Send) -> None:
    name = 'demo.whl' if scope['path'].endswith('.whl') else 'app.js'
    media_type = 'application/octet-stream' if name.endswith('.whl') else 'text/javascript'
    await FileResponse(tmp_path / name, media_type=media_type)(scope, receive, send)

  requested = False

  async def receive() -> Message:
    nonlocal requested
    if not requested:
      requested = True
      return {'type': 'http.request', 'body': b'', 'more_body': False}
    await anyio.sleep_forever()  # the client stays connected
    raise AssertionError

  async def send(message: Message) -> None:
    sent.append(message)

  async def get(path: str) -> list[Message]:
    nonlocal requested
    sent.clear()
    requested = False
    scope = {
      'type': 'http',
      'method': 'GET',
      'path': path,
      'headers': [(b'accept-encoding', b'zstd')],
      'extensions': {'http.response.pathsend': {}},
    }
    await CompressionMiddleware(file_app)(scope, receive, send)
    return list(sent)

  asset = await get('/assets/app.js')
  assert dict(asset[0]['headers'])[b'content-encoding'] == b'zstd'
  assert all(message['type'] != 'http.response.pathsend' for message in asset)

  dist = await get('/files/local/ab/abc/demo.whl')
  assert b'content-encoding' not in dict(dist[0]['headers'])
  assert dist[-1]['type'] == 'http.response.pathsend'  # distribution files keep the shortcut
