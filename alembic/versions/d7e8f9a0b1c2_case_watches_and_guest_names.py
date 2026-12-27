"""客戶端可以自己認領關注（case_watches）；訪客取的名字不能重複（guest_names）

Additive only.

Revision ID: d7e8f9a0b1c2
Revises: c6d7e8f9a0b1
"""
import sqlalchemy as sa
from alembic import op

revision = "d7e8f9a0b1c2"
down_revision = "c6d7e8f9a0b1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    tables = sa.inspect(op.get_bind()).get_table_names()  # 已升級過時不可失敗
    if "case_watches" not in tables:
        op.create_table(
            "case_watches",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column(
                "case_id", sa.Integer(),
                sa.ForeignKey("cases.id", ondelete="CASCADE"), nullable=False,
            ),
            sa.Column("watcher_key", sa.String(120), nullable=False),
            sa.Column("watcher_name", sa.String(100), nullable=False),
            sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
            sa.UniqueConstraint("case_id", "watcher_key", name="uk_case_watch"),
        )
        op.create_index("ix_case_watches_case_id", "case_watches", ["case_id"])
    if "guest_names" not in tables:
        op.create_table(
            "guest_names",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("name_key", sa.String(100), nullable=False, unique=True),
            sa.Column("name", sa.String(100), nullable=False),
            sa.Column("holder", sa.String(32), nullable=False),
            sa.Column("last_seen", sa.DateTime(), nullable=False),
            sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        )


def downgrade() -> None:
    tables = sa.inspect(op.get_bind()).get_table_names()
    for table in ("guest_names", "case_watches"):
        if table in tables:
            op.drop_table(table)
