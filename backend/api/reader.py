"""Read access to the index (D8, D51): public, or only for authenticated callers."""

from typing import Annotated

import fastapi

from backend.api import state as app_state
from backend.api.problems import Problem
from backend.auth.principal import Principal, authenticate
from backend.db.engine import DbSession
from backend.settings import ReadMode

# pip and uv only send credentials after a 401 that asks for HTTP Basic
WWW_AUTHENTICATE = {'WWW-Authenticate': 'Basic realm="pythia"'}


async def index_reader(request: fastapi.Request, session: DbSession) -> Principal | None:
  """Dependency: in `authenticated` read mode the caller must authenticate (API key via Basic/Bearer, or session).

  Args:
    request: The current request.
    session: The request's database session.

  Returns:
    The principal, or None in public mode.

  Raises:
    Problem: 401 with a Basic challenge when credentials are missing or invalid in `authenticated` mode.
  """
  if app_state.settings(request).index.read_mode == ReadMode.PUBLIC:
    return None
  try:
    return await authenticate(request, session)
  except Problem as exc:
    if exc.status == 401:
      exc.headers = {**exc.headers, **WWW_AUTHENTICATE}
    raise


IndexReader = Annotated[Principal | None, fastapi.Depends(index_reader)]


async def index_viewer(request: fastapi.Request, session: DbSession) -> Principal | None:
  """Dependency for project views of the REST API: like `index_reader`, but identifies callers in public mode too.

  Callers who send credentials are identified so responses can say what they may do; invalid credentials count as
  anonymous.

  Args:
    request: The current request.
    session: The request's database session.

  Returns:
    The principal, or None for anonymous callers in public mode.
  """
  if app_state.settings(request).index.read_mode != ReadMode.PUBLIC:
    return await index_reader(request, session)
  try:
    return await authenticate(request, session)
  except Problem:
    return None


IndexViewer = Annotated[Principal | None, fastapi.Depends(index_viewer)]
