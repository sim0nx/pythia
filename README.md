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

Settings come from `config.yaml` in the project folder (optional, see `config.yaml_sample`) and from environment
variables `PYTHIA_<SECTION>__<KEY>`. Database migrations live in `alembic/` (`uv run alembic ...`).

The frontend lives in `frontend/` (see `frontend/README.md`).
