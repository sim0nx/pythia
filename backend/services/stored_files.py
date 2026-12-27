"""Deleting local distribution files from the storage without racing uploads of the same file.

The storage key is derived from the content, so a file deleted from the index and uploaded again has the same key. Uploads
and deletions of a key therefore exclude each other: both hold `lock_file` while they touch the storage.
"""

import asyncio
import logging

import sqlalchemy as sa
import sqlalchemy.exc
from sqlalchemy.ext.asyncio import AsyncSession

from backend.db.models import DistributionFile
from backend.storage.filesystem import FileSystemStorage

logger = logging.getLogger(__name__)

# core metadata is stored next to its distribution file
METADATA_SUFFIX = '.metadata'


async def lock_file(session: AsyncSession, sha256: str) -> None:
  """Hold the stored files of a digest until the transaction ends.

  PostgreSQL: an advisory lock. SQLite: the database's write lock, which an update of no rows takes as well.

  Args:
    session: The database session.
    sha256: The file's digest (hex).
  """
  if session.get_bind().dialect.name == 'postgresql':
    key = int.from_bytes(bytes.fromhex(sha256[:16]), 'big', signed=True)
    await session.execute(sa.select(sa.func.pg_advisory_xact_lock(key)))
  else:
    await session.execute(sa.update(DistributionFile).where(sa.false()).values(size=DistributionFile.size))


async def delete_unreferenced(session: AsyncSession, storage: FileSystemStorage, keys: list[str]) -> None:
  """Delete stored files whose rows are gone; files uploaded again in the meantime are kept.

  Call it after the rows' deletion was committed. Uses one short transaction per key. A file whose lock cannot be had
  (busy database) stays behind unused, which is harmless; the deletion of its row is already done.

  Args:
    session: A session without an open transaction.
    storage: The local file storage.
    keys: Storage keys (`<sha256[:2]>/<sha256>/<filename>`, optionally with `.metadata`).
  """
  for key in keys:
    _prefix, sha256, name = key.split('/')
    query = sa.select(DistributionFile.id).where(DistributionFile.sha256 == sha256, DistributionFile.filename == name.removesuffix(METADATA_SUFFIX))
    try:
      await lock_file(session, sha256)
      if await session.scalar(query) is None:
        await asyncio.to_thread(storage.delete, key)
      await session.commit()
    except sqlalchemy.exc.OperationalError as exc:
      await session.rollback()
      logger.warning('stored file %s was not deleted: %s', key, exc)
