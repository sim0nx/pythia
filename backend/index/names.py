"""Project names (PEP 503 normalization, PEP 508 validity)."""

import re

from packaging.utils import canonicalize_name

VALID_NAME = re.compile(r'^([A-Z0-9]|[A-Z0-9][A-Z0-9._-]*[A-Z0-9])$', re.IGNORECASE)
MAX_NAME_LENGTH = 200


def normalize(name: str) -> str:
  """PEP 503 normalized form (`Foo.Bar_baz` -> `foo-bar-baz`).

  Args:
    name: A project name.

  Returns:
    The normalized name.
  """
  return str(canonicalize_name(name))


def is_valid(name: str) -> bool:
  """Whether a project name is valid (PEP 508).

  Args:
    name: The name.

  Returns:
    True if valid.
  """
  return len(name) <= MAX_NAME_LENGTH and VALID_NAME.fullmatch(name) is not None
