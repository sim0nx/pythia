import pytest

from backend import __version__
from backend.cli import main


def test_version(capsys):
  with pytest.raises(SystemExit) as exc:
    main(['--version'])
  assert exc.value.code == 0
  assert capsys.readouterr().out.strip() == f'pythia {__version__}'


def test_no_arguments_prints_help(capsys):
  assert main([]) == 0
  assert 'usage: pythia' in capsys.readouterr().out
