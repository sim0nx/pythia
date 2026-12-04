# pythia

Private Python package index (Simple Repository API) with transparent upstream pass-through and caching, plus a
management web UI.

## Development

```bash
uv sync
uv run prek install
uv run pytest                      # SQLite; PostgreSQL too when PYTHIA_TEST_DATABASE_URL points at an empty database
```

Run the server (migrates the database first, then starts granian):

```bash
export PYTHIA_SECURITY__MASTER_KEY="$(uv run pythia master-key generate)"
scripts/serve.sh --host 127.0.0.1 --port 8000 --reload
```

There are no default credentials; create the first administrator (prompts for the password):

```bash
uv run pythia create-admin --email admin@example.org --full-name 'Admin'
```

For local development over plain HTTP set `PYTHIA_SESSION__COOKIE_SECURE=false`.

Local debugging with hot reload, using a `config.yaml` in the project folder (gitignored; start from
`config.yaml_sample`, with `session.cookie_secure: false` and `webauthn.rp_id: localhost`):

```bash
./debug_backend.sh    # migrations, then the backend on http://127.0.0.1:8000 (auto-reload, /api/docs with server.debug)
./debug_frontend.sh   # the web UI on http://localhost:5173, proxying /api, /simple, /files and /legacy to the backend
```

## Using the index

Create an API key in the web UI (or through `POST /api/v1/me/api-keys`); users with the `publisher` role may create
new projects, uploads to existing projects need the owner or maintainer role on the project.

```bash
uv publish --publish-url https://pypi.example.org/legacy/ --token <api key> dist/*
uv pip install --index-url https://pypi.example.org/simple/ <project>
```

twine works the same way (`--repository-url https://pypi.example.org/legacy/`, username `__token__`, the key as
password). With `index.read_mode: authenticated`, installers need the key too, e.g.
`https://__token__:<api key>@pypi.example.org/simple/`.

## Web UI

The UI is served by the backend from the committed build in `frontend/dist` (rebuild with
`frontend/scripts/npm.sh run build`). With `index.read_mode: public` anyone can use the home page, search
(`/search/?q=...&c=<classifier>&o=relevance|updated|name`) and the project pages (`/project/<name>/` and
`/project/<name>/<version>/`); everything else needs a sign-in. Signed-in users get a dashboard, "Your projects"
and, on project pages they own or maintain, a Manage tab (yank, delete, status, members, retention). Admin pages
appear by global permission: users, roles, groups and service accounts (`user.manage`), upstream policies
(`policy.manage`; the connection needs `admin`), cache (`cache.manage`), retention defaults and settings (`admin`),
audit log (`audit.read`).

README images hosted elsewhere are blocked by default (alt text only); an admin can allow `https:` images under
Settings. Setting changes reach every worker at once on PostgreSQL (LISTEN/NOTIFY); other databases pick them up
within `database.settings_check_seconds`.

## Upstream

Projects that are not local are served from the upstream index (pypi.org by default): pages are cached and
revalidated after a TTL, files are fetched on first download, checked against their SHA-256 and kept in
`<storage.path>/cache/`. When upstream is unreachable, stored pages are served (marked `X-Pythia-Upstream: stale`).
A name that exists upstream can only be taken locally by users holding `project.claim` (admins).

Admins change the upstream (URL, credentials, proxy, timeout, page TTL) under `/api/v1/settings/upstream` and the
policies (allow/deny lists, minimum release age, hiding malicious releases) under `/api/v1/settings/upstream-policy`;
both are stored in the database, the upstream password encrypted with the master key.

Hiding malicious releases needs the OSV advisories for PyPI; refresh them regularly (e.g. a daily timer):

```bash
uv run pythia osv refresh                  # download the export from osv.dev (through the configured proxy)
uv run pythia osv refresh --file all.zip   # or import a file fetched elsewhere
```

## Operations

Maintenance jobs are CLI commands; run them from timers (systemd, cron), e.g. daily:

```bash
uv run pythia prune                 # old audit events and statistics, expired sessions, unused upstream pages (prune.* settings)
uv run pythia retention [--dry-run] # delete local releases according to the retention rules
uv run pythia cache evict [--dry-run]
```

- **Retention** (local releases): admins set the default rules under `/api/v1/settings/retention` (keep the newest
  N versions, not downloaded for N days, uploaded more than N days ago; a release is deleted with all its files
  only when every rule that is set agrees; no rules = keep forever). Project owners use the default, set their own
  rules or turn retention off under `/api/v1/projects/<project>/retention`. Both offer preview and run-now.
- **Cache eviction** (`cache.manage`): a size cap (least recently downloaded first) and/or "not downloaded for
  N days" under `/api/v1/settings/cache-eviction`; pinned projects are exempt; preview, run-now, pins and purge
  under `/api/v1/cache`.
- **Statistics**: downloads per file and day (counts only), cache hits/misses and upstream traffic under
  `/api/v1/stats/`. **Audit log**: `/api/v1/audit` (`audit.read`).
- **Proxy-served files**: with `server.public_files_url` set and the public read mode, stored files are answered
  with a 302 to that URL; the reverse proxy serves `storage.path` (its `local/` and `cache/` folders) there.

Settings come from `config.yaml` in the project folder (optional, see `config.yaml_sample`) and from environment
variables `PYTHIA_<SECTION>__<KEY>`. Database migrations live in `alembic/` (`uv run alembic ...`).

The frontend lives in `frontend/` (see `frontend/README.md`).
