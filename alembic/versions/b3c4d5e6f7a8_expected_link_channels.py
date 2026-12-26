"""確認連線時記下所屬 Port-Channel 應有幾個成員

Port-Channel 驗收改成對照「確認當下的成員數」：成員斷線後可能直接從
設備回報的名單上消失，只看「現有成員是不是都 up」會看不出少了一條。

Revision ID: b3c4d5e6f7a8
Revises: a2b3c4d5e6f7
"""
import sqlalchemy as sa
from alembic import op

revision = "b3c4d5e6f7a8"
down_revision = "a2b3c4d5e6f7"
branch_labels = None
depends_on = None


def _has_column() -> bool:
    columns = sa.inspect(op.get_bind()).get_columns("expected_links")
    return "channels" in {c["name"] for c in columns}


def upgrade() -> None:
    if not _has_column():  # 已升級過時不可失敗
        op.add_column("expected_links", sa.Column("channels", sa.JSON(), nullable=True))


def downgrade() -> None:
    if _has_column():
        op.drop_column("expected_links", "channels")
