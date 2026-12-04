"""Command line interface: `pythia <command>`."""

import argparse
import asyncio
import getpass
import sys
from collections.abc import Sequence

from backend import __version__
from backend.security import secretbox


def _master_key_generate(_args: argparse.Namespace) -> int:
  # only the key on stdout, so it can be captured; where it goes (config.yaml or the environment) is the admin's choice
  print(secretbox.generate_key())  # noqa: T201
  print('set it as security.master_key in config.yaml or as PYTHIA_SECURITY__MASTER_KEY; keep a backup', file=sys.stderr)  # noqa: T201
  return 0


def _read_password(args: argparse.Namespace) -> str | None:
  if args.password_stdin:
    return str(sys.stdin.readline()).rstrip('\n')  # sys.stdin is typed loosely
  first = getpass.getpass('Password: ')
  if first != getpass.getpass('Repeat password: '):
    print('error: passwords do not match', file=sys.stderr)  # noqa: T201
    return None
  return first


async def _create_admin_async(email: str, full_name: str, password: str) -> int:
  from backend.api.problems import Problem  # noqa: PLC0415  # keep CLI start-up light
  from backend.auth.permissions import BuiltinRole  # noqa: PLC0415
  from backend.db.engine import Database  # noqa: PLC0415
  from backend.services import users as user_service  # noqa: PLC0415
  from backend.settings import get_settings  # noqa: PLC0415

  database = Database(get_settings().database.url)
  try:
    async with database.session() as session:
      admin_role = await user_service.builtin_role(session, BuiltinRole.ADMIN)
      user = await user_service.create_user(session, None, email=email, full_name=full_name, password=password, role_ids=[admin_role.id])
      await session.commit()
  except Problem as exc:
    print(f'error: {exc}', file=sys.stderr)  # noqa: T201
    return 1
  finally:
    await database.dispose()
  print(f'created admin {user.email} ({user.id})')  # noqa: T201
  return 0


def _create_admin(args: argparse.Namespace) -> int:
  password = _read_password(args)
  if password is None:
    return 1
  return asyncio.run(_create_admin_async(args.email, args.full_name, password))


async def _osv_refresh_async(file: str | None, url: str) -> int:
  import tempfile  # noqa: PLC0415  # keep CLI start-up light

  import httpx2  # noqa: PLC0415

  from backend.db.engine import Database  # noqa: PLC0415
  from backend.settings import get_settings  # noqa: PLC0415
  from backend.upstream import config as upstream_config  # noqa: PLC0415
  from backend.upstream import osv  # noqa: PLC0415

  database = Database(get_settings().database.url)
  try:
    with tempfile.TemporaryFile() as download:
      if file is None:
        async with database.session() as session:
          config = await upstream_config.load_config(session)
        # the export is public: no upstream credentials, but the configured outbound proxy
        client = httpx2.AsyncClient(proxy=config.proxy, timeout=httpx2.Timeout(config.timeout_seconds), follow_redirects=True)
        async with client, client.stream('GET', url) as response:
          if response.status_code != 200:
            print(f'error: {url} answered {response.status_code}', file=sys.stderr)  # noqa: T201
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
    print(f'error: {exc}', file=sys.stderr)  # noqa: T201
    return 1
  finally:
    await database.dispose()
  print(f'stored {count} OSV advisories')  # noqa: T201
  return 0


def _osv_refresh(args: argparse.Namespace) -> int:
  return asyncio.run(_osv_refresh_async(args.file, args.url))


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

  create_admin = commands.add_parser('create-admin', help='create a user with the admin role (no default credentials exist)')
  create_admin.add_argument('--email', required=True)
  create_admin.add_argument('--full-name', required=True)
  create_admin.add_argument('--password-stdin', action='store_true', help='read the password from the first line of stdin instead of prompting')
  create_admin.set_defaults(func=_create_admin)

  osv_commands = commands.add_parser('osv', help='OSV vulnerability data').add_subparsers(dest='osv_command', required=True)
  osv_refresh = osv_commands.add_parser('refresh', help='download the PyPI advisories of OSV and replace the stored ones (run by a timer)')
  osv_refresh.add_argument('--file', help='import this all.zip instead of downloading it')
  osv_refresh.add_argument('--url', default='https://osv-vulnerabilities.storage.googleapis.com/PyPI/all.zip', help='export to download')
  osv_refresh.set_defaults(func=_osv_refresh)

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
