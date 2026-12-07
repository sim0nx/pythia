"""Parsing upstream Simple API pages (JSON preferred, HTML fallback) into one stored shape.

A parsed page is a JSON-serialisable dict:
`{'name', 'status', 'status_reason', 'versions', 'latest', 'files': [{'filename', 'url', 'hashes', 'requires_python', 'yanked',
'upload_time', 'size', 'metadata_sha256', 'has_metadata', 'provenance', 'version'}]}` with absolute URLs.
Everything derived from a file (its `version` from the filename, `upload_time` in the API's format) is computed here,
once per fetched page, so serving a stored page never parses filenames or dates. Files without a sha256
are left out: they could not be verified (D3) nor addressed in `/files/cache/`.
"""

import datetime as dt
import functools
import html.parser
import json
import logging
import re
import urllib.parse
from typing import Any, override

from packaging import utils
from packaging.version import InvalidVersion, Version

from backend.index.negotiation import JSON_V1

logger = logging.getLogger(__name__)

SHA256 = re.compile(r'^[0-9a-f]{64}$')
# the API's own upload-time format (pypi.org sends exactly this): kept as it is, no parsing
CANONICAL_TIME = re.compile(r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}Z$')
LEGACY_FILENAME = re.compile(r'^(?P<name>.+?)-(?P<version>[0-9][^-]*?)(?:\.tar\.gz|\.tar\.bz2|\.tar\.xz|\.zip|\.tgz|\.egg|\.exe|\.msi|\.rpm|-.*)$')


class PageError(ValueError):
  """The upstream page cannot be parsed."""


def version_of(filename: str) -> str | None:
  """Version in a distribution filename (wheels, sdists, legacy formats).

  Args:
    filename: The filename.

  Returns:
    The normalized version, or None if it cannot be determined.
  """
  # fast path (a page lists thousands of files of a few hundred versions): the version part of a wheel or sdist name,
  # normalized once per distinct text; anything unusual takes the full parse below
  if filename.endswith('.whl'):
    parts = filename[:-4].split('-')
    candidate = parts[1] if len(parts) in {5, 6} else None
  elif filename.endswith('.tar.gz'):
    candidate = filename[:-7].rpartition('-')[2]
  else:
    candidate = None
  if candidate is not None and (normalized := _normalized(candidate)) is not None:
    return normalized
  try:
    if filename.endswith('.whl'):
      return str(utils.parse_wheel_filename(filename)[1])
    if filename.endswith('.tar.gz'):
      return str(utils.parse_sdist_filename(filename)[1])
  except (utils.InvalidWheelFilename, utils.InvalidSdistFilename, InvalidVersion):
    pass
  match = LEGACY_FILENAME.match(filename)
  if match is None:
    return None
  try:
    return str(Version(match.group('version')))
  except InvalidVersion:
    return None


@functools.lru_cache(maxsize=4096)
def _normalized(version: str) -> str | None:
  try:
    return str(Version(version))
  except InvalidVersion:
    return None


def _absolute(url: str, base_url: str) -> str:
  url = url.split('#', 1)[0]
  return url if url.startswith(('https://', 'http://')) else urllib.parse.urljoin(base_url, url)


def _api_time(value: object) -> str | None:
  if not isinstance(value, str):
    return None
  if CANONICAL_TIME.match(value) is not None:
    return value
  parsed = upload_time(value)
  return format_upload_time(parsed) if parsed is not None else None


def _metadata_hash(value: object) -> tuple[bool, str | None]:
  if isinstance(value, dict):
    digest = value.get('sha256')
    lowered = str(digest).lower() if isinstance(digest, str) else ''
    return True, (lowered if SHA256.match(lowered) is not None else None)
  return bool(value), None


def _file(entry: dict[str, Any], base_url: str) -> dict[str, Any] | None:
  filename = entry.get('filename')
  url = entry.get('url')
  raw_hashes = entry.get('hashes')
  hashes: dict[str, Any] = raw_hashes if isinstance(raw_hashes, dict) else {}
  sha256 = str(hashes.get('sha256', '')).lower()
  if not isinstance(filename, str) or not isinstance(url, str) or not SHA256.match(sha256) or '/' in filename:
    return None
  has_metadata, metadata_sha256 = _metadata_hash(entry.get('core-metadata', entry.get('dist-info-metadata', False)))
  yanked = entry.get('yanked', False)
  size = entry.get('size')
  provenance = entry.get('provenance')
  return {
    'filename': filename,
    'url': _absolute(url, base_url),
    'hashes': {key: str(value).lower() for key, value in hashes.items() if isinstance(value, str)},
    'requires_python': entry.get('requires-python') if isinstance(entry.get('requires-python'), str) else None,
    'yanked': yanked if isinstance(yanked, (bool, str)) else bool(yanked),
    'upload_time': _api_time(entry.get('upload-time')),
    'size': size if isinstance(size, int) else None,
    'has_metadata': has_metadata,
    'metadata_sha256': metadata_sha256,
    'provenance': _absolute(provenance, base_url) if isinstance(provenance, str) else None,
    'version': version_of(filename),
  }


def _status(value: object) -> tuple[str, str | None]:
  if isinstance(value, dict):
    status = value.get('status')
    reason = value.get('reason')
    known = str(status) if status in {'active', 'archived', 'quarantined', 'deprecated'} else 'active'
    return known, (str(reason) if isinstance(reason, str) else None)
  return 'active', None


def _versions(files: list[dict[str, Any]], listed: object) -> list[str]:
  values = {str(item) for item in listed} if isinstance(listed, list) else {item['version'] for item in files if item['version'] is not None}

  def order(value: str) -> tuple[int, Version | str]:
    try:
      return (0, Version(value))
    except InvalidVersion:
      return (1, value)

  return sorted(values, key=order)


def latest(versions: list[str]) -> str | None:
  """The newest final release of a sorted version list (the newest pre-release if there is none).

  Args:
    versions: Versions, oldest first.

  Returns:
    The version, or None for an empty list.
  """
  for value in reversed(versions):
    try:
      if not Version(value).is_prerelease:
        return value
    except InvalidVersion:
      continue
  return versions[-1] if versions else None


def _page(name: str, status: str, reason: str | None, versions: list[str], files: list[dict[str, Any]]) -> dict[str, Any]:
  return {'name': name, 'status': status, 'status_reason': reason, 'versions': versions, 'latest': latest(versions), 'files': files}


def parse_json(body: bytes, base_url: str, name: str) -> dict[str, Any]:
  """Parse a JSON project page (`application/vnd.pypi.simple.v1+json`).

  Args:
    body: Response body.
    base_url: URL the page was fetched from (relative URLs are resolved against it).
    name: Normalized project name.

  Returns:
    The parsed page.

  Raises:
    PageError: If the body is not a valid page.
  """
  try:
    data = json.loads(body)
  except (ValueError, UnicodeDecodeError) as exc:
    raise PageError(f'invalid JSON: {exc}') from exc
  if not isinstance(data, dict) or not isinstance(data.get('files'), list):
    raise PageError('not a project page')
  files = [parsed for entry in data['files'] if isinstance(entry, dict) and (parsed := _file(entry, base_url)) is not None]
  skipped = len(data['files']) - len(files)
  if skipped:
    logger.info('upstream page of %s: %d files without sha256 left out', name, skipped)
  status, reason = _status(data.get('project-status'))
  return _page(name, status, reason, _versions(files, data.get('versions')), files)


class _LinkParser(html.parser.HTMLParser):
  def __init__(self) -> None:
    super().__init__(convert_charrefs=True)
    self.links: list[dict[str, str | None]] = []
    self.meta: dict[str, str] = {}
    self._current: dict[str, str | None] | None = None
    self._text: list[str] = []

  @override
  def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
    attributes = dict(attrs)
    if tag == 'a' and attributes.get('href') is not None:
      self._current, self._text = attributes, []
    elif tag == 'meta' and attributes.get('name') is not None and attributes.get('content') is not None:
      self.meta[str(attributes['name'])] = str(attributes['content'])

  @override
  def handle_data(self, data: str) -> None:
    if self._current is not None:
      self._text.append(data)

  @override
  def handle_endtag(self, tag: str) -> None:
    if tag == 'a' and self._current is not None:
      self._current['__text__'] = ''.join(self._text).strip()
      self.links.append(self._current)
      self._current = None


def _html_entry(link: dict[str, str | None]) -> dict[str, Any]:
  href = str(link['href'])
  url, _, fragment = href.partition('#')
  algorithm, _, digest = fragment.partition('=')
  path_name = urllib.parse.unquote(urllib.parse.urlsplit(url).path.rsplit('/', 1)[-1])
  entry: dict[str, Any] = {'filename': link.get('__text__') or path_name, 'url': url, 'hashes': {algorithm: digest} if digest else {}}
  if link.get('data-requires-python') is not None:
    entry['requires-python'] = link['data-requires-python']
  if 'data-yanked' in link:
    entry['yanked'] = link['data-yanked'] or True
  metadata = link.get('data-core-metadata', link.get('data-dist-info-metadata'))
  if metadata is not None:
    meta_algorithm, _, meta_digest = metadata.partition('=')
    entry['core-metadata'] = {meta_algorithm: meta_digest} if meta_digest else True
  elif 'data-core-metadata' in link or 'data-dist-info-metadata' in link:
    entry['core-metadata'] = True
  provenance = link.get('data-provenance')
  if provenance is not None and provenance:
    entry['provenance'] = provenance
  return entry


def parse_html(body: bytes, base_url: str, name: str) -> dict[str, Any]:
  """Parse an HTML project page (fallback for indexes without JSON).

  Args:
    body: Response body.
    base_url: URL the page was fetched from.
    name: Normalized project name.

  Returns:
    The parsed page (no upload times or sizes: HTML does not carry them).
  """
  parser = _LinkParser()
  parser.feed(body.decode('utf-8', errors='replace'))
  entries = [_html_entry(link) for link in parser.links]
  files = [parsed for entry in entries if (parsed := _file(entry, base_url)) is not None]
  status = parser.meta.get('pypi:project-status')
  marker = {'status': status, 'reason': parser.meta.get('pypi:project-status-reason')} if status is not None else None
  status_value, reason = _status(marker)
  return _page(name, status_value, reason, _versions(files, None), files)


def parse(body: bytes, content_type: str, base_url: str, name: str) -> dict[str, Any]:
  """Parse a page by its content type.

  Args:
    body: Response body.
    content_type: Response Content-Type.
    base_url: URL the page was fetched from.
    name: Normalized project name.

  Returns:
    The parsed page.
  """
  media_type = content_type.split(';', 1)[0].strip().lower()
  if media_type in {JSON_V1, 'application/json'}:
    return parse_json(body, base_url, name)
  return parse_html(body, base_url, name)


def upload_time(value: str | None) -> dt.datetime | None:
  """Parse an upload-time value.

  Args:
    value: ISO 8601 text such as `2024-01-02T03:04:05.123456Z`.

  Returns:
    An aware UTC datetime, or None.
  """
  if value is None:
    return None
  try:
    parsed = dt.datetime.fromisoformat(value)
  except ValueError:
    return None
  return parsed.replace(tzinfo=dt.UTC) if parsed.tzinfo is None else parsed.astimezone(dt.UTC)


def format_upload_time(value: dt.datetime) -> str:
  """An upload time in the Simple API's format (`yyyy-mm-ddThh:mm:ss.ffffffZ`).

  Args:
    value: An aware datetime.

  Returns:
    The text.
  """
  return value.astimezone(dt.UTC).strftime('%Y-%m-%dT%H:%M:%S.%fZ')


def current(entry: dict[str, Any]) -> dict[str, Any]:
  """A stored file entry in the current shape (pages stored before `version` existed are completed on the fly).

  Args:
    entry: A file entry of a stored page.

  Returns:
    The entry, with `version` and a normalized `upload_time`.
  """
  if 'version' in entry:
    return entry
  uploaded = upload_time(entry['upload_time'])
  return entry | {'version': version_of(entry['filename']), 'upload_time': format_upload_time(uploaded) if uploaded is not None else None}
