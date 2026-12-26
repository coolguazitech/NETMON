"""Client 的 Ping 以第一次的結果為基準

歲修前就 Ping 不到的 Client（本來就關機、本來就擋 ICMP）不該算不通過。
記下每個 Client 第一次的 Ping 結果；第一次通、現在不通才算不通過。

Revision ID: e6f7a8b9c0d1
Revises: d5e6f7a8b9c0
"""
import sqlalchemy as sa
from alembic import op

revision = "e6f7a8b9c0d1"
down_revision = "d5e6f7a8b9c0"
branch_labels = None
depends_on = None


def _has_column() -> bool:
    columns = sa.inspect(op.get_bind()).get_columns("cases")
    return "first_ping_reachable" in {c["name"] for c in columns}


def upgrade() -> None:
    if not _has_column():  # 已升級過時不可失敗
        op.add_column("cases", sa.Column("first_ping_reachable", sa.Boolean(), nullable=True))


def downgrade() -> None:
    if _has_column():
        op.drop_column("cases", "first_ping_reachable")
