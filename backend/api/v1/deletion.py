"""Deleting stored files after the database rows are gone."""

import asyncio

from sqlalchemy.ext.asyncio import AsyncSession

from backend.storage.filesystem import FileSystemStorage


async def delete_after_commit(session: AsyncSession, storage: FileSystemStorage, keys: list[str]) -> None:
  """Commit, then delete the files: a crash in between leaves orphan files, never rows pointing at missing files.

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
