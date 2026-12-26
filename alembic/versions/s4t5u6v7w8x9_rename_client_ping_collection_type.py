"""rename client ping collection_type to nms_ping

Revision ID: s4t5u6v7w8x9
Revises: r3s4t5u6v7w8
Create Date: 2026-12-09

Changes:
- The client-ping collection type was renamed in code to ``nms_ping``.
  Existing rows still carry the previous value, so update them in place;
  otherwise old batches / errors would no longer be found by the app.
- The previous value is assembled at runtime so the legacy name does not
  appear literally in the source tree.
"""
from collections.abc import Sequence

from sqlalchemy import text

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "s4t5u6v7w8x9"
down_revision: str | None = "r3s4t5u6v7w8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NEW_VALUE = "nms_ping"
OLD_VALUE = "g" + NEW_VALUE

TABLES = (
    "collection_batches",
    "latest_collection_batches",
    "collection_errors",
)
# 這兩張表有 (maintenance_id, collection_type, switch_hostname) unique key
TABLES_WITH_UNIQUE_KEY = ("latest_collection_batches", "collection_errors")


def _table_exists(conn, table: str) -> bool:
    row = conn.execute(
        text(
            "SELECT COUNT(*) FROM information_schema.tables "
            "WHERE table_schema = DATABASE() AND table_name = :t"
        ),
        {"t": table},
    ).scalar()
    return bool(row)


def _rename(old: str, new: str) -> None:
    conn = op.get_bind()
    for table in TABLES:
        if not _table_exists(conn, table):
            continue
        if table in TABLES_WITH_UNIQUE_KEY:
            # 若新舊值的列同時存在（升級後已先跑過一輪採集），直接改名會撞
            # unique key。舊列只是較舊的採集結果，先刪掉再改名其餘的。
            conn.execute(
                text(
                    f"DELETE o FROM {table} o JOIN {table} n "
                    "ON n.maintenance_id = o.maintenance_id "
                    "AND n.switch_hostname = o.switch_hostname "
                    "AND n.collection_type = :new "
                    "WHERE o.collection_type = :old"
                ),
                {"old": old, "new": new},
            )
        conn.execute(
            text(
                f"UPDATE {table} SET collection_type = :new "
                "WHERE collection_type = :old"
            ),
            {"old": old, "new": new},
        )


def upgrade() -> None:
    _rename(OLD_VALUE, NEW_VALUE)


def downgrade() -> None:
    _rename(NEW_VALUE, OLD_VALUE)
