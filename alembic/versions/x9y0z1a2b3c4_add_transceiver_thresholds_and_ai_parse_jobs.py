"""transceiver alarm thresholds, and the queue of outputs for the AI to parse

Revision ID: x9y0z1a2b3c4
Revises: w8x9y0z1a2b3
Create Date: 2026-12-18

Changes:
- `transceiver_records`: the module's own alarm thresholds
  (`*_low` / `*_high`) and the alarm the device itself reports (`device_alarm`)
- `ai_parse_jobs`: raw outputs the regular parser could not read

Additive only.
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "x9y0z1a2b3c4"
down_revision: str | None = "w8x9y0z1a2b3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_THRESHOLDS = [
    f"{name}_{side}"
    for name in ("temperature", "voltage", "tx_power", "rx_power")
    for side in ("low", "high")
]


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)

    existing = {c["name"] for c in inspector.get_columns("transceiver_records")}
    for name in _THRESHOLDS:
        if name not in existing:
            op.add_column("transceiver_records", sa.Column(name, sa.Float(), nullable=True))
    if "device_alarm" not in existing:
        op.add_column(
            "transceiver_records", sa.Column("device_alarm", sa.String(255), nullable=True),
        )

    if "ai_parse_jobs" not in inspector.get_table_names():
        op.create_table(
            "ai_parse_jobs",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("maintenance_id", sa.String(100), nullable=False),
            sa.Column("device_id", sa.Integer(), nullable=False),
            sa.Column("identity_id", sa.Integer(), nullable=False),
            sa.Column("storage_name", sa.String(255), nullable=False),
            sa.Column("api_name", sa.String(100), nullable=False),
            sa.Column("vendor", sa.String(50), nullable=False),
            sa.Column("raw_hash", sa.String(64), nullable=False),
            sa.Column("raw", sa.Text(16_777_215), nullable=False),
            sa.Column("reason", sa.String(20), nullable=False),
            sa.Column("status", sa.String(20), nullable=False, server_default="pending"),
            sa.Column("result", sa.JSON(), nullable=True),
            sa.Column("item_count", sa.Integer(), nullable=True),
            sa.Column("saved_batch_id", sa.Integer(), nullable=True),
            sa.Column("error", sa.Text(), nullable=True),
            sa.Column("model", sa.String(100), nullable=True),
            sa.Column("created_at", sa.DateTime(), server_default=sa.func.now()),
            sa.Column("finished_at", sa.DateTime(), nullable=True),
        )
        op.create_index("ix_ai_parse_jobs_maintenance_id", "ai_parse_jobs", ["maintenance_id"])
        op.create_index("ix_ai_parse_jobs_status", "ai_parse_jobs", ["status"])
        op.create_index("ix_ai_parse_jobs_saved_batch_id", "ai_parse_jobs", ["saved_batch_id"])
        op.create_index("ix_ai_parse_jobs_lookup", "ai_parse_jobs", ["api_name", "vendor", "raw_hash"])


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    if "ai_parse_jobs" in inspector.get_table_names():
        op.drop_table("ai_parse_jobs")
    existing = {c["name"] for c in inspector.get_columns("transceiver_records")}
    with op.batch_alter_table("transceiver_records") as batch:
        for name in [*_THRESHOLDS, "device_alarm"]:
            if name in existing:
                batch.drop_column(name)
