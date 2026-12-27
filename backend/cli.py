"""Command line interface: `pythia <command>`."""

import argparse
import asyncio
import pathlib
import secrets
import sys
from collections.abc import Sequence
from typing import TYPE_CHECKING

from backend import __version__
from backend.security import secretbox

if TYPE_CHECKING:
  import uuid


def _master_key_generate(_args: argparse.Namespace) -> int:
  # only the key on stdout, so it can be captured; where it goes (config.yaml or the environment) is the admin's choice
  print(secretbox.generate_key())
  print('set it as security.master_key in config.yaml or as PYTHIA_SECURITY__MASTER_KEY; keep a backup', file=sys.stderr)
  return 0


def _one_time_password(args: argparse.Namespace) -> str | None:
  """The initial admin's one-time password (D73): from stdin with --password-stdin, else generated.

  Args:
    args: Parsed arguments of `create-admin`.

  Returns:
    The password, or None for an empty line on stdin.
  """
  if not args.password_stdin:
    return secrets.token_urlsafe(18)  # 24 characters; printed once, changed at the first sign-in
  password = str(sys.stdin.readline()).rstrip('\n')  # sys.stdin is typed loosely
  if not password.strip():
    print('error: empty password', file=sys.stderr)
    return None
  return password


async def _create_admin_async(email: str, full_name: str, password: str, *, show_password: bool) -> int:
  from backend.api.problems import Problem
  from backend.auth.permissions import BuiltinRole
  from backend.db.engine import Database
  from backend.services import users as user_service
  from backend.settings import get_settings

  database = Database(get_settings().database.url)
  try:
    async with database.session() as session:
      admin_role = await user_service.builtin_role(session, BuiltinRole.ADMIN)
      user = await user_service.create_user(
        session, None, email=email, full_name=full_name, password=password, role_ids=[admin_role.id], must_change_password=True, check_policy=False
      )
      await session.commit()
  except Problem as exc:
    print(f'error: {exc}', file=sys.stderr)
    return 1
  finally:
    await database.dispose()
  print(f'created admin {user.email} ({user.id})')
  if show_password:
    print(f'one-time password: {password}')
  print('sign in with it in the web UI and choose a new password (required at the first sign-in)', file=sys.stderr)
  return 0


def _create_admin(args: argparse.Namespace) -> int:
  password = _one_time_password(args)
  if password is None:
    return 1
  return asyncio.run(_create_admin_async(args.email, args.full_name, password, show_password=not args.password_stdin))


async def _osv_refresh_async(file: str | None, url: str | None) -> int:
  import tempfile

  import httpx2

  from backend.db.engine import Database
  from backend.settings import get_settings
  from backend.upstream import config as upstream_config
  from backend.upstream import osv

  source_url = url or osv.EXPORT_URL
  database = Database(get_settings().database.url)
  try:
    with tempfile.TemporaryFile() as download:
      if file is None:
        async with database.session() as session:
          config = await upstream_config.load_config(session)
        # the export is public: no upstream credentials, but the configured outbound proxy
        client = httpx2.AsyncClient(proxy=config.proxy, timeout=httpx2.Timeout(config.timeout_seconds), follow_redirects=True)
        async with client, client.stream('GET', source_url) as response:
          if response.status_code != 200:
            print(f'error: {source_url} answered {response.status_code}', file=sys.stderr)
            return 1
          async for chunk in response.aiter_bytes():
            download.write(chunk)
        source = download
      else:
        source = open(file, 'rb')  # noqa: ASYNC230, PTH123, SIM115  # a local file given by the admin, read once
      with source:
        source.seek(0)
        advisories = list(osv.read_export(source))
    async with database.session() as session:
      count = await osv.replace_all(session, iter(advisories))
      await session.commit()
  except (OSError, httpx2.HTTPError, ValueError) as exc:
    print(f'error: {exc}', file=sys.stderr)
    return 1
  finally:
    await database.dispose()
  print(f'stored {count} OSV advisories')
  return 0


def _osv_refresh(args: argparse.Namespace) -> int:
  return asyncio.run(_osv_refresh_async(args.file, args.url))


async def _prune_async() -> int:
  from backend.db.engine import Database
  from backend.services import audit, downloads, housekeeping
  from backend.settings import get_settings

  settings = get_settings()
  database = Database(settings.database.url)
  try:
    async with database.session() as session:
      pages, keys = await housekeeping.prune_upstream_pages(session, settings.prune.upstream_pages_days)
      counts = {
        'audit_event': await audit.prune(session, settings.prune.audit_days),
        'download_statistics': await downloads.prune(session, settings.prune.downloads_days),
        'upstream_project': pages,
        **await housekeeping.prune_auth_state(session),
      }
      await session.commit()
  finally:
    await database.dispose()
  await asyncio.to_thread(_delete_keys, settings.storage.cache_path, keys)
  print(', '.join(f'{name}: {count}' for name, count in counts.items()))
  return 0


def _prune(_args: argparse.Namespace) -> int:
  return asyncio.run(_prune_async())


def _delete_keys(root: pathlib.Path, keys: list[str]) -> None:
  from backend.storage.filesystem import FileSystemStorage

  storage = FileSystemStorage(root)
  for key in keys:
    storage.delete(key)


async def _retention_async(projects: list[str] | None, *, dry_run: bool) -> int:
  from backend.api.problems import Problem
  from backend.auth.principal import system_principal
  from backend.db.base import utcnow
  from backend.db.engine import Database
  from backend.services import audit, retention, stored_files
  from backend.services import projects as project_service
  from backend.settings import get_settings
  from backend.storage.filesystem import FileSystemStorage

  settings = get_settings()
  database = Database(settings.database.url)
  now = utcnow()
  try:
    async with database.session() as session:
      try:
        selected = (
          [await project_service.get_project(session, name) for name in projects] if projects is not None else await project_service.list_projects(session)
        )
      except Problem as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 1
      if dry_run:
        candidates = [item for project in selected for item in await retention.preview(session, project, now)]
        keys: list[str] = []
      else:
        candidates, keys = await retention.apply(session, selected, now)
        if candidates:
          audit.record(
            session,
            'retention.apply',
            actor=system_principal('system:retention'),
            details={'releases': [f'{item.project} {item.version}' for item in candidates], 'bytes': sum(item.size for item in candidates)},
          )
        await session.commit()
        await stored_files.delete_unreferenced(session, FileSystemStorage(settings.storage.local_path), keys)
  finally:
    await database.dispose()
  verb = 'would delete' if dry_run else 'deleted'
  for item in candidates:
    print(f'{verb} {item.project} {item.version} ({item.files} files, {item.size} bytes; {", ".join(item.reasons)})')
  print(f'{len(candidates)} releases {"would be deleted" if dry_run else "deleted"}')
  return 0


def _retention(args: argparse.Namespace) -> int:
  return asyncio.run(_retention_async(args.project, dry_run=args.dry_run))


async def _cache_evict_async(*, dry_run: bool) -> int:
  from backend.auth.principal import system_principal
  from backend.db.base import utcnow
  from backend.db.engine import Database
  from backend.services import audit, eviction
  from backend.settings import get_settings

  settings = get_settings()
  database = Database(settings.database.url)
  now = utcnow()
  try:
    async with database.session() as session:
      if dry_run:
        candidates, keys = await eviction.preview(session, now), []
      else:
        candidates, keys = await eviction.apply(session, now)
        if candidates:
          audit.record(
            session,
            'cache.evict',
            actor=system_principal('system:eviction'),
            details={'files': len(candidates), 'bytes': sum(item.size for item in candidates)},
          )
        await session.commit()
  finally:
    await database.dispose()
  await asyncio.to_thread(_delete_keys, settings.storage.cache_path, keys)
  verb = 'would evict' if dry_run else 'evicted'
  for item in candidates:
    print(f'{verb} {item.filename} ({item.size} bytes; {", ".join(item.reasons)})')
  print(f'{len(candidates)} files ({sum(item.size for item in candidates)} bytes) {"would be evicted" if dry_run else "evicted"}')
  return 0


def _cache_evict(args: argparse.Namespace) -> int:
  return asyncio.run(_cache_evict_async(dry_run=args.dry_run))


async def _cache_analyse_async(*, again: bool, verbose: bool) -> int:
  from backend.db.base import utcnow
  from backend.db.engine import Database
  from backend.services import cache_analysis
  from backend.settings import get_settings
  from backend.storage.filesystem import FileSystemStorage

  settings = get_settings()
  database = Database(settings.database.url)
  try:
    async with database.session() as session:
      result = await cache_analysis.analyse(session, FileSystemStorage(settings.storage.cache_path), utcnow(), again=again)
  finally:
    await database.dispose()
  if verbose:
    for filename, found in result.files:
      requires = ', '.join(sorted({item['name'] + (' (extra)' if item['optional'] else '') for item in found.requires})) or '-'
      print(f'{filename}: license {found.license!r}; requires {requires}')
  print(f'{result.analysed} files analysed, {result.projects} projects completed')
  return 0


def _cache_analyse(args: argparse.Namespace) -> int:
  return asyncio.run(_cache_analyse_async(again=args.again, verbose=args.verbose))


async def _import_async(folder: pathlib.Path, *, claim: bool, dry_run: bool) -> int:
  import tempfile

  from backend.api.problems import Problem
  from backend.db.engine import Database
  from backend.services import audit, imports
  from backend.settings import get_settings
  from backend.storage.filesystem import FileSystemStorage
  from backend.upstream.client import UpstreamClient

  settings = get_settings()
  database = Database(settings.database.url)
  upstream = UpstreamClient(secretbox.SecretBox.from_key(settings.security.master_key_bytes()))
  principal = imports.import_principal(claim=claim)
  counts = dict.fromkeys(imports.Outcome, 0)
  with tempfile.TemporaryDirectory() as scratch:
    # a dry run stores into a throwaway folder and rolls every file back
    storage = FileSystemStorage(pathlib.Path(scratch) if dry_run else settings.storage.local_path)
    try:
      for path in imports.candidates(folder):
        async with database.session() as session:
          try:
            result = await imports.import_file(session, storage, upstream, principal, path)
          except Problem as exc:
            await session.rollback()
            result = imports.FileResult(path, imports.Outcome.REJECTED, f'{exc.title}: {exc.detail}' if exc.detail is not None else exc.title)
          else:
            await (session.rollback() if dry_run else session.commit())
        counts[result.outcome] += 1
        date = f' ({result.uploaded_at:%Y-%m-%d %H:%M})' if result.uploaded_at is not None else ''
        detail = f': {result.detail}' if result.detail is not None else ''
        print(f'{result.outcome.value} {path.relative_to(folder)}{date}{detail}')
      if not dry_run:
        async with database.session() as session:
          audit.record(session, 'projects.import', actor=principal, details={'folder': str(folder), **{key.value: value for key, value in counts.items()}})
          await session.commit()
    finally:
      await upstream.close()
      await database.dispose()
  summary = ', '.join(f'{value} {key.value}' for key, value in counts.items())
  print(f'{summary}{" (dry run: nothing changed)" if dry_run else ""}')
  return 3 if counts[imports.Outcome.REJECTED] else 0


def _import(args: argparse.Namespace) -> int:
  if not pathlib.Path(args.folder).is_dir():
    print(f'error: {args.folder} is not a folder', file=sys.stderr)
    return 1
  return asyncio.run(_import_async(pathlib.Path(args.folder), claim=args.claim, dry_run=args.dry_run))


async def _projects_grant_async(args: argparse.Namespace) -> int:
  import sqlalchemy as sa

  from backend.api.problems import Problem
  from backend.auth.permissions import ProjectRole
  from backend.auth.principal import system_principal
  from backend.db.engine import Database
  from backend.db.models import Group, ServiceAccount
  from backend.services import audit
  from backend.services import projects as project_service
  from backend.services import users as user_service
  from backend.settings import get_settings

  role = ProjectRole(args.role)
  database = Database(get_settings().database.url)
  try:
    async with database.session() as session:
      subject: dict[str, uuid.UUID] = {}
      if args.user is not None:
        user = await user_service.find_user_by_email(session, args.user)
        subject = {'user_id': user.id} if user is not None else {}
      elif args.group is not None:
        group_id = await session.scalar(sa.select(Group.id).where(Group.name == args.group))
        subject = {'group_id': group_id} if group_id is not None else {}
      else:
        account_id = await session.scalar(sa.select(ServiceAccount.id).where(ServiceAccount.name == args.service_account))
        subject = {'service_account_id': account_id} if account_id is not None else {}
      if not subject:
        print(f'error: no such {"user" if args.user else "group" if args.group else "service account"}', file=sys.stderr)
        return 1
      try:
        selected = await project_service.list_projects(session) if args.all else [await project_service.get_project(session, name) for name in args.projects]
      except Problem as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 1
      counts = dict.fromkeys(project_service.GrantOutcome, 0)
      for project in selected:
        outcome = await project_service.grant_role(session, project, role, **subject)
        counts[outcome] += 1
        print(f'{outcome.value} {project.name}{" (last owner, not demoted)" if outcome == project_service.GrantOutcome.REFUSED else ""}')
      if args.dry_run:
        await session.rollback()
      else:
        details = {'role': role.value, **{key: str(value) for key, value in subject.items()}, **{key.value: value for key, value in counts.items()}}
        audit.record(session, 'projects.grant', actor=system_principal('system:grant'), details=details)
        await session.commit()
  finally:
    await database.dispose()
  print(', '.join(f'{value} {key.value}' for key, value in counts.items()) + (' (dry run: nothing changed)' if args.dry_run else ''))
  return 0


def _projects_grant(args: argparse.Namespace) -> int:
  if bool(args.all) == bool(args.projects):
    print('error: give project names or --all', file=sys.stderr)
    return 2
  return asyncio.run(_projects_grant_async(args))


def build_parser() -> argparse.ArgumentParser:
  """Argument parser with all sub-commands.

  Returns:
    The top-level parser.
  """
  parser = argparse.ArgumentParser(prog='pythia', description='Private Python package index.')
  parser.add_argument('--version', action='version', version=f'%(prog)s {__version__}')
  commands = parser.add_subparsers(dest='command', required=True)

  master_key = commands.add_parser('master-key', help='master key for secrets at rest').add_subparsers(dest='master_key_command', required=True)
  generate = master_key.add_parser('generate', help='print a new master key (for security.master_key)')
  generate.set_defaults(func=_master_key_generate)

  create_admin = commands.add_parser(
    'create-admin', help='create a user with the admin role and print a generated one-time password (no default credentials exist)'
  )
  create_admin.add_argument('--email', required=True)
  create_admin.add_argument('--full-name', required=True)
  create_admin.add_argument(
    '--password-stdin', action='store_true', help='take the one-time password from the first line of stdin instead of generating one (scripts)'
  )
  create_admin.set_defaults(func=_create_admin)

  osv_commands = commands.add_parser('osv', help='OSV vulnerability data').add_subparsers(dest='osv_command', required=True)
  osv_refresh = osv_commands.add_parser('refresh', help='download the PyPI advisories of OSV and replace the stored ones (run by a timer)')
  osv_refresh.add_argument('--file', help='import this all.zip instead of downloading it')
  osv_refresh.add_argument('--url', help='export to download (default: the OSV export of the PyPI ecosystem)')
  osv_refresh.set_defaults(func=_osv_refresh)

  prune = commands.add_parser('prune', help='delete old audit events, statistics and upstream pages, expired sessions and login state (run by a timer)')
  prune.set_defaults(func=_prune)

  retention = commands.add_parser('retention', help='delete local releases according to the retention rules (run by a timer)')
  retention.add_argument('--project', '-p', action='append', metavar='NAME', help='only this project (repeatable; default: all)')
  retention.add_argument('--dry-run', action='store_true', help='only list what would be deleted')
  retention.set_defaults(func=_retention)

  cache_commands = commands.add_parser('cache', help='the upstream cache').add_subparsers(dest='cache_command', required=True)
  cache_evict = cache_commands.add_parser('evict', help='evict cached upstream files according to the eviction rules (run by a timer)')
  cache_evict.add_argument('--dry-run', action='store_true', help='only list what would be evicted')
  cache_evict.set_defaults(func=_cache_evict)
  cache_analyse = cache_commands.add_parser('analyse', help='read license, dependencies and summary of newly cached files from local data (run by a timer)')
  cache_analyse.add_argument(
    '--again', action='store_true', help='also re-read files analysed before (e.g. after an upgrade that changes the license grouping)'
  )
  cache_analyse.add_argument('--verbose', '-v', action='store_true', help='print what was found per file')
  cache_analyse.set_defaults(func=_cache_analyse)

  import_command = commands.add_parser(
    'import', help='upload the distributions of a folder (migration from another index); each file keeps its date on disk as upload date'
  )
  import_command.add_argument('folder', help='folder with wheels and sdists (searched recursively; hidden files are skipped)')
  import_command.add_argument('--claim', action='store_true', help='also import projects whose name exists upstream (default: reject their files)')
  import_command.add_argument('--dry-run', action='store_true', help='only report what would be imported')
  import_command.set_defaults(func=_import)

  project_commands = commands.add_parser('projects', help='local projects').add_subparsers(dest='projects_command', required=True)
  grant = project_commands.add_parser('grant', help='give a user, group or service account a role on many projects (existing members get the new role)')
  subject = grant.add_mutually_exclusive_group(required=True)
  subject.add_argument('--user', metavar='EMAIL')
  subject.add_argument('--group', metavar='NAME')
  subject.add_argument('--service-account', metavar='NAME')
  grant.add_argument('--role', required=True, choices=['owner', 'maintainer'])
  grant.add_argument('--all', action='store_true', help='every local project')
  grant.add_argument('projects', nargs='*', metavar='PROJECT', help='project names (or --all)')
  grant.add_argument('--dry-run', action='store_true', help='only report what would change')
  grant.set_defaults(func=_projects_grant)

  return parser


def main(argv: Sequence[str] | None = None) -> int:
  """Run the CLI.

  Args:
    argv: Arguments without the program name; defaults to `sys.argv[1:]`.

  Returns:
    The process exit code.
  """
  args = build_parser().parse_args(argv)
  return int(args.func(args))


if __name__ == '__main__':
  sys.exit(main())
