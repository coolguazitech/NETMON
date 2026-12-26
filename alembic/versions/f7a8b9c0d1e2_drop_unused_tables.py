"""drop the tables nothing reads or writes any more

Revision ID: f7a8b9c0d1e2
Revises: e6f7a8b9c0d1
Create Date: 2026-12-20

Changes:
- drops eleven tables left over from earlier designs; no code path uses them

Destructive: the rows in these tables are gone after upgrade. Downgrade does
not bring the tables back; restore from a database backup if they are needed.
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f7a8b9c0d1e2"
down_revision: str | None = "e6f7a8b9c0d1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# children before the tables they point at
UNUSED_TABLES = (
    "client_category_members",
    "client_categories",
    "client_comparisons",
    "client_severity_overrides",
    "reference_clients",
    "indicator_results",
    "expected_links",
    "uplink_expectations",
    "version_expectations",
    "port_channel_expectations",
    "maintenance_device_list",
)


def upgrade() -> None:
    existing = set(sa.inspect(op.get_bind()).get_table_names())
    for table in UNUSED_TABLES:
        if table in existing:
            op.drop_table(table)


def downgrade() -> None:
    pass
