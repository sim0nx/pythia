# Using the index

The examples use `https://pypi.example.org`; the home page of the web UI shows the same commands with the real URL.

| | URL |
|---|---|
| Index (Simple API) | `https://pypi.example.org/simple/` |
| Upload | `https://pypi.example.org/legacy/` |

`/simple/` lists only local projects; every other name is passed through to the upstream index, so pythia can be
the only index your tools know.

## Installing

=== "pip"

    ```bash
    pip install --index-url https://pypi.example.org/simple/ <project>
    ```

    Or for every command, in `pip.conf` / `pip.ini`:

    ```ini
    [global]
    index-url = https://pypi.example.org/simple/
    ```

=== "uv"

    In `pyproject.toml`:

    ```toml
    [[tool.uv.index]]
    name = "pythia"
    url = "https://pypi.example.org/simple/"
    default = true
    ```

    Or for one command: `uv pip install --index-url https://pypi.example.org/simple/ <project>`.

## Authenticated read mode

With `index.read_mode: authenticated`, installers need an API key, sent with HTTP Basic: the key is the password,
the username is ignored (use `__token__`). Account passwords are never accepted by the index.

=== "pip"

    ```bash
    pip install --index-url "https://__token__:$PYTHIA_TOKEN@pypi.example.org/simple/" <project>
    ```

    Or keep the credentials out of the URL with a `~/.netrc` (mode 0600):

    ```text
    machine pypi.example.org login __token__ password <api key>
    ```

=== "uv"

    With the `pythia` index above, uv reads the credentials from the environment:

    ```bash
    export UV_INDEX_PYTHIA_USERNAME=__token__
    export UV_INDEX_PYTHIA_PASSWORD=<api key>
    ```

Create a key in the web UI (Profile, API keys); every valid key may read. For machines that only install, use a key
of a [service account](access.md#service-accounts-and-api-keys) without roles.

## Publishing

Uploads need an API key whose owner may upload to the project: owners and maintainers of an existing project, or,
for a new project, holders of the `publisher` role (see [users and access](access.md)). The uploader of a new
project becomes its owner.

=== "uv"

    ```bash
    uv publish --publish-url https://pypi.example.org/legacy/ --token "$PYTHIA_TOKEN"
    ```

=== "twine"

    ```bash
    twine upload --repository-url https://pypi.example.org/legacy/ -u __token__ -p "$PYTHIA_TOKEN" dist/*
    ```

    Or in `~/.pypirc`:

    ```ini
    [distutils]
    index-servers = pythia

    [pythia]
    repository = https://pypi.example.org/legacy/
    username = __token__
    password = <api key>
    ```

Uploads are checked as strictly as on pypi.org:

- wheels and `.tar.gz` sdists only; the filename must match the project name and version of the upload;
- the SHA-256 digest (and MD5 / BLAKE2 when sent) must match; the core metadata must be valid;
- local versions (`1.0+local`) are refused; one sdist per release;
- an existing filename is refused, also with identical content (`twine upload --skip-existing` and
  `uv publish` skip such files); the name of a deleted file may be used again;
- a new project whose name exists upstream needs the `project.claim` permission (admins), so nobody can shadow an
  upstream project by accident;
- archived and quarantined projects take no uploads.

## Moving from another index server

Lock files (`uv.lock`, `pylock.toml`, pinned requirements with URLs) store the URL of every file. When pythia
replaces another index server at the same address, the index URL in those files stays valid, so `uv lock` changes
nothing, but the file URLs point at the old server's layout. With `index.legacy_packages_urls` on (off by default;
`PYTHIA_INDEX__LEGACY_PACKAGES_URLS=true`), pythia accepts the common `/packages/<filename>` form (also with folders
before the filename) and answers with a redirect to the file as the project page lists it, so existing lock files
keep working without re-locking. Turn it off again once the lock files have been made against pythia. The same rules apply as on the project page: read access, a
local project shadows the upstream one, quarantined projects and files hidden by a policy are not found. The hashes
in the lock file still protect the downloads.

### Importing the old server's files

`pythia import <folder>` uploads every wheel and sdist below a folder (for example the old server's package
directory), as an upload would: the same validation applies, files pythia refuses are reported and skipped. Each file
keeps its date on disk (the earlier of its creation and modification time) as upload date; releases and projects take
the date of their oldest file. The command can be run again: files pythia already holds (same name and content) only
get their date corrected, never to a later one, which also fixes the dates of files uploaded before by other means.

```bash
pythia import /srv/old-index/packages --dry-run
pythia import /srv/old-index/packages
```

- files of projects whose name exists upstream are rejected (as for uploads without `project.claim`); `--claim`
  imports them, so the local project shadows the upstream one;
- a file with the name of a file pythia holds but other content is rejected;
- the exit code is 3 when a file was rejected, the output lists each file with its outcome;
- imported projects get no members: give them owners with `pythia projects grant` (see
  [Users and access](access.md#project-roles)).

## API

Scripts can use the REST API under `/api/v1/` with an API key as Bearer token
(`Authorization: Bearer <api key>`). With `server.debug` on, the OpenAPI documentation is at `/api/docs`.
