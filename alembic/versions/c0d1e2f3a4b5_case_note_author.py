"""備註記下是哪一個使用者寫的

- `case_notes.author_id`：寫備註的使用者 id。之前只存顯示名稱，改名或
  帳號刪除後別人取同樣的名稱就能改別人的備註。舊備註沒有這個值，
  仍然用名稱判斷。

Additive only.

Revision ID: c0d1e2f3a4b5
Revises: b9c0d1e2f3a4
"""
import sqlalchemy as sa
from alembic import op

revision = "c0d1e2f3a4b5"
down_revision = "b9c0d1e2f3a4"
branch_labels = None
depends_on = None


def _has_column() -> bool:
    inspector = sa.inspect(op.get_bind())
    if "case_notes" not in inspector.get_table_names():
        return True  # 沒有這張表就沒有東西要改
    return "author_id" in {c["name"] for c in inspector.get_columns("case_notes")}


def upgrade() -> None:
    if not _has_column():  # 已升級過時不可失敗
        op.add_column("case_notes", sa.Column("author_id", sa.Integer(), nullable=True))


def downgrade() -> None:
    if _has_column():
        op.drop_column("case_notes", "author_id")
