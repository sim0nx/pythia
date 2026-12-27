"""Deleting stored files after the database rows are gone."""

import asyncio

from sqlalchemy.ext.asyncio import AsyncSession

from backend.services import stored_files
from backend.storage.filesystem import FileSystemStorage


async def delete_after_commit(session: AsyncSession, storage: FileSystemStorage, keys: list[str]) -> None:
  """Commit, then delete files of the upstream cache (they can be fetched again): a crash in between leaves orphan files, never rows pointing at missing files.

  Args:
    session: The request's session.
    storage: Where the files are.
    keys: Storage keys to delete.
  """
  await session.commit()

  def delete() -> None:
    for key in keys:
      storage.delete(key)

  await asyncio.to_thread(delete)


async def delete_local_after_commit(session: AsyncSession, storage: FileSystemStorage, keys: list[str]) -> None:
  """Commit, then delete local distribution files, except those uploaded again meanwhile.

  Args:
    session: The request's session.
    storage: The local file storage.
    keys: Storage keys to delete.
  """
  await session.commit()
  await stored_files.delete_unreferenced(session, storage, keys)
