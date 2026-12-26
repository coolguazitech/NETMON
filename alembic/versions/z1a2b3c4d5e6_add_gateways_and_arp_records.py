"""gateway devices and their ARP tables

Revision ID: z1a2b3c4d5e6
Revises: y0z1a2b3c4d5
Create Date: 2026-12-19

Changes:
- `devices.is_gateway`: the devices whose ARP table is collected, so that
  client MACs get an IP
- `arp_records`: the collected ARP entries (IP → MAC)

Additive only.
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "z1a2b3c4d5e6"
down_revision: str | None = "y0z1a2b3c4d5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)

    if "is_gateway" not in {c["name"] for c in inspector.get_columns("devices")}:
        op.add_column(
            "devices",
            sa.Column(
                "is_gateway", sa.Boolean(), nullable=False,
                server_default=sa.text("0"),
            ),
        )

    if "arp_records" not in inspector.get_table_names():
        op.create_table(
            "arp_records",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column(
                "batch_id", sa.Integer(),
                sa.ForeignKey("collection_batches.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("switch_hostname", sa.String(255), nullable=False),
            sa.Column("maintenance_id", sa.String(100), nullable=False),
            sa.Column("collected_at", sa.DateTime(), nullable=False),
            sa.Column("ip_address", sa.String(45), nullable=False),
            sa.Column("mac_address", sa.String(17), nullable=False),
            sa.Column("interface_name", sa.String(100), nullable=True),
        )
        for column in ("batch_id", "switch_hostname", "maintenance_id", "collected_at"):
            op.create_index(f"ix_arp_records_{column}", "arp_records", [column])


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)

    if "arp_records" in inspector.get_table_names():
        op.drop_table("arp_records")
    if "is_gateway" in {c["name"] for c in inspector.get_columns("devices")}:
        op.drop_column("devices", "is_gateway")
