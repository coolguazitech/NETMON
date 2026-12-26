"""add maintenance fab, device discovery fields and collection_runs

Revision ID: u6v7w8x9y0z1
Revises: t5u6v7w8x9y0
Create Date: 2026-12-15

Changes:
- `maintenance_configs.tenant_group`: the fab is a property of the whole
  maintenance (it selects which fab's ping service to call).
- `devices`: reachability and last-probe result columns.
- New `collection_runs` table: one row per discovery / collection run.

All additive.
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op
from app.core.enums import TenantGroup

# revision identifiers, used by Alembic.
revision: str = "u6v7w8x9y0z1"
down_revision: str | None = "t5u6v7w8x9y0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_DEVICE_COLUMNS: list[sa.Column] = [
    sa.Column("is_reachable", sa.Boolean(), nullable=True),
    sa.Column("last_ping_at", sa.DateTime(), nullable=True),
    sa.Column(
        "probe_status", sa.String(20), nullable=False,
        server_default="pending",
    ),
    sa.Column("probe_error", sa.String(500), nullable=True),
    sa.Column("last_probed_at", sa.DateTime(), nullable=True),
]


def _has_table(conn, table: str) -> bool:
    return sa.inspect(conn).has_table(table)


def _columns(conn, table: str) -> set[str]:
    return {c["name"] for c in sa.inspect(conn).get_columns(table)}


def upgrade() -> None:
    conn = op.get_bind()

    # Fresh databases are built by create_all() before Alembic is stamped,
    # so any of these may already exist.
    if "tenant_group" not in _columns(conn, "maintenance_configs"):
        op.add_column(
            "maintenance_configs",
            sa.Column("tenant_group", sa.Enum(TenantGroup), nullable=True),
        )

    existing = _columns(conn, "devices")
    for column in _DEVICE_COLUMNS:
        if column.name not in existing:
            op.add_column("devices", column.copy())

    if not _has_table(conn, "collection_runs"):
        op.create_table(
            "collection_runs",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("maintenance_id", sa.String(100), nullable=False),
            sa.Column("trigger", sa.String(20), nullable=False),
            sa.Column("triggered_by", sa.String(100), nullable=True),
            sa.Column("status", sa.String(20), nullable=False),
            sa.Column("scope", sa.String(20), nullable=True),
            sa.Column("stage", sa.String(20), nullable=False),
            sa.Column("total_devices", sa.Integer(), nullable=False),
            sa.Column("processed_devices", sa.Integer(), nullable=False),
            sa.Column("summary", sa.JSON(), nullable=True),
            sa.Column("error", sa.String(1000), nullable=True),
            sa.Column("started_at", sa.DateTime(), nullable=False),
            sa.Column("finished_at", sa.DateTime(), nullable=True),
        )
        op.create_index(
            "ix_collection_runs_maintenance_id",
            "collection_runs", ["maintenance_id"],
        )
        op.create_index(
            "ix_collection_runs_status", "collection_runs", ["status"],
        )


def downgrade() -> None:
    conn = op.get_bind()
    if _has_table(conn, "collection_runs"):
        op.drop_table("collection_runs")

    existing = _columns(conn, "devices")
    with op.batch_alter_table("devices") as batch:
        for column in _DEVICE_COLUMNS:
            if column.name in existing:
                batch.drop_column(column.name)

    if "tenant_group" in _columns(conn, "maintenance_configs"):
        with op.batch_alter_table("maintenance_configs") as batch:
            batch.drop_column("tenant_group")
