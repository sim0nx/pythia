"""Command line interface (`pythia`)."""

import argparse
from collections.abc import Sequence

from backend import __version__


def build_parser() -> argparse.ArgumentParser:
  """Build the argument parser.

  Returns:
    The top-level parser.
  """
  parser = argparse.ArgumentParser(prog='pythia', description='Private Python package index.')
  parser.add_argument('--version', action='version', version=f'%(prog)s {__version__}')
  return parser


def main(argv: Sequence[str] | None = None) -> int:
  """Run the CLI.

  Args:
    argv: Arguments without the program name; defaults to `sys.argv[1:]`.

  Returns:
    The process exit code.
  """
  parser = build_parser()
  parser.parse_args(argv)
  parser.print_help()
  return 0
