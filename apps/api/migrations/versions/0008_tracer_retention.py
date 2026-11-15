"""保存新版 Tracer 匯出到期時間。"""
import sqlalchemy as sa
from alembic import op

revision = "0008_tracer_retention"
down_revision = "0007_recovery_checkpoint"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if "expires_at" not in {col["name"] for col in sa.inspect(op.get_bind()).get_columns("tracer_exports")}:
        op.add_column("tracer_exports", sa.Column("expires_at", sa.DateTime(timezone=True)))


def downgrade() -> None:
    op.drop_column("tracer_exports", "expires_at")
