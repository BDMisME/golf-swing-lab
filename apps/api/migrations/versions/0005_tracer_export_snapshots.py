"""Store the source and revisions selected when submitting a Tracer export."""

import sqlalchemy as sa
from alembic import op

revision = "0005_tracer_export_snapshots"
down_revision = "0004_browser_sessions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if not any(c["name"] == "clip_snapshots_json" for c in sa.inspect(op.get_bind()).get_columns("tracer_exports")):
        op.add_column("tracer_exports", sa.Column("clip_snapshots_json", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("tracer_exports", "clip_snapshots_json")
