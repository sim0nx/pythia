"""Simple Repository API serialization (HTML and JSON, api-version 1.4)."""

import dataclasses
import datetime as dt
import html
import json

from backend.index.negotiation import JSON_V1

API_VERSION = '1.4'


@dataclasses.dataclass(frozen=True)
class SimpleFile:
  """A file entry of a project detail page.

  Attributes:
    filename: The filename.
    url: Download URL.
    sha256: SHA-256 hex digest.
    size: Size in bytes (unknown for some upstream files).
    upload_time: Upload time (UTC), or already as text in the API's format (stored upstream pages).
    requires_python: Requires-Python, if any.
    metadata_sha256: SHA-256 of the core metadata file, if one is served.
    yanked: False, True (no reason) or the reason.
    has_metadata: A core metadata file is served even though its hash is unknown (upstream pages).
    provenance_url: URL of the provenance document (PEP 740), if any.
    other_hashes: Further digests announced by upstream (e.g. `blake2b_256`).
  """

  filename: str
  url: str
  sha256: str
  size: int | None
  upload_time: dt.datetime | str | None
  requires_python: str | None
  metadata_sha256: str | None
  yanked: bool | str
  has_metadata: bool = False
  provenance_url: str | None = None
  other_hashes: dict[str, str] = dataclasses.field(default_factory=dict)


@dataclasses.dataclass(frozen=True)
class SimpleProject:
  """A project detail page.

  Attributes:
    name: Normalized name.
    status: Project status marker.
    status_reason: Optional reason.
    versions: All versions, oldest first.
    files: The files (empty for quarantined projects).
  """

  name: str
  status: str
  status_reason: str | None
  versions: list[str]
  files: list[SimpleFile]


def _upload_time(value: dt.datetime | str) -> str:
  return value if isinstance(value, str) else value.astimezone(dt.UTC).strftime('%Y-%m-%dT%H:%M:%S.%fZ')


def _page(title: str, head: str, body: str) -> str:
  return (
    '<!DOCTYPE html>\n<html>\n  <head>\n'
    f'    <meta name="pypi:repository-version" content="{API_VERSION}">\n{head}'
    f'    <title>{html.escape(title)}</title>\n  </head>\n  <body>\n{body}  </body>\n</html>\n'
  )


def project_list(projects: list[tuple[str, str]], content_type: str) -> str:
  """The root page `/simple/`.

  Args:
    projects: (display name, normalized name) pairs.
    content_type: The negotiated content type.

  Returns:
    The body.
  """
  if content_type == JSON_V1:
    return json.dumps({'meta': {'api-version': API_VERSION}, 'projects': [{'name': name} for name, _ in projects]})
  links = ''.join(f'    <a href="/simple/{html.escape(normalized)}/">{html.escape(name)}</a>\n' for name, normalized in projects)
  return _page('Simple index', '', links)


def _file_json(item: SimpleFile) -> dict[str, object]:
  entry: dict[str, object] = {'filename': item.filename, 'url': item.url, 'hashes': item.other_hashes | {'sha256': item.sha256}}
  if item.size is not None:
    entry['size'] = item.size
  if item.requires_python is not None:
    entry['requires-python'] = item.requires_python
  metadata: dict[str, str] | bool = {'sha256': item.metadata_sha256} if item.metadata_sha256 is not None else item.has_metadata
  entry['core-metadata'] = metadata
  entry['dist-info-metadata'] = metadata
  entry['yanked'] = item.yanked
  if item.upload_time is not None:
    entry['upload-time'] = _upload_time(item.upload_time)
  if item.provenance_url is not None:
    entry['provenance'] = item.provenance_url
  return entry


def _file_html(item: SimpleFile) -> str:
  attributes = [f'href="{html.escape(item.url)}#sha256={item.sha256}"']
  if item.requires_python is not None:
    attributes.append(f'data-requires-python="{html.escape(item.requires_python)}"')
  if item.metadata_sha256 is not None or item.has_metadata:
    value = f'sha256={item.metadata_sha256}' if item.metadata_sha256 is not None else 'true'
    attributes.append(f'data-core-metadata="{value}"')
    attributes.append(f'data-dist-info-metadata="{value}"')
  if item.yanked is True:
    attributes.append('data-yanked=""')
  elif item.yanked:
    attributes.append(f'data-yanked="{html.escape(item.yanked)}"')
  if item.provenance_url is not None:
    attributes.append(f'data-provenance="{html.escape(item.provenance_url)}"')
  return f'    <a {" ".join(attributes)}>{html.escape(item.filename)}</a><br>\n'


def project_detail(project: SimpleProject, content_type: str) -> str:
  """A project page `/simple/<project>/`.

  Args:
    project: The project.
    content_type: The negotiated content type.

  Returns:
    The body.
  """
  if content_type == JSON_V1:
    status: dict[str, str] = {'status': project.status}
    if project.status_reason is not None and project.status_reason:
      status['reason'] = project.status_reason
    return json.dumps(
      {
        'meta': {'api-version': API_VERSION},
        'name': project.name,
        'project-status': status,
        'versions': project.versions,
        'files': [_file_json(item) for item in project.files],
      }
    )
  head = ''
  if project.status != 'active':
    head += f'    <meta name="pypi:project-status" content="{html.escape(project.status)}">\n'
    if project.status_reason is not None and project.status_reason:
      head += f'    <meta name="pypi:project-status-reason" content="{html.escape(project.status_reason)}">\n'
  body = f'    <h1>Links for {html.escape(project.name)}</h1>\n' + ''.join(_file_html(item) for item in project.files)
  return _page(f'Links for {project.name}', head, body)
