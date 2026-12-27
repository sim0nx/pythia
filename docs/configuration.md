# Configuration

There are two kinds of settings:

- **Deployment settings** (this page): read at start from `config.yaml` in the project folder (optional; `/app/config.yaml`
  in the container) and from environment variables. Changing them needs a restart.
- **Settings stored in the database**, changed in the web UI by administrators: the upstream connection and policies,
  retention defaults, cache eviction rules, "second factor required for password sign-ins" and the
  external-images switch. They reach every worker at once on PostgreSQL (LISTEN/NOTIFY); with SQLite, workers check
  a stamp file at most every `database.settings_check_seconds`.

## File and environment

`config.yaml_sample` lists every deployment setting with comments; copy it to `config.yaml` (mode 0640 or stricter:
it holds the master key). Every value can also be set, or overridden, with an environment variable
`PYTHIA_<SECTION>__<KEY>` (two underscores between section and key). Lists are comma-separated in the environment:

```bash
PYTHIA_SECURITY__MASTER_KEY=...
PYTHIA_SERVER__PUBLIC_URL=https://pypi.example.org
PYTHIA_SERVER__TRUSTED_PROXIES=127.0.0.1,10.0.0.0/8
```

`PYTHIA_CONFIG_FILE` reads another file instead of `config.yaml` in the project folder (e.g.
`/etc/pythia/config.yaml`; it must exist), or no file at all with `PYTHIA_CONFIG_FILE=none` (environment variables
and defaults only).

Relative paths (`database.url` for SQLite, `storage.path`, `ui.dist_path`) are resolved against the project folder.
granian, the server, reads its own `GRANIAN_*` variables (e.g. `GRANIAN_LOG_LEVEL`),
except `GRANIAN_WORKERS`: the number of workers is `server.workers`.

## Reference

### database

| Key | Default | |
|-----|---------|---|
| `url` | `sqlite:///data/pythia.db` | SQLite (`sqlite:////absolute/path` with four slashes) or `postgresql://user:password@host/db` |
| `settings_check_seconds` | `1800` | How often workers look for changed database settings without PostgreSQL; 0 = every request |

SQLite suits a single host with moderate traffic. Use PostgreSQL for several hosts, or for many workers under load.

### security

| Key | Default | |
|-----|---------|---|
| `master_key` | none (required) | Encrypts secrets at rest; create with `pythia master-key generate` |

### server

| Key | Default | |
|-----|---------|---|
| `public_url` | none | External URL, e.g. `https://pypi.example.org`; used in instructions and as the allowed origin |
| `allowed_origins` | origin of `public_url` | Origins allowed to send state-changing browser requests |
| `trusted_proxies` | `127.0.0.1` | Addresses or networks whose `X-Forwarded-*` headers are trusted |
| `trust_unix_socket` | `true` | Connections over the Unix socket come from the proxy |
| `public_files_url` | none | Proxy-served files, see [reverse proxy](install/reverse-proxy.md#proxy-served-files-optional) |
| `workers` | `4` | granian worker processes started by `scripts/serve.sh` and the container; a `--workers` argument wins |
| `debug` | `false` | Exposes the OpenAPI documentation at `/api/docs`; never in production |

### index

| Key | Default | |
|-----|---------|---|
| `read_mode` | `public` | `public`: anyone may read the index and the project pages; `authenticated`: installers need an API key, the web UI a sign-in |
| `legacy_packages_urls` | `false` | Redirect `/packages/<filename>` to the file, for lock files made against an index server that ran at this address before (see [moving from another index server](clients.md#moving-from-another-index-server)) |

### storage, limits, prune, ui

| Key | Default | |
|-----|---------|---|
| `storage.path` | `data` | Uploads go to `<path>/local/`, the upstream cache to `<path>/cache/` |
| `limits.max_upload_mb` | `512` | Largest upload (checked while it streams in) |
| `limits.max_body_kb` | `1024` | Largest other request body |
| `prune.audit_days` | `365` | Audit events older than this are deleted by `pythia prune` |
| `prune.downloads_days` | `400` | Daily download statistics and cache traffic |
| `prune.upstream_pages_days` | `90` | Stored upstream pages nobody asked for and without cached files |
| `ui.dist_path` | `frontend/dist` | The web UI build |

### session, login

| Key | Default | |
|-----|---------|---|
| `session.idle_timeout_minutes` | `30` | A session without requests ends |
| `session.absolute_timeout_hours` | `12` | Every session ends this long after sign-in |
| `session.mfa_timeout_minutes` | `5` | Time to complete the second factor |
| `session.cookie_secure` | `true` | Disable only for local development over plain HTTP |
| `login.free_failures` | `5` | Failed attempts before delays start (per account, address and second factor) |
| `login.max_delay_seconds` | `900` | Upper bound of the doubling delay; there is never a permanent lockout |

### webauthn

Security keys and passkeys are offered once `rp_id` and `origins` are set.

| Key | Default | |
|-----|---------|---|
| `rp_id` | none | Host name of the web UI, e.g. `pypi.example.org` |
| `rp_name` | `pythia` | Name shown by the authenticator |
| `origins` | none | Origins of the web UI, e.g. `https://pypi.example.org` |

### api_keys

| Key | Default | |
|-----|---------|---|
| `allow_non_expiring` | `true` | Keys may be created without an expiry date |
| `max_lifetime_days` | `365` | Upper bound for keys that expire; empty = none |

### oidc

Single sign-on with an OpenID Connect provider; see [users and access](access.md#single-sign-on).

| Key | Default | |
|-----|---------|---|
| `enabled` | `false` | Offer the single sign-on button |
| `issuer` | none | Issuer identifier; discovery is read from `<issuer>/.well-known/openid-configuration` |
| `client_id`, `client_secret` | none | The client registered at the provider |
| `redirect_uri` | none | `https://pypi.example.org/api/v1/auth/oidc/callback` (registered at the provider) |
| `scopes` | `openid, email, profile` | Requested scopes |
| `roles_claim` | `groups` | Claim holding group or role names for the role mapping |
| `auto_activate` | `false` | Accounts created by a first sign-in are usable at once; otherwise an admin activates them |
| `link_verified_email` | `true` | Link a first sign-in to an existing account with the same verified e-mail |
| `display_name` | `Single sign-on` | Label of the button |
| `allowed_algorithms` | RSA, PSS, ECDSA, EdDSA | ID token signature algorithms (never `none` or HMAC) |

!!! warning "link_verified_email"
    Only keep it on for a provider you fully trust: whoever controls its e-mail verification can take over local
    accounts.
