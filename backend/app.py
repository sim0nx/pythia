"""FastAPI application factory."""

import asyncio
import contextlib
from collections.abc import AsyncGenerator

import fastapi

from backend import __version__
from backend.api import cache_files, files, health, problems, simple, spa, upload
from backend.api import v1 as api_v1
from backend.api.audit_middleware import AuditMiddleware
from backend.api.compression import CompressionMiddleware
from backend.api.hardening import RequestSizeLimitMiddleware, SecurityHeadersMiddleware
from backend.api.proxy import ProxyHeadersMiddleware
from backend.auth.oidc import OidcClient
from backend.db.engine import Database
from backend.security.secretbox import SecretBox
from backend.services.downloads import DownloadCounter
from backend.services.settings_cache import SettingsCache, run_listener
from backend.settings import Settings, get_settings
from backend.storage.filesystem import FileSystemStorage
from backend.upstream.client import UpstreamClient


def create_app(settings: Settings | None = None) -> fastapi.FastAPI:
  """Build the application.

  The database schema is not touched here: migrations run before the server starts (`scripts/serve.sh`).

  Args:
    settings: Settings to use; defaults to the process settings (config.yaml and environment).

  Returns:
    The ASGI application.

  Raises:
    ValueError: If `security.master_key` is not set (the application refuses to start without it).
  """
  settings = settings or get_settings()
  secretbox = SecretBox.from_key(settings.security.master_key_bytes())
  database = Database(settings.database.url)

  @contextlib.asynccontextmanager
  async def lifespan(_app: fastapi.FastAPI) -> AsyncGenerator[None]:
    flusher = asyncio.create_task(_app.state.downloads.run())
    listener = asyncio.create_task(run_listener(_app.state.settings_cache))
    yield
    for task in (listener, flusher):
      task.cancel()
      with contextlib.suppress(asyncio.CancelledError):
        await task
    await _app.state.upstream.close()
    await database.dispose()

  docs = settings.server.debug
  app = fastapi.FastAPI(
    title='pythia',
    version=__version__,
    lifespan=lifespan,
    docs_url='/api/docs' if docs else None,
    redoc_url=None,
    openapi_url='/api/openapi.json' if docs else None,
  )
  app.state.settings = settings
  app.state.database = database
  app.state.secretbox = secretbox
  app.state.oidc = OidcClient(settings.oidc) if settings.oidc.enabled else None
  app.state.storage = FileSystemStorage(settings.storage.local_path)
  app.state.cache_storage = FileSystemStorage(settings.storage.cache_path)
  app.state.upstream = UpstreamClient(secretbox)
  app.state.downloads = DownloadCounter(database)
  app.state.settings_cache = SettingsCache(database, settings.storage.path / '.settings-stamp', settings.database.settings_check_seconds)

  problems.install(app)
  # innermost: records state-changing API requests after the response, with the principal the handlers resolved
  app.add_middleware(AuditMiddleware, database_getter=lambda: app.state.database)
  app.add_middleware(CompressionMiddleware)  # D76; inside the security headers, which then also cover compressed answers
  # added last = outermost: limits apply before anything reads the body, headers cover every response
  app.add_middleware(RequestSizeLimitMiddleware, settings_getter=lambda: app.state.settings)
  app.add_middleware(SecurityHeadersMiddleware)
  # outermost: everything inside (throttling, audit, statistics) sees the real client address
  app.add_middleware(ProxyHeadersMiddleware, trusted_proxies=settings.server.trusted_proxies, trust_unix_socket=settings.server.trust_unix_socket)
  app.include_router(health.router)
  app.include_router(api_v1.router)
  app.include_router(simple.router)
  app.include_router(files.router)
  app.include_router(cache_files.router)
  app.include_router(upload.router)
  spa.install(app, settings.ui.dist_path)  # last: its catch-all route answers every remaining GET

  return app
