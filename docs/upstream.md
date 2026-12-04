# Upstream and cache

Every project name that is not a local project is passed through to the upstream index. Clients see one index;
pythia keeps a copy of what they used.

## Connection

Admin, Upstream (the connection needs `admin`): on/off, the Simple API URL (default `https://pypi.org/simple/`),
optional HTTP Basic credentials (the password is stored encrypted with the master key), an outbound proxy, the
request timeout and the page TTL. When no proxy is set there, the usual `HTTPS_PROXY` / `NO_PROXY` environment
variables apply.

## Pages

Project pages are fetched as JSON (HTML for indexes without JSON), stored in the database and rewritten so that file
URLs point at pythia (`/files/cache/...`); hashes, sizes, `requires-python`, yanks, upload times, core metadata,
provenance and project status markers are kept. A page is served from the database while younger than the TTL,
then revalidated (ETag). When upstream cannot be reached, the stored page is served and marked with the response
header `X-Pythia-Upstream: stale`. Files that upstream lists without a SHA-256 are left out.

## Files

A file is fetched on its first download and streamed to the client while it is written to
`<storage.path>/cache/`. It is kept only when its SHA-256 matches the page; concurrent downloads of the same file
share one fetch. `.metadata` and provenance documents are cached the same way.

## Policies

Admin, Upstream (`policy.manage`); all off by default.

- **Allow and deny lists** of project name patterns. Blocked projects answer `403`.
- **Minimum release age**: files uploaded upstream less than N days ago are hidden (files without an upload time
  count as old). This gives the community time to spot a compromised release before you install it.
- **Hide malicious releases**: releases with an OSV `MAL-*` advisory (malicious package) are hidden. Needs the OSV
  data, refreshed by `pythia osv refresh` (see [operations](operations.md#maintenance-jobs)). Other advisories are
  shown in the web UI but do not hide anything.

Upstream yanks and project status markers (archived, quarantined, deprecated) are always mirrored; a quarantined
upstream project offers no files.

The "inspect" box on the same page shows what pythia knows about one upstream project: versions, hidden ones,
advisories, and whether a policy blocks it. `cache.manage` can force a refresh of its page.

## Local names and upstream names

A local project hides the upstream project of the same name. Creating a local project whose name exists upstream
needs `project.claim` (admins); if upstream cannot be asked, the creation is refused. Deleting a local project frees
the name: it is served from upstream again.

## Cache management

Admin, Cache (`cache.manage`): cached projects with their file count, size and last use.

- **Pin** a project to keep its files whatever the eviction rules say.
- **Purge** a project to delete its cached files (its page is fetched again).
- **Eviction rules**: a size cap for the whole cache (least recently downloaded files go first) and/or "not
  downloaded for N days". A file is evicted when either rule selects it; pinned projects are never evicted but count
  towards the size cap. Preview shows what a run would delete; `pythia cache evict` applies the stored rules from a
  timer, and "run now" does the same from the UI.
