"""
Database ORM models.

All table/column definitions are aligned with the production MariaDB schema.
Tables marked "local only" exist in our codebase but not yet in production.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.enums import CaseStatus, ClientDetectionStatus, TenantGroup, UserRole
from app.db.base import Base


# ══════════════════════════════════════════════════════════════════
# 使用者
# ══════════════════════════════════════════════════════════════════


class User(Base):
    """使用者帳號。"""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(100), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    display_name: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    email: Mapped[str | None] = mapped_column(String(200), nullable=True)
    role: Mapped[UserRole] = mapped_column(
        Enum(UserRole),
        default=UserRole.GUEST,
    )
    maintenance_id: Mapped[str | None] = mapped_column(
        String(100), nullable=True, index=True,
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=False)
    last_login_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now(),
    )

    def __repr__(self) -> str:
        return f"<User {self.username} ({self.role})>"


# ══════════════════════════════════════════════════════════════════
# 專案管理
# ══════════════════════════════════════════════════════════════════


class MaintenanceConfig(Base):
    """
    專案設定。

    每一場都會自動撈取和 Ping，沒有暫停（is_active 一律是 True，欄位留著相容舊資料）。
    """

    __tablename__ = "maintenance_configs"

    id = Column(Integer, primary_key=True, index=True)
    maintenance_id = Column(String(100), unique=True, index=True, nullable=False)
    name = Column(String(200), nullable=True)
    start_date = Column(DateTime, nullable=True)
    end_date = Column(DateTime, nullable=True)
    anchor_time = Column(DateTime, nullable=True, index=True)
    is_active = Column(Boolean, default=False, nullable=False)
    config_data = Column(JSON, nullable=True)

    # 廠區：一次專案只有一個廠區，決定 Ping 服務要打哪一個廠區的網址。
    # 舊資料可能為 NULL，加入設備前必須先設定。
    tenant_group = Column(Enum(TenantGroup), nullable=True)

    # 累計活躍計時器（local only — 尚未同步至生產）
    active_seconds_accumulated = Column(Integer, default=0, nullable=False)
    last_activated_at = Column(DateTime, nullable=True)

    created_at = Column(DateTime, server_default=text('CURRENT_TIMESTAMP'))
    updated_at = Column(DateTime, server_default=text('CURRENT_TIMESTAMP'), onupdate=text('CURRENT_TIMESTAMP'))


# 設備廠商選項
DEVICE_VENDOR_OPTIONS = ["HPE", "Cisco-IOS", "Cisco-NXOS"]


class Device(Base):
    """專案設備 — 以 IP 為單位。

    使用者只需要提供 IP；hostname、廠牌、型號、序號都由系統探測後填入。
    同一個 IP 背後的實體設備可能被更換，每一台出現過的實體設備
    各有一筆 DeviceIdentity；這裡的 current_* 欄位是「現在這台」的快取，
    讓清單查詢不必 join。
    """

    __tablename__ = "devices"
    __table_args__ = (
        UniqueConstraint(
            "maintenance_id", "ip_address", name="uk_device_maintenance_ip",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    maintenance_id: Mapped[str] = mapped_column(String(100), index=True)
    ip_address: Mapped[str] = mapped_column(String(45))
    tenant_group: Mapped[TenantGroup] = mapped_column(
        Enum(TenantGroup), default=TenantGroup.F18,
    )
    description: Mapped[str | None] = mapped_column(String(500), nullable=True)

    # 使用者可選填的廠牌提示。只在 SNMP 不通、需要走 API 且 API 端點
    # 依廠牌區分時用來決定先試哪一種；探測成功後以探測結果為準。
    vendor_hint: Mapped[str | None] = mapped_column(String(50), nullable=True)

    # 已不使用：「已下線」已併入下面的 in_acceptance（不列入驗收）。
    # 欄位留著只是不去動資料表；舊資料由 migration 轉成 in_acceptance=False。
    is_retired: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("0"),
    )
    retired_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    # 是否列入設備驗收。False = 被換掉 / 下線的設備：照常 Ping、照常撈
    # （Ping 不通就撈不到，照實顯示），只是不算進設備驗收。
    in_acceptance: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=text("1"),
    )
    # 這台是 Client 的 Router：只有 Router 會被撈 ARP 表，用來把 MAC 配上 IP。
    is_gateway: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("0"),
    )
    # 已經不用了（每台都是兩條在用就夠）；欄位留著，舊資料庫不用再動一次。
    four_uplinks: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("0"),
    )
    # 使用者手動排除的驗收項目，例如 ["fan", "power"]
    ignored_checks: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # 介面錯誤「重新起算」時存下的基準：
    # {"identity_id": 3, "at": "2026-12-20T02:30:00", "by": "pm",
    #  "counters": {"Gi1/0/1": {"crc_errors": 12, "input_errors": 0, "output_errors": 0}}}
    # 設備換成另一台實體（identity 不同）後不再適用，改回用新設備第一次撈到的。
    error_baseline: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    # 使用者核對過的 UPLINK：按「通過」時把當時看到的內容存下來，之後撈到的
    # 不一樣就退回待確認。
    # {"links": [{"port_channel", "local", "peer", "remote"}], "by": "pm", "at": "...",
    #  "verdict": "pass" / "fail"}（沒有 verdict 的舊資料是通過）
    uplink_confirmed: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # 使用者確認過的上游對：同一對的設備存同一個值（那一對裡最小的設備 id）。
    upstream_group: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # UPLINK 畫面上的標記：{"tracked": true, "ai": {"key": "...", "text": "..."}}
    uplink_review: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    # ── 目前這台實體設備（DeviceIdentity.is_current 那筆的快取）──
    current_serial: Mapped[str | None] = mapped_column(
        String(100), nullable=True, index=True,
    )
    hostname: Mapped[str | None] = mapped_column(
        String(255), nullable=True, index=True,
    )
    vendor: Mapped[str | None] = mapped_column(String(50), nullable=True)
    model: Mapped[str | None] = mapped_column(String(255), nullable=True)

    # 最近一次成功取得身分的方式："snmp" 或 "api"
    identity_source: Mapped[str | None] = mapped_column(
        String(20), nullable=True,
    )
    last_identified_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True,
    )

    # ── 最近一次探索的結果 ──
    # is_reachable: None = 還沒 Ping 過，或 Ping 服務沒有回這個 IP 的結果
    is_reachable: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    last_ping_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True,
    )
    # probe_status: 見 app.services.discovery.ProbeStatus
    probe_status: Mapped[str] = mapped_column(
        String(20), default="pending", server_default="pending",
    )
    probe_error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    last_probed_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now(),
    )

    def __repr__(self) -> str:
        return (
            f"<Device {self.ip_address} "
            f"sn={self.current_serial} host={self.hostname}>"
        )


class DeviceIdentity(Base):
    """某個 IP 上出現過的一台實體設備。

    一個 Device 最多只有一筆 is_current = True。換機時舊的那筆改為
    is_current = False 但不刪除 — 它名下的採集資料要留著做換機前後對照。

    serial_number 為 NULL 表示「序號未知」（SNMP 與 API 都取不到）。
    一個 Device 至多一筆序號未知的紀錄；之後取得序號時會直接補上，
    不另建新紀錄。
    """

    __tablename__ = "device_identities"
    __table_args__ = (
        UniqueConstraint(
            "device_id", "serial_number", name="uk_identity_device_serial",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    device_id: Mapped[int] = mapped_column(
        ForeignKey("devices.id", ondelete="CASCADE"), index=True,
    )
    serial_number: Mapped[str | None] = mapped_column(
        String(100), nullable=True,
    )
    hostname: Mapped[str | None] = mapped_column(String(255), nullable=True)
    vendor: Mapped[str | None] = mapped_column(String(50), nullable=True)
    model: Mapped[str | None] = mapped_column(String(255), nullable=True)

    # 改名紀錄：序號相同但 hostname 變了時，保留改名前的名稱
    previous_hostname: Mapped[str | None] = mapped_column(
        String(255), nullable=True,
    )
    hostname_changed_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True,
    )

    is_current: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=text("1"),
    )
    first_seen_at: Mapped[datetime] = mapped_column(DateTime)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime)

    def __repr__(self) -> str:
        return (
            f"<DeviceIdentity device={self.device_id} "
            f"sn={self.serial_number} current={self.is_current}>"
        )


class CollectionRun(Base):
    """一次探索 / 撈取的執行紀錄。

    畫面的進度、「同一個專案同時只跑一個」的保護、事後追查都靠這一筆。
    """

    __tablename__ = "collection_runs"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    maintenance_id: Mapped[str] = mapped_column(String(100), index=True)
    # 觸發來源："manual" / "hourly"（定時自動，名稱沿用）/ "activation"
    trigger: Mapped[str] = mapped_column(String(20), default="manual")
    triggered_by: Mapped[str | None] = mapped_column(String(100), nullable=True)
    # "running" / "done" / "failed" / "interrupted"
    status: Mapped[str] = mapped_column(String(20), default="running", index=True)
    # 範圍：NULL = 只探索；"client" = 加撈 Client 相關項目；"full" = 全部項目
    scope: Mapped[str | None] = mapped_column(String(20), nullable=True)
    # 目前階段："ping" / "identify" / "collect" / "assemble" / "done"
    stage: Mapped[str] = mapped_column(String(20), default="ping")

    total_devices: Mapped[int] = mapped_column(Integer, default=0)
    processed_devices: Mapped[int] = mapped_column(Integer, default=0)
    # 各種結果的台數，例如 {"ok": 180, "unreachable": 15, "replaced": 2}
    summary: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    error: Mapped[str | None] = mapped_column(String(1000), nullable=True)

    started_at: Mapped[datetime] = mapped_column(DateTime)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


# ══════════════════════════════════════════════════════════════════
# 採集資料 (CollectionBatch + Typed Records)
# ══════════════════════════════════════════════════════════════════


class CollectionBatch(Base):
    """採集批次表。"""

    __tablename__ = "collection_batches"
    __table_args__ = (
        Index(
            "ix_collection_batches_lookup",
            "collection_type", "maintenance_id", "switch_hostname",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    collection_type: Mapped[str] = mapped_column(String(100), index=True)
    switch_hostname: Mapped[str] = mapped_column(String(255), index=True)
    maintenance_id: Mapped[str] = mapped_column(String(100), index=True)
    # 這批資料屬於哪一台設備（devices.id）與哪一台實體設備
    # （device_identities.id，即序號）。換機後舊機的批次仍留著，
    # 用 identity_id 查得到，供換機前後對照。
    # NULL = 不屬於任何交換機的資料（例如 Client Ping）。
    device_id: Mapped[int | None] = mapped_column(
        Integer, nullable=True, index=True,
    )
    identity_id: Mapped[int | None] = mapped_column(
        Integer, nullable=True, index=True,
    )
    raw_data: Mapped[str | None] = mapped_column(Text(16_777_215), nullable=True)  # MEDIUMTEXT
    item_count: Mapped[int] = mapped_column(Integer, default=0)
    collected_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), index=True,
    )

    def __repr__(self) -> str:
        return f"<CollectionBatch {self.collection_type}@{self.switch_hostname}>"


class LatestCollectionBatch(Base):
    """
    最新採集狀態指標（基準 + 變化點策略）。

    local only — 尚未同步至生產。
    """

    __tablename__ = "latest_collection_batches"
    __table_args__ = (
        UniqueConstraint(
            "maintenance_id", "collection_type", "switch_hostname",
            name="uk_latest_batch",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    maintenance_id: Mapped[str] = mapped_column(String(100), index=True)
    collection_type: Mapped[str] = mapped_column(String(100))
    switch_hostname: Mapped[str] = mapped_column(String(255))
    # 見 CollectionBatch。這張表只保留「目前這台」的資料：
    # 換機或改名時，舊的列會被刪掉重建。
    device_id: Mapped[int | None] = mapped_column(
        Integer, nullable=True, index=True,
    )
    identity_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    batch_id: Mapped[int] = mapped_column(
        ForeignKey("collection_batches.id", ondelete="CASCADE"),
        index=True,
    )
    data_hash: Mapped[str] = mapped_column(String(16))
    collected_at: Mapped[datetime] = mapped_column(DateTime)
    last_checked_at: Mapped[datetime] = mapped_column(DateTime)

    def __repr__(self) -> str:
        return (
            f"<LatestCollectionBatch {self.collection_type}"
            f"@{self.switch_hostname}>"
        )


# ── Typed Record Models ──────────────────────────────────────────


class TransceiverRecord(Base):
    """光模組診斷數據（對應 transceiver_records）。"""

    __tablename__ = "transceiver_records"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    batch_id: Mapped[int] = mapped_column(
        ForeignKey("collection_batches.id", ondelete="CASCADE"), index=True,
    )
    switch_hostname: Mapped[str] = mapped_column(String(255), index=True)
    maintenance_id: Mapped[str] = mapped_column(String(100), index=True)
    collected_at: Mapped[datetime] = mapped_column(DateTime, index=True)

    interface_name: Mapped[str] = mapped_column(String(100))
    tx_power: Mapped[float | None] = mapped_column(Float, nullable=True)
    rx_power: Mapped[float | None] = mapped_column(Float, nullable=True)
    temperature: Mapped[float | None] = mapped_column(Float, nullable=True)
    voltage: Mapped[float | None] = mapped_column(Float, nullable=True)

    # 模組自己的告警門檻與設備標示的告警（見 TransceiverData）
    temperature_low: Mapped[float | None] = mapped_column(Float, nullable=True)
    temperature_high: Mapped[float | None] = mapped_column(Float, nullable=True)
    voltage_low: Mapped[float | None] = mapped_column(Float, nullable=True)
    voltage_high: Mapped[float | None] = mapped_column(Float, nullable=True)
    tx_power_low: Mapped[float | None] = mapped_column(Float, nullable=True)
    tx_power_high: Mapped[float | None] = mapped_column(Float, nullable=True)
    rx_power_low: Mapped[float | None] = mapped_column(Float, nullable=True)
    rx_power_high: Mapped[float | None] = mapped_column(Float, nullable=True)
    device_alarm: Mapped[str | None] = mapped_column(String(255), nullable=True)

    def __repr__(self) -> str:
        return f"<TransceiverRecord {self.switch_hostname}:{self.interface_name}>"


class PortChannelRecord(Base):
    """Port-Channel / LAG 記錄（對應 port_channel_records）。"""

    __tablename__ = "port_channel_records"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    batch_id: Mapped[int] = mapped_column(
        ForeignKey("collection_batches.id", ondelete="CASCADE"), index=True,
    )
    switch_hostname: Mapped[str] = mapped_column(String(255), index=True)
    maintenance_id: Mapped[str] = mapped_column(String(100), index=True)
    collected_at: Mapped[datetime] = mapped_column(DateTime, index=True)

    interface_name: Mapped[str] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(50))
    members: Mapped[list | None] = mapped_column(JSON, nullable=True)
    member_status: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    def __repr__(self) -> str:
        return f"<PortChannelRecord {self.switch_hostname}:{self.interface_name}>"


class NeighborRecord(Base):
    """CDP/LLDP 鄰居記錄（對應 neighbor_records）。"""

    __tablename__ = "neighbor_records"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    batch_id: Mapped[int] = mapped_column(
        ForeignKey("collection_batches.id", ondelete="CASCADE"), index=True,
    )
    switch_hostname: Mapped[str] = mapped_column(String(255), index=True)
    maintenance_id: Mapped[str] = mapped_column(String(100), index=True)
    collected_at: Mapped[datetime] = mapped_column(DateTime, index=True)

    local_interface: Mapped[str] = mapped_column(String(100))
    remote_hostname: Mapped[str] = mapped_column(String(255))
    remote_interface: Mapped[str] = mapped_column(String(100))

    def __repr__(self) -> str:
        return f"<NeighborRecord {self.switch_hostname}:{self.local_interface}>"


class InterfaceErrorRecord(Base):
    """介面錯誤計數（對應 interface_error_records）。"""

    __tablename__ = "interface_error_records"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    batch_id: Mapped[int] = mapped_column(
        ForeignKey("collection_batches.id", ondelete="CASCADE"), index=True,
    )
    switch_hostname: Mapped[str] = mapped_column(String(255), index=True)
    maintenance_id: Mapped[str] = mapped_column(String(100), index=True)
    collected_at: Mapped[datetime] = mapped_column(DateTime, index=True)

    interface_name: Mapped[str] = mapped_column(String(100))
    crc_errors: Mapped[int] = mapped_column(Integer, default=0)
    input_errors: Mapped[int] = mapped_column(Integer, default=0)
    output_errors: Mapped[int] = mapped_column(Integer, default=0)
    collisions: Mapped[int] = mapped_column(Integer, default=0)
    giants: Mapped[int] = mapped_column(Integer, default=0)
    runts: Mapped[int] = mapped_column(Integer, default=0)

    def __repr__(self) -> str:
        return f"<InterfaceErrorRecord {self.switch_hostname}:{self.interface_name}>"


class StaticAclRecord(Base):
    """Static ACL 綁定（local only）。"""

    __tablename__ = "static_acl_records"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    batch_id: Mapped[int] = mapped_column(
        ForeignKey("collection_batches.id", ondelete="CASCADE"), index=True,
    )
    switch_hostname: Mapped[str] = mapped_column(String(255), index=True)
    maintenance_id: Mapped[str] = mapped_column(String(100), index=True)
    collected_at: Mapped[datetime] = mapped_column(DateTime, index=True)

    interface_name: Mapped[str] = mapped_column(String(100))
    acl_number: Mapped[str | None] = mapped_column(String(100), nullable=True)

    def __repr__(self) -> str:
        return f"<StaticAclRecord {self.switch_hostname}:{self.interface_name}>"


class DynamicAclRecord(Base):
    """Dynamic ACL 綁定（local only）。"""

    __tablename__ = "dynamic_acl_records"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    batch_id: Mapped[int] = mapped_column(
        ForeignKey("collection_batches.id", ondelete="CASCADE"), index=True,
    )
    switch_hostname: Mapped[str] = mapped_column(String(255), index=True)
    maintenance_id: Mapped[str] = mapped_column(String(100), index=True)
    collected_at: Mapped[datetime] = mapped_column(DateTime, index=True)

    interface_name: Mapped[str] = mapped_column(String(100))
    acl_number: Mapped[str | None] = mapped_column(String(100), nullable=True)
    mac_address: Mapped[str | None] = mapped_column(String(17), nullable=True)

    def __repr__(self) -> str:
        return f"<DynamicAclRecord {self.switch_hostname}:{self.interface_name}>"


class MacTableRecord(Base):
    """MAC 位址表（local only）。"""

    __tablename__ = "mac_table_records"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    batch_id: Mapped[int] = mapped_column(
        ForeignKey("collection_batches.id", ondelete="CASCADE"), index=True,
    )
    switch_hostname: Mapped[str] = mapped_column(String(255), index=True)
    maintenance_id: Mapped[str] = mapped_column(String(100), index=True)
    collected_at: Mapped[datetime] = mapped_column(DateTime, index=True)

    mac_address: Mapped[str] = mapped_column(String(17))
    interface_name: Mapped[str] = mapped_column(String(100))
    vlan_id: Mapped[int] = mapped_column(Integer)

    def __repr__(self) -> str:
        return f"<MacTableRecord {self.switch_hostname}:{self.mac_address}>"


class ArpRecord(Base):
    """Router 設備的 ARP 表：IP 對應的 MAC。"""

    __tablename__ = "arp_records"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    batch_id: Mapped[int] = mapped_column(
        ForeignKey("collection_batches.id", ondelete="CASCADE"), index=True,
    )
    switch_hostname: Mapped[str] = mapped_column(String(255), index=True)
    maintenance_id: Mapped[str] = mapped_column(String(100), index=True)
    collected_at: Mapped[datetime] = mapped_column(DateTime, index=True)

    ip_address: Mapped[str] = mapped_column(String(45))
    mac_address: Mapped[str] = mapped_column(String(17))
    interface_name: Mapped[str | None] = mapped_column(String(100), nullable=True)

    def __repr__(self) -> str:
        return f"<ArpRecord {self.switch_hostname}:{self.ip_address}>"


class FanRecord(Base):
    """風扇狀態。"""

    __tablename__ = "fan_records"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    batch_id: Mapped[int] = mapped_column(
        ForeignKey("collection_batches.id", ondelete="CASCADE"), index=True,
    )
    switch_hostname: Mapped[str] = mapped_column(String(255), index=True)
    maintenance_id: Mapped[str] = mapped_column(String(100), index=True)
    collected_at: Mapped[datetime] = mapped_column(DateTime, index=True)

    fan_id: Mapped[str] = mapped_column(String(50))
    status: Mapped[str] = mapped_column(String(50))

    def __repr__(self) -> str:
        return f"<FanRecord {self.switch_hostname}:{self.fan_id}>"


class PowerRecord(Base):
    """電源供應器狀態。"""

    __tablename__ = "power_records"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    batch_id: Mapped[int] = mapped_column(
        ForeignKey("collection_batches.id", ondelete="CASCADE"), index=True,
    )
    switch_hostname: Mapped[str] = mapped_column(String(255), index=True)
    maintenance_id: Mapped[str] = mapped_column(String(100), index=True)
    collected_at: Mapped[datetime] = mapped_column(DateTime, index=True)

    ps_id: Mapped[str] = mapped_column(String(50))
    status: Mapped[str] = mapped_column(String(50))

    def __repr__(self) -> str:
        return f"<PowerRecord {self.switch_hostname}:{self.ps_id}>"


class VersionRecord(Base):
    """韌體版本。"""

    __tablename__ = "version_records"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    batch_id: Mapped[int] = mapped_column(
        ForeignKey("collection_batches.id", ondelete="CASCADE"), index=True,
    )
    switch_hostname: Mapped[str] = mapped_column(String(255), index=True)
    maintenance_id: Mapped[str] = mapped_column(String(100), index=True)
    collected_at: Mapped[datetime] = mapped_column(DateTime, index=True)

    packages: Mapped[list | None] = mapped_column(JSON, nullable=True)

    def __repr__(self) -> str:
        return f"<VersionRecord {self.switch_hostname}:{self.packages}>"


class PingRecord(Base):
    """Ping 可達性記錄。"""

    __tablename__ = "ping_records"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    batch_id: Mapped[int] = mapped_column(
        ForeignKey("collection_batches.id", ondelete="CASCADE"), index=True,
    )
    switch_hostname: Mapped[str] = mapped_column(String(255), index=True)
    maintenance_id: Mapped[str] = mapped_column(String(100), index=True)
    collected_at: Mapped[datetime] = mapped_column(DateTime, index=True)

    target: Mapped[str] = mapped_column(String(255))
    is_reachable: Mapped[bool] = mapped_column(Boolean)

    def __repr__(self) -> str:
        return f"<PingRecord {self.switch_hostname}:{self.target}>"


class InterfaceStatusRecord(Base):
    """介面狀態記錄（速率/雙工/連線狀態）。"""

    __tablename__ = "interface_status_records"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    batch_id: Mapped[int] = mapped_column(
        ForeignKey("collection_batches.id", ondelete="CASCADE"), index=True,
    )
    switch_hostname: Mapped[str] = mapped_column(String(255), index=True)
    maintenance_id: Mapped[str] = mapped_column(String(100), index=True)
    collected_at: Mapped[datetime] = mapped_column(DateTime, index=True)

    interface_name: Mapped[str] = mapped_column(String(100))
    link_status: Mapped[str] = mapped_column(String(20))
    speed: Mapped[str | None] = mapped_column(String(20), nullable=True)
    duplex: Mapped[str | None] = mapped_column(String(20), nullable=True)

    def __repr__(self) -> str:
        return f"<InterfaceStatusRecord {self.switch_hostname}:{self.interface_name}>"


# ══════════════════════════════════════════════════════════════════
# 期望值（Expectations）
# ══════════════════════════════════════════════════════════════════


class VersionStandard(Base):
    """標準版本 — 每個型號一條，用白話寫（例如 "R6728P06"）。

    不必逐台填寫：撈回來的版本是否符合標準，
    由 AI 判定（完全吻合才算符合），見 app/services/version_check.py。
    model 為 "*" 表示沒有專屬標準的型號都用這條。
    """

    __tablename__ = "version_standards"
    __table_args__ = (
        UniqueConstraint("maintenance_id", "model", name="uk_version_standard"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    maintenance_id: Mapped[str] = mapped_column(String(100), index=True)
    model: Mapped[str] = mapped_column(String(255))
    standard: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now(),
    )


class Judgement(Base):
    """一個「這題的答案」— AI 判定的快取，以及人工覆寫。

    同一題（kind + input_hash）只問 AI 一次。
    maintenance_id = "" 是 AI 的答案（所有專案共用）；
    有值的是那個專案的人工覆寫，優先於 AI。
    """

    __tablename__ = "judgements"
    __table_args__ = (
        UniqueConstraint(
            "maintenance_id", "kind", "input_hash", name="uk_judgement",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    maintenance_id: Mapped[str] = mapped_column(String(100), default="", index=True)
    kind: Mapped[str] = mapped_column(String(50))
    input_hash: Mapped[str] = mapped_column(String(64), index=True)
    input: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    verdict: Mapped[str] = mapped_column(String(20))
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    source: Mapped[str] = mapped_column(String(20))  # ai / human
    model: Mapped[str | None] = mapped_column(String(100), nullable=True)
    decided_by: Mapped[str | None] = mapped_column(String(100), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now(),
    )


class AiParseJob(Base):
    """一份一般解析器讀不出來、交給 AI 解析的設備輸出。

    撈取時只排入佇列（不拖慢撈取），背景工作解析後把結果存到該設備名下。
    已完成的工作同時是快取：同樣的輸出不會再問第二次。
    """

    __tablename__ = "ai_parse_jobs"
    __table_args__ = (
        Index("ix_ai_parse_jobs_lookup", "api_name", "vendor", "raw_hash"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    maintenance_id: Mapped[str] = mapped_column(String(100), index=True)
    device_id: Mapped[int] = mapped_column(Integer)
    identity_id: Mapped[int] = mapped_column(Integer)
    storage_name: Mapped[str] = mapped_column(String(255))
    api_name: Mapped[str] = mapped_column(String(100))
    vendor: Mapped[str] = mapped_column(String(50))
    raw_hash: Mapped[str] = mapped_column(String(64))
    raw: Mapped[str] = mapped_column(Text(16_777_215))
    # empty = 解析器沒解出任何資料；error = 解析器出錯
    reason: Mapped[str] = mapped_column(String(20))
    # pending / done / failed / stale（等到的時候已經有更新的資料）
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    result: Mapped[list | None] = mapped_column(JSON, nullable=True)
    item_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 結果存成了哪一個批次（畫面用它標示「這份資料是 AI 解析的」）
    saved_batch_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    model: Mapped[str | None] = mapped_column(String(100), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


# ══════════════════════════════════════════════════════════════════
# 錯誤追蹤 + 審計日誌
# ══════════════════════════════════════════════════════════════════


class CollectionError(Base):
    """採集錯誤記錄（current-state 表）。"""

    __tablename__ = "collection_errors"
    __table_args__ = (
        UniqueConstraint(
            "maintenance_id", "collection_type", "switch_hostname",
            name="uk_collection_error",
        ),
    )

    id = Column(Integer, primary_key=True)
    maintenance_id = Column(String(100), index=True, nullable=False)
    collection_type = Column(String(100), nullable=False)
    switch_hostname = Column(String(255), nullable=False)
    device_id = Column(Integer, nullable=True, index=True)
    error_message = Column(Text, nullable=False)
    occurred_at = Column(DateTime, server_default=text('CURRENT_TIMESTAMP'))

    def __repr__(self) -> str:
        return f"<CollectionError {self.collection_type}@{self.switch_hostname}>"


class SystemLog(Base):
    """系統日誌（audit log）。"""

    __tablename__ = "system_logs"

    id = Column(Integer, primary_key=True)
    level = Column(String(20), index=True, nullable=False)
    source = Column(String(50), index=True, nullable=False)
    module = Column(String(200), nullable=True)
    summary = Column(String(500), nullable=False)
    detail = Column(Text, nullable=True)
    user_id = Column(Integer, nullable=True)
    username = Column(String(100), nullable=True)
    maintenance_id = Column(String(100), nullable=True, index=True)
    request_path = Column(String(500), nullable=True)
    request_method = Column(String(10), nullable=True)
    status_code = Column(Integer, nullable=True)
    ip_address = Column(String(45), nullable=True)
    created_at = Column(DateTime, server_default=text('CURRENT_TIMESTAMP'), index=True)

    def __repr__(self) -> str:
        return f"<SystemLog [{self.level}] {self.source}: {self.summary[:30]}>"


# ══════════════════════════════════════════════════════════════════
# 閾值設定
# ══════════════════════════════════════════════════════════════════


class SystemSetting(Base):
    """整個系統共用、可以在介面上改的設定。一個主題一列，內容是 JSON。"""

    __tablename__ = "system_settings"

    name: Mapped[str] = mapped_column(String(50), primary_key=True)
    value: Mapped[dict] = mapped_column(JSON, nullable=False)
    updated_by: Mapped[str | None] = mapped_column(String(100), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now(),
    )


class ThresholdConfig(Base):
    """Per-maintenance 閾值覆寫。"""

    __tablename__ = "threshold_config"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    maintenance_id: Mapped[str] = mapped_column(
        String(100), unique=True, nullable=False, index=True,
    )

    transceiver_tx_power_min: Mapped[float | None] = mapped_column(Float, nullable=True)
    transceiver_tx_power_max: Mapped[float | None] = mapped_column(Float, nullable=True)
    transceiver_rx_power_min: Mapped[float | None] = mapped_column(Float, nullable=True)
    transceiver_rx_power_max: Mapped[float | None] = mapped_column(Float, nullable=True)
    transceiver_temperature_min: Mapped[float | None] = mapped_column(Float, nullable=True)
    transceiver_temperature_max: Mapped[float | None] = mapped_column(Float, nullable=True)
    transceiver_voltage_min: Mapped[float | None] = mapped_column(Float, nullable=True)
    transceiver_voltage_max: Mapped[float | None] = mapped_column(Float, nullable=True)


    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now(),
    )

    def __repr__(self) -> str:
        return f"<ThresholdConfig {self.maintenance_id}>"


# ══════════════════════════════════════════════════════════════════
# 業務模型
# ══════════════════════════════════════════════════════════════════


class AcceptanceHistory(Base):
    """每隔一段時間記下當時的驗收統計，總覽的趨勢圖用。"""

    __tablename__ = "acceptance_history"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    maintenance_id: Mapped[str] = mapped_column(String(100), index=True)
    recorded_at: Mapped[datetime] = mapped_column(DateTime, index=True)  # UTC
    client_total: Mapped[int] = mapped_column(Integer, default=0)
    client_pass: Mapped[int] = mapped_column(Integer, default=0)
    client_fail: Mapped[int] = mapped_column(Integer, default=0)
    client_pending: Mapped[int] = mapped_column(Integer, default=0)
    device_total: Mapped[int] = mapped_column(Integer, default=0)
    device_pass: Mapped[int] = mapped_column(Integer, default=0)
    device_fail: Mapped[int] = mapped_column(Integer, default=0)
    device_pending: Mapped[int] = mapped_column(Integer, default=0)


class Checkpoint(Base):
    """專案檢查點。"""

    __tablename__ = "checkpoints"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    maintenance_id: Mapped[str] = mapped_column(String(100), index=True)
    name: Mapped[str] = mapped_column(String(200))
    checkpoint_time: Mapped[datetime] = mapped_column(DateTime, index=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    summary_data: Mapped[str | None] = mapped_column(JSON, nullable=True)
    created_by: Mapped[str | None] = mapped_column(String(100), nullable=True)
    created_at: Mapped[datetime | None] = mapped_column(
        DateTime, server_default=func.now(),
    )


class ClientRecord(Base):
    """客戶記錄。"""

    __tablename__ = "client_records"
    __table_args__ = (
        Index("ix_cr_mid_mac_ts", "maintenance_id", "mac_address", "collected_at"),
        Index("ix_cr_mid_cid_ts", "maintenance_id", "client_id", "collected_at"),
        # 「某一次快照的全部客戶端」和清理舊資料都是用這兩欄找
        Index("ix_cr_mid_ts", "maintenance_id", "collected_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    maintenance_id: Mapped[str | None] = mapped_column(
        String(50), nullable=True, index=True,
    )
    collected_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, server_default=func.now(),
    )
    client_id: Mapped[int | None] = mapped_column(
        ForeignKey("maintenance_mac_list.id", ondelete="SET NULL"),
        nullable=True, index=True,
    )
    mac_address: Mapped[str | None] = mapped_column(String(17), nullable=True, index=True)
    ip_address: Mapped[str | None] = mapped_column(String(15), nullable=True, index=True)
    switch_hostname: Mapped[str | None] = mapped_column(
        String(100), nullable=True, index=True,
    )
    interface_name: Mapped[str | None] = mapped_column(String(50), nullable=True)
    vlan_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    speed: Mapped[str | None] = mapped_column(String(20), nullable=True)
    duplex: Mapped[str | None] = mapped_column(String(20), nullable=True)
    link_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    ping_reachable: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    acl_rules_applied: Mapped[str | None] = mapped_column(JSON, nullable=True)
    raw_data: Mapped[str | None] = mapped_column(Text, nullable=True)
    parsed_data: Mapped[str | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime | None] = mapped_column(
        DateTime, server_default=func.now(),
    )


class LatestClientRecord(Base):
    """
    Per-client 變化偵測指標（基準 + 變化點策略）。

    與 LatestCollectionBatch 相同模式，但以 (maintenance_id, client_id) 為 key。
    每次 ClientCollectionService 組裝 ClientRecord 時，比對 data_hash：
    - hash 相同 → 只更新 last_checked_at，不寫新 ClientRecord
    - hash 不同 → 寫新 ClientRecord，更新 data_hash
    """

    __tablename__ = "latest_client_records"
    __table_args__ = (
        UniqueConstraint(
            "maintenance_id", "client_id",
            name="uk_latest_client_record",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    maintenance_id: Mapped[str] = mapped_column(String(100), index=True)
    client_id: Mapped[int] = mapped_column(
        ForeignKey("maintenance_mac_list.id", ondelete="CASCADE"),
        index=True,
    )
    mac_address: Mapped[str] = mapped_column(String(17))
    data_hash: Mapped[str] = mapped_column(String(16))
    collected_at: Mapped[datetime] = mapped_column(DateTime)
    last_checked_at: Mapped[datetime] = mapped_column(DateTime)

    def __repr__(self) -> str:
        return f"<LatestClientRecord {self.maintenance_id}:{self.client_id}>"


class ContactCategory(Base):
    """通訊錄分類。"""

    __tablename__ = "contact_categories"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    maintenance_id: Mapped[str] = mapped_column(String(100), index=True)
    parent_id: Mapped[int | None] = mapped_column(
        ForeignKey("contact_categories.id"), nullable=True, index=True,
    )
    name: Mapped[str] = mapped_column(String(100))
    description: Mapped[str | None] = mapped_column(String(500), nullable=True)
    color: Mapped[str | None] = mapped_column(String(20), nullable=True)
    icon: Mapped[str | None] = mapped_column(String(10), nullable=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now(),
    )


class Contact(Base):
    """通訊錄聯絡人。"""

    __tablename__ = "contacts"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    maintenance_id: Mapped[str] = mapped_column(String(100), index=True)
    category_id: Mapped[int | None] = mapped_column(
        ForeignKey("contact_categories.id"), nullable=True, index=True,
    )
    name: Mapped[str] = mapped_column(String(100))
    title: Mapped[str | None] = mapped_column(String(115), nullable=True)
    department: Mapped[str | None] = mapped_column(String(100), nullable=True)
    company: Mapped[str | None] = mapped_column(String(100), nullable=True)
    phone: Mapped[str | None] = mapped_column(String(50), nullable=True)
    mobile: Mapped[str | None] = mapped_column(String(50), nullable=True)
    extension: Mapped[str | None] = mapped_column(String(20), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now(),
    )


class MaintenanceMacList(Base):
    """專案 MAC 清單。"""

    __tablename__ = "maintenance_mac_list"
    __table_args__ = (
        Index("ix_mml_mid_mac", "maintenance_id", "mac_address"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    maintenance_id: Mapped[str] = mapped_column(String(50), index=True)
    mac_address: Mapped[str] = mapped_column(String(17))
    ip_address: Mapped[str] = mapped_column(String(45))
    tenant_group: Mapped[TenantGroup] = mapped_column(Enum(TenantGroup))
    detection_status: Mapped[ClientDetectionStatus] = mapped_column(
        Enum(ClientDetectionStatus),
    )
    description: Mapped[str | None] = mapped_column(String(255), nullable=True)
    default_assignee: Mapped[str | None] = mapped_column(
        String(100), nullable=True,
    )
    created_at: Mapped[datetime | None] = mapped_column(
        DateTime, server_default=func.now(),
    )


class Case(Base):
    """案件（每個 Client 一個案件）。"""

    __tablename__ = "cases"
    __table_args__ = (
        UniqueConstraint(
            "maintenance_id", "client_id",
            name="uk_case_maintenance_client",
        ),
        Index("ix_cases_mid_status_ping", "maintenance_id", "status", "last_ping_reachable"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    maintenance_id: Mapped[str] = mapped_column(String(100), index=True)
    client_id: Mapped[int] = mapped_column(
        ForeignKey("maintenance_mac_list.id", ondelete="CASCADE"),
        index=True,
    )
    mac_address: Mapped[str] = mapped_column(String(17), index=True)

    # 狀態與指派
    status: Mapped[CaseStatus] = mapped_column(
        Enum(CaseStatus), default=CaseStatus.ASSIGNED,
    )
    assignee: Mapped[str | None] = mapped_column(String(100), nullable=True)
    status_before_ignore: Mapped[str | None] = mapped_column(String(20), nullable=True)

    # 案件摘要
    summary: Mapped[str | None] = mapped_column(String(500), nullable=True)

    # 快取最新 ping 狀態（由 client collection 更新，用於快速排序）
    last_ping_reachable: Mapped[bool | None] = mapped_column(
        Boolean, nullable=True,
    )

    # 這個 Client 第一次的 Ping 結果：驗收的基準，記下來就不再變。
    # 第一次就不通的 Client 之後不通不算不通過（不是這次維修造成的）。
    first_ping_reachable: Mapped[bool | None] = mapped_column(
        Boolean, nullable=True,
    )

    # 各指標第一次看到的值（驗收的基準）：{指標: {"value": …, "vlans": […]}}。
    # 記下來就不再變 — 舊快照會被清掉，不能每次都從剩下的快照重找。
    baseline: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)

    # Ping 可達起始時間（用於 anti-flapping：持續可達 10 分鐘才自動結案）
    ping_reachable_since: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True,
    )

    # 預先計算的屬性變化旗標 {"speed": true, "duplex": false, ...}
    change_flags: Mapped[dict[str, Any] | None] = mapped_column(
        JSON, nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now(),
    )


class GuestName(Base):
    """訪客取的名字：一個名字同時只給一個人用，備註和關注才知道是誰。"""

    __tablename__ = "guest_names"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    # 比對用的（去掉前後空白、不分大小寫）；唯一
    name_key: Mapped[str] = mapped_column(String(100), unique=True)
    name: Mapped[str] = mapped_column(String(100))
    # 發給這個人的憑證編號：同一個人回來才認得
    holder: Mapped[str] = mapped_column(String(32))
    last_seen: Mapped[datetime] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(),
    )


class CaseWatch(Base):
    """誰正在關注這個客戶端（自己認領，不用別人指派）。"""

    __tablename__ = "case_watches"
    __table_args__ = (
        UniqueConstraint("case_id", "watcher_key", name="uk_case_watch"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    case_id: Mapped[int] = mapped_column(
        ForeignKey("cases.id", ondelete="CASCADE"), index=True,
    )
    # 有帳號的是 u:<id>，訪客是 g:<名字>
    watcher_key: Mapped[str] = mapped_column(String(120))
    watcher_name: Mapped[str] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(),
    )


class CaseNote(Base):
    """案件筆記（歷史保留，不覆寫）。"""

    __tablename__ = "case_notes"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    case_id: Mapped[int] = mapped_column(
        ForeignKey("cases.id", ondelete="CASCADE"), index=True,
    )
    author: Mapped[str] = mapped_column(String(100))
    # 寫的人；舊備註沒有（那些仍用顯示名稱判斷是不是本人）
    author_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    content: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(),
    )


# ══════════════════════════════════════════════════════════════════
# 交換機管理
# ══════════════════════════════════════════════════════════════════


class Switch(Base):
    """交換機設備資訊。"""

    __tablename__ = "switches"

    id = Column(Integer, primary_key=True)
    hostname = Column(String(255), unique=True, nullable=False, index=True)
    ip_address = Column(String(45), unique=True, nullable=False)
    vendor = Column(String(100), nullable=False)
    platform = Column(String(100), nullable=False)
    site = Column(String(200), nullable=True)
    model = Column(String(200), nullable=True)
    location = Column(String(500), nullable=True)
    description = Column(Text, nullable=True)
    is_active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime, server_default=text('CURRENT_TIMESTAMP'))
    updated_at = Column(DateTime, server_default=text('CURRENT_TIMESTAMP'), onupdate=func.now())
