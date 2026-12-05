"""HTTP access to the upstream index (httpx2, async): project pages, file downloads.

Credentials are sent only to the index's own origin (files usually live on another host, e.g. files.pythonhosted.org).
"""

import asyncio
import contextlib
import dataclasses
import urllib.parse
from collections.abc import AsyncGenerator
from typing import Any

import httpx2

from backend import __version__
from backend.security.secretbox import SecretBox
from backend.upstream import pages
from backend.upstream.config import UpstreamConfig

PAGE_ACCEPT = 'application/vnd.pypi.simple.v1+json, application/vnd.pypi.simple.v1+html;q=0.2, text/html;q=0.01'
USER_AGENT = f'pythia/{__version__}'
MAX_PAGE_BYTES = 64 * 1024 * 1024
MAX_SMALL_FILE_BYTES = 64 * 1024 * 1024


class UpstreamUnavailableError(Exception):
  """Upstream could not be reached or answered with an error."""


@dataclasses.dataclass(frozen=True)
class PageResult:
  """Outcome of a page request.

  Attributes:
    status: `ok`, `not_modified` or `not_found`.
    page: The parsed page (for `ok`).
    etag: The response's ETag.
  """

  status: str
  page: dict[str, Any] | None = None
  etag: str | None = None


def _origin(url: str) -> tuple[str, str]:
  parts = urllib.parse.urlsplit(url)
  return parts.scheme, parts.netloc


class UpstreamClient:
  """Shared async client; rebuilt when the upstream configuration changes.

  Args:
    secretbox: Master-key encryption (to decrypt the upstream password).
    transport: Optional transport (tests).
  """

  def __init__(self, secretbox: SecretBox, transport: httpx2.AsyncBaseTransport | None = None) -> None:
    self.secretbox = secretbox
    self.transport = transport
    self._client: httpx2.AsyncClient | None = None
    self._key: str | None = None

  def _client_for(self, config: UpstreamConfig) -> httpx2.AsyncClient:
    key = config.model_dump_json(include={'proxy', 'timeout_seconds'})
    if self._client is None or self._key != key:
      # the previous client is left to the garbage collector: requests in flight may still use it
      self._client = httpx2.AsyncClient(
        transport=self.transport,
        proxy=config.proxy if self.transport is None else None,
        timeout=httpx2.Timeout(config.timeout_seconds),
        follow_redirects=True,
        headers={'User-Agent': USER_AGENT},
      )
      self._key = key
    return self._client

  def _auth(self, config: UpstreamConfig, url: str) -> httpx2.BasicAuth | None:
    if config.username is None or _origin(url) != _origin(config.url):
      return None
    return httpx2.BasicAuth(config.username, config.password(self.secretbox) or '')

  async def close(self) -> None:
    """Close the client."""
    if self._client is not None:
      await self._client.aclose()
      self._client = None

  async def fetch_page(self, config: UpstreamConfig, name: str, etag: str | None = None) -> PageResult:
    """Fetch a project page, conditionally if an ETag is known.

    Args:
      config: Upstream configuration.
      name: Normalized project name.
      etag: ETag of the stored copy.

    Returns:
      The result.

    Raises:
      UpstreamUnavailableError: On network errors, 5xx, other unexpected statuses or unparsable pages.
    """
    url = f'{config.url}{urllib.parse.quote(name)}/'
    headers = {'Accept': PAGE_ACCEPT} | ({'If-None-Match': etag} if etag is not None else {})
    client = self._client_for(config)
    try:
      async with client.stream('GET', url, headers=headers, auth=self._auth(config, url)) as response:
        if response.status_code == 304:
          return PageResult('not_modified', etag=etag)
        if response.status_code in {404, 410}:
          return PageResult('not_found')
        if response.status_code != 200:
          raise UpstreamUnavailableError(f'upstream answered {response.status_code}')
        # read with a cap: an oversized page never ends up in memory as a whole
        body = await _read_capped(response, MAX_PAGE_BYTES, 'upstream page too large')
    except httpx2.HTTPError as exc:
      raise UpstreamUnavailableError(f'{type(exc).__name__}: {exc}') from exc
    try:
      # pages of big projects are megabytes of JSON: parsed off the event loop, which serves everyone else meanwhile
      page = await asyncio.to_thread(pages.parse, body, response.headers.get('content-type', ''), str(response.url), name)
    except pages.PageError as exc:
      raise UpstreamUnavailableError(f'unparsable upstream page: {exc}') from exc
    return PageResult('ok', page=page, etag=response.headers.get('etag'))

  @contextlib.asynccontextmanager
  async def stream(self, config: UpstreamConfig, url: str) -> AsyncGenerator[httpx2.Response]:
    """Stream a file from upstream.

    Args:
      config: Upstream configuration.
      url: Absolute file URL.

    Yields:
      The response (status 200), for `aiter_bytes()`.

    Raises:
      UpstreamUnavailableError: On network errors or a non-200 answer.
    """
    client = self._client_for(config)
    try:
      async with client.stream('GET', url, auth=self._auth(config, url)) as response:
        if response.status_code != 200:
          raise UpstreamUnavailableError(f'upstream answered {response.status_code} for {url}')
        yield response
    except httpx2.HTTPError as exc:
      raise UpstreamUnavailableError(f'{type(exc).__name__}: {exc}') from exc

  async def get_bytes(self, config: UpstreamConfig, url: str) -> bytes:
    """Download a small document (core metadata, provenance).

    Args:
      config: Upstream configuration.
      url: Absolute URL.

    Returns:
      The body.

    Raises:
      UpstreamUnavailableError: On network errors, a non-200 answer or an oversized body.
    """
    async with self.stream(config, url) as response:
      return await _read_capped(response, MAX_SMALL_FILE_BYTES, f'{url} is too large')


async def _read_capped(response: httpx2.Response, limit: int, message: str) -> bytes:
  chunks = []
  size = 0
  async for chunk in response.aiter_bytes():
    size += len(chunk)
    if size > limit:
      raise UpstreamUnavailableError(message)
    chunks.append(chunk)
  return b''.join(chunks)
