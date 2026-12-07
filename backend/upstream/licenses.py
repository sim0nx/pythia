"""License grouping for the cache overview (D81).

Order: the core metadata's `License-Expression` (SPDX) as declared; else the license classifiers mapped to SPDX ids
(several are joined with `OR`, as a project listing two licenses usually offers either); else the `License` field
when it is a short one-line name; else `Unknown`. The declared values are kept next to the group.
"""

from typing import Any

UNKNOWN = 'Unknown'
SHORT_LICENSE = 60

CLASSIFIERS: dict[str, str] = {
  'License :: OSI Approved :: Academic Free License (AFL)': 'AFL-3.0',
  'License :: OSI Approved :: Apache Software License': 'Apache-2.0',
  'License :: OSI Approved :: Apple Public Source License': 'APSL-2.0',
  'License :: OSI Approved :: Artistic License': 'Artistic-2.0',
  'License :: OSI Approved :: Boost Software License 1.0 (BSL-1.0)': 'BSL-1.0',
  'License :: OSI Approved :: BSD License': 'BSD',
  'License :: OSI Approved :: CEA CNRS Inria Logiciel Libre License, version 2.1 (CeCILL-2.1)': 'CECILL-2.1',
  'License :: OSI Approved :: Common Development and Distribution License 1.0 (CDDL-1.0)': 'CDDL-1.0',
  'License :: OSI Approved :: Common Public License': 'CPL-1.0',
  'License :: OSI Approved :: Eclipse Public License 1.0 (EPL-1.0)': 'EPL-1.0',
  'License :: OSI Approved :: Eclipse Public License 2.0 (EPL-2.0)': 'EPL-2.0',
  'License :: OSI Approved :: European Union Public Licence 1.1 (EUPL 1.1)': 'EUPL-1.1',
  'License :: OSI Approved :: European Union Public Licence 1.2 (EUPL 1.2)': 'EUPL-1.2',
  'License :: OSI Approved :: GNU Affero General Public License v3': 'AGPL-3.0-only',
  'License :: OSI Approved :: GNU Affero General Public License v3 or later (AGPLv3+)': 'AGPL-3.0-or-later',
  'License :: OSI Approved :: GNU Free Documentation License (FDL)': 'GFDL',
  'License :: OSI Approved :: GNU General Public License (GPL)': 'GPL',
  'License :: OSI Approved :: GNU General Public License v2 (GPLv2)': 'GPL-2.0-only',
  'License :: OSI Approved :: GNU General Public License v2 or later (GPLv2+)': 'GPL-2.0-or-later',
  'License :: OSI Approved :: GNU General Public License v3 (GPLv3)': 'GPL-3.0-only',
  'License :: OSI Approved :: GNU General Public License v3 or later (GPLv3+)': 'GPL-3.0-or-later',
  'License :: OSI Approved :: GNU Lesser General Public License v2 (LGPLv2)': 'LGPL-2.0-only',
  'License :: OSI Approved :: GNU Lesser General Public License v2 or later (LGPLv2+)': 'LGPL-2.0-or-later',
  'License :: OSI Approved :: GNU Lesser General Public License v3 (LGPLv3)': 'LGPL-3.0-only',
  'License :: OSI Approved :: GNU Lesser General Public License v3 or later (LGPLv3+)': 'LGPL-3.0-or-later',
  'License :: OSI Approved :: GNU Library or Lesser General Public License (LGPL)': 'LGPL',
  'License :: OSI Approved :: ISC License (ISCL)': 'ISC',
  'License :: OSI Approved :: MIT License': 'MIT',
  'License :: OSI Approved :: MIT No Attribution License (MIT-0)': 'MIT-0',
  'License :: OSI Approved :: Mozilla Public License 1.0 (MPL)': 'MPL-1.0',
  'License :: OSI Approved :: Mozilla Public License 1.1 (MPL 1.1)': 'MPL-1.1',
  'License :: OSI Approved :: Mozilla Public License 2.0 (MPL 2.0)': 'MPL-2.0',
  'License :: OSI Approved :: Python Software Foundation License': 'PSF-2.0',
  'License :: OSI Approved :: The Unlicense (Unlicense)': 'Unlicense',
  'License :: OSI Approved :: Universal Permissive License (UPL)': 'UPL-1.0',
  'License :: OSI Approved :: University of Illinois/NCSA Open Source License': 'NCSA',
  'License :: OSI Approved :: W3C License': 'W3C',
  'License :: OSI Approved :: Zope Public License': 'ZPL-2.1',
  'License :: OSI Approved :: zlib/libpng License': 'Zlib',
  'License :: CC0 1.0 Universal (CC0 1.0) Public Domain Dedication': 'CC0-1.0',
  'License :: Public Domain': 'Public Domain',
}


def group(expression: str | None, declared: str | None, classifiers: list[str]) -> str:
  """The license group of one distribution.

  Args:
    expression: License-Expression, if any.
    declared: The License field, if any.
    classifiers: All classifiers of the distribution.

  Returns:
    The group: an SPDX expression or id, a short declared name, or `Unknown`.
  """
  if expression is not None and expression.strip():
    return expression.strip()[:200]
  mapped = sorted({CLASSIFIERS[item] for item in classifiers if item in CLASSIFIERS})
  if mapped:
    return ' OR '.join(mapped)
  text = (declared or '').strip()
  if text and '\n' not in text and len(text) <= SHORT_LICENSE and text.upper() not in {'UNKNOWN', 'NONE', 'N/A'}:
    return text
  return UNKNOWN


def raw(expression: str | None, declared: str | None, classifiers: list[str]) -> dict[str, Any]:
  """The declared license values, as kept next to the group (long texts cut).

  Args:
    expression: License-Expression.
    declared: The License field.
    classifiers: All classifiers.

  Returns:
    `expression`, `license` (at most 1000 characters) and the license classifiers.
  """
  return {
    'expression': expression,
    'license': declared[:1000] if declared is not None and declared.strip() else None,
    'classifiers': [item for item in classifiers if item.startswith('License ::')],
  }
