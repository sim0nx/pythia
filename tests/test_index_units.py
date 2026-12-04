"""Units of the index: names, README rendering, filesystem storage."""

import io
import pathlib

import pytest

from backend.index import names, readme
from backend.storage.filesystem import FileSystemStorage


@pytest.mark.parametrize(('name', 'normalized'), [('Foo.Bar_baz', 'foo-bar-baz'), ('a--b', 'a-b'), ('X', 'x')])
def test_normalize(name: str, normalized: str) -> None:
  assert names.normalize(name) == normalized


@pytest.mark.parametrize(
  ('name', 'valid'), [('demo', True), ('Demo.Pkg_2', True), ('a', True), ('-a', False), ('a-', False), ('a b', False), ('', False), ('x' * 201, False)]
)
def test_valid_names(name: str, *, valid: bool) -> None:
  assert names.is_valid(name) is valid


def test_readme_rendering() -> None:
  assert readme.render(None, None) is None
  assert readme.render('  \n', 'text/markdown') is None
  markdown = readme.render('# Hi\n\n<script>x()</script>\n\n[link](javascript:alert(1))', 'text/markdown; charset=UTF-8; variant=CommonMark')
  assert markdown is not None
  assert '<h1' in markdown
  assert '<script>' not in markdown
  assert 'javascript:' not in markdown
  rst = readme.render('Title\n=====\n\n*em*', None)  # no content type: reStructuredText, as on pypi.org
  assert rst is not None
  assert '<em>em</em>' in rst


def test_broken_rst_and_unknown_types_fall_back_to_plain_text() -> None:
  assert readme.render('.. raw:: html\n\n   <b>x</b>', 'text/x-rst') == '.. raw:: html<br><br>   &lt;b&gt;x&lt;/b&gt;'
  assert readme.render('<b>plain</b>', 'text/plain') == '&lt;b&gt;plain&lt;/b&gt;'
  assert readme.render('<b>odd</b>', 'application/x-unknown') == '&lt;b&gt;odd&lt;/b&gt;'


def test_storage_write_and_delete(tmp_path: pathlib.Path) -> None:
  storage = FileSystemStorage(tmp_path / 'local')
  storage.write('ab/abcd/demo.whl', io.BytesIO(b'wheel'))
  storage.write_bytes('ab/abcd/demo.whl.metadata', b'meta')

  assert storage.path('ab/abcd/demo.whl').read_bytes() == b'wheel'
  assert storage.path('ab/abcd/demo.whl').stat().st_mode & 0o777 == 0o644
  assert storage.exists('ab/abcd/demo.whl.metadata')

  storage.delete('ab/abcd/demo.whl')
  assert (tmp_path / 'local' / 'ab' / 'abcd').is_dir()  # still holds the metadata file
  storage.delete('ab/abcd/demo.whl.metadata')
  storage.delete('ab/abcd/missing')
  assert not (tmp_path / 'local' / 'ab').exists()
  assert list((tmp_path / 'local' / '.tmp').iterdir()) == []


@pytest.mark.parametrize('key', ['', '/etc/passwd', '../x', 'a/../b', 'a//b', 'a/./b', '.tmp/x', 'a\\b', 'a\x00'])
def test_storage_refuses_unsafe_keys(tmp_path: pathlib.Path, key: str) -> None:
  with pytest.raises(ValueError, match='unsafe storage key'):
    FileSystemStorage(tmp_path).path(key)
