"""device acceptance scope, and the links the user confirmed

Revision ID: y0z1a2b3c4d5
Revises: x9y0z1a2b3c4
Create Date: 2026-12-18

Changes:
- `devices.in_acceptance`: False for devices that are replaced during the
  maintenance (still collected, not part of device acceptance)
- `devices.ignored_checks`: acceptance checks the user excluded by hand
- `expected_links`: device-to-device links the user confirmed must exist

Additive only.
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "y0z1a2b3c4d5"
down_revision: str | None = "x9y0z1a2b3c4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)

    existing = {c["name"] for c in inspector.get_columns("devices")}
    if "in_acceptance" not in existing:
        op.add_column(
            "devices",
            sa.Column(
                "in_acceptance", sa.Boolean(), nullable=False,
                server_default=sa.text("1"),
            ),
        )
    if "ignored_checks" not in existing:
        op.add_column("devices", sa.Column("ignored_checks", sa.JSON(), nullable=True))

    if "expected_links" not in inspector.get_table_names():
        op.create_table(
            "expected_links",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("maintenance_id", sa.String(100), nullable=False),
            sa.Column(
                "device_id", sa.Integer(),
                sa.ForeignKey("devices.id", ondelete="CASCADE"), nullable=False,
            ),
            sa.Column("peer_key", sa.String(270), nullable=False),
            sa.Column("peer_device_id", sa.Integer(), nullable=True),
            sa.Column("peer_name", sa.String(255), nullable=True),
            sa.Column("status", sa.String(20), nullable=False, server_default="required"),
            sa.Column("link_count", sa.Integer(), nullable=False, server_default="1"),
            sa.Column(
                "bundled", sa.Boolean(), nullable=False, server_default=sa.text("0"),
            ),
            sa.Column("bundle", sa.String(300), nullable=True),
            sa.Column("confirmed_by", sa.String(100), nullable=True),
            sa.Column("created_at", sa.DateTime(), server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now()),
            sa.UniqueConstraint(
                "maintenance_id", "device_id", "peer_key", name="uk_expected_link",
            ),
        )
        op.create_index(
            "ix_expected_links_maintenance_id", "expected_links", ["maintenance_id"],
        )
        op.create_index("ix_expected_links_device_id", "expected_links", ["device_id"])


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)

    if "expected_links" in inspector.get_table_names():
        op.drop_table("expected_links")
    existing = {c["name"] for c in inspector.get_columns("devices")}
    for name in ("ignored_checks", "in_acceptance"):
        if name in existing:
            op.drop_column("devices", name)
