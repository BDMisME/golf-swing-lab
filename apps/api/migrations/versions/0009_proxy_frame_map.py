"""記錄真正轉碼產生的代理影格對應檔。"""
import sqlalchemy as sa
from alembic import op

revision = "0009_proxy_frame_map"
down_revision = "0008_tracer_retention"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if "proxy_map_storage_key" not in {col["name"] for col in sa.inspect(op.get_bind()).get_columns("videos")}:
        op.add_column("videos", sa.Column("proxy_map_storage_key", sa.String(512)))


def downgrade() -> None:
    op.drop_column("videos", "proxy_map_storage_key")
