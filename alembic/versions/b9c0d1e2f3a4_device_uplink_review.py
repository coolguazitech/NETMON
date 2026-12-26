"""Uplink 依可疑程度排序：上游對、追蹤

- `devices.upstream_group`：使用者確認過的上游對（同一對的設備存同一個值）
- `devices.uplink_review`：追蹤標記與 AI 說明

Additive only.

Revision ID: b9c0d1e2f3a4
Revises: a8b9c0d1e2f3
"""
import sqlalchemy as sa
from alembic import op

revision = "b9c0d1e2f3a4"
down_revision = "a8b9c0d1e2f3"
branch_labels = None
depends_on = None

_COLUMNS = (("upstream_group", sa.Integer()), ("uplink_review", sa.JSON()))


def _present() -> set[str]:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns("devices")}


def upgrade() -> None:
    present = _present()  # 已升級過時不可失敗
    for name, kind in _COLUMNS:
        if name not in present:
            op.add_column("devices", sa.Column(name, kind, nullable=True))


def downgrade() -> None:
    present = _present()
    for name, _ in _COLUMNS:
        if name in present:
            op.drop_column("devices", name)
