# Reverse proxy

pythia speaks plain HTTP; TLS, HSTS and the public port belong to a reverse proxy. Samples (TLS, HSTS, upload size,
streaming, proxy-served files):

| Proxy | Sample |
|-------|--------|
| nginx | `deploy/nginx.conf` |
| Caddy | `deploy/Caddyfile` |
| Apache httpd | `deploy/apache.conf` |

They connect to the Unix socket of the [host installation](host.md) (`/run/pythia/socket`); for a
[container](container.md), point them at `127.0.0.1:8000` instead (each sample says how).

## What the proxy must do

- **Forward the client address.** pythia uses it for login throttling and the audit log. It trusts
  `X-Forwarded-For` / `X-Forwarded-Proto` only from `server.trusted_proxies` (default `127.0.0.1`) and, with
  `server.trust_unix_socket` (default on), from connections over the Unix socket. The proxy must overwrite (nginx)
  or append to (Apache, Caddy) the header; pythia takes the right-most address. For a container, the proxy's
  connections arrive from the container network's gateway: set `PYTHIA_SERVER__TRUSTED_PROXIES` to it.
- **Allow large uploads.** Keep the body limit in line with `limits.max_upload_mb` (512 MB by default); pythia
  checks the limit as well while the upload streams in. nginx should not buffer request bodies
  (`proxy_request_buffering off`).
- **Stream responses.** Files from upstream that are not cached yet are passed to the client while pythia fetches
  them; the samples turn response buffering off.
- **Set HSTS.** pythia sends every other security header itself (CSP with a nonce, `X-Content-Type-Options`, ...).

Set `server.public_url` to the external URL (e.g. `https://pypi.example.org`); pythia uses it in the instructions
it shows and, unless `server.allowed_origins` is set, as the only origin allowed to send state-changing browser
requests.

## Proxy-served files (optional)

In the public read mode, the proxy can serve stored files itself, which keeps large downloads away from the Python
workers. Set `server.public_files_url` (e.g. `/files-direct`, or an `https://` URL of another host serving the same
folders): pythia then answers file requests with a `302` to `<public_files_url>/local/...` or
`<public_files_url>/cache/...` after counting the download. Files from upstream that are not cached yet are still
streamed by pythia. In the authenticated read mode the setting is ignored: pythia checks every download.

The samples contain the matching location, commented out. Enable it only together with `server.public_files_url`
and the public read mode: the proxy serves these files without any check. The location is written so that:

- only `data/local/` and `data/cache/` are exposed, never `data/` itself (it may hold the SQLite database);
- hidden files and folders (the `.tmp` folder of partial writes) are never served;
- the proxy user needs read access: it is in the group `pythia`, the service runs with `UMask=0027` and stored files
  are created mode 0644.
