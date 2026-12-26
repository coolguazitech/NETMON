"""動態 ACL 記下是哪個 MAC 的連線

同一個介面可以有好幾條認證連線，各自的 ACL 不一樣；只用介面對會拿到別人的。
舊紀錄沒有這個值，仍然用介面對。

Additive only.

Revision ID: e2f3a4b5c6d7
Revises: d1e2f3a4b5c6
"""
import sqlalchemy as sa
from alembic import op

revision = "e2f3a4b5c6d7"
down_revision = "d1e2f3a4b5c6"
branch_labels = None
depends_on = None

_TABLE, _COLUMN = "dynamic_acl_records", "mac_address"


def _columns() -> set[str] | None:
    inspector = sa.inspect(op.get_bind())
    if _TABLE not in inspector.get_table_names():
        return None
    return {c["name"] for c in inspector.get_columns(_TABLE)}


def upgrade() -> None:
    columns = _columns()
    if columns is not None and _COLUMN not in columns:  # 已升級過時不可失敗
        op.add_column(_TABLE, sa.Column(_COLUMN, sa.String(17), nullable=True))


def downgrade() -> None:
    columns = _columns()
    if columns is not None and _COLUMN in columns:
        op.drop_column(_TABLE, _COLUMN)
