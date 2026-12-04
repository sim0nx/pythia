"""Upload API used by twine and `uv publish` (`POST /legacy/`, multipart, `:action=file_upload`); API keys only (D10, D22)."""

import fastapi
from starlette.datastructures import UploadFile

from backend.api import state as app_state
from backend.api.problems import Problem
from backend.api.reader import WWW_AUTHENTICATE
from backend.auth.principal import AuthVia, Principal, authenticate, get_principal
from backend.db.engine import DbSession
from backend.services import audit
from backend.services import uploads as upload_service

router = fastapi.APIRouter(include_in_schema=False)

# non-file fields: the description (README) is the largest
MAX_FIELD_BYTES = 16 * 1024 * 1024
MAX_FIELDS = 1000


def _field(form: fastapi.datastructures.FormData, name: str) -> str | None:
  value = form.get(name)
  if value is None or isinstance(value, UploadFile):
    return None
  return value.strip() or None


async def _principal(request: fastapi.Request, session: DbSession) -> Principal:
  try:
    principal = get_principal(await authenticate(request, session))
  except Problem as exc:
    if exc.status == 401:
      exc.headers = {**exc.headers, **WWW_AUTHENTICATE}
    raise
  if principal.via != AuthVia.API_KEY:
    raise Problem(403, 'API key required', 'upload with an API key (HTTP Basic: any username, the key as password)')
  return principal


async def _form(request: fastapi.Request) -> tuple[upload_service.UploadForm, UploadFile]:
  form = await request.form(max_files=1, max_fields=MAX_FIELDS, max_part_size=MAX_FIELD_BYTES)
  action = _field(form, ':action')
  if action != 'file_upload':
    raise Problem(400, 'Unsupported action', f'{action!r} is not supported; only file_upload')
  if _field(form, 'protocol_version') not in {None, '1'}:
    raise Problem(400, 'Unsupported protocol version')
  if form.get('attestations') is not None:
    raise Problem(400, 'Attestations not supported', 'upload without attestations')
  content = form.get('content')
  if not isinstance(content, UploadFile) or content.filename is None or not content.filename.strip():
    raise Problem(400, 'Missing file', 'the upload has no content file')
  name, version, filetype = _field(form, 'name'), _field(form, 'version'), _field(form, 'filetype')
  if name is None or version is None or filetype is None:
    raise Problem(400, 'Missing fields', 'name, version and filetype are required')
  fields = upload_service.UploadForm(
    name=name,
    version=version,
    filetype=filetype,
    pyversion=_field(form, 'pyversion') or '',
    filename=content.filename,
    sha256_digest=_field(form, 'sha256_digest'),
    md5_digest=_field(form, 'md5_digest'),
    blake2_256_digest=_field(form, 'blake2_256_digest'),
    user_agent=request.headers.get('user-agent'),
  )
  return fields, content


@router.post('/legacy/')
@router.post('/legacy')  # repository URLs are often configured without the slash
async def upload(request: fastapi.Request, session: DbSession) -> dict[str, str]:
  """Upload one distribution file.

  Args:
    request: The current request.
    session: The database session.

  Returns:
    A short confirmation.

  Raises:
    Problem: On any refusal (also audited).
  """
  principal = await _principal(request, session)
  target = None
  try:
    form, content = await _form(request)
    target = form.filename
    try:
      row = await upload_service.upload(session, app_state.storage(request), app_state.upstream(request), principal, form=form, source=content.file)
    finally:
      await content.close()
  except Problem as exc:
    await session.rollback()  # SQLite allows one writer: release this request's transaction first
    await audit.record_failure(
      app_state.database(request),
      'uploads.upload',
      actor=principal,
      request=request,
      target_type='file',
      target_label=target,
      details={'status': exc.status, 'reason': exc.title},
    )
    raise
  audit.record(
    session, 'uploads.upload', actor=principal, request=request, target_type='file', target_id=row.id, target_label=row.filename, details={'sha256': row.sha256}
  )
  return {'status': 'ok', 'filename': row.filename}
