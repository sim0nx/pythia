"""Upstream connection and policies: admin settings stored in the database (credentials encrypted, master key)."""

import fnmatch
from typing import Annotated

import pydantic
from sqlalchemy.ext.asyncio import AsyncSession

from backend.index import names
from backend.security.secretbox import SecretBox
from backend.services import stored_settings
from backend.services.settings_cache import SettingsCache

UPSTREAM_SETTING = 'upstream'
POLICY_SETTING = 'upstream_policy'
PASSWORD_CONTEXT = 'upstream.password'  # noqa: S105  # secretbox context label, not a password
DEFAULT_URL = 'https://pypi.org/simple/'


def _index_url(value: str) -> str:
  if not value.startswith(('https://', 'http://')):
    raise ValueError('the upstream URL must be http(s)')
  return value if value.endswith('/') else f'{value}/'


def _patterns(values: list[str]) -> list[str]:
  # patterns match normalized names; normalize literal parts so `Foo_Bar*` means `foo-bar*`
  return sorted({names.normalize(value.replace('*', '\x00')).replace('\x00', '*') if '*' in value else names.normalize(value) for value in values})


class UpstreamConfig(pydantic.BaseModel):
  """The upstream index.

  Attributes:
    model_config: Unknown fields are an error.
    enabled: Pass-through on; when off, only local projects exist (and new names need no upstream check).
    url: Simple API root of the upstream index.
    username: HTTP Basic user, sent only to the index's own origin.
    password_encrypted: HTTP Basic password, encrypted with the master key (never returned by the API).
    proxy: Outbound HTTP proxy URL.
    timeout_seconds: Connect/read timeout of upstream requests.
    page_ttl_seconds: How long a fetched project page is served without asking upstream again.
  """

  model_config = pydantic.ConfigDict(extra='forbid')

  enabled: bool = True
  url: Annotated[str, pydantic.AfterValidator(_index_url)] = DEFAULT_URL
  username: str | None = None
  password_encrypted: str | None = None
  proxy: str | None = None
  timeout_seconds: float = pydantic.Field(default=30, gt=0, le=600)
  page_ttl_seconds: int = pydantic.Field(default=600, ge=0, le=7 * 24 * 3600)

  def password(self, secretbox: SecretBox) -> str | None:
    """The decrypted password.

    Args:
      secretbox: Master-key encryption.

    Returns:
      The password, or None.
    """
    if self.password_encrypted is None:
      return None
    return secretbox.decrypt(self.password_encrypted, context=PASSWORD_CONTEXT).decode()


class UpstreamPolicy(pydantic.BaseModel):
  """Policies for upstream projects (D15; all off by default). Local projects are never affected.

  Attributes:
    model_config: Unknown fields are an error.
    allow: If not empty, only upstream projects matching one of these patterns (normalized names, `*` wildcards) pass.
    deny: Upstream projects matching one of these patterns are blocked (403, D56).
    min_age_days: Hide files uploaded less than this many days ago; 0 = off (files without upload-time pass, D55).
    hide_malicious: Hide releases with OSV `MAL-*` advisories (D57).
  """

  model_config = pydantic.ConfigDict(extra='forbid')

  allow: Annotated[list[str], pydantic.AfterValidator(_patterns)] = []
  deny: Annotated[list[str], pydantic.AfterValidator(_patterns)] = []
  min_age_days: int = pydantic.Field(default=0, ge=0, le=3650)
  hide_malicious: bool = False

  def block_reason(self, normalized_name: str) -> str | None:
    """Why an upstream project is blocked.

    Args:
      normalized_name: The project.

    Returns:
      The reason, or None if it passes.
    """
    if any(fnmatch.fnmatchcase(normalized_name, pattern) for pattern in self.deny):
      return 'on the deny list'
    if self.allow and not any(fnmatch.fnmatchcase(normalized_name, pattern) for pattern in self.allow):
      return 'not on the allow list'
    return None


async def cached_config(cache: SettingsCache) -> UpstreamConfig:
  """The upstream connection from the worker's settings cache (request paths, D64).

  Args:
    cache: The settings cache.

  Returns:
    The configuration.
  """
  return UpstreamConfig.model_validate(await cache.get(UPSTREAM_SETTING))


async def cached_policy(cache: SettingsCache) -> UpstreamPolicy:
  """The upstream policies from the worker's settings cache (request paths, D64).

  Args:
    cache: The settings cache.

  Returns:
    The policies.
  """
  return UpstreamPolicy.model_validate(await cache.get(POLICY_SETTING))


async def load_config(session: AsyncSession) -> UpstreamConfig:
  """The upstream connection (defaults: pypi.org, enabled).

  Args:
    session: The database session.

  Returns:
    The configuration.
  """
  return UpstreamConfig.model_validate(await stored_settings.load(session, UPSTREAM_SETTING))


async def store_config(session: AsyncSession, config: UpstreamConfig) -> None:
  """Save the upstream connection.

  Args:
    session: The database session.
    config: The configuration (password already encrypted).
  """
  await stored_settings.store(session, UPSTREAM_SETTING, config.model_dump(mode='json'))


async def load_policy(session: AsyncSession) -> UpstreamPolicy:
  """The upstream policies.

  Args:
    session: The database session.

  Returns:
    The policies.
  """
  return UpstreamPolicy.model_validate(await stored_settings.load(session, POLICY_SETTING))


async def store_policy(session: AsyncSession, policy: UpstreamPolicy) -> None:
  """Save the upstream policies.

  Args:
    session: The database session.
    policy: The policies.
  """
  await stored_settings.store(session, POLICY_SETTING, policy.model_dump(mode='json'))
