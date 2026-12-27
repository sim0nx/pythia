# Users and access

## First administrator

There are no default credentials. Create the first administrator on the command line:

```bash
pythia create-admin --email admin@example.org --full-name "Admin"
```

It prints a generated one-time password. Sign in with it in the web UI: pythia then asks for a new password (the
password rules apply from there on). Scripts can pass their own one-time password on the first line of stdin with
`--password-stdin`; it is not checked against the rules, and it must be changed at the first sign-in as well.

Everything else is done in the web UI under Admin.

## Who may read

`index.read_mode` (see [configuration](configuration.md#index)) decides:

- `public`: anyone may use the Simple API, download files and see the home page, search and project pages;
- `authenticated`: installers need an API key (see [using the index](clients.md#authenticated-read-mode)), the web
  UI a sign-in.

## Global roles

Roles are bundles of global permissions. Users get roles from an administrator or from the
[single sign-on role mapping](#single-sign-on); service accounts from an administrator.

| Permission | Allows |
|------------|--------|
| `admin` | Everything (implies all the others) |
| `project.create` | Create new local projects (by uploading) |
| `project.claim` | Create a local project whose name exists upstream |
| `project.manage_any` | Owner rights on every project |
| `project.upload_any` | Upload to every project (nothing else: no yank, delete or member changes) |
| `cache.manage` | Cache pins, purge, eviction rules |
| `policy.manage` | Upstream allow/deny lists, minimum age, malicious-release hiding |
| `user.manage` | Users, roles, groups, service accounts |
| `audit.read` | The audit log |

Built-in roles: **admin** (`admin`), **publisher** (`project.create`), **user** (no permission: reads the index and
works on the projects it is a member of), **uploader** (`project.create`, `project.upload_any`: meant for a shared
CI service account). Further roles can be created in the UI.

## Project roles

Access to a project comes from its members, managed by its owners on the project page (Manage tab):

- **owner**: upload, yank, delete files, releases or the project, change the project status, manage members;
- **maintainer**: upload and yank.

Members can be users, service accounts and groups; a group's role applies to all its members. A project always keeps
at least one owner. Whoever uploads a new project becomes its owner, except a service account holding
`project.upload_any` (e.g. a shared CI job): it gets no membership, so people are added as owners afterwards (holders of
`project.manage_any`, such as admins, can manage the project meanwhile).

To give a user, group or service account a role on many projects at once (e.g. after a migration), use the CLI or
`POST /api/v1/projects/-/grant` (holders of `project.manage_any`). Existing members get the new role; a project's last
owner is not demoted (reported as refused):

```bash
pythia projects grant --group platform-team --role owner --all
pythia projects grant --user alice@example.org --role maintainer demo-pkg other-pkg --dry-run
```

## Groups

Groups are named sets of users and service accounts, created and filled by holders of `user.manage`. They carry no
global permissions; they exist to give project roles to many accounts at once.

## Service accounts and API keys

API keys (`pyt_<id>_<secret>`, shown once at creation) authenticate tools: HTTP Basic with the key as password for
installers and uploads, `Authorization: Bearer` for the REST API. A key never has more rights than its owner and can
be narrowed:

- to some of its owner's global permissions;
- to a list of projects (also projects not created yet): such a key acts on these projects only and keeps no global
  permission except `project.create` and `project.upload_any`, which then apply to its projects only (an admin's
  project-limited key cannot manage users or settings);
- by an expiry date (`api_keys.allow_non_expiring`, `api_keys.max_lifetime_days`).

Users create their own keys under Profile. **Service accounts** are non-personal accounts for CI and other machines:
they cannot sign in, get global roles and project roles like users and own API keys managed by `user.manage`. A
user manager cannot give a service account permissions they do not hold themselves, nor create keys for, change or
delete a service account that holds such permissions.

A CI job that publishes many projects (a shared pipeline) uses a service account with the **uploader** role: it may
create projects and upload to every project, but not yank or delete. Narrow its keys to projects where possible;
creating a project whose name exists upstream still needs `project.claim`.

## Sign-in security

- Passwords are hashed with argon2; failed sign-ins slow down progressively (per account, address and second
  factor) without ever locking an account (`login.*`).
- Second factors: TOTP apps, security keys and passkeys (WebAuthn; needs `webauthn.rp_id` and `webauthn.origins`)
  and one-time recovery codes. Administrators can require a second factor for every password sign-in (Settings).
- Sessions are server-side (cookie `__Host-pythia_session`), end after `session.idle_timeout_minutes` without
  activity and at the latest after `session.absolute_timeout_hours`; users see and end their sessions under Profile.
- An administrator can block an account, which also stops its API keys.

## Single sign-on

With `oidc.enabled` and the provider settings (see [configuration](configuration.md#oidc)) the sign-in page offers
a single sign-on button. Register `https://pypi.example.org/api/v1/auth/oidc/callback` as redirect URI at the
provider.

- A first sign-in creates an account, blocked until an administrator activates it unless `oidc.auto_activate` is on;
  with `oidc.link_verified_email` it is linked to an existing account with the same verified e-mail instead.
- Users can also link their provider identity to their account under Profile, after confirming their password.
- **Role mapping** (Admin, Settings): values of the `oidc.roles_claim` claim (e.g. provider groups) are mapped to
  pythia roles; the mapped roles are updated at every sign-in.

## Audit log

Sign-ins (also with single sign-on), account and role changes, uploads, deletions (also by retention and eviction runs) and setting changes are
recorded with the acting user or key and the client address (Admin, Audit; `audit.read`). `pythia prune` deletes events older
than `prune.audit_days`.
