"""設備可以標成「UPLINK 要有四條」（devices.four_uplinks）

Additive only.

Revision ID: e8f9a0b1c2d3
Revises: d7e8f9a0b1c2
"""
import sqlalchemy as sa
from alembic import op

revision = "e8f9a0b1c2d3"
down_revision = "d7e8f9a0b1c2"
branch_labels = None
depends_on = None


def _has_column() -> bool:
    columns = sa.inspect(op.get_bind()).get_columns("devices")
    return any(c["name"] == "four_uplinks" for c in columns)


def upgrade() -> None:
    if not _has_column():  # 已升級過時不可失敗
        op.add_column(
            "devices",
            sa.Column("four_uplinks", sa.Boolean(), server_default=sa.text("0"), nullable=False),
        )


def downgrade() -> None:
    if _has_column():
        op.drop_column("devices", "four_uplinks")
