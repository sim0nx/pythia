"""Distribution files of local projects: `/files/local/<sha256[:2]>/<sha256>/<filename>` (+ `.metadata`)."""

import fastapi
import sqlalchemy as sa

from backend.api import state as app_state
from backend.api.problems import Problem
from backend.api.reader import IndexReader
from backend.db.engine import DbSession
from backend.db.models import DistributionFile, Project, ProjectStatus, Release
from backend.settings import ReadMode

router = fastapi.APIRouter(include_in_schema=False)

METADATA_SUFFIX = '.metadata'


@router.api_route('/files/local/{prefix}/{sha256}/{filename}', methods=['GET', 'HEAD'])
async def local_file(prefix: str, sha256: str, filename: str, request: fastapi.Request, session: DbSession, _reader: IndexReader) -> fastapi.Response:
  """Serve an uploaded file or its core metadata file; files of quarantined projects are not served.

  Args:
    prefix: First two characters of the digest.
    sha256: SHA-256 of the distribution file.
    filename: The filename, or the filename plus `.metadata`.
    request: The current request.
    session: The database session.
    _reader: Read access check.

  Returns:
    The file.

  Raises:
    Problem: 404 for unknown files.
  """
  if prefix != sha256[:2]:
    raise Problem(404, 'File not found')
  wants_metadata = filename.endswith(METADATA_SUFFIX)  # distributions end in .whl or .tar.gz
  base = filename.removesuffix(METADATA_SUFFIX) if wants_metadata else filename
  query = (
    sa.select(DistributionFile, Project.status)
    .join(Release, DistributionFile.release_id == Release.id)
    .join(Project, Release.project_id == Project.id)
    .where(DistributionFile.sha256 == sha256, DistributionFile.filename == base)
  )
  found = (await session.execute(query)).first()
  if found is None or found[1] == ProjectStatus.QUARANTINED or (wants_metadata and found[0].metadata_sha256 is None):
    raise Problem(404, 'File not found')
  row = found[0]
  key = f'{row.storage_key}{METADATA_SUFFIX}' if wants_metadata else row.storage_key
  path = app_state.storage(request).path(key)
  if not path.is_file():
    raise Problem(404, 'File not found')
  public = app_state.settings(request).index.read_mode == ReadMode.PUBLIC
  headers = {'Cache-Control': f'{"public" if public else "private"}, max-age=31536000, immutable'}
  return fastapi.responses.FileResponse(path, media_type='application/octet-stream', headers=headers, filename=None)
