"""What the web UI needs to know about this instance (public), and the UI settings (admin, D36)."""

from typing import Annotated

import fastapi
import pydantic

from backend import __version__
from backend.api import state as app_state
from backend.auth.permissions import GlobalPermission
from backend.auth.principal import Principal, require
from backend.db.engine import DbSession
from backend.services import stored_settings
from backend.services.settings_cache import SettingsCache
from backend.settings import ReadMode

router = fastapi.APIRouter(tags=['instance'])

Admin = Annotated[Principal, fastapi.Depends(require(GlobalPermission.ADMIN))]
UI_SETTING = 'ui'


class UiOptions(pydantic.BaseModel):
  """Settings of the web UI.

  Attributes:
    model_config: Unknown fields are refused.
    allow_external_images: README images from other sites (`https:` only) are shown (D36); off = alt text only.
  """

  model_config = pydantic.ConfigDict(extra='forbid')

  allow_external_images: bool = False


async def ui_options(cache: SettingsCache) -> UiOptions:
  """The UI settings from the worker's settings cache.

  Args:
    cache: The settings cache.

  Returns:
    The settings.
  """
  return UiOptions.model_validate(await cache.get(UI_SETTING))


class Instance(pydantic.BaseModel):
  """Facts about this instance.

  Attributes:
    version: pythia version.
    index_url: Simple API root for installers (from `server.public_url`, else the request).
    upload_url: Upload endpoint for uv and twine.
    read_mode: public or authenticated.
    allow_external_images: README images from other sites are shown (D36); the web UI enforces it itself as well,
      because the CSP of the backend's index.html is not there when the UI is served elsewhere (Vite dev server).
  """

  version: str
  index_url: str
  upload_url: str
  read_mode: ReadMode
  allow_external_images: bool


@router.get('/instance')
async def instance(request: fastapi.Request) -> Instance:
  """Facts about this instance (public: the login page and setup snippets need them).

  Args:
    request: The current request.

  Returns:
    The facts.
  """
  settings = app_state.settings(request)
  base = (settings.server.public_url or str(request.base_url)).rstrip('/')
  options = await ui_options(app_state.settings_cache(request))
  return Instance(
    version=__version__,
    index_url=f'{base}/simple/',
    upload_url=f'{base}/legacy/',
    read_mode=settings.index.read_mode,
    allow_external_images=options.allow_external_images,
  )


@router.get('/settings/ui')
async def get_ui(session: DbSession, _admin: Admin) -> UiOptions:
  """The UI settings.

  Args:
    session: The database session.
    _admin: Requires admin.

  Returns:
    The settings.
  """
  return UiOptions.model_validate(await stored_settings.load(session, UI_SETTING))


@router.put('/settings/ui')
async def put_ui(body: UiOptions, request: fastapi.Request, session: DbSession, _admin: Admin) -> UiOptions:
  """Change the UI settings (every worker follows, D64).

  Args:
    body: The settings.
    request: The current request.
    session: The database session.
    _admin: Requires admin.

  Returns:
    The stored settings.
  """
  await stored_settings.store(session, UI_SETTING, body.model_dump(mode='json'))
  await session.commit()
  await app_state.settings_cache(request).changed()
  return body
