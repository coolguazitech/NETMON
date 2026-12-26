"""撈取錯誤記下是哪一台設備；略過的案件記下原本的狀態

- `collection_errors.device_id`：錯誤原本只用設備名稱對回設備，名稱重複
  或改名時會對到別台。舊紀錄沒有這個值，仍然用名稱對。
- `cases.status_before_ignore`：取消略過時回到原本的處理狀態。

Additive only.

Revision ID: d1e2f3a4b5c6
Revises: c0d1e2f3a4b5
"""
import sqlalchemy as sa
from alembic import op

revision = "d1e2f3a4b5c6"
down_revision = "c0d1e2f3a4b5"
branch_labels = None
depends_on = None

_COLUMNS = (
    ("collection_errors", "device_id", sa.Integer()),
    ("cases", "status_before_ignore", sa.String(20)),
)


def _has(table: str, column: str) -> bool:
    inspector = sa.inspect(op.get_bind())
    if table not in inspector.get_table_names():
        return True  # 沒有這張表就沒有東西要改
    return column in {c["name"] for c in inspector.get_columns(table)}


def upgrade() -> None:
    for table, column, kind in _COLUMNS:
        if not _has(table, column):  # 已升級過時不可失敗
            op.add_column(table, sa.Column(column, kind, nullable=True))
    inspector = sa.inspect(op.get_bind())
    if "collection_errors" not in inspector.get_table_names():
        return
    indexes = {i["name"] for i in inspector.get_indexes("collection_errors")}
    if "ix_collection_errors_device_id" not in indexes:
        op.create_index(
            "ix_collection_errors_device_id", "collection_errors", ["device_id"],
        )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    if "collection_errors" in tables:
        indexes = {i["name"] for i in inspector.get_indexes("collection_errors")}
        if "ix_collection_errors_device_id" in indexes:
            op.drop_index(
                "ix_collection_errors_device_id", table_name="collection_errors",
            )
    for table, column, _ in _COLUMNS:
        if table in tables and column in {c["name"] for c in inspector.get_columns(table)}:
            op.drop_column(table, column)
