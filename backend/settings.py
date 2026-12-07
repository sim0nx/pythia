"""Typed application settings (pydantic-settings).

Sources, highest precedence first:
  1. values passed to the constructor (tests),
  2. environment variables `PYTHIA_<SECTION>__<KEY>` (e.g. `PYTHIA_SERVER__DEBUG=true`),
  3. the config file: `config.yaml` in the project root, if it exists (optional: without it, environment variables and
     defaults apply). `PYTHIA_CONFIG_FILE` names another file (it must exist), or `none` for no file at all (D72).
Unknown top-level keys are ignored; unknown keys inside a section are rejected (typos fail loudly).
"""

import base64
import enum
import functools
import json
import logging
import os
import pathlib
from typing import Annotated, Any, ClassVar, override

import pydantic
import pydantic_settings
from pydantic_settings import NoDecode

from backend.paths import BASE_PATH

logger = logging.getLogger(__name__)

ENV_PREFIX = 'PYTHIA_'
CONFIG_PATH = BASE_PATH / 'config.yaml'
# names the config file instead of CONFIG_PATH; `none` = no config file (environment and defaults only)
CONFIG_FILE_ENV = f'{ENV_PREFIX}CONFIG_FILE'
MASTER_KEY_SIZE = 32


def _split_list(value: object) -> object:
  """Lists from the environment: comma-separated (`a,b`) or JSON (`["a","b"]`); lists from config.yaml pass through.

  Comma-separated values need no quoting, so they survive every env-file format (sh, docker compose, podman, systemd).

  Args:
    value: The raw value.

  Returns:
    A list for strings, anything else unchanged.
  """
  if not isinstance(value, str):
    return value
  value = value.strip()
  if value.startswith('['):
    return json.loads(value)
  return [item.strip() for item in value.split(',') if item.strip()]


# a list setting that can be given in the environment as `a,b` or as JSON
StrList = Annotated[tuple[str, ...], NoDecode, pydantic.BeforeValidator(_split_list)]


def _absolute(value: pathlib.Path) -> pathlib.Path:
  return value if value.is_absolute() else BASE_PATH / value


ProjectPath = Annotated[pathlib.Path, pydantic.AfterValidator(_absolute)]


class _Section(pydantic.BaseModel):
  model_config = pydantic.ConfigDict(extra='forbid', frozen=True)


class DatabaseSettings(_Section):
  """Database connection (SQLite or PostgreSQL; the async drivers are chosen automatically).

  Attributes:
    url: SQLite: `sqlite:///relative/path` (resolved against the project root) or `sqlite:////absolute/path` (four
      slashes); `sqlite:///<project root>/...` is taken as absolute too. PostgreSQL: `postgresql://user:password@host/db`.
    settings_check_seconds: How often a worker checks whether settings stored in the database changed (D64), via a
      stamp file under `storage.path`; 0 = on every request. Ignored on PostgreSQL, which notifies workers at once.
  """

  url: str = 'sqlite:///data/pythia.db'
  settings_check_seconds: int = pydantic.Field(default=1800, ge=0, le=7 * 24 * 3600)

  @pydantic.field_validator('url', mode='after')
  @classmethod
  def _check_scheme(cls, value: str) -> str:
    scheme = value.split(':', 1)[0]
    if scheme.split('+', 1)[0] not in {'sqlite', 'postgresql'}:
      raise ValueError('database.url must be a sqlite:// or postgresql:// URL')
    return value


class SecuritySettings(_Section):
  """Secrets handling.

  Attributes:
    master_key: Key that encrypts secrets at rest (TOTP secrets, upstream credentials): urlsafe base64 of 32 random
      bytes, created with `pythia master-key generate`; set it in config.yaml or `PYTHIA_SECURITY__MASTER_KEY`.
      Required to start.
  """

  master_key: pydantic.SecretStr | None = None

  @pydantic.field_validator('master_key', mode='after')
  @classmethod
  def _check_master_key(cls, value: pydantic.SecretStr | None) -> pydantic.SecretStr | None:
    if value is None:
      return None
    try:
      key = base64.urlsafe_b64decode(value.get_secret_value().strip().encode('ascii'))
    except (ValueError, UnicodeEncodeError) as exc:
      raise ValueError('master_key must be urlsafe base64') from exc
    if len(key) != MASTER_KEY_SIZE:
      raise ValueError(f'master_key must encode {MASTER_KEY_SIZE} bytes (use `pythia master-key generate`)')
    return value

  def master_key_bytes(self) -> bytes:
    """The decoded master key.

    Returns:
      The 32 key bytes.

    Raises:
      ValueError: If no master key is configured.
    """
    if self.master_key is None:
      raise ValueError('security.master_key is not set; generate one with `pythia master-key generate`')
    return base64.urlsafe_b64decode(self.master_key.get_secret_value().strip().encode('ascii'))


class ServerSettings(_Section):
  """HTTP server behaviour.

  Attributes:
    trusted_proxies: Proxies whose X-Forwarded-* headers are trusted (client IP for throttling and audit).
    trust_unix_socket: Connections over the Unix socket come from the proxy (socket mode 0660); trust their forwarded headers.
    debug: Exposes the OpenAPI docs at /api/docs; never enable in production.
    allowed_origins: Origins (scheme://host[:port]) the web UI is served from; when set, state-changing browser
      requests from other origins are refused.
    public_url: External base URL (e.g. https://pypi.example.org) used in generated instructions; defaults to the request URL.
    public_files_url: Where the reverse proxy serves `storage.path` (D18), e.g. `/files-direct` or
      `https://cdn.example.org/pythia`. When set and the read mode is public, stored files are answered with a 302
      there (downloads are still counted); upstream files not cached yet are always streamed by the app.
    workers: granian worker processes started by `scripts/serve.sh` and the container (D75); explicit `--workers`
      arguments win. Serving pages is CPU-bound Python, so more workers serve more clients at once.
  """

  trusted_proxies: StrList = ('127.0.0.1',)
  trust_unix_socket: bool = True
  debug: bool = False
  allowed_origins: StrList = ()
  public_url: str | None = None
  public_files_url: str | None = None
  workers: int = pydantic.Field(default=4, ge=1, le=256)

  @pydantic.field_validator('public_files_url', mode='after')
  @classmethod
  def _check_public_files_url(cls, value: str | None) -> str | None:
    if value is None:
      return None
    value = value.rstrip('/')
    if not (value.startswith('https://') or (value.startswith('/') and not value.startswith('//'))):
      raise ValueError('public_files_url must be an absolute path (/files-direct) or an https:// URL')
    if any(char in value for char in '?#\\') or any(ord(char) < 0x21 for char in value):
      raise ValueError('public_files_url must not contain a query, fragment, backslash, space or control character')
    return value


class SessionSettings(_Section):
  """Browser sessions.

  Attributes:
    idle_timeout_minutes: A session without requests for this long ends.
    absolute_timeout_hours: Every session ends this long after login.
    mfa_timeout_minutes: Time to complete the second factor after the password step.
    cookie_secure: Only disable for local development over plain HTTP; the cookie then loses its `__Host-` prefix.
  """

  idle_timeout_minutes: int = pydantic.Field(default=30, ge=5, le=24 * 60)
  absolute_timeout_hours: int = pydantic.Field(default=12, ge=1, le=7 * 24)
  mfa_timeout_minutes: int = pydantic.Field(default=5, ge=1, le=30)
  cookie_secure: bool = True


class LoginSettings(_Section):
  """Brute-force protection: progressive delays, never a permanent lockout.

  Attributes:
    free_failures: Failed attempts per account, address or second factor before delays start.
    max_delay_seconds: Upper bound of the delay (it doubles with every further failure).
  """

  free_failures: int = pydantic.Field(default=5, ge=1, le=100)
  max_delay_seconds: int = pydantic.Field(default=900, ge=1, le=24 * 3600)


class WebAuthnSettings(_Section):
  """WebAuthn (security keys, passkeys); disabled until `rp_id` and `origins` are set.

  Attributes:
    rp_id: Relying party id: the host name of the web UI (e.g. pypi.example.org).
    rp_name: Name shown by the authenticator.
    origins: Origins the web UI is served from (e.g. https://pypi.example.org).
  """

  rp_id: str | None = None
  rp_name: str = 'pythia'
  origins: StrList = ()


class ApiKeySettings(_Section):
  """API keys.

  Attributes:
    allow_non_expiring: Keys may be created without an expiry date; when false every key must expire.
    max_lifetime_days: Upper bound for the lifetime of keys that do expire; None = no upper bound.
  """

  allow_non_expiring: bool = True
  max_lifetime_days: int | None = pydantic.Field(default=365, ge=1, le=3650)


class OidcSettings(_Section):
  """Single sign-on via OpenID Connect; the provider is configured here, claim -> role mappings in the UI.

  Attributes:
    enabled: Offer the single sign-on login.
    issuer: Exact issuer identifier; discovery is read from `<issuer>/.well-known/openid-configuration`.
    client_id: Client registered at the provider.
    client_secret: Client secret (config.yaml or `PYTHIA_OIDC__CLIENT_SECRET`).
    scopes: Requested scopes.
    redirect_uri: Callback URL registered at the provider; never derived from request headers.
    roles_claim: ID token / userinfo claim holding group or role names for the role mapping.
    auto_activate: New accounts from a first OIDC login are usable at once; otherwise they wait for an admin.
    link_verified_email: Link an OIDC login to an existing account with the same e-mail if the provider marks it
      verified. Only enable for a provider you fully trust: whoever controls its e-mail verification can take over
      local accounts.
    display_name: Label of the login button.
    success_redirect: Where the browser goes after the callback (relative path).
    error_redirect: Where the browser goes after a failed callback (relative path; `?error=<code>` is added).
    allowed_algorithms: Signature algorithms accepted for ID tokens (no "none", no shared-secret HMAC).
  """

  enabled: bool = False
  issuer: str | None = None
  client_id: str | None = None
  client_secret: pydantic.SecretStr | None = None
  scopes: StrList = ('openid', 'email', 'profile')
  redirect_uri: str | None = None
  roles_claim: str = 'groups'
  auto_activate: bool = False
  link_verified_email: bool = True
  display_name: str = 'Single sign-on'
  success_redirect: str = '/'
  error_redirect: str = '/login'
  allowed_algorithms: StrList = ('RS256', 'RS384', 'RS512', 'PS256', 'PS384', 'PS512', 'ES256', 'ES384', 'ES512', 'EdDSA')

  @pydantic.model_validator(mode='after')
  def _complete_when_enabled(self) -> 'OidcSettings':
    if self.enabled:
      missing = [name for name in ('issuer', 'client_id', 'redirect_uri') if not getattr(self, name)]
      if self.client_secret is None:
        missing.append('client_secret')
      if missing:
        raise ValueError(f'oidc is enabled but missing: {", ".join(missing)}')
    for path in (self.success_redirect, self.error_redirect):
      if not path.startswith('/') or path.startswith('//'):
        raise ValueError('success_redirect/error_redirect must be relative paths starting with a single "/"')
    if any(algorithm.upper().startswith('HS') or algorithm.lower() == 'none' for algorithm in self.allowed_algorithms):
      raise ValueError('allowed_algorithms must not contain "none" or HMAC algorithms')
    return self

  def secret(self) -> str:
    """The client secret.

    Returns:
      The secret value.

    Raises:
      ValueError: If no client secret is configured.
    """
    if self.client_secret is None:
      raise ValueError('no OIDC client secret configured')
    return self.client_secret.get_secret_value()


class ReadMode(enum.StrEnum):
  """Who may read the index (Simple API, files, project views).

  Attributes:
    PUBLIC: Anyone, without credentials.
    AUTHENTICATED: Only callers with an API key (pip, uv: HTTP Basic) or a browser session.
  """

  PUBLIC = 'public'
  AUTHENTICATED = 'authenticated'


class IndexSettings(_Section):
  """The package index.

  Attributes:
    read_mode: `public` or `authenticated` (D51: changed with the deployment, not in the UI).
    legacy_packages_urls: Redirect `/packages/[<folders>/]<filename>` (file URLs of another index server that ran at
      this address before, as kept in lock files) to the file; off by default.
  """

  read_mode: ReadMode = ReadMode.PUBLIC
  legacy_packages_urls: bool = False


class StorageSettings(_Section):
  """Where distribution files are stored (D6).

  Attributes:
    path: Root folder; uploads go to `<path>/local/`, the upstream cache to `<path>/cache/`. Relative paths are
      resolved against the project root.
  """

  path: ProjectPath = pathlib.Path('data')

  @property
  def local_path(self) -> pathlib.Path:
    """Folder of uploaded (local) distributions.

    Returns:
      The folder.
    """
    return self.path / 'local'

  @property
  def cache_path(self) -> pathlib.Path:
    """Folder of cached upstream files.

    Returns:
      The folder.
    """
    return self.path / 'cache'


class LimitsSettings(_Section):
  """Request size limits; a reverse proxy may cap earlier.

  Attributes:
    max_upload_mb: Distribution uploads (POST /legacy/), checked while the body streams in.
    max_body_kb: Every other request body (JSON).
  """

  max_upload_mb: int = pydantic.Field(default=512, ge=1, le=64 * 1024)
  max_body_kb: int = pydantic.Field(default=1024, ge=16, le=64 * 1024)


class PruneSettings(_Section):
  """How long history is kept; `pythia prune` deletes older rows.

  Attributes:
    audit_days: Audit events.
    downloads_days: Daily download statistics and cache traffic.
    upstream_pages_days: Stored upstream pages of projects nobody asked for in this many days and that have no
      cached files (they are fetched again when asked for).
  """

  audit_days: int = pydantic.Field(default=365, ge=1)
  downloads_days: int = pydantic.Field(default=400, ge=1)
  upstream_pages_days: int = pydantic.Field(default=90, ge=1)


class UiSettings(_Section):
  """The web UI.

  Attributes:
    dist_path: The committed Vite build; relative paths are resolved against the project root.
  """

  dist_path: ProjectPath = pathlib.Path('frontend/dist')


class Settings(pydantic_settings.BaseSettings):
  """All application settings.

  Attributes:
    model_config: pydantic-settings configuration (environment prefix `PYTHIA_`, nested delimiter `__`).
    config_file: The YAML file read by this class; None = environment and defaults only.
    database: Database connection.
    security: Secrets handling.
    server: HTTP server behaviour.
    session: Browser sessions.
    login: Brute-force protection.
    webauthn: Security keys and passkeys.
    api_keys: API key policy.
    oidc: Single sign-on.
    index: The package index.
    storage: Distribution file storage.
    limits: Request size limits.
    prune: How long history is kept.
    ui: The web UI.
  """

  model_config = pydantic_settings.SettingsConfigDict(
    env_prefix=ENV_PREFIX,
    env_nested_delimiter='__',
    extra='ignore',
    frozen=True,
    validate_default=True,
  )
  # set on the subclass created by `load_settings`; None = no config file (environment and defaults only)
  config_file: ClassVar[pathlib.Path | None] = None

  database: DatabaseSettings = DatabaseSettings()
  security: SecuritySettings = SecuritySettings()
  server: ServerSettings = ServerSettings()
  session: SessionSettings = SessionSettings()
  login: LoginSettings = LoginSettings()
  webauthn: WebAuthnSettings = WebAuthnSettings()
  api_keys: ApiKeySettings = ApiKeySettings()
  oidc: OidcSettings = OidcSettings()
  index: IndexSettings = IndexSettings()
  storage: StorageSettings = StorageSettings()
  limits: LimitsSettings = LimitsSettings()
  prune: PruneSettings = PruneSettings()
  ui: UiSettings = UiSettings()

  @pydantic.field_validator('database', mode='after')
  @classmethod
  def _resolve_sqlite_path(cls, value: DatabaseSettings) -> DatabaseSettings:
    scheme, sep, rest = value.url.partition(':///')
    if not sep or not scheme.startswith('sqlite') or rest.startswith('/') or rest == ':memory:' or not rest:
      return value
    # sqlite:///opt/pythia/data/pythia.db is a relative URL (absolute needs four slashes), but a path that already
    # starts with the project root was clearly meant as absolute; resolving it would repeat the root
    as_absolute = pathlib.Path('/', rest)
    path = as_absolute if as_absolute.is_relative_to(BASE_PATH) else BASE_PATH / rest
    return DatabaseSettings(url=f'{scheme}:///{path}')

  @classmethod
  @override
  def settings_customise_sources(
    cls,
    settings_cls: type[pydantic_settings.BaseSettings],
    init_settings: pydantic_settings.PydanticBaseSettingsSource,
    env_settings: pydantic_settings.PydanticBaseSettingsSource,
    dotenv_settings: pydantic_settings.PydanticBaseSettingsSource,  # required by the pydantic-settings hook; not used
    file_secret_settings: pydantic_settings.PydanticBaseSettingsSource,  # required by the pydantic-settings hook; not used
  ) -> tuple[pydantic_settings.PydanticBaseSettingsSource, ...]:
    """Constructor values, then environment, then the YAML file (no .env or secrets-dir sources).

    Args:
      settings_cls: The settings class.
      init_settings: Values passed to the constructor.
      env_settings: Environment variables.
      dotenv_settings: .env file (not used).
      file_secret_settings: Secrets directory (not used).

    Returns:
      The sources in order of precedence.
    """
    sources: list[pydantic_settings.PydanticBaseSettingsSource] = [init_settings, env_settings]
    if cls.config_file is not None:
      sources.append(pydantic_settings.YamlConfigSettingsSource(settings_cls, yaml_file=cls.config_file))
    return tuple(sources)


def load_settings(path: pathlib.Path | None = None, **overrides: Any) -> Settings:
  """Load and validate the settings.

  Args:
    path: Config file (tests only); defaults to `PYTHIA_CONFIG_FILE`, else `config.yaml` in the project root, which is
      optional.
    **overrides: Values with the highest precedence (mainly for tests).

  Returns:
    The validated settings.

  Raises:
    FileNotFoundError: If an explicitly given config file (argument or `PYTHIA_CONFIG_FILE`) does not exist.
  """
  if path is None:
    named = os.environ.get(CONFIG_FILE_ENV, '').strip()
    if named.lower() == 'none':
      return Settings(**overrides)
    if named:
      path = pathlib.Path(named)
  if path is not None and not path.is_file():
    raise FileNotFoundError(f'config file {path} not found')
  config_path = path or (CONFIG_PATH if CONFIG_PATH.is_file() else None)
  if config_path is not None and config_path.stat().st_mode & 0o077:
    logger.warning('config file %s is accessible by group or others but may hold the master key; run: chmod 600 %s', config_path, config_path)
  file_settings = type('FileSettings', (Settings,), {'config_file': config_path})
  return file_settings(**overrides)


@functools.cache
def get_settings() -> Settings:
  """Settings of the running process (loaded once).

  Returns:
    The process settings.
  """
  return load_settings()
