"""Uplink 改成使用者核對後手動通過

系統照實列出每台設備的 Uplink（以 Port-Channel 為單位），使用者看過後按通過；
當時看到的內容存在設備上，之後撈到的不一樣就退回待確認。

Revision ID: d5e6f7a8b9c0
Revises: c4d5e6f7a8b9
"""
import sqlalchemy as sa
from alembic import op

revision = "d5e6f7a8b9c0"
down_revision = "c4d5e6f7a8b9"
branch_labels = None
depends_on = None


def _has_column() -> bool:
    columns = sa.inspect(op.get_bind()).get_columns("devices")
    return "uplink_confirmed" in {c["name"] for c in columns}


def upgrade() -> None:
    if not _has_column():  # 已升級過時不可失敗
        op.add_column("devices", sa.Column("uplink_confirmed", sa.JSON(), nullable=True))


def downgrade() -> None:
    if _has_column():
        op.drop_column("devices", "uplink_confirmed")
