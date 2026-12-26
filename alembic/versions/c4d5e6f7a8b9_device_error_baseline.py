"""介面錯誤可以「重新起算」

介面錯誤的驗收是和基準比有沒有增加。基準原本只能是這台設備第一次撈到的
那一筆；施工期間拔插線造成的錯誤會永遠算不通過。現在使用者可以按
「重新起算」，把當下的計數存成新的基準。

Revision ID: c4d5e6f7a8b9
Revises: b3c4d5e6f7a8
"""
import sqlalchemy as sa
from alembic import op

revision = "c4d5e6f7a8b9"
down_revision = "b3c4d5e6f7a8"
branch_labels = None
depends_on = None


def _has_column() -> bool:
    columns = sa.inspect(op.get_bind()).get_columns("devices")
    return "error_baseline" in {c["name"] for c in columns}


def upgrade() -> None:
    if not _has_column():  # 已升級過時不可失敗
        op.add_column("devices", sa.Column("error_baseline", sa.JSON(), nullable=True))


def downgrade() -> None:
    if _has_column():
        op.drop_column("devices", "error_baseline")
