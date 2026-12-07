"""Inspecting uploaded distributions (D50): filename rules, archive structure and core metadata.

Strict as pypi.org: wheels and `.tar.gz` sdists only, sdist filenames per PEP 625, core metadata validated with
`packaging` and matched against the filename.
"""

import dataclasses
import tarfile
import zipfile
from typing import Any, BinaryIO

from packaging import metadata, utils
from packaging.version import InvalidVersion, Version

from backend.db.models import PackageType
from backend.index import names

MAX_METADATA_BYTES = 16 * 1024 * 1024
# sdists are gzip streams: reaching PKG-INFO means decompressing everything stored before it, so the scan is bounded
# by a multiple of the compressed size (source compresses far less; a gzip bomb far more), at least / at most a fixed size
MAX_SDIST_MEMBERS = 100_000
SDIST_SCAN_RATIO = 20
MIN_SDIST_SCAN_BYTES = 512 * 1024 * 1024
MAX_SDIST_SCAN_BYTES = 8 * 1024 * 1024 * 1024


class InvalidDistributionError(ValueError):
  """The upload is not an acceptable distribution; the message is shown to the uploader."""


@dataclasses.dataclass(frozen=True)
class Inspected:
  """What an uploaded distribution contains.

  Attributes:
    packagetype: Wheel or sdist.
    name: Project name from the core metadata.
    version: Version from the core metadata.
    metadata_bytes: The raw core metadata file (wheel `METADATA` or sdist `PKG-INFO`).
    core_metadata: Parsed metadata (raw, JSON-serialisable).
    serve_metadata: Whether the metadata file is served as `<file>.metadata` (wheels; sdists from 2.2, D29).
  """

  packagetype: PackageType
  name: str
  version: Version
  metadata_bytes: bytes
  core_metadata: dict[str, Any]
  serve_metadata: bool


def _parse_filename(filename: str) -> tuple[PackageType, str, Version]:
  if '/' in filename or '\\' in filename or filename != filename.strip():
    raise InvalidDistributionError(f'Invalid filename: {filename!r}')
  if filename.endswith('.whl'):
    try:
      name, version, _build, _tags = utils.parse_wheel_filename(filename)
    except (utils.InvalidWheelFilename, ValueError) as exc:
      raise InvalidDistributionError(f'Invalid wheel filename: {exc}') from exc
    return PackageType.WHEEL, str(name), version
  if filename.endswith('.tar.gz'):
    try:
      name, version = utils.parse_sdist_filename(filename)
    except (utils.InvalidSdistFilename, ValueError) as exc:
      raise InvalidDistributionError(f'Invalid sdist filename: {exc}') from exc
    expected = f'{str(name).replace("-", "_")}-{version}.tar.gz'
    if filename != expected:
      raise InvalidDistributionError(f'Invalid sdist filename {filename!r}: must be normalized as {expected!r} (PEP 625)')
    return PackageType.SDIST, str(name), version
  raise InvalidDistributionError('Invalid file extension: only wheels (.whl) and source distributions (.tar.gz) are accepted')


def _is_dist_info_of(folder: str, name: str, version: Version) -> bool:
  stem, _, folder_version = folder.removesuffix('.dist-info').rpartition('-')
  try:
    return names.normalize(stem) == name and Version(folder_version) == version
  except InvalidVersion:
    return False


def _wheel_metadata(source: BinaryIO, name: str, version: Version) -> bytes:
  try:
    source.seek(0)
    with zipfile.ZipFile(source) as archive:
      members = {info.filename: info for info in archive.infolist()}
      folders = {member.split('/', 1)[0] for member in members if '/' in member and member.split('/', 1)[0].endswith('.dist-info')}
      found = [folder for folder in folders if _is_dist_info_of(folder, name, version)]
      if len(found) != 1:
        raise InvalidDistributionError('Wheel has no single .dist-info folder matching its filename')
      info = members.get(f'{found[0]}/METADATA')
      if info is None or f'{found[0]}/WHEEL' not in members:
        raise InvalidDistributionError('Wheel has no METADATA or WHEEL file')
      if info.file_size > MAX_METADATA_BYTES:
        raise InvalidDistributionError('Wheel METADATA is too large')
      return archive.read(info)
  except (zipfile.BadZipFile, OSError, EOFError, RuntimeError) as exc:
    raise InvalidDistributionError(f'Invalid wheel: {exc}') from exc


def _scan_limit(source: BinaryIO) -> int:
  compressed = source.seek(0, 2)
  return min(max(compressed * SDIST_SCAN_RATIO, MIN_SDIST_SCAN_BYTES), MAX_SDIST_SCAN_BYTES)


def _sdist_metadata(source: BinaryIO, filename: str) -> bytes:
  expected = filename.removesuffix('.tar.gz') + '/PKG-INFO'
  try:
    limit = _scan_limit(source)
    source.seek(0)
    with tarfile.open(fileobj=source, mode='r:gz') as archive:
      for count, member in enumerate(archive):
        if count >= MAX_SDIST_MEMBERS:
          break
        if member.name.removeprefix('./') == expected:
          if not member.isfile() or member.size > MAX_METADATA_BYTES:
            raise InvalidDistributionError('Invalid PKG-INFO in sdist')
          extracted = archive.extractfile(member)
          if extracted is None:
            raise InvalidDistributionError('Invalid PKG-INFO in sdist')
          return extracted.read()
        # checked before tarfile moves on: moving past a member decompresses its data, however large it claims to be
        if member.offset_data + member.size > limit:
          raise InvalidDistributionError(f'Sdist has no {expected} within the first {limit // (1024 * 1024)} MiB of its content')
  except (tarfile.TarError, OSError, EOFError) as exc:
    raise InvalidDistributionError(f'Invalid sdist: {exc}') from exc
  raise InvalidDistributionError(f'Sdist has no {expected}')


def core_metadata(source: BinaryIO, filename: str) -> bytes:
  """The core metadata file of a wheel or `.tar.gz` sdist, without validating it (blocking; for cached upstream files).

  Args:
    source: The distribution (seekable).
    filename: Its filename (wheels: name and version locate the `.dist-info` folder).

  Returns:
    The METADATA or PKG-INFO bytes.

  Raises:
    InvalidDistributionError: If the file is no wheel or sdist, or has no readable metadata.
  """
  if filename.endswith('.whl'):
    try:
      name, version, _build, _tags = utils.parse_wheel_filename(filename)
    except (utils.InvalidWheelFilename, ValueError) as exc:
      raise InvalidDistributionError(f'Invalid wheel filename: {exc}') from exc
    return _wheel_metadata(source, str(name), version)
  if filename.endswith('.tar.gz'):
    return _sdist_metadata(source, filename)
  raise InvalidDistributionError('only wheels and .tar.gz sdists carry readable metadata')


def _validate(data: bytes) -> tuple[metadata.Metadata, dict[str, Any]]:
  raw, unparsed = metadata.parse_email(data)
  if unparsed:
    raise InvalidDistributionError(f'Invalid core metadata: unrecognized or malformed fields: {", ".join(sorted(unparsed))}')
  try:
    parsed = metadata.Metadata.from_raw(raw, validate=True)
  except ExceptionGroup as group:
    messages = '; '.join(str(exc) for exc in group.exceptions)
    raise InvalidDistributionError(f'Invalid core metadata: {messages}') from group
  except (metadata.InvalidMetadata, ValueError) as exc:
    raise InvalidDistributionError(f'Invalid core metadata: {exc}') from exc
  return parsed, dict(raw)


def inspect(source: BinaryIO, filename: str) -> Inspected:
  """Check an uploaded file and extract its core metadata (blocking; run in a worker thread).

  Args:
    source: The uploaded file (seekable).
    filename: Its filename as uploaded.

  Returns:
    What it contains.

  Raises:
    InvalidDistributionError: If the file is not acceptable.
  """
  packagetype, file_name, file_version = _parse_filename(filename)
  data = _wheel_metadata(source, file_name, file_version) if packagetype == PackageType.WHEEL else _sdist_metadata(source, filename)
  parsed, raw = _validate(data)
  if names.normalize(parsed.name) != file_name:
    raise InvalidDistributionError(f'Metadata name {parsed.name!r} does not match the filename')
  if parsed.version != file_version:
    raise InvalidDistributionError(f'Metadata version {parsed.version} does not match the filename')
  if parsed.version.local is not None:
    raise InvalidDistributionError(f'Local versions are not allowed: {parsed.version}')
  serve = packagetype == PackageType.WHEEL or Version(parsed.metadata_version) >= Version('2.2')
  return Inspected(packagetype=packagetype, name=parsed.name, version=parsed.version, metadata_bytes=data, core_metadata=raw, serve_metadata=serve)
