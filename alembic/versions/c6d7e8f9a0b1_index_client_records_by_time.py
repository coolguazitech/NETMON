"""客戶端紀錄加上（歲修, 時間）索引：一次快照的全部客戶端、清理舊資料都靠它

Additive only.

Revision ID: c6d7e8f9a0b1
Revises: b5c6d7e8f9a0
"""
import sqlalchemy as sa
from alembic import op

revision = "c6d7e8f9a0b1"
down_revision = "b5c6d7e8f9a0"
branch_labels = None
depends_on = None

_TABLE = "client_records"
_INDEX = "ix_cr_mid_ts"


def _exists() -> bool:
    inspector = sa.inspect(op.get_bind())
    return any(index["name"] == _INDEX for index in inspector.get_indexes(_TABLE))


def upgrade() -> None:
    if _exists():  # 已升級過時不可失敗
        return
    op.create_index(_INDEX, _TABLE, ["maintenance_id", "collected_at"])


def downgrade() -> None:
    if _exists():
        op.drop_index(_INDEX, table_name=_TABLE)
