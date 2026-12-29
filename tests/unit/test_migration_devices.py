"""The devices / device_identities migration, run against a scratch database."""
from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from app.db.base import Base
from app.db.models import (
    CollectionRun,
    Device,
    DeviceIdentity,
    MaintenanceConfig,
)

VERSIONS = Path(__file__).parents[2] / "alembic" / "versions"
MIGRATION = VERSIONS / "t5u6v7w8x9y0_add_devices_and_identities.py"
DISCOVERY_MIGRATION = VERSIONS / "u6v7w8x9y0z1_add_discovery_fields.py"
ACCEPTANCE_MIGRATION = VERSIONS / "y0z1a2b3c4d5_add_device_acceptance_and_expected_links.py"
GATEWAY_MIGRATION = VERSIONS / "z1a2b3c4d5e6_add_gateways_and_arp_records.py"
CHANNELS_MIGRATION = VERSIONS / "b3c4d5e6f7a8_expected_link_channels.py"
ERROR_BASELINE_MIGRATION = VERSIONS / "c4d5e6f7a8b9_device_error_baseline.py"
UPLINK_CONFIRMED_MIGRATION = VERSIONS / "d5e6f7a8b9c0_device_uplink_confirmed.py"
FIRST_PING_MIGRATION = VERSIONS / "e6f7a8b9c0d1_case_first_ping.py"
DROP_UNUSED_MIGRATION = VERSIONS / "f7a8b9c0d1e2_drop_unused_tables.py"
SETTINGS_MIGRATION = VERSIONS / "a8b9c0d1e2f3_system_settings.py"
UPLINK_REVIEW_MIGRATION = VERSIONS / "b9c0d1e2f3a4_device_uplink_review.py"
NOTE_AUTHOR_MIGRATION = VERSIONS / "c0d1e2f3a4b5_case_note_author.py"
ERROR_DEVICE_MIGRATION = VERSIONS / "d1e2f3a4b5c6_error_device_and_ignore_origin.py"
FOUR_UPLINKS_MIGRATION = VERSIONS / "e8f9a0b1c2d3_device_four_uplinks.py"


def _load(path: Path = MIGRATION) -> ModuleType:
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _columns(conn: sa.Connection, table: str) -> set[str]:
    return {c["name"] for c in sa.inspect(conn).get_columns(table)}


def _old_maintenance_table(conn: sa.Connection) -> None:
    """升級前的 maintenance_configs：沒有 tenant_group 欄位。"""
    conn.execute(sa.text(
        "CREATE TABLE maintenance_configs ("
        "id INTEGER PRIMARY KEY, maintenance_id VARCHAR(100))"
    ))


def test_upgrade_creates_tables_matching_the_models() -> None:
    """Migration 建出來的欄位必須跟 ORM model 一致，否則升級上來的資料庫
    和全新建立的資料庫會長得不一樣。"""
    migration = _load()
    discovery_migration = _load(DISCOVERY_MIGRATION)
    engine = sa.create_engine("sqlite:///:memory:")

    with engine.begin() as conn:
        _old_maintenance_table(conn)
        with Operations.context(MigrationContext.configure(conn)):
            migration.upgrade()
            discovery_migration.upgrade()
            _load(ACCEPTANCE_MIGRATION).upgrade()
            _load(GATEWAY_MIGRATION).upgrade()
            baseline = _load(ERROR_BASELINE_MIGRATION)
            assert baseline.down_revision == "b3c4d5e6f7a8"
            baseline.upgrade()
            baseline.upgrade()  # 已升級過時不可失敗
            confirmed = _load(UPLINK_CONFIRMED_MIGRATION)
            assert confirmed.down_revision == "c4d5e6f7a8b9"
            confirmed.upgrade()
            confirmed.upgrade()  # 已升級過時不可失敗
            first_ping = _load(FIRST_PING_MIGRATION)
            assert first_ping.down_revision == "d5e6f7a8b9c0"
            conn.execute(sa.text("CREATE TABLE cases (id INTEGER PRIMARY KEY)"))
            first_ping.upgrade()
            first_ping.upgrade()  # 已升級過時不可失敗
            assert "first_ping_reachable" in _columns(conn, "cases")
            review = _load(UPLINK_REVIEW_MIGRATION)
            assert review.down_revision == "a8b9c0d1e2f3"
            review.upgrade()
            review.upgrade()  # 已升級過時不可失敗
            author = _load(NOTE_AUTHOR_MIGRATION)
            assert author.down_revision == "b9c0d1e2f3a4"
            conn.execute(sa.text("CREATE TABLE case_notes (id INTEGER PRIMARY KEY)"))
            author.upgrade()
            author.upgrade()  # 已升級過時不可失敗
            assert "author_id" in _columns(conn, "case_notes")

            later = _load(ERROR_DEVICE_MIGRATION)
            conn.execute(sa.text(
                "CREATE TABLE collection_errors (id INTEGER PRIMARY KEY)"
            ))
            later.upgrade()
            later.upgrade()  # 已升級過時不可失敗
            four = _load(FOUR_UPLINKS_MIGRATION)
            assert four.down_revision == "d7e8f9a0b1c2"
            four.upgrade()
            four.upgrade()  # 已升級過時不可失敗
            assert "device_id" in _columns(conn, "collection_errors")
            assert "status_before_ignore" in _columns(conn, "cases")

        assert "tenant_group" in _columns(conn, "maintenance_configs")
        assert _columns(conn, "collection_runs") == set(
            CollectionRun.__table__.columns.keys()
        )

        assert _columns(conn, "devices") == set(Device.__table__.columns.keys())
        assert _columns(conn, "device_identities") == set(
            DeviceIdentity.__table__.columns.keys()
        )


def test_upgrade_is_a_no_op_when_tables_already_exist() -> None:
    """全新資料庫由 create_all 先建表再跑 migration，不可因表已存在而失敗。"""
    migration = _load()
    engine = sa.create_engine("sqlite:///:memory:")

    with engine.begin() as conn:
        Base.metadata.create_all(
            conn, tables=[Device.__table__, DeviceIdentity.__table__],
        )
        with Operations.context(MigrationContext.configure(conn)):
            migration.upgrade()

        assert sa.inspect(conn).has_table("devices")


def test_downgrade_removes_both_tables() -> None:
    migration = _load()
    engine = sa.create_engine("sqlite:///:memory:")

    with engine.begin() as conn:
        with Operations.context(MigrationContext.configure(conn)):
            migration.upgrade()
            migration.downgrade()

        inspector = sa.inspect(conn)
        assert not inspector.has_table("devices")
        assert not inspector.has_table("device_identities")


def test_revision_chain() -> None:
    migration = _load()
    assert migration.down_revision == "s4t5u6v7w8x9"


def test_discovery_migration_is_a_no_op_on_a_fresh_database() -> None:
    discovery_migration = _load(DISCOVERY_MIGRATION)
    engine = sa.create_engine("sqlite:///:memory:")

    with engine.begin() as conn:
        Base.metadata.create_all(conn, tables=[
            MaintenanceConfig.__table__, Device.__table__,
            DeviceIdentity.__table__, CollectionRun.__table__,
        ])
        with Operations.context(MigrationContext.configure(conn)):
            discovery_migration.upgrade()

        assert _columns(conn, "devices") == set(Device.__table__.columns.keys())


def test_discovery_migration_downgrade_restores_the_previous_shape() -> None:
    migration = _load()
    discovery_migration = _load(DISCOVERY_MIGRATION)
    engine = sa.create_engine("sqlite:///:memory:")

    with engine.begin() as conn:
        _old_maintenance_table(conn)
        with Operations.context(MigrationContext.configure(conn)):
            migration.upgrade()
            before = _columns(conn, "devices")
            discovery_migration.upgrade()
            discovery_migration.downgrade()

        assert _columns(conn, "devices") == before
        assert "tenant_group" not in _columns(conn, "maintenance_configs")
        assert not sa.inspect(conn).has_table("collection_runs")


def test_discovery_revision_chain() -> None:
    assert _load(DISCOVERY_MIGRATION).down_revision == "t5u6v7w8x9y0"


def test_batch_migration_adds_device_and_identity_columns() -> None:
    from app.db.models import CollectionBatch, LatestCollectionBatch

    path = VERSIONS / "v7w8x9y0z1a2_add_batch_device_identity.py"
    batch_migration = _load(path)
    assert batch_migration.down_revision == "u6v7w8x9y0z1"
    engine = sa.create_engine("sqlite:///:memory:")

    with engine.begin() as conn:
        # 升級前的兩張表：沒有 device_id / identity_id
        conn.execute(sa.text(
            "CREATE TABLE collection_batches (id INTEGER PRIMARY KEY, "
            "collection_type VARCHAR(100))"
        ))
        conn.execute(sa.text(
            "CREATE TABLE latest_collection_batches (id INTEGER PRIMARY KEY, "
            "collection_type VARCHAR(100))"
        ))
        with Operations.context(MigrationContext.configure(conn)):
            batch_migration.upgrade()
            batch_migration.upgrade()  # 重跑不可失敗

        for table in ("collection_batches", "latest_collection_batches"):
            assert {"device_id", "identity_id"} <= _columns(conn, table)

        with Operations.context(MigrationContext.configure(conn)):
            batch_migration.downgrade()
        for table in ("collection_batches", "latest_collection_batches"):
            assert not {"device_id", "identity_id"} & _columns(conn, table)

    # 全新資料庫（create_all 先建好）：升級是 no-op，索引名稱與 model 一致
    engine = sa.create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        Base.metadata.create_all(conn, tables=[
            CollectionBatch.__table__, LatestCollectionBatch.__table__,
        ])
        with Operations.context(MigrationContext.configure(conn)):
            batch_migration.upgrade()


def test_version_standard_migration_matches_the_models_and_is_repeatable() -> None:
    from app.db.models import Judgement, VersionStandard

    migration = _load(VERSIONS / "w8x9y0z1a2b3_add_version_standards_and_judgements.py")
    engine = sa.create_engine("sqlite:///:memory:")

    with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        migration.upgrade()
        migration.upgrade()  # 已存在時不可失敗

        assert _columns(conn, "version_standards") == set(
            VersionStandard.__table__.columns.keys()
        )
        assert _columns(conn, "judgements") == set(Judgement.__table__.columns.keys())

        migration.downgrade()
        assert "judgements" not in sa.inspect(conn).get_table_names()


def test_transceiver_threshold_and_ai_job_migration_matches_the_models() -> None:
    from app.db.models import AiParseJob, TransceiverRecord

    migration = _load(VERSIONS / "x9y0z1a2b3c4_add_transceiver_thresholds_and_ai_parse_jobs.py")
    engine = sa.create_engine("sqlite:///:memory:")
    old_columns = ("id", "batch_id", "switch_hostname", "maintenance_id", "collected_at",
                   "interface_name", "tx_power", "rx_power", "temperature", "voltage")

    with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        conn.execute(sa.text(
            "CREATE TABLE transceiver_records ("
            + ", ".join(f"{c} TEXT" for c in old_columns) + ")"
        ))
        migration.upgrade()
        migration.upgrade()  # 已升級過時不可失敗

        assert _columns(conn, "transceiver_records") == set(
            TransceiverRecord.__table__.columns.keys()
        )
        assert _columns(conn, "ai_parse_jobs") == set(AiParseJob.__table__.columns.keys())

        migration.downgrade()
        assert _columns(conn, "transceiver_records") == set(old_columns)
        assert "ai_parse_jobs" not in sa.inspect(conn).get_table_names()


def test_acceptance_migration_matches_the_models_and_is_repeatable() -> None:
    migration = _load(ACCEPTANCE_MIGRATION)
    assert migration.down_revision == "x9y0z1a2b3c4"
    engine = sa.create_engine("sqlite:///:memory:")

    with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        conn.execute(sa.text("CREATE TABLE devices (id INTEGER PRIMARY KEY, ip_address TEXT)"))
        conn.execute(sa.text("INSERT INTO devices (id, ip_address) VALUES (1, '10.0.0.1')"))
        migration.upgrade()
        migration.upgrade()  # 已升級過時不可失敗

        assert {"in_acceptance", "ignored_checks"} <= _columns(conn, "devices")
        # 既有的設備預設納入驗收
        assert conn.execute(sa.text("SELECT in_acceptance FROM devices")).scalar() == 1
        # 之後加的欄位（Port-Channel 成員數）在後面的 migration，一樣可以重複執行
        channels = _load(CHANNELS_MIGRATION)
        assert channels.down_revision == "a2b3c4d5e6f7"
        assert "channels" not in _columns(conn, "expected_links")
        channels.upgrade()
        channels.upgrade()
        assert "channels" in _columns(conn, "expected_links")
        channels.downgrade()
        channels.downgrade()
        assert "channels" not in _columns(conn, "expected_links")

        migration.downgrade()
        assert _columns(conn, "devices") == {"id", "ip_address"}
        assert "expected_links" not in sa.inspect(conn).get_table_names()


def test_gateway_migration_matches_the_models_and_is_repeatable() -> None:
    from app.db.models import ArpRecord

    migration = _load(GATEWAY_MIGRATION)
    assert migration.down_revision == "y0z1a2b3c4d5"
    engine = sa.create_engine("sqlite:///:memory:")

    with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        conn.execute(sa.text("CREATE TABLE collection_batches (id INTEGER PRIMARY KEY)"))
        conn.execute(sa.text("CREATE TABLE devices (id INTEGER PRIMARY KEY, ip_address TEXT)"))
        conn.execute(sa.text("INSERT INTO devices (id, ip_address) VALUES (1, '10.0.0.1')"))
        migration.upgrade()
        migration.upgrade()  # 已升級過時不可失敗

        # 既有的設備預設不是 Router
        assert conn.execute(sa.text("SELECT is_gateway FROM devices")).scalar() == 0
        assert _columns(conn, "arp_records") == set(ArpRecord.__table__.columns.keys())

        migration.downgrade()
        assert _columns(conn, "devices") == {"id", "ip_address"}
        assert "arp_records" not in sa.inspect(conn).get_table_names()


def test_drop_unused_tables_migration_is_repeatable_and_leaves_live_tables() -> None:
    from app.db.base import Base

    migration = _load(DROP_UNUSED_MIGRATION)
    assert migration.down_revision == "e6f7a8b9c0d1"
    # 還在用的資料表一張都不能被刪
    assert not set(migration.UNUSED_TABLES) & set(Base.metadata.tables)
    engine = sa.create_engine("sqlite:///:memory:")

    with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        conn.execute(sa.text("PRAGMA foreign_keys=ON"))
        conn.execute(sa.text("CREATE TABLE devices (id INTEGER PRIMARY KEY)"))
        conn.execute(sa.text("CREATE TABLE client_categories (id INTEGER PRIMARY KEY)"))
        conn.execute(sa.text(
            "CREATE TABLE client_category_members (id INTEGER PRIMARY KEY, "
            "category_id INTEGER REFERENCES client_categories(id))"
        ))
        conn.execute(sa.text("CREATE TABLE expected_links (id INTEGER PRIMARY KEY)"))
        conn.execute(sa.text("INSERT INTO client_categories (id) VALUES (1)"))
        conn.execute(sa.text("INSERT INTO client_category_members VALUES (1, 1)"))

        migration.upgrade()
        migration.upgrade()  # 已升級過、或有些表本來就不存在時不可失敗
        assert sa.inspect(conn).get_table_names() == ["devices"]

        migration.downgrade()
        assert sa.inspect(conn).get_table_names() == ["devices"]


def test_system_settings_migration_matches_the_model_and_is_repeatable() -> None:
    from app.db.models import SystemSetting

    migration = _load(SETTINGS_MIGRATION)
    assert migration.down_revision == "f7a8b9c0d1e2"
    engine = sa.create_engine("sqlite:///:memory:")

    with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        migration.upgrade()
        migration.upgrade()  # 已升級過時不可失敗
        assert _columns(conn, "system_settings") == set(SystemSetting.__table__.columns.keys())
        migration.downgrade()
        migration.downgrade()
        assert "system_settings" not in sa.inspect(conn).get_table_names()
