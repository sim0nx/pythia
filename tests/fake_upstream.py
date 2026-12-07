"""A fake upstream index (pypi.org-like JSON Simple API, files on another host) for httpx2.MockTransport."""

import dataclasses
import datetime as dt
import gzip
import hashlib
import html
import json
from typing import Any

import httpx2

INDEX = 'https://pypi.org/simple/'
FILES = 'https://files.example.org/packages/'
PROVENANCE = 'https://files.example.org/provenance/'


@dataclasses.dataclass
class FakeFile:
  filename: str
  content: bytes
  upload_time: dt.datetime | None = None
  metadata: bytes | None = None
  provenance: bytes | None = None
  yanked: bool | str = False
  requires_python: str | None = None
  # serve other bytes than announced (hash mismatch)
  corrupt: bool = False
  # send the file gzip-encoded (Content-Encoding), as some mirrors do
  gzip: bool = False


@dataclasses.dataclass
class FakeProject:
  files: list[FakeFile]
  status: str | None = None
  status_reason: str | None = None


class FakeUpstream:
  """Projects by normalized name; `down` makes every request fail; `requests` records what was asked.

  The URLs default to pypi.org-like hosts (for httpx2.MockTransport); a real server (tests/test_e2e.py) passes its own.
  """

  def __init__(self, index: str = INDEX, files: str = FILES, provenance: str = PROVENANCE) -> None:
    self.index = index
    self.files = files
    self.provenance = provenance
    self.projects: dict[str, FakeProject] = {}
    self.down = False
    self.html_only = False
    self.requests: list[httpx2.Request] = []

  def add(self, name: str, *files: FakeFile, status: str | None = None, status_reason: str | None = None) -> FakeProject:
    project = FakeProject(list(files), status, status_reason)
    self.projects[name] = project
    return project

  def page_requests(self, name: str) -> list[httpx2.Request]:
    return [request for request in self.requests if str(request.url) == f'{self.index}{name}/']

  def file_requests(self, filename: str) -> list[httpx2.Request]:
    return [request for request in self.requests if str(request.url) == f'{self.files}{filename}']

  def _entry(self, item: FakeFile) -> dict[str, Any]:
    entry: dict[str, Any] = {
      'filename': item.filename,
      'url': f'{self.files}{item.filename}',
      'hashes': {'sha256': hashlib.sha256(item.content).hexdigest()},
      'size': len(item.content),
      'yanked': item.yanked,
    }
    if item.requires_python is not None:
      entry['requires-python'] = item.requires_python
    if item.upload_time is not None:
      entry['upload-time'] = item.upload_time.strftime('%Y-%m-%dT%H:%M:%S.%fZ')
    if item.metadata is not None:
      entry['core-metadata'] = {'sha256': hashlib.sha256(item.metadata).hexdigest()}
    if item.provenance is not None:
      entry['provenance'] = f'{self.provenance}{item.filename}'
    return entry

  def _page(self, name: str, project: FakeProject) -> httpx2.Response:
    if self.html_only:
      links = ''.join(
        f'<a href="{self.files}{item.filename}#sha256={hashlib.sha256(item.content).hexdigest()}"'
        + (f' data-yanked="{html.escape(item.yanked)}"' if isinstance(item.yanked, str) else ' data-yanked' if item.yanked else '')
        + f'>{item.filename}</a>'
        for item in project.files
      )
      links += f'<a href="{self.files}nohash-1.0.tar.gz">nohash-1.0.tar.gz</a>'
      body = f'<!DOCTYPE html><html><head><meta name="pypi:repository-version" content="1.0"></head><body>{links}</body></html>'.encode()
      return httpx2.Response(200, content=body, headers={'Content-Type': 'text/html'})
    data: dict[str, Any] = {'meta': {'api-version': '1.4'}, 'name': name, 'files': [self._entry(item) for item in project.files]}
    if project.status is not None:
      data['project-status'] = {'status': project.status} | ({'reason': project.status_reason} if project.status_reason is not None else {})
    body = json.dumps(data).encode()
    etag = f'"{hashlib.sha256(body).hexdigest()[:16]}"'
    return httpx2.Response(200, content=body, headers={'Content-Type': 'application/vnd.pypi.simple.v1+json', 'ETag': etag})

  def handle(self, request: httpx2.Request) -> httpx2.Response:
    self.requests.append(request)
    if self.down:
      raise httpx2.ConnectError('upstream down', request=request)
    url = str(request.url)
    if url.startswith(self.index):
      name = url.removeprefix(self.index).strip('/')
      project = self.projects.get(name)
      if project is None:
        return httpx2.Response(404)
      response = self._page(name, project)
      if response.headers.get('etag') is not None and request.headers.get('if-none-match') == response.headers['etag']:
        return httpx2.Response(304, headers={'ETag': response.headers['etag']})
      return response
    return self._file(url)

  def _file(self, url: str) -> httpx2.Response:
    for project in self.projects.values():
      for item in project.files:
        if url == f'{self.files}{item.filename}' and item.gzip:
          body = gzip.compress(item.content)
          return httpx2.Response(200, content=body, headers={'Content-Length': str(len(body)), 'Content-Encoding': 'gzip'})
        if url == f'{self.files}{item.filename}':
          return httpx2.Response(
            200, content=item.content + (b'tampered' if item.corrupt else b''), headers={'Content-Length': str(len(item.content) + (8 if item.corrupt else 0))}
          )
        if url == f'{self.files}{item.filename}.metadata' and item.metadata is not None:
          return httpx2.Response(200, content=item.metadata)
        if url == f'{self.provenance}{item.filename}' and item.provenance is not None:
          return httpx2.Response(200, content=item.provenance)
    return httpx2.Response(404)
