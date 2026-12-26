"""standard versions per model, and the cache of AI / human judgements

Revision ID: w8x9y0z1a2b3
Revises: v7w8x9y0z1a2
Create Date: 2026-12-17

Changes:
- `version_standards`: one plain-text standard per (maintenance, model)
- `judgements`: answers to "does X meet the standard" — AI answers are
  shared (maintenance_id = ""), human overrides belong to a maintenance

Additive only.
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "w8x9y0z1a2b3"
down_revision: str | None = "v7w8x9y0z1a2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _tables(conn) -> set[str]:
    return set(sa.inspect(conn).get_table_names())


def upgrade() -> None:
    existing = _tables(op.get_bind())

    if "version_standards" not in existing:
        op.create_table(
            "version_standards",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("maintenance_id", sa.String(100), nullable=False),
            sa.Column("model", sa.String(255), nullable=False),
            sa.Column("standard", sa.Text(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now()),
            sa.UniqueConstraint("maintenance_id", "model", name="uk_version_standard"),
        )
        op.create_index(
            "ix_version_standards_maintenance_id", "version_standards", ["maintenance_id"],
        )

    if "judgements" not in existing:
        op.create_table(
            "judgements",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("maintenance_id", sa.String(100), nullable=False, server_default=""),
            sa.Column("kind", sa.String(50), nullable=False),
            sa.Column("input_hash", sa.String(64), nullable=False),
            sa.Column("input", sa.JSON(), nullable=True),
            sa.Column("verdict", sa.String(20), nullable=False),
            sa.Column("reason", sa.Text(), nullable=True),
            sa.Column("source", sa.String(20), nullable=False),
            sa.Column("model", sa.String(100), nullable=True),
            sa.Column("decided_by", sa.String(100), nullable=True),
            sa.Column("created_at", sa.DateTime(), server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now()),
            sa.UniqueConstraint(
                "maintenance_id", "kind", "input_hash", name="uk_judgement",
            ),
        )
        op.create_index("ix_judgements_maintenance_id", "judgements", ["maintenance_id"])
        op.create_index("ix_judgements_input_hash", "judgements", ["input_hash"])


def downgrade() -> None:
    existing = _tables(op.get_bind())
    for table in ("judgements", "version_standards"):
        if table in existing:
            op.drop_table(table)
