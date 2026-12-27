"""每隔一段時間記下驗收統計，總覽的趨勢圖用

Additive only.

Revision ID: a4b5c6d7e8f9
Revises: f3a4b5c6d7e8
"""
import sqlalchemy as sa
from alembic import op

revision = "a4b5c6d7e8f9"
down_revision = "f3a4b5c6d7e8"
branch_labels = None
depends_on = None

_TABLE = "acceptance_history"
_COUNTS = (
    "client_total", "client_pass", "client_fail", "client_pending",
    "device_total", "device_pass", "device_fail", "device_pending",
)


def _exists() -> bool:
    return _TABLE in sa.inspect(op.get_bind()).get_table_names()


def upgrade() -> None:
    if _exists():  # 已升級過時不可失敗
        return
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("maintenance_id", sa.String(100), nullable=False),
        sa.Column("recorded_at", sa.DateTime(), nullable=False),
        *(
            sa.Column(name, sa.Integer(), nullable=False, server_default="0")
            for name in _COUNTS
        ),
    )
    op.create_index("ix_acceptance_history_maintenance_id", _TABLE, ["maintenance_id"])
    op.create_index("ix_acceptance_history_recorded_at", _TABLE, ["recorded_at"])


def downgrade() -> None:
    if _exists():
        op.drop_table(_TABLE)
