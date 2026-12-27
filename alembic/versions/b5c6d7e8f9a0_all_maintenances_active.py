"""歲修不再有暫停：把暫停中的都改成啟用

Revision ID: b5c6d7e8f9a0
Revises: a4b5c6d7e8f9
"""
from datetime import datetime, timezone

import sqlalchemy as sa
from alembic import op

revision = "b5c6d7e8f9a0"
down_revision = "a4b5c6d7e8f9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    table = sa.table(
        "maintenance_configs",
        sa.column("is_active", sa.Boolean()),
        sa.column("last_activated_at", sa.DateTime()),
    )
    op.execute(
        table.update()
        .where(table.c.is_active.is_(False))
        .values(is_active=True, last_activated_at=datetime.now(timezone.utc).replace(tzinfo=None))
    )


def downgrade() -> None:
    pass
