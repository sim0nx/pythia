# pythia

pythia is a private Python package index. Installers (pip, uv) and upload tools (twine, `uv publish`) talk to it
through the standard [Simple Repository API](https://packaging.python.org/en/latest/specifications/simple-repository-api/).
pythia serves your own packages and passes everything else through to an upstream index (pypi.org by default),
caching what is downloaded.

## What it does

- **Local packages**: uploads with `twine` or `uv publish` (API keys), strict validation as on pypi.org, yank,
  delete, project status, per-project owners and maintainers (users, groups, service accounts), retention rules.
- **Upstream pass-through**: project pages are cached with a TTL and served stale when upstream is down; files are
  fetched on first download, checked against their SHA-256 and kept. Policies: allow/deny lists, a minimum release
  age, hiding releases that OSV marks as malicious. Cache eviction by size or age; pinned projects stay.
- **Simple API**: HTML and JSON (API version 1.4), `.metadata` files, provenance, yanks, project status markers.
- **Web UI**: pypi.org-style project pages with the README, search, a dashboard with statistics, project
  management, and the admin pages (users, roles, groups, service accounts, upstream and policies, cache, retention,
  audit log, settings).
- **Identity**: local accounts (argon2), TOTP, security keys and passkeys (WebAuthn), recovery codes, single sign-on
  with OpenID Connect (claims mapped to roles), API keys narrowed to projects, service accounts, an audit log.

## How it is built

A Python ASGI application (FastAPI) run by granian; SQLite or PostgreSQL; files on the local filesystem under
`data/`. The web UI is a prebuilt single-page application shipped with the code. Background work (pruning,
retention, cache eviction, OSV refresh) runs as CLI commands started by timers.

```text
client (pip, uv, twine, browser)
   -> reverse proxy (TLS)                     nginx, Caddy or Apache
      -> pythia (granian, Unix socket or TCP)  /simple/, /files/, /legacy/, /api/v1/, web UI
         -> database                           SQLite (data/pythia.db) or PostgreSQL
         -> data/local/, data/cache/           uploaded and cached files
         -> upstream index                     https://pypi.org/simple/ (configurable)
```

## Where to start

1. Install pythia: [in a container](install/container.md) (docker compose or podman quadlet) or
   [on the host](install/host.md) with systemd.
2. Put a [reverse proxy](install/reverse-proxy.md) with TLS in front of it.
3. Review the [configuration](configuration.md); create the first administrator.
4. Point your tools at it: [using the index](clients.md).
5. Set up [users and access](access.md), the [upstream and cache](upstream.md) and the
   [maintenance jobs](operations.md).
