"""FastAPI application factory."""

from fastapi import FastAPI

from backend import __version__


def create_app() -> FastAPI:
  """Build the pythia ASGI application.

  Returns:
    The configured FastAPI application.
  """
  app = FastAPI(title='pythia', version=__version__, docs_url=None, redoc_url=None)

  @app.get('/healthz', include_in_schema=False)
  async def healthz() -> dict[str, str]:
    return {'status': 'ok'}

  return app
