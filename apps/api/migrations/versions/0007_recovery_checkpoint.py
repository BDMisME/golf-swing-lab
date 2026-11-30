"""追蹤 RQ 終止與補派進度。"""
import sqlalchemy as sa
from alembic import op

revision = "0007_recovery_checkpoint"
down_revision = "0006_job_dispatch_outbox"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    existing = {col["name"] for col in inspector.get_columns("job_dispatches")}
    for name in ("checked_at", "settled_at"):
        if name not in existing:
            op.add_column("job_dispatches", sa.Column(name, sa.DateTime(timezone=True), nullable=True))
    if "recoveries" not in existing:
        op.add_column("job_dispatches", sa.Column("recoveries", sa.Integer(), nullable=False, server_default="0"))
    if "ix_job_dispatches_settled_at" not in {index["name"] for index in inspector.get_indexes("job_dispatches")}:
        op.create_index("ix_job_dispatches_settled_at", "job_dispatches", ["settled_at"])


def downgrade() -> None:
    op.drop_index("ix_job_dispatches_settled_at", table_name="job_dispatches")
    for name in ("recoveries", "settled_at", "checked_at"):
        op.drop_column("job_dispatches", name)
