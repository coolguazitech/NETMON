"""settings that can be changed from the UI

Revision ID: a8b9c0d1e2f3
Revises: f7a8b9c0d1e2
Create Date: 2026-12-24

Changes:
- `system_settings`: one row per topic, value stored as JSON

Additive only.
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a8b9c0d1e2f3"
down_revision: str | None = "f7a8b9c0d1e2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _exists() -> bool:
    return "system_settings" in sa.inspect(op.get_bind()).get_table_names()


def upgrade() -> None:
    if not _exists():  # 已升級過時不可失敗
        op.create_table(
            "system_settings",
            sa.Column("name", sa.String(50), primary_key=True),
            sa.Column("value", sa.JSON(), nullable=False),
            sa.Column("updated_by", sa.String(100), nullable=True),
            sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now()),
        )


def downgrade() -> None:
    if _exists():
        op.drop_table("system_settings")
