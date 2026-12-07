# pythia

Private Python package index (Simple Repository API) with transparent upstream pass-through and caching, plus a
management web UI.

- Your own packages: uploads with `twine` / `uv publish`, strict validation, project owners and maintainers, yank,
  retention.
- Everything else from upstream (pypi.org by default): pages and files cached, served stale when upstream is down,
  policies (allow/deny, minimum release age, hiding malicious releases from OSV), cache eviction.
- A web UI with pypi.org-style project pages, search, statistics and administration; local accounts with second
  factors, single sign-on (OpenID Connect), API keys, service accounts and an audit log.

## Documentation

The operator documentation is in [`docs/`](docs/index.md): [installation](docs/install/container.md) (container,
[systemd](docs/install/host.md), [reverse proxy](docs/install/reverse-proxy.md)),
[configuration](docs/configuration.md), [using the index](docs/clients.md), [users and access](docs/access.md),
[upstream and cache](docs/upstream.md) and [operations](docs/operations.md). Build or preview it with
[zensical](https://zensical.org/):

```bash
uv run --group docs zensical serve -a localhost:8001
```

Deployment samples are in `deploy/` (systemd units, podman quadlet units, a compose file, nginx / Caddy / Apache) and
the `Dockerfile`.

## Quick start

With docker (see [the container page](docs/install/container.md) for a real installation):

```bash
docker build -t pythia .
docker volume create pythia-data
docker run --rm pythia pythia master-key generate           # keep it: it encrypts secrets in the database
docker run -d --name pythia -p 127.0.0.1:8000:8000 -v pythia-data:/app/data \
  -e PYTHIA_SECURITY__MASTER_KEY=<key> -e PYTHIA_SESSION__COOKIE_SECURE=false pythia
docker exec pythia pythia create-admin --email admin@example.org --full-name Admin   # prints a one-time password
pip install --index-url http://127.0.0.1:8000/simple/ requests
```

The web UI is then at http://127.0.0.1:8000/ (`cookie_secure=false` only because this runs without TLS).

## Development

```bash
uv sync
uv run prek install
uv run pytest                      # SQLite; PostgreSQL too when PYTHIA_TEST_DATABASE_URL points at an empty database
uv run pytest -m e2e               # end-to-end: the real server (scripts/serve.sh) and uv against a fake upstream
```

Run the server (migrates the database first, then starts granian):

```bash
export PYTHIA_SECURITY__MASTER_KEY="$(uv run pythia master-key generate)"
scripts/serve.sh --host 127.0.0.1 --port 8000 --reload
```

There are no default credentials; create the first administrator (prints a one-time password, to be changed at the
first sign-in):

```bash
uv run pythia create-admin --email admin@example.org --full-name 'Admin'
```

For local development over plain HTTP set `PYTHIA_SESSION__COOKIE_SECURE=false`.

Local debugging with hot reload, using a `config.yaml` in the project folder (gitignored; start from
`config.yaml_sample`, with `session.cookie_secure: false` and `webauthn.rp_id: localhost`):

```bash
./debug_backend.sh    # migrations, then the backend on http://127.0.0.1:8000 (auto-reload, /api/docs with server.debug)
./debug_frontend.sh   # the web UI on http://localhost:5173, proxying /api, /simple, /files and /legacy to the backend
./debug_analyse.sh    # the cache analysis once (WATCH=10 to repeat, --again to re-read all files), printing what it found
./debug_osv.sh        # load the OSV advisories (download from osv.dev, or --file all.zip)
```

The web UI is served by the backend from the committed build in `frontend/dist`; after changing the frontend,
rebuild it with `frontend/scripts/npm.sh run build` (a prek hook checks that the build is current). The frontend
lives in `frontend/` (see `frontend/README.md`). Database migrations live in `alembic/` (`uv run alembic ...`).
