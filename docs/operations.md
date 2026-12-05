# Operations

## Maintenance jobs

Background work runs as CLI commands started by timers. The samples run them as systemd services
(`deploy/systemd/pythia-<job>.service` + `.timer`), as one-shot podman containers
(`deploy/container/pythia-<job>.container` with the same timers), or from cron with docker compose (the lines are in
`deploy/container/compose.yaml_sample`).

| Job | Command | Sample schedule | Does |
|-----|---------|-----------------|------|
| prune | `pythia prune` | daily 03:00 | Deletes audit events, download statistics and unused upstream pages older than the `prune.*` periods, expired sessions and stale sign-in state |
| retention | `pythia retention` | daily 03:30 | Deletes local releases according to the retention rules |
| cache-evict | `pythia cache evict` | daily 04:00 | Evicts cached upstream files according to the eviction rules |
| cache-analyse | `pythia cache analyse` | every 10 minutes | Reads license, dependencies and summary of newly cached files for the cache page (local files only) |
| osv-refresh | `pythia osv refresh` | every 4 hours | Downloads the OSV advisories for PyPI (needed to hide malicious releases) |

`pythia retention --dry-run` and `pythia cache evict --dry-run` show what a run would delete; the web UI has the
same previews. Without internet access, fetch `https://osv-vulnerabilities.storage.googleapis.com/PyPI/all.zip`
elsewhere and import it with `pythia osv refresh --file all.zip`. Deletions by retention and eviction runs are
recorded in the audit log. `pythia cache analyse --verbose` prints what it found per file; `--again` re-reads
files analysed before (after an upgrade that changes the license grouping).

## Retention

Retention deletes old releases of local projects, with all their files. Rules (Admin, Retention, for the default;
the project's Manage tab for one project):

- keep the newest N versions;
- delete releases not downloaded for N days;
- delete releases uploaded more than N days ago.

A release is deleted only when every rule that is set agrees; no rules means keep everything. Owners of a project
can use the default, set their own rules or turn retention off for it. Both places offer a preview and "run now".

## Statistics

Downloads are counted per file and day (counts only, no client data), together with cache hits, misses and upstream
traffic; the dashboard and the project pages show them. Each worker buffers the counts and writes them every few
seconds and at shutdown.

## Backups

| What | How | Needed |
|------|-----|--------|
| Master key | Copy of `security.master_key`, kept apart | Always: without it TOTP secrets and the upstream password cannot be decrypted |
| Database | SQLite: `sqlite3 data/pythia.db ".backup /backup/pythia.db"` (consistent while running); PostgreSQL: `pg_dump` | Always |
| `data/local/` | File copy (rsync, snapshots) after the database backup | Always: uploaded packages exist nowhere else |
| `data/cache/` | Optional | Fetched again from upstream when missing |

Restore the database and `data/local/` together, then start pythia with the same master key; it migrates the
database to the current version. Files in `data/local/` without a database row are never served.

## Upgrades

Back up, update the code or image, restart: the start migrates the database before the server accepts requests,
and a failed migration stops the start. With several instances on one database, restart them one after another
(see [container](install/container.md#upgrades) and [host](install/host.md#upgrades)).

## Monitoring

- `GET /healthz` answers `{"status":"ok"}` when the server and its database work; the container image and the
  quadlet use it as health check.
- granian writes an access log; pythia logs to standard output / the journal.
- `X-Pythia-Upstream: stale` in responses (and the "stale" marker in Admin, Upstream) means upstream could not be
  reached and stored pages are served.
