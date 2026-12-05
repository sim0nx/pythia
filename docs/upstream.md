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
URLs point at pythia (`/files/cache/<project>/...`); hashes, sizes, `requires-python`, yanks, upload times, core metadata,
provenance and project status markers are kept. A page is served from the database while younger than the TTL,
then revalidated (ETag). When upstream cannot be reached, the stored page is served and marked with the response
header `X-Pythia-Upstream: stale`. Files that upstream lists without a SHA-256 are left out. Pages (and core
metadata files) are sent compressed when the client accepts it: zstd for uv, gzip for pip; a large page such as
pydantic-core's shrinks from about 10 MB to under 2 MB.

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

Admin, Cache (`cache.manage`): what is in use from upstream. A version is "in use" once a client downloaded one of
its files (it is stored in the cache). Projects whose page was requested but none of whose files was downloaded
(resolvers ask for pages and core metadata of many versions they never install) carry no usage data and are hidden;
a switch above the list shows them.

- **Licenses in use**: the cached projects grouped by license, as a chart; select a license to filter the list.
  The group is the package's `License-Expression` (SPDX) if it declares one, else its license classifiers mapped to
  SPDX ids (`License :: OSI Approved :: MIT License` becomes `MIT`), else a short one-line `License` field, else
  "Unknown". The declared values are shown in the details.
- **Per project**: the versions in use, their licenses, OSV advisories affecting them (malicious ones in red),
  requests from the cache, size, the newest upstream release ("outdated" when the newest version in use is older),
  versions yanked upstream and the upstream status (archived, deprecated, quarantined).
- **Details** (click a row to expand it): per version its files, licenses, advisories (linked to osv.dev), requests,
  Requires-Python, first caching and last download; the projects it requires and the cached projects that require
  it (from `Requires-Dist`; `*` marks dependencies needed only with an extra); selecting one opens its row.

Licenses, dependencies and summaries come from the core metadata of the cached files, read by `pythia cache analyse`
from a timer (every 10 minutes in the samples, see [operations](operations.md#maintenance-jobs)). It reads only
local data (the cached `.metadata`, else the METADATA / PKG-INFO inside the wheel or sdist), never asks upstream
and never runs inside the server, so downloads are not slowed. Until it has run, new versions show "not analysed
yet". Advisories need the OSV data (`pythia osv refresh`); request counts cover the statistics period
(`prune.downloads_days`).

The cache page also offers:

- **Pin** a project to keep its files whatever the eviction rules say.
- **Purge** a project to delete its cached files (its page is fetched again).
- **Eviction rules**: a size cap for the whole cache (least recently downloaded files go first) and/or "not
  downloaded for N days". A file is evicted when either rule selects it; pinned projects are never evicted but count
  towards the size cap. Preview shows what a run would delete; `pythia cache evict` applies the stored rules from a
  timer, and "run now" does the same from the UI.

## Dependencies of local projects

For signed-in users, every release of a local project has a **Dependencies** tab (one look can make pythia ask
upstream for hundreds of pages, so anonymous visitors do not get it): its whole dependency tree, resolved for a target that
can be changed on the page:

- **Python version**: by default the newest one the release supports (`Requires-Python`);
- **operating system**: Linux, macOS or Windows;
- **extras** of the release, switched on one by one.

Requirements whose environment markers do not match the target (`sys_platform == "win32"` on Linux, an extra that
is off, ...) are listed under "Not for this target" and not followed.

Every project in the tree gets one version that satisfies all the ranges asking for it, as pip and uv do: a local
project's own releases first; else the newest matching version already in the cache; else the newest matching
upstream version. Yanked versions and versions whose `Requires-Python` excludes the target are skipped, and the
upstream policies apply as for clients (blocked projects, minimum age, malicious releases). When no version satisfies
every range, the project is shown as a conflict, with each range and who asks for it. The resolver does not try
older versions of the parents to get around a conflict, as an installer would; the conflict shows which ranges to
look at.

What is missing to resolve the tree is fetched like an install would: upstream pages not stored yet, and the core
metadata (`.metadata`) of the chosen versions, kept in the cache. Distribution files are never downloaded; a version
that publishes no `.metadata` (old sdist-only releases) shows "requirements unknown" until a client downloads it.
The first look at a large tree takes a few seconds, later ones are served from the cache.

The page shows the tree as a graph (drag nodes, zoom, hover for the ranges; dashed lines come from an extra) and as a
table with each project's version, source (local, cached, upstream not cached yet), license, the ranges asking for
it, its depth and OSV advisories affecting the chosen version, plus the license spread of the whole tree.
