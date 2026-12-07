# Container

The `Dockerfile` in the repository builds a self-contained image on the official `python:3.13-slim` image:

- the Python environment is built with uv from the lock file (no development tools);
- the web UI is the committed build in `frontend/dist` (no Node.js needed);
- the server runs as the unprivileged user `pythia` (uid/gid 10001) and listens on port 8000;
- the project folder inside the image is `/app`; only `/app/data` is written to (database, stored files);
- at start the entrypoint migrates the database (`alembic upgrade head`), then starts granian; a failed migration
  stops the start;
- the image has a health check (`/healthz`).

No image is published; build it yourself (or in your own pipeline):

```bash
docker build -t pythia .        # or: podman build -t pythia .
```

Settings come from environment variables (`PYTHIA_<SECTION>__<KEY>`, see [configuration](../configuration.md)),
optionally also from a `config.yaml` mounted read-only at `/app/config.yaml`. Start from
`deploy/container/pythia.env_sample`. The master key is required:

```bash
docker run --rm pythia pythia master-key generate
```

!!! warning "Back up the master key"
    It encrypts TOTP secrets and the upstream password in the database. Keep a copy apart from the database
    backups; without it those secrets cannot be read.

Commands other than the server run as they are, so the same image runs the CLI and the maintenance jobs, e.g.
`docker run --rm ... pythia prune`. Jobs expect the database schema the running server has already migrated to.

## docker compose

`deploy/container/compose.yaml_sample` runs the image with a host folder `./data`, a read-only root filesystem, no
capabilities and the port bound to 127.0.0.1 for the reverse proxy on the host. Steps (in a checkout of the
repository):

```bash
cp deploy/container/compose.yaml_sample compose.yaml
mkdir -p data && sudo chown 10001:10001 data
install -m 600 deploy/container/pythia.env_sample .env       # then edit it
docker compose build
docker compose run --rm app pythia master-key generate       # put it into .env
docker compose up -d
docker compose exec app pythia create-admin --email admin@example.org --full-name "Admin"   # prints a one-time password
```

The maintenance jobs are one-shot containers started by the host, with cron or systemd timers. The compose sample
lists the cron lines; see [operations](../operations.md#maintenance-jobs) for what each job does.

The sample also has a commented PostgreSQL service.

## Podman quadlet (rootless)

`deploy/container/pythia.container` runs the server as a systemd user service of an unprivileged host user;
`deploy/container/pythia-<job>.container` are the one-shot job containers, started by the timers in
`deploy/systemd/pythia-<job>.timer`. As root, prepare the user:

```bash
useradd --create-home pythia
loginctl enable-linger pythia        # user services run without a login
apt install podman passt
```

Then, as that user:

```bash
podman build -t pythia /path/to/checkout
mkdir -p ~/pythia/data ~/.config/containers/systemd ~/.config/systemd/user
install -m 600 /path/to/checkout/deploy/container/pythia.env_sample ~/pythia/pythia.env    # then edit it
podman run --rm localhost/pythia pythia master-key generate                                # into pythia.env
cp /path/to/checkout/deploy/container/pythia*.container ~/.config/containers/systemd/
cp /path/to/checkout/deploy/systemd/pythia-*.timer ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user start pythia
systemctl --user enable --now pythia-prune.timer pythia-retention.timer pythia-cache-evict.timer pythia-cache-analyse.timer pythia-osv-refresh.timer
podman exec pythia pythia create-admin --email admin@example.org --full-name "Admin"   # prints a one-time password
```

`UserNS=keep-id:uid=10001,gid=10001` maps the host user to the container user, so `~/pythia/data` stays owned by the
host user. The data folder is mounted with `:z` (shared SELinux label) because the job containers use it while the
server runs. Podman's default image format drops the Dockerfile health check, so the unit declares its own.

Logs, including the migration steps of every start: `journalctl --user -u pythia`.

## Upgrades

Build the new image, then restart the service (`docker compose up -d`, or `systemctl --user restart pythia`); the
entrypoint migrates the database before the server starts. Back up first (see [operations](../operations.md#backups)).
With several instances on one database, restart them one after another.
