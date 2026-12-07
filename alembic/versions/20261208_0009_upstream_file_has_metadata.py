"""Upstream files remember whether upstream serves their core metadata (also without a hash).

A `.metadata` request for a file whose page lists none is answered 404 instead of asking upstream. Existing rows keep
the old behaviour (marked as having one) until their page's next refresh sets the real value.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-08 10:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = '0009'
down_revision: str | Sequence[str] | None = '0008'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
  with op.batch_alter_table('upstream_file') as batch:
    batch.add_column(sa.Column('has_metadata', sa.Boolean(), server_default=sa.false(), nullable=False))
  upstream_file = sa.table('upstream_file', sa.column('has_metadata', sa.Boolean()))
  op.execute(sa.update(upstream_file).values(has_metadata=True))


def downgrade() -> None:
  with op.batch_alter_table('upstream_file') as batch:
    batch.drop_column('has_metadata')
