import asyncio
import base64
import io

import pytest

from backend import __version__
from backend.auth.permissions import GlobalPermission
from backend.cli import main
from backend.db.engine import Database
from backend.services import users as user_service
from backend.settings import DatabaseSettings, Settings
from tests.conftest import STRONG_PASSWORD, migrate


def test_version(capsys: pytest.CaptureFixture[str]) -> None:
  with pytest.raises(SystemExit) as exc:
    main(['--version'])
  assert exc.value.code == 0
  assert capsys.readouterr().out.strip() == f'pythia {__version__}'


def test_a_command_is_required(capsys: pytest.CaptureFixture[str]) -> None:
  with pytest.raises(SystemExit) as exc:
    main([])
  assert exc.value.code == 2
  assert 'usage: pythia' in capsys.readouterr().err


def test_master_key_generate_prints_only_the_key_on_stdout(capsys: pytest.CaptureFixture[str]) -> None:
  assert main(['master-key', 'generate']) == 0
  captured = capsys.readouterr()

  assert len(base64.urlsafe_b64decode(captured.out.strip())) == 32
  assert 'PYTHIA_SECURITY__MASTER_KEY' in captured.err


def test_create_admin(db_url: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
  migrate(db_url)
  monkeypatch.setattr('backend.settings.get_settings', lambda: Settings(database=DatabaseSettings(url=db_url)))
  monkeypatch.setattr('sys.stdin', io.StringIO(f'{STRONG_PASSWORD}\n'))

  args = ['create-admin', '--email', 'Root@Example.org', '--full-name', 'Root User', '--password-stdin']
  assert main(args) == 0
  assert 'created admin root@example.org' in capsys.readouterr().out

  async def permissions() -> frozenset[GlobalPermission]:
    database = Database(db_url)
    try:
      async with database.session() as session:
        user = await user_service.find_user_by_email(session, 'root@example.org')
        assert user is not None
        return user_service.effective_permissions(user)
    finally:
      await database.dispose()

  assert GlobalPermission.ADMIN in asyncio.run(permissions())

  monkeypatch.setattr('sys.stdin', io.StringIO(f'{STRONG_PASSWORD}\n'))
  assert main(args) == 1  # duplicate e-mail
  monkeypatch.setattr('sys.stdin', io.StringIO('weak\n'))
  assert main(['create-admin', '--email', 'x@example.org', '--full-name', 'X', '--password-stdin']) == 1
  assert 'error:' in capsys.readouterr().err
