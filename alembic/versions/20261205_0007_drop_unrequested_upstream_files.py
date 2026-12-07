"""Drop rows of upstream files never downloaded; analyse cached files once more.

Before D74 every file listed on an upstream page got a row (hundreds of thousands for a few big projects). Rows of
files that were never stored are dropped: they are created again from the stored page when a client asks for one.
Cached files are marked as not analysed, so `pythia cache analyse` stores their full Requires-Dist lines once (the
dependency resolver needs specifiers and markers, not only names).

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-05 10:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = '0007'
down_revision: str | Sequence[str] | None = '0006'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

upstream_file = sa.table('upstream_file', sa.column('cached_at'), sa.column('analysed_at'))


def upgrade() -> None:
  """Apply this revision."""
  op.execute(sa.delete(upstream_file).where(upstream_file.c.cached_at.is_(None)))
  op.execute(sa.update(upstream_file).values(analysed_at=None))


def downgrade() -> None:
  """Revert this revision (dropped rows are recreated on demand; nothing to restore)."""
