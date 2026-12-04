"""Version 1 of the JSON API, mounted under `/api/v1`."""

import fastapi

from backend.api.v1 import (
  api_keys,
  audit_log,
  auth,
  cache,
  groups,
  instance,
  me,
  oidc,
  projects,
  retention,
  roles,
  search,
  security_settings,
  stats,
  upstream,
  users,
)

router = fastapi.APIRouter(prefix='/api/v1')
router.include_router(auth.router)
router.include_router(me.router)
router.include_router(oidc.router)
router.include_router(users.router)
router.include_router(api_keys.router)
router.include_router(roles.router)
router.include_router(groups.router)
router.include_router(security_settings.router)
router.include_router(projects.router)
router.include_router(upstream.router)
router.include_router(retention.router)
router.include_router(cache.router)
router.include_router(stats.router)
router.include_router(audit_log.router)
router.include_router(instance.router)
router.include_router(search.router)
