"""Uploads through the legacy upload API (twine, uv publish): permissions, validation, storage."""

import hashlib
from typing import Any

import httpx2
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.permissions import BuiltinRole, ProjectRole
from backend.db.models import AuditEvent, DistributionFile, Group, GroupMember, Project, ProjectMember, ProjectStatus, Release
from tests.conftest import make_key, make_service_account, make_user
from tests.dists import core_metadata, sdist, upload, wheel

pytestmark = pytest.mark.anyio


@pytest.fixture
async def publisher(db: AsyncSession) -> str:
  """API key of a user with `project.create`."""
  return await make_key(db, await make_user(db, 'pub@example.org', BuiltinRole.PUBLISHER))


async def project_named(db: AsyncSession, name: str) -> Project:
  project = await db.scalar(sa.select(Project).where(Project.normalized_name == name).execution_options(populate_existing=True))
  assert project is not None
  return project


async def simple_json(client: httpx2.AsyncClient, name: str, headers: dict[str, str] | None = None) -> dict[str, Any]:
  response = await client.get(f'/simple/{name}/', headers={'Accept': 'application/vnd.pypi.simple.v1+json'} | (headers or {}))
  assert response.status_code == 200, response.text
  return response.json()


# --- happy paths -----------------------------------------------------------------------------------------------------


async def test_first_upload_creates_project_owned_by_uploader(client: httpx2.AsyncClient, publisher: str, db: AsyncSession) -> None:
  dist = wheel('Demo-Pkg', '1.0', metadata=core_metadata('Demo-Pkg', '1.0', extra='Requires-Python: >=3.10\nKeywords: a,b\n'))

  response = await upload(client, publisher, dist)

  assert response.status_code == 200, response.text
  project = await project_named(db, 'demo-pkg')
  assert (project.name, project.created_by_label) == ('Demo-Pkg', 'pub@example.org')
  member = (await db.scalars(sa.select(ProjectMember).where(ProjectMember.project_id == project.id))).one()
  assert member.role == ProjectRole.OWNER
  row = (await db.scalars(sa.select(DistributionFile))).one()
  assert (row.filename, row.size, row.sha256, row.uploaded_by_label, row.uploaded_via) == (
    dist[0],
    len(dist[1]),
    hashlib.sha256(dist[1]).hexdigest(),
    'pub@example.org',
    'twine/6.2.0',
  )
  release = (await db.scalars(sa.select(Release))).one()
  assert (release.version, release.summary, release.requires_python, release.keywords) == ('1.0', 'The Demo-Pkg project', '>=3.10', 'a, b')

  page = await simple_json(client, 'demo-pkg')
  [entry] = page['files']
  assert entry['requires-python'] == '>=3.10'
  assert (await client.get(entry['url'])).content == dist[1]
  metadata = await client.get(entry['url'] + '.metadata')
  assert hashlib.sha256(metadata.content).hexdigest() == entry['core-metadata']['sha256']
  assert metadata.content.startswith(b'Metadata-Version: 2.4\nName: Demo-Pkg')


async def test_upload_without_trailing_slash(client: httpx2.AsyncClient, publisher: str) -> None:
  assert (await upload(client, publisher, wheel(), path='/legacy')).status_code == 200


@pytest.mark.parametrize(('metadata_version', 'served'), [('2.1', False), ('2.2', True)])
async def test_sdist_metadata_is_served_from_2_2(client: httpx2.AsyncClient, publisher: str, metadata_version: str, *, served: bool) -> None:
  assert (await upload(client, publisher, sdist(metadata_version=metadata_version))).status_code == 200

  [entry] = (await simple_json(client, 'demo'))['files']
  assert bool(entry['core-metadata']) is served
  assert (await client.get(entry['url'] + '.metadata')).status_code == (200 if served else 404)


async def test_existing_filename_is_refused_until_deleted(client: httpx2.AsyncClient, publisher: str) -> None:
  dist = wheel()
  assert (await upload(client, publisher, dist)).status_code == 200

  again = await upload(client, publisher, dist)
  assert again.status_code == 400
  assert 'File already exists' in again.text  # what twine's and uv's --skip-existing look for

  deleted = await client.delete(f'/api/v1/projects/demo/files/{dist[0]}', headers={'Authorization': f'Bearer {publisher}'})
  assert deleted.status_code == 204
  assert (await upload(client, publisher, dist)).status_code == 200  # D48


async def test_one_sdist_per_release(client: httpx2.AsyncClient, publisher: str) -> None:
  assert (await upload(client, publisher, sdist())).status_code == 200
  second = await upload(client, publisher, sdist(version='1.0.0'))  # another spelling of the same release

  assert second.status_code == 400
  assert 'already has an sdist' in second.text


async def test_versions_are_compared_canonically(client: httpx2.AsyncClient, publisher: str, db: AsyncSession) -> None:
  assert (await upload(client, publisher, wheel(version='1.0'))).status_code == 200
  assert (await upload(client, publisher, wheel(version='1.0.0', tag='py2.py3-none-any'))).status_code == 200

  assert len((await db.scalars(sa.select(Release))).all()) == 1


# --- permissions -----------------------------------------------------------------------------------------------------


async def test_anonymous_upload_asks_for_credentials(client: httpx2.AsyncClient) -> None:
  response = await upload(client, None, wheel())

  assert response.status_code == 401
  assert response.headers['www-authenticate'] == 'Basic realm="pythia"'


async def test_new_project_needs_project_create(client: httpx2.AsyncClient, db: AsyncSession) -> None:
  token = await make_key(db, await make_user(db, 'plain@example.org', BuiltinRole.USER))

  assert (await upload(client, token, wheel())).status_code == 403
  assert await db.scalar(sa.select(sa.func.count()).select_from(Project)) == 0


async def test_existing_project_needs_a_project_role(client: httpx2.AsyncClient, publisher: str, db: AsyncSession) -> None:
  assert (await upload(client, publisher, wheel(version='1.0'))).status_code == 200
  other = await make_user(db, 'other@example.org', BuiltinRole.PUBLISHER)
  other_token = await make_key(db, other)

  assert (await upload(client, other_token, wheel(version='2.0'))).status_code == 403
  # rights come before anything about the file: no hint which filenames exist, no work on files of others
  assert (await upload(client, other_token, wheel(version='1.0'))).status_code == 403
  assert (await upload(client, other_token, ('demo-3.0-py3-none-any.whl', b'not a wheel'))).status_code == 403

  project = await project_named(db, 'demo')
  db.add(ProjectMember(project_id=project.id, role=ProjectRole.MAINTAINER, user_id=other.id))
  await db.commit()
  assert (await upload(client, other_token, wheel(version='2.0'))).status_code == 200


async def test_group_role_applies_to_members(client: httpx2.AsyncClient, publisher: str, db: AsyncSession) -> None:
  assert (await upload(client, publisher, wheel(version='1.0'))).status_code == 200
  account = await make_service_account(db, 'ci')
  group = Group(name='team')
  db.add(group)
  await db.flush()
  db.add(GroupMember(group_id=group.id, service_account_id=account.id))
  db.add(ProjectMember(project_id=(await project_named(db, 'demo')).id, role=ProjectRole.MAINTAINER, group_id=group.id))
  await db.commit()

  response = await upload(client, await make_key(db, account), wheel(version='2.0'))

  assert response.status_code == 200
  row = await db.scalar(sa.select(DistributionFile).where(DistributionFile.filename.like('demo-2.0%')))
  assert row is not None
  assert (row.uploaded_by_label, row.uploaded_by_service_account_id) == ('ci', account.id)


async def test_uploader_service_account_uploads_everywhere(client: httpx2.AsyncClient, publisher: str, db: AsyncSession) -> None:
  # a shared CI job: built-in role uploader (project.create + project.upload_any)
  assert (await upload(client, publisher, wheel(version='1.0'))).status_code == 200
  ci = await make_key(db, await make_service_account(db, 'ci', BuiltinRole.UPLOADER))

  assert (await upload(client, ci, wheel(version='2.0'))).status_code == 200  # someone else's project
  assert (await upload(client, ci, wheel('fresh', '1.0'))).status_code == 200  # a new project
  fresh = await project_named(db, 'fresh')
  assert await db.scalar(sa.select(sa.func.count()).select_from(ProjectMember).where(ProjectMember.project_id == fresh.id)) == 0  # not a member

  # upload only: no yank, no delete
  assert (await client.put('/api/v1/projects/demo/releases/1.0/yank', json={}, headers={'Authorization': f'Bearer {ci}'})).status_code == 403
  assert (await client.delete('/api/v1/projects/fresh', headers={'Authorization': f'Bearer {ci}'})).status_code == 403


async def test_uploader_key_limited_to_projects(client: httpx2.AsyncClient, publisher: str, db: AsyncSession) -> None:
  assert (await upload(client, publisher, wheel(version='1.0'))).status_code == 200
  plain = await make_key(db, await make_service_account(db, 'plain'))
  limited = await make_key(db, await make_service_account(db, 'limited', BuiltinRole.UPLOADER), projects=['demo'])

  assert (await upload(client, plain, wheel(version='2.0'))).status_code == 403  # no role: only projects it is a member of
  assert (await upload(client, limited, wheel(version='2.0'))).status_code == 200
  assert (await upload(client, limited, wheel('other', '1.0'))).status_code == 403  # outside the key's projects


async def test_manage_any_may_upload_everywhere(client: httpx2.AsyncClient, publisher: str, db: AsyncSession) -> None:
  assert (await upload(client, publisher, wheel(version='1.0'))).status_code == 200
  admin_token = await make_key(db, await make_user(db, 'root@example.org', BuiltinRole.ADMIN))

  assert (await upload(client, admin_token, wheel(version='2.0'))).status_code == 200


async def test_key_project_scope(client: httpx2.AsyncClient, db: AsyncSession) -> None:
  user = await make_user(db, 'scoped@example.org', BuiltinRole.PUBLISHER)
  only_other = await make_key(db, user, projects=['other'])
  only_demo = await make_key(db, user, projects=['demo'])

  assert (await upload(client, only_other, wheel())).status_code == 403
  assert (await upload(client, only_demo, wheel())).status_code == 200
  assert (await upload(client, only_other, wheel(version='2.0'))).status_code == 403


@pytest.mark.parametrize('status', [ProjectStatus.ARCHIVED, ProjectStatus.QUARANTINED])
async def test_archived_and_quarantined_projects_refuse_uploads(client: httpx2.AsyncClient, publisher: str, db: AsyncSession, status: ProjectStatus) -> None:
  assert (await upload(client, publisher, wheel(version='1.0'))).status_code == 200
  project = await project_named(db, 'demo')
  project.status = status
  await db.commit()

  response = await upload(client, publisher, wheel(version='2.0'))

  assert response.status_code == 400
  assert status.value in response.text


async def test_uploads_are_audited(client: httpx2.AsyncClient, publisher: str, db: AsyncSession) -> None:
  assert (await upload(client, publisher, wheel())).status_code == 200
  assert (await upload(client, publisher, wheel())).status_code == 400

  events = (await db.scalars(sa.select(AuditEvent).where(AuditEvent.action == 'uploads.upload').order_by(AuditEvent.id))).all()
  assert [(event.success, event.actor_label, event.target_label) for event in events] == [
    (True, 'pub@example.org', 'demo-1.0-py3-none-any.whl'),
    (False, 'pub@example.org', 'demo-1.0-py3-none-any.whl'),
  ]


# --- validation (D50) ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
  ('dist', 'fields', 'expected'),
  [
    (wheel(), {'sha256_digest': '0' * 64}, 'sha256_digest does not match'),
    (wheel(), {'md5_digest': '0' * 32}, 'md5_digest does not match'),
    (sdist(filename='demo-1.0.zip'), {}, 'Invalid file extension'),
    (sdist(filename='demo-1.0.tar.bz2'), {}, 'Invalid file extension'),
    (sdist('Demo', filename='Demo-1.0.tar.gz'), {'name': 'Demo'}, 'PEP 625'),
    (sdist('demo', '2.0', metadata=core_metadata('demo', '1.0')), {}, 'version 1.0 does not match the filename'),
    (wheel(filename='demo-1.0.whl'), {}, 'Invalid wheel filename'),
    (wheel(metadata=core_metadata('other', '1.0')), {}, "name 'other' does not match"),
    (wheel(), {'name': 'other'}, "form name 'other' does not match"),
    (wheel(), {'version': '2.0'}, "form version '2.0' does not match"),
    (wheel(), {'filetype': 'sdist'}, 'filetype'),
    (wheel(metadata=core_metadata('demo', '1.0', extra='Requires-Python: >=3.x\n')), {}, 'Invalid core metadata'),
    (wheel(metadata=core_metadata('demo', '1.0', extra='Frobnicate: yes\n')), {}, 'malformed fields: frobnicate'),
    (wheel(metadata='Name: demo\nVersion: 1.0\n'), {}, 'Invalid core metadata'),
    (wheel(version='1.0+local'), {}, 'Local versions are not allowed'),
    (wheel(skip=frozenset({'METADATA'})), {}, 'no METADATA'),
    (wheel(dist_info='something-else.dist-info'), {}, 'dist-info'),
    (('demo-1.0-py3-none-any.whl', b'not a zip'), {}, 'Invalid wheel'),
    (('demo-1.0.tar.gz', b'not gzip'), {}, 'Invalid sdist'),
    (wheel(), {':action': 'submit'}, 'Unsupported action'),
    (wheel(), {'attestations': '[]'}, 'Attestations not supported'),
  ],
)
async def test_invalid_uploads_are_refused(
  client: httpx2.AsyncClient, publisher: str, db: AsyncSession, *, dist: tuple[str, bytes], fields: dict[str, str], expected: str
) -> None:
  response = await upload(client, publisher, dist, extra=fields)

  assert response.status_code == 400, response.text
  assert expected in response.text, response.text
  assert await db.scalar(sa.select(sa.func.count()).select_from(DistributionFile)) == 0


async def test_a_digest_is_required(client: httpx2.AsyncClient, publisher: str) -> None:
  response = await upload(client, publisher, wheel(), digests=False)

  assert response.status_code == 400
  assert 'Missing digest' in response.text


async def test_readme_is_rendered_and_sanitized(client: httpx2.AsyncClient, publisher: str, db: AsyncSession) -> None:
  metadata = core_metadata('demo', '1.0', extra='Description-Content-Type: text/markdown\n', description='# Title\n\n<script>alert(1)</script>\n')

  assert (await upload(client, publisher, wheel(metadata=metadata))).status_code == 200

  release = (await db.scalars(sa.select(Release))).one()
  assert release.readme_html is not None
  assert '<h1' in release.readme_html
  assert '<script>' not in release.readme_html
  assert 'description' not in release.core_metadata
