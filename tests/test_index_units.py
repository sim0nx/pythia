"""Units of the index: names, README rendering, filesystem storage."""

import io
import pathlib
import tarfile

import pytest

from backend.index import distributions, names, readme
from backend.storage.filesystem import FileSystemStorage
from tests.dists import core_metadata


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


def _sdist_with_padding(padding: int) -> bytes:
  # a member of zeros (compresses about 1000:1) stored before PKG-INFO, as a gzip bomb would be
  metadata = core_metadata('demo', '1.0').encode()
  buffer = io.BytesIO()
  with tarfile.open(fileobj=buffer, mode='w:gz', compresslevel=1) as archive:
    info = tarfile.TarInfo('demo-1.0/padding')
    info.size = padding
    archive.addfile(info, io.BytesIO(bytes(padding)))
    info = tarfile.TarInfo('demo-1.0/PKG-INFO')
    info.size = len(metadata)
    archive.addfile(info, io.BytesIO(metadata))
  return buffer.getvalue()


def test_sdist_scan_is_bounded_by_its_compressed_size(monkeypatch: pytest.MonkeyPatch) -> None:
  monkeypatch.setattr(distributions, 'MIN_SDIST_SCAN_BYTES', 1024 * 1024)
  # 4 MiB of content before PKG-INFO, but a compressed file of a few KiB: refused before the padding is decompressed
  with pytest.raises(distributions.InvalidDistributionError, match='within the first 1 MiB'):
    distributions.inspect(io.BytesIO(_sdist_with_padding(4 * 1024 * 1024)), 'demo-1.0.tar.gz')
  # within the bound it is found
  assert distributions.inspect(io.BytesIO(_sdist_with_padding(512 * 1024)), 'demo-1.0.tar.gz').name == 'demo'
