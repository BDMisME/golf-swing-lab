"""Add durable RQ dispatch intents."""

from alembic import op

from apps.api.db import Base

revision = "0006_job_dispatch_outbox"
down_revision = "0005_tracer_export_snapshots"
branch_labels = None
depends_on = None


def upgrade() -> None:
    Base.metadata.tables["job_dispatches"].create(op.get_bind(), checkfirst=True)


def downgrade() -> None:
    Base.metadata.tables["job_dispatches"].drop(op.get_bind(), checkfirst=True)
