# Host (systemd)

pythia runs from a checkout of the repository with its own virtual environment, as a systemd service listening on a
Unix socket; the reverse proxy on the same host connects to that socket.

Requirements: Python 3.13 (e.g. Debian 13), [uv](https://docs.astral.sh/uv/), a reverse proxy. No Node.js: the web
UI build is part of the repository.

## Install

As root:

```bash
useradd --system --home-dir /opt/pythia --shell /usr/sbin/nologin pythia
git clone <repository> /opt/pythia
cd /opt/pythia
uv sync --frozen --no-dev                         # .venv from the lock file, without development tools
install -d -o pythia -g pythia -m 0750 data       # database and stored files; the only writable folder
```

The code and the virtual environment stay owned by root; the service can only write to `data/`.

## Configure

Settings come from `/opt/pythia/config.yaml` and/or environment variables (see [configuration](../configuration.md)).

```bash
install -o root -g pythia -m 0640 config.yaml_sample config.yaml
.venv/bin/pythia master-key generate             # put the key into config.yaml (security.master_key)
```

Edit at least `security.master_key`, `server.public_url` and, for security keys, `webauthn.rp_id` and
`webauthn.origins`. To use PostgreSQL, set `database.url`.

!!! warning "Back up the master key"
    It encrypts TOTP secrets and the upstream password in the database. Keep a copy apart from the database
    backups.

## Run

```bash
cp deploy/systemd/pythia.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now pythia
sudo -u pythia .venv/bin/pythia create-admin --email admin@example.org --full-name "Admin"   # prints a one-time password
```

The unit runs `scripts/serve.sh`, which migrates the database (`alembic upgrade head`) and then starts granian on
`/run/pythia/socket` (mode 0660, group `pythia`) with `server.workers` worker processes (default 4). The unit is sandboxed: read-only filesystem except
`data/`, no capabilities, private `/tmp`, a system call filter. Add the reverse proxy's user to the group `pythia`
(`usermod -aG pythia www-data`) and configure it as in [reverse proxy](reverse-proxy.md).

Then enable the maintenance jobs: copy `deploy/systemd/pythia-*.service` and `pythia-*.timer` to
`/etc/systemd/system/` and enable the timers (see [operations](../operations.md#maintenance-jobs)).

```bash
cp deploy/systemd/pythia-*.service deploy/systemd/pythia-*.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now pythia-prune.timer pythia-retention.timer pythia-cache-evict.timer pythia-cache-analyse.timer pythia-osv-refresh.timer
```

Logs: `journalctl -u pythia` (access log and application log), `journalctl -u pythia-<job>`.

## Upgrades

```bash
cd /opt/pythia
git pull
uv sync --frozen --no-dev
systemctl restart pythia          # migrates the database before granian starts
```

Back up first (see [operations](../operations.md#backups)). With several instances on one database, restart them one
after another: migrations take no lock.
