"""客戶端各指標的基準值存下來

基準原本每次都從手上的快照重找；舊快照清掉以後基準會跟著往後移，
很久以前的變化就看不出來了。

Additive only.

Revision ID: f3a4b5c6d7e8
Revises: e2f3a4b5c6d7
"""
import sqlalchemy as sa
from alembic import op

revision = "f3a4b5c6d7e8"
down_revision = "e2f3a4b5c6d7"
branch_labels = None
depends_on = None

_TABLE, _COLUMN = "cases", "baseline"


def _columns() -> set[str] | None:
    inspector = sa.inspect(op.get_bind())
    if _TABLE not in inspector.get_table_names():
        return None
    return {c["name"] for c in inspector.get_columns(_TABLE)}


def upgrade() -> None:
    columns = _columns()
    if columns is not None and _COLUMN not in columns:  # 已升級過時不可失敗
        op.add_column(_TABLE, sa.Column(_COLUMN, sa.JSON(), nullable=True))


def downgrade() -> None:
    columns = _columns()
    if columns is not None and _COLUMN in columns:
        op.drop_column(_TABLE, _COLUMN)
