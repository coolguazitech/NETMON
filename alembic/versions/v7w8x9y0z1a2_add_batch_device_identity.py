"""record collection batches under a device and a serial number

Revision ID: v7w8x9y0z1a2
Revises: u6v7w8x9y0z1
Create Date: 2026-12-16

Changes:
- `collection_batches.device_id / identity_id`
- `latest_collection_batches.device_id / identity_id`

Nullable and additive: batches that do not belong to a switch
(client ping) keep NULL.
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "v7w8x9y0z1a2"
down_revision: str | None = "u6v7w8x9y0z1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# table -> columns that get an index
_TABLES: dict[str, list[str]] = {
    "collection_batches": ["device_id", "identity_id"],
    "latest_collection_batches": ["device_id"],
}


def _columns(conn, table: str) -> set[str]:
    return {c["name"] for c in sa.inspect(conn).get_columns(table)}


def _indexes(conn, table: str) -> set[str]:
    return {i["name"] for i in sa.inspect(conn).get_indexes(table)}


def upgrade() -> None:
    conn = op.get_bind()
    for table, indexed in _TABLES.items():
        existing = _columns(conn, table)
        for name in ("device_id", "identity_id"):
            if name not in existing:
                op.add_column(table, sa.Column(name, sa.Integer(), nullable=True))
        existing_indexes = _indexes(conn, table)
        for name in indexed:
            index = f"ix_{table}_{name}"
            if index not in existing_indexes:
                op.create_index(index, table, [name])


def downgrade() -> None:
    conn = op.get_bind()
    for table, indexed in _TABLES.items():
        existing_indexes = _indexes(conn, table)
        for name in indexed:
            index = f"ix_{table}_{name}"
            if index in existing_indexes:
                op.drop_index(index, table_name=table)
        existing = _columns(conn, table)
        with op.batch_alter_table(table) as batch:
            for name in ("device_id", "identity_id"):
                if name in existing:
                    batch.drop_column(name)
