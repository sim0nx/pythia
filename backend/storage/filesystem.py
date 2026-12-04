"""Filesystem storage: files below a root folder, written to a temp file and renamed into place atomically."""

import contextlib
import os
import pathlib
import shutil
import tempfile
from collections.abc import Callable
from typing import BinaryIO

TEMP_DIR = '.tmp'


class FileSystemStorage:
  """Files addressed by a relative key such as `ab/abcdef.../name.whl` (the tail of their URL).

  Methods are blocking; call them from a worker thread in async code.

  Args:
    root: The root folder (created on first write).
  """

  def __init__(self, root: pathlib.Path) -> None:
    self.root = root

  def path(self, key: str) -> pathlib.Path:
    """Absolute path of a key; keys can never point outside the root.

    Args:
      key: The relative key.

    Returns:
      The path.

    Raises:
      ValueError: For absolute keys, `..` or other unsafe parts.
    """
    parts = key.split('/')
    if not key or any(part in {'', '.', '..'} or '\\' in part or '\x00' in part for part in parts) or parts[0] == TEMP_DIR:
      raise ValueError(f'unsafe storage key: {key!r}')
    return self.root.joinpath(*parts)

  def exists(self, key: str) -> bool:
    """Whether a file exists.

    Args:
      key: The key.

    Returns:
      True if it exists.
    """
    return self.path(key).is_file()

  def write(self, key: str, source: BinaryIO) -> None:
    """Copy a stream to `key` atomically (an existing file is replaced).

    Args:
      key: The target key.
      source: Readable binary stream, read from its current position.
    """
    self._write(key, lambda target: shutil.copyfileobj(source, target, 1024 * 1024))

  def write_bytes(self, key: str, data: bytes) -> None:
    """Store bytes at `key` atomically.

    Args:
      key: The target key.
      data: The content.
    """
    self._write(key, lambda target: target.write(data))

  def _write(self, key: str, fill: Callable[[BinaryIO], object]) -> None:
    pending = self.begin(key)
    try:
      fill(pending.file)
    except BaseException:
      pending.discard()
      raise
    pending.commit()

  def begin(self, key: str) -> 'PendingWrite':
    """Start writing `key` through a temp file; nothing is visible until `commit()`.

    Args:
      key: The target key.

    Returns:
      The pending write.
    """
    target = self.path(key)
    temp_dir = self.root / TEMP_DIR
    temp_dir.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(dir=temp_dir)
    return PendingWrite(os.fdopen(handle, 'wb'), pathlib.Path(temp_name), target)

  def delete(self, key: str) -> None:
    """Delete a file (missing files are ignored) and the folders it leaves empty.

    Args:
      key: The key.
    """
    path = self.path(key)
    path.unlink(missing_ok=True)
    for parent in path.parents:
      if parent == self.root or not parent.is_relative_to(self.root):
        break
      try:
        parent.rmdir()
      except OSError:
        break


class PendingWrite:
  """A file being written to a temp file; `commit()` moves it into place atomically, `discard()` drops it.

  Args:
    file: The open temp file.
    temp_path: Its path.
    target: The final path.
  """

  def __init__(self, file: BinaryIO, temp_path: pathlib.Path, target: pathlib.Path) -> None:
    self.file = file
    self.temp_path = temp_path
    self.target = target

  def write(self, data: bytes) -> None:
    """Append data.

    Args:
      data: The bytes.
    """
    self.file.write(data)

  def commit(self) -> None:
    """Flush to disk and move the file into place (replacing an existing one)."""
    try:
      self.file.flush()
      os.fsync(self.file.fileno())
      self.file.close()
      self.temp_path.chmod(0o644)  # mkstemp creates 0600; the reverse proxy may serve these files (D18)
      self.target.parent.mkdir(parents=True, exist_ok=True)
      self.temp_path.replace(self.target)
    except BaseException:
      self.discard()
      raise

  def discard(self) -> None:
    """Drop the temp file (idempotent)."""
    with contextlib.suppress(OSError):
      self.file.close()
    self.temp_path.unlink(missing_ok=True)
