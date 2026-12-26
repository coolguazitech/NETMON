"""「已下線」併入「不列入驗收」

以前設備有兩種排除方式：已下線（is_retired）與汰換（in_acceptance=False）。
現在只剩「不列入驗收」一種。舊的已下線設備轉成不列入驗收；
is_retired 欄位留著不刪，但程式不再讀它。

Revision ID: a2b3c4d5e6f7
Revises: z1a2b3c4d5e6
"""
from alembic import op

revision = "a2b3c4d5e6f7"
down_revision = "z1a2b3c4d5e6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("UPDATE devices SET in_acceptance = 0 WHERE is_retired = 1")
    op.execute("UPDATE devices SET is_retired = 0, retired_at = NULL WHERE is_retired = 1")


def downgrade() -> None:
    # 轉換後分不出哪些原本是「已下線」，不還原
    pass
