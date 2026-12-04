"""Build small wheels and sdists in memory, and upload them like twine does."""

import base64
import hashlib
import io
import tarfile
import zipfile

import httpx2


def core_metadata(name: str, version: str, *, metadata_version: str = '2.4', extra: str = '', description: str | None = None) -> str:
  text = f'Metadata-Version: {metadata_version}\nName: {name}\nVersion: {version}\nSummary: The {name} project\n{extra}'
  if description is not None:
    text += f'\n{description}'
  return text


def wheel(
  name: str = 'demo',
  version: str = '1.0',
  *,
  tag: str = 'py3-none-any',
  metadata: str | None = None,
  filename: str | None = None,
  dist_info: str | None = None,
  skip: frozenset[str] = frozenset(),
) -> tuple[str, bytes]:
  """A wheel; `metadata` replaces the METADATA text, `skip` leaves out dist-info files (METADATA, WHEEL)."""
  stem = f'{name.replace("-", "_")}-{version}'
  folder = dist_info or f'{stem}.dist-info'
  buffer = io.BytesIO()
  with zipfile.ZipFile(buffer, 'w') as archive:
    archive.writestr(f'{name.replace("-", "_")}/__init__.py', 'VALUE = 1\n')
    if 'METADATA' not in skip:
      archive.writestr(f'{folder}/METADATA', metadata if metadata is not None else core_metadata(name, version))
    if 'WHEEL' not in skip:
      archive.writestr(f'{folder}/WHEEL', 'Wheel-Version: 1.0\nGenerator: tests\nRoot-Is-Purelib: true\nTag: py3-none-any\n')
    archive.writestr(f'{folder}/RECORD', '')
  return filename or f'{stem}-{tag}.whl', buffer.getvalue()


def sdist(
  name: str = 'demo', version: str = '1.0', *, metadata: str | None = None, metadata_version: str = '2.4', filename: str | None = None
) -> tuple[str, bytes]:
  """A `.tar.gz` sdist with `<name>-<version>/PKG-INFO`."""
  stem = f'{name.replace("-", "_").lower()}-{version}'
  buffer = io.BytesIO()
  with tarfile.open(fileobj=buffer, mode='w:gz') as archive:
    for member, text in (
      (f'{stem}/pyproject.toml', '[project]\n'),
      (f'{stem}/PKG-INFO', metadata if metadata is not None else core_metadata(name, version, metadata_version=metadata_version)),
    ):
      data = text.encode()
      info = tarfile.TarInfo(member)
      info.size = len(data)
      archive.addfile(info, io.BytesIO(data))
  return filename or f'{stem}.tar.gz', buffer.getvalue()


def basic(token: str, username: str = '__token__') -> dict[str, str]:
  return {'Authorization': 'Basic ' + base64.b64encode(f'{username}:{token}'.encode()).decode()}


def bearer(token: str) -> dict[str, str]:
  return {'Authorization': f'Bearer {token}'}


async def upload(
  client: httpx2.AsyncClient,
  token: str | None,
  dist: tuple[str, bytes],
  *,
  path: str = '/legacy/',
  digests: bool = True,
  extra: dict[str, str] | None = None,
) -> httpx2.Response:
  """POST a file like twine: name/version/filetype come from the filename; `extra` adds or overrides form fields."""
  filename, data = dist
  is_wheel = filename.endswith('.whl')
  stem = filename.removesuffix('.whl').removesuffix('.tar.gz')
  name, version = stem.split('-')[:2]
  form = {
    ':action': 'file_upload',
    'protocol_version': '1',
    'name': name,
    'version': version,
    'filetype': 'bdist_wheel' if is_wheel else 'sdist',
    'pyversion': 'py3' if is_wheel else 'source',
    'metadata_version': '2.4',
  }
  if digests:
    form['sha256_digest'] = hashlib.sha256(data).hexdigest()
    form['md5_digest'] = hashlib.md5(data, usedforsecurity=False).hexdigest()
    form['blake2_256_digest'] = hashlib.blake2b(data, digest_size=32).hexdigest()
  form |= extra or {}
  headers = (basic(token) if token is not None else {}) | {'User-Agent': 'twine/6.2.0'}
  return await client.post(path, data=form, files={'content': (filename, data, 'application/octet-stream')}, headers=headers)
