"""add devices and device_identities tables

Revision ID: t5u6v7w8x9y0
Revises: s4t5u6v7w8x9
Create Date: 2026-12-09

Changes:
- New `devices` table: one row per (maintenance, IP). Hostname, vendor,
  model and serial are filled in by identity probing, not by the user.
- New `device_identities` table: every physical device (serial number)
  that has answered on a given IP. A serial change on the same IP is a
  device replacement; the old identity row is kept for before/after
  comparison.

Both tables are additive — existing tables are untouched.
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op
from app.core.enums import TenantGroup

# revision identifiers, used by Alembic.
revision: str = "t5u6v7w8x9y0"
down_revision: str | None = "s4t5u6v7w8x9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _table_exists(conn, table: str) -> bool:
    return sa.inspect(conn).has_table(table)


def upgrade() -> None:
    conn = op.get_bind()

    # Fresh databases are built by create_all() before Alembic is stamped,
    # so these tables may already exist.
    if not _table_exists(conn, "devices"):
        op.create_table(
            "devices",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("maintenance_id", sa.String(100), nullable=False),
            sa.Column("ip_address", sa.String(45), nullable=False),
            sa.Column(
                "tenant_group", sa.Enum(TenantGroup), nullable=False,
            ),
            sa.Column("description", sa.String(500), nullable=True),
            sa.Column("vendor_hint", sa.String(50), nullable=True),
            sa.Column(
                "is_retired", sa.Boolean(), nullable=False,
                server_default=sa.text("0"),
            ),
            sa.Column("retired_at", sa.DateTime(), nullable=True),
            sa.Column("current_serial", sa.String(100), nullable=True),
            sa.Column("hostname", sa.String(255), nullable=True),
            sa.Column("vendor", sa.String(50), nullable=True),
            sa.Column("model", sa.String(255), nullable=True),
            sa.Column("identity_source", sa.String(20), nullable=True),
            sa.Column("last_identified_at", sa.DateTime(), nullable=True),
            sa.Column(
                "created_at", sa.DateTime(), nullable=False,
                server_default=sa.func.now(),
            ),
            sa.Column(
                "updated_at", sa.DateTime(), nullable=False,
                server_default=sa.func.now(),
            ),
            sa.UniqueConstraint(
                "maintenance_id", "ip_address",
                name="uk_device_maintenance_ip",
            ),
        )
        op.create_index(
            "ix_devices_maintenance_id", "devices", ["maintenance_id"],
        )
        op.create_index(
            "ix_devices_current_serial", "devices", ["current_serial"],
        )
        op.create_index("ix_devices_hostname", "devices", ["hostname"])

    if not _table_exists(conn, "device_identities"):
        op.create_table(
            "device_identities",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column(
                "device_id", sa.Integer(),
                sa.ForeignKey("devices.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("serial_number", sa.String(100), nullable=True),
            sa.Column("hostname", sa.String(255), nullable=True),
            sa.Column("vendor", sa.String(50), nullable=True),
            sa.Column("model", sa.String(255), nullable=True),
            sa.Column("previous_hostname", sa.String(255), nullable=True),
            sa.Column("hostname_changed_at", sa.DateTime(), nullable=True),
            sa.Column(
                "is_current", sa.Boolean(), nullable=False,
                server_default=sa.text("1"),
            ),
            sa.Column("first_seen_at", sa.DateTime(), nullable=False),
            sa.Column("last_seen_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint(
                "device_id", "serial_number",
                name="uk_identity_device_serial",
            ),
        )
        op.create_index(
            "ix_device_identities_device_id",
            "device_identities", ["device_id"],
        )


def downgrade() -> None:
    conn = op.get_bind()
    if _table_exists(conn, "device_identities"):
        op.drop_table("device_identities")
    if _table_exists(conn, "devices"):
        op.drop_table("devices")
