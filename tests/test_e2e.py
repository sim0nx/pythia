"""End-to-end: the real server and the real uv against a fake upstream (D69-D71).

The server starts as in production (`scripts/serve.sh`: migrations, then granian) on a free 127.0.0.1 port with SQLite
in a temporary folder and no config file (`PYTHIA_CONFIG_FILE=none`, D72); the upstream is `FakeUpstream` behind a
real HTTP server. uv is the one running the tests (`$UV`, set by `uv run`) or the first on PATH. Opt-in:
`uv run pytest -m e2e` (the normal run skips them).
"""

import contextlib
import datetime as dt
import http.server
import os
import pathlib
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Generator
from typing import cast, override

import httpx2
import pytest

from backend.security import secretbox
from tests import dists
from tests.fake_upstream import FakeFile, FakeUpstream

pytestmark = pytest.mark.e2e

ROOT = pathlib.Path(__file__).resolve().parents[1]
BIN = pathlib.Path(sys.executable).parent
UV = os.environ.get('UV') or shutil.which('uv')
START_TIMEOUT = 60.0
EMAIL = 'admin@example.org'

APP = 'e2e-app'
DEP = 'e2e-dep'
DEP_WHEEL = dists.wheel(DEP, '2.0')
APP_WHEEL = dists.wheel(APP, '1.0', metadata=dists.core_metadata(APP, '1.0', extra='Requires-Dist: e2e-dep>=2'))
APP_SDIST = dists.sdist(APP, '1.0')


def _free_port() -> int:
  with socket.socket() as sock:
    sock.bind(('127.0.0.1', 0))
    return int(sock.getsockname()[1])


def _clean_environ() -> dict[str, str]:
  """The calling environment without settings, proxies or uv/pip configuration that could leak into a run."""
  dropped = ('PYTHIA_', 'UV_', 'PIP_', 'VIRTUAL_ENV')
  proxies = {'http_proxy', 'https_proxy', 'all_proxy', 'no_proxy'}
  return {key: value for key, value in os.environ.items() if not key.startswith(dropped) and key.lower() not in proxies}


# --- fake upstream over HTTP -------------------------------------------------------------------------------------------
class _UpstreamServer(http.server.ThreadingHTTPServer):
  fake: FakeUpstream


class _UpstreamHandler(http.server.BaseHTTPRequestHandler):
  def do_GET(self) -> None:  # http.server's naming
    server = cast('_UpstreamServer', self.server)
    host, port = server.server_address[:2]
    request = httpx2.Request('GET', f'http://{host!s}:{port}{self.path}', headers=dict(self.headers.items()))
    try:
      response = server.fake.handle(request)
    except httpx2.ConnectError:  # `down`
      self.send_error(503)
      return
    self.send_response(response.status_code)
    for key, value in response.headers.items():
      if key.lower() not in {'content-length', 'transfer-encoding'}:
        self.send_header(key, value)
    self.send_header('Content-Length', str(len(response.content)))
    self.end_headers()
    self.wfile.write(response.content)

  @override
  def log_message(self, format: str, *args: object) -> None:  # signature of the base class
    pass


@contextlib.contextmanager
def _fake_upstream() -> Generator[FakeUpstream]:
  server = _UpstreamServer(('127.0.0.1', 0), _UpstreamHandler)
  base = f'http://127.0.0.1:{server.server_address[1]}/'
  fake = FakeUpstream(index=f'{base}simple/', files=f'{base}packages/', provenance=f'{base}provenance/')
  server.fake = fake
  name, content = DEP_WHEEL
  fake.add(DEP, FakeFile(name, content, upload_time=dt.datetime(2024, 1, 2, tzinfo=dt.UTC), metadata=dists.core_metadata(DEP, '2.0').encode()))
  thread = threading.Thread(target=server.serve_forever, daemon=True)
  thread.start()
  try:
    yield fake
  finally:
    server.shutdown()
    server.server_close()


# --- the pythia instance -----------------------------------------------------------------------------------------------
class Instance:
  """A running pythia server with an admin, its API key and the fake upstream."""

  def __init__(self, folder: pathlib.Path, upstream: FakeUpstream, *, read_mode: str) -> None:
    self.folder = folder
    self.upstream = upstream
    self.port = _free_port()
    self.url = f'http://127.0.0.1:{self.port}'
    self.log = folder / 'server.log'
    self.env = _clean_environ() | {
      'PYTHIA_CONFIG_FILE': 'none',
      'PYTHIA_VENV': sys.prefix,
      'PYTHIA_SECURITY__MASTER_KEY': secretbox.generate_key(),
      'PYTHIA_DATABASE__URL': f'sqlite:///{folder / "pythia.db"}',
      'PYTHIA_DATABASE__SETTINGS_CHECK_SECONDS': '0',
      'PYTHIA_STORAGE__PATH': str(folder / 'data'),
      'PYTHIA_SERVER__PUBLIC_URL': self.url,
      'PYTHIA_SESSION__COOKIE_SECURE': 'false',
      'PYTHIA_INDEX__READ_MODE': read_mode,
    }
    self.process: subprocess.Popen[bytes] | None = None
    self.token = ''

  def start(self) -> None:
    with self.log.open('wb') as log:
      self.process = subprocess.Popen(  # noqa: S603  # fixed command
        [str(ROOT / 'scripts' / 'serve.sh'), '--host', '127.0.0.1', '--port', str(self.port), '--workers', '1'],
        cwd=ROOT,
        env=self.env,
        stdout=log,
        stderr=subprocess.STDOUT,
        start_new_session=True,
      )
    deadline = time.monotonic() + START_TIMEOUT
    while time.monotonic() < deadline:
      if self.process.poll() is not None:
        pytest.fail(f'server exited with {self.process.returncode}:\n{self.log.read_text()}')
      with contextlib.suppress(httpx2.HTTPError):
        if httpx2.get(f'{self.url}/healthz', timeout=1, trust_env=False).status_code == httpx2.codes.OK:
          return
      time.sleep(0.2)
    pytest.fail(f'server not healthy after {START_TIMEOUT} s:\n{self.log.read_text()}')

  def stop(self) -> None:
    if self.process is None or self.process.poll() is not None:
      return
    os.killpg(self.process.pid, signal.SIGTERM)
    try:
      self.process.wait(timeout=15)
    except subprocess.TimeoutExpired:
      os.killpg(self.process.pid, signal.SIGKILL)
      self.process.wait()

  def set_up(self) -> None:
    """Create the admin (CLI), point the upstream at the fake and create an API key (web API, as the UI does)."""
    one_time = secrets.token_urlsafe(8)  # no password rules for the initial admin; it must be changed at the first sign-in
    created = subprocess.run(  # noqa: S603  # fixed command
      [str(BIN / 'pythia'), 'create-admin', '--email', EMAIL, '--full-name', 'Admin', '--password-stdin'],
      cwd=ROOT,
      env=self.env,
      input=f'{one_time}\n',
      capture_output=True,
      text=True,
      check=False,
    )
    assert created.returncode == 0, created.stderr
    with httpx2.Client(base_url=self.url, trust_env=False, headers={'Origin': self.url}) as client:
      login = client.post('/api/v1/auth/login', json={'email': EMAIL, 'password': one_time})
      assert login.status_code == httpx2.codes.OK, login.text
      assert login.json()['restriction'] == 'password_change'
      client.headers['X-CSRF-Token'] = login.json()['csrf_token']
      changed = client.put('/api/v1/me/password', json={'current_password': one_time, 'new_password': f'E2e-{secrets.token_urlsafe(16)}!1a'})
      assert changed.status_code == httpx2.codes.NO_CONTENT, changed.text
      upstream = {
        'enabled': True,
        'url': self.upstream.index,
        'username': None,
        'password': None,
        'clear_password': False,
        'proxy': None,
        'timeout_seconds': 10,
        'page_ttl_seconds': 0,  # every page request revalidates: lets tests see the stale fallback
      }
      response = client.put('/api/v1/settings/upstream', json=upstream)
      assert response.status_code == httpx2.codes.OK, response.text
      key = client.post('/api/v1/me/api-keys', json={'name': 'e2e'})
      assert key.status_code == httpx2.codes.CREATED, key.text
      self.token = key.json()['token']


@contextlib.contextmanager
def _instance(folder: pathlib.Path, *, read_mode: str) -> Generator[Instance]:
  with _fake_upstream() as upstream:
    instance = Instance(folder, upstream, read_mode=read_mode)
    try:
      instance.start()
      instance.set_up()
      yield instance
    finally:
      instance.stop()


@pytest.fixture(scope='module')
def public(tmp_path_factory: pytest.TempPathFactory) -> Generator[Instance]:
  with _instance(tmp_path_factory.mktemp('public'), read_mode='public') as instance:
    yield instance


@pytest.fixture(scope='module')
def private(tmp_path_factory: pytest.TempPathFactory) -> Generator[Instance]:
  with _instance(tmp_path_factory.mktemp('private'), read_mode='authenticated') as instance:
    yield instance


# --- uv ----------------------------------------------------------------------------------------------------------------
def _uv(folder: pathlib.Path, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
  """Run uv with its own fresh cache and no user configuration."""
  cache = folder / f'uv-cache-{secrets.token_hex(4)}'
  uv_env = _clean_environ() | {'UV_NO_CONFIG': '1', 'UV_CACHE_DIR': str(cache), 'UV_PYTHON_DOWNLOADS': 'never', 'UV_NO_PROGRESS': '1'} | (env or {})
  if UV is None:
    pytest.fail('uv not found: run the tests with `uv run pytest -m e2e` or put uv on PATH')
  return subprocess.run([UV, *args], cwd=folder, env=uv_env, capture_output=True, text=True, check=False)  # noqa: S603  # fixed command


def _dist_folder(folder: pathlib.Path) -> pathlib.Path:
  dist = folder / 'dist'
  dist.mkdir(exist_ok=True)
  for name, content in (APP_WHEEL, APP_SDIST):
    (dist / name).write_bytes(content)
  return dist


def _publish(instance: Instance, folder: pathlib.Path, *extra: str) -> subprocess.CompletedProcess[str]:
  dist = _dist_folder(folder)
  return _uv(folder, 'publish', '--publish-url', f'{instance.url}/legacy/', '--token', instance.token, '--trusted-publishing', 'never', *extra, f'{dist}/*')


def _venv(folder: pathlib.Path) -> pathlib.Path:
  venv = folder / f'venv-{secrets.token_hex(4)}'
  made = _uv(folder, 'venv', '--python', sys.executable, str(venv))
  assert made.returncode == 0, made.stderr
  return venv


def _install(folder: pathlib.Path, index_url: str, *extra: str, env: dict[str, str] | None = None) -> tuple[pathlib.Path, subprocess.CompletedProcess[str]]:
  venv = _venv(folder)
  result = _uv(folder, 'pip', 'install', '--python', str(venv / 'bin' / 'python'), '--index-url', index_url, *extra, APP, env=env)
  return venv, result


def _imports(venv: pathlib.Path) -> str:
  code = 'import e2e_app, e2e_dep; print(e2e_app.VALUE + e2e_dep.VALUE)'
  return subprocess.run([str(venv / 'bin' / 'python'), '-c', code], capture_output=True, text=True, check=True).stdout.strip()  # noqa: S603


@pytest.fixture(scope='module')
def published(public: Instance, tmp_path_factory: pytest.TempPathFactory) -> Instance:
  result = _publish(public, tmp_path_factory.mktemp('publish'))
  assert result.returncode == 0, result.stderr
  return public


def test_publish_creates_the_project(published: Instance) -> None:
  page = httpx2.get(f'{published.url}/simple/{APP}/', headers={'Accept': 'application/vnd.pypi.simple.v1+json'}, trust_env=False)

  assert page.status_code == httpx2.codes.OK
  assert sorted(item['filename'] for item in page.json()['files']) == sorted([APP_WHEEL[0], APP_SDIST[0]])


def test_install_local_project_with_upstream_dependency(published: Instance, tmp_path: pathlib.Path) -> None:
  venv, result = _install(tmp_path, f'{published.url}/simple/')

  assert result.returncode == 0, result.stderr
  assert _imports(venv) == '2'

  # a second install with an empty uv cache gets the dependency from pythia's cache, not from upstream again
  venv, result = _install(tmp_path, f'{published.url}/simple/')
  assert result.returncode == 0, result.stderr
  assert len(published.upstream.file_requests(DEP_WHEEL[0])) == 1


def test_install_works_while_upstream_is_down(published: Instance, tmp_path: pathlib.Path) -> None:
  _warm, result = _install(tmp_path, f'{published.url}/simple/')
  assert result.returncode == 0, result.stderr
  published.upstream.down = True
  try:
    page = httpx2.get(f'{published.url}/simple/{DEP}/', trust_env=False)
    venv, result = _install(tmp_path, f'{published.url}/simple/')
  finally:
    published.upstream.down = False

  assert page.status_code == httpx2.codes.OK
  assert page.headers['X-Pythia-Upstream'] == 'stale'
  assert result.returncode == 0, result.stderr
  assert _imports(venv) == '2'


def test_publish_again_needs_check_url_to_skip_existing_files(published: Instance, tmp_path: pathlib.Path) -> None:
  again = _publish(published, tmp_path)
  skipped = _publish(published, tmp_path, '--check-url', f'{published.url}/simple/')

  assert again.returncode != 0
  assert 'already exists' in again.stderr.lower()
  assert skipped.returncode == 0, skipped.stderr


def test_publish_with_a_wrong_token_is_refused(public: Instance, tmp_path: pathlib.Path) -> None:
  dist = _dist_folder(tmp_path)
  result = _uv(tmp_path, 'publish', '--publish-url', f'{public.url}/legacy/', '--token', 'pyt_wrong_token', '--trusted-publishing', 'never', f'{dist}/*')

  assert result.returncode != 0
  assert '403' in result.stderr or '401' in result.stderr


# --- authenticated read mode -------------------------------------------------------------------------------------------
@pytest.fixture(scope='module')
def private_published(private: Instance, tmp_path_factory: pytest.TempPathFactory) -> Instance:
  result = _publish(private, tmp_path_factory.mktemp('publish'))
  assert result.returncode == 0, result.stderr
  return private


def test_authenticated_index_refuses_anonymous_installs(private_published: Instance, tmp_path: pathlib.Path) -> None:
  _venv_path, result = _install(tmp_path, f'{private_published.url}/simple/')

  assert result.returncode != 0
  assert '401' in result.stderr


def test_authenticated_index_with_credentials_in_the_url(private_published: Instance, tmp_path: pathlib.Path) -> None:
  index = f'http://__token__:{private_published.token}@127.0.0.1:{private_published.port}/simple/'
  venv, result = _install(tmp_path, index)

  assert result.returncode == 0, result.stderr
  assert _imports(venv) == '2'


def test_authenticated_index_with_credentials_from_the_environment(private_published: Instance, tmp_path: pathlib.Path) -> None:
  venv = _venv(tmp_path)
  env = {'UV_INDEX_PYTHIA_USERNAME': '__token__', 'UV_INDEX_PYTHIA_PASSWORD': private_published.token}
  result = _uv(tmp_path, 'pip', 'install', '--python', str(venv / 'bin' / 'python'), '--default-index', f'pythia={private_published.url}/simple/', APP, env=env)

  assert result.returncode == 0, result.stderr
  assert _imports(venv) == '2'
