"""Add revocable browser sessions."""

from alembic import op

from apps.api.db import Base

revision = "0004_browser_sessions"
down_revision = "0003_tracer_studio"
branch_labels = None
depends_on = None


def upgrade() -> None:
    Base.metadata.tables["browser_sessions"].create(op.get_bind(), checkfirst=True)


def downgrade() -> None:
    Base.metadata.tables["browser_sessions"].drop(op.get_bind(), checkfirst=True)
