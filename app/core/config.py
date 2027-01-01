"""
Application configuration using pydantic-settings.

All settings are loaded from environment variables or .env file.

Nested config（如 FetcherSourceConfig）使用 ``__`` 分隔符：
    FETCHER_SOURCE__FAPI__BASE_URL=http://...
    FETCHER_SOURCE__FAPI__TIMEOUT=30
"""
from __future__ import annotations

from functools import lru_cache
from urllib.parse import quote
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class SourceConfig(BaseModel):
    """Connection config for an external API source."""

    base_url: str = ""
    timeout: int = 30
    token: str = ""  # FAPI: Bearer token; DAPI: 留空


class FetcherSourceConfig(BaseModel):
    """All external API source configs (FAPI / DAPI)."""

    fapi: SourceConfig = SourceConfig()
    dapi: SourceConfig = SourceConfig()


class SshConfig(BaseModel):
    """直接 SSH 到交換器下指令（取代設備 API）。

    .env 範例::

        SSH__ENABLED=true
        SSH__USERNAME=...
        SSH__PASSWORD=...
        SSH__MAX_SESSIONS=20        # 全部設備加起來同時最多開幾條連線
    """

    # 版本、ACL、光模組一律由系統自己登入設備撈。關掉只給測試用（改走模擬的 HTTP 來源）
    enabled: bool = True
    username: str = ""
    password: str = ""
    # Cisco 登入後停在 > 的帳號，進特權模式用的密碼（大多數唯讀帳號不需要）
    enable_password: str = ""
    # 設備只收問答式（keyboard-interactive）驗證、而且先試密碼會被它斷線時才開
    keyboard_interactive: bool = False
    port: int = 22
    # 用什麼登入設備：ssh、telnet，或 auto（先試 SSH，連不上再用 Telnet，並記住這台走 Telnet）。
    # Telnet 的帳號密碼在網路上是明碼，只在設備沒開 SSH 時用
    protocol: Literal["ssh", "telnet", "auto"] = "ssh"
    telnet_port: int = 23
    # 連線＋登入最多等幾秒；一個指令最多等幾秒
    connect_timeout: float = 30.0
    command_timeout: float = 120.0
    # 全部設備加起來同時最多幾條連線（一台設備永遠只有一條）
    max_sessions: int = 50
    # 連線閒置幾秒就登出：同一輪的幾個項目共用一條，用完不留 session 在設備上
    idle_seconds: float = 3.0
    # 連不上、逾時的設備先休息幾秒再問
    rest_seconds: float = 60.0
    # 預設關（0）：哪一台登不進去就跳過那一台，其他照撈。
    # 帳號會因為登入失敗被鎖的環境才開：連續幾台登入被拒就整個暫停，暫停幾秒
    auth_failure_limit: int = 0
    auth_cooldown_seconds: int = 300


class NmsPingConfig(BaseModel):
    """NMS Ping per-tenant config.

    每個 tenant_group 有自己的 base_url，endpoint 相同。
    .env 範例::

        NMSPING__TIMEOUT=60
        NMSPING__ENDPOINT=/api/v1/ping
        NMSPING__TOKEN=your-nmsping-token
        NMSPING__BASE_URLS__F18=http://nmsping-f18:8001
        NMSPING__BASE_URLS__F6=http://nmsping-f6:8001
        NMSPING__CHUNK_SIZE=20            # 一次請求送幾個 IP
        NMSPING__CHUNK_CONCURRENCY=8      # 同時最多送幾個請求
    """

    timeout: int = 60
    chunk_size: int = 20
    chunk_concurrency: int = 8
    endpoint: str = "/api/v1/ping"
    token: str = ""  # NMSPING token（所有 tenant 共用）
    base_urls: dict[str, str] = {}  # TenantGroup value → base_url


class NmsMacArpConfig(BaseModel):
    """NMS MacARP API config.

    用於從 NMS 批次查詢設備的 client MAC/IP 清單。
    .env 範例::

        NMS_MACARP__BASE_URL=http://<nms-inventory-host>
        NMS_MACARP__TOKEN=<your-nms-macarp-bearer-token>
        NMS_MACARP__TIMEOUT=60
        NMS_MACARP__BATCH_SIZE=100
    """

    base_url: str = ""
    token: str = ""
    timeout: int = 60
    batch_size: int = 100  # API 每次最多查詢設備數



class FetcherEndpointConfig(BaseModel):
    """Per-fetcher endpoint templates.

    屬性名必須與 scheduler.yaml 的 fetcher key 完全一致（get_* 命名）。
    ConfiguredFetcher 透過 getattr(settings.fetcher_endpoint, fetch_type) 查找。

    FAPI endpoint: str 型別，所有廠牌共用，支援 {switch_ip} 佔位符。
    DAPI endpoint: str | dict[str, str] 型別：
      - dict 模式（production）: key 為 device_type ("hpe"/"ios"/"nxos")
        .env 用 __HPE/__IOS/__NXOS 後綴設定：
          FETCHER_ENDPOINT__GET_FAN__HPE=/api/v1/hpe/environment/display_fan
      - str 模式（mock）: 單一模板，所有 device_type 共用
        .env 直接設定：FETCHER_ENDPOINT__GET_FAN=/api/get_fan

    佔位符會從 FetchContext 帶入路徑。
    模板含 '?' → 顯式 query params（如 ?hosts={switch_ip}）；
    模板不含 '?' → 未消耗變數自動附加為 query params（Mock 相容）。
    """

    # FAPI (5) — 所有廠牌共用，IP 在 path 中
    get_gbic_details: str = "/switch/network/get_gbic_details/{switch_ip}"
    get_channel_group: str = "/switch/network/get_channel_group/{switch_ip}"
    get_error_count: str = "/switch/network/get_interface_error_count/{switch_ip}"
    get_static_acl: str = "/switch/network/get_static_acl/{switch_ip}"
    get_dynamic_acl: str = "/switch/network/get_dynamic_acl/{switch_ip}"
    # ARP 表：只對 Router 設備撈（SNMP 撈不到時才走這裡）
    get_arp_table: str = "/switch/network/get_arp_table/{switch_ip}"
    # DAPI (7) — per-device-type，IP 透過 ?hosts={switch_ip} 顯式帶入
    get_mac_table: str | dict[str, str] = {
        "hpe": "/api/v1/hpe/macaddress/display_macaddress?hosts={switch_ip}",
        "ios": "/api/v1/ios/macaddress/show_mac_address_table?hosts={switch_ip}",
        "nxos": "/api/v1/nxos/macaddress/show_mac_address_table?hosts={switch_ip}",
    }
    get_fan: str | dict[str, str] = {
        "hpe": "/api/v1/hpe/environment/display_fan?hosts={switch_ip}",
        "ios": "/api/v1/ios/environment/show_env_fan?hosts={switch_ip}",
        "nxos": "/api/v1/nxos/environment/show_environment_fan?hosts={switch_ip}",
    }
    get_power: str | dict[str, str] = {
        "hpe": "/api/v1/hpe/environment/display_power?hosts={switch_ip}",
        "ios": "/api/v1/ios/environment/show_env_power?hosts={switch_ip}",
        "nxos": "/api/v1/nxos/environment/show_environment_power?hosts={switch_ip}",
    }
    get_version: str = "/switch/network/get_install_active/{switch_ip}"
    get_interface_status: str | dict[str, str] = {
        "hpe": "/api/v1/hpe/interface/display_interface_brief?hosts={switch_ip}",
        "ios": "/api/v1/ios/interface/show_interface_status?hosts={switch_ip}",
        "nxos": "/api/v1/nxos/interface/show_interface_status?hosts={switch_ip}",
    }
    get_uplink_lldp: str | dict[str, str] = {
        "hpe": "/api/v1/hpe/neighbor/display_lldp_neighbor-information_list?hosts={switch_ip}",
        "ios": "/api/v1/ios/neighbor/show_lldp_neighbors?hosts={switch_ip}",
        "nxos": "/api/v1/nxos/neighbor/show_lldp_neighbors?hosts={switch_ip}",
    }
    get_uplink_cdp: str | dict[str, str] = {
        "ios": "/api/v1/ios/neighbor/show_cdp_neighbors?hosts={switch_ip}",
        "nxos": "/api/v1/nxos/neighbor/show_cdp_neighbors?hosts={switch_ip}",
    }
    # 設備身分（序號 / hostname / 型號）— SNMP 取不到身分時的 API 後備。
    # 預設為空 = 未設定：此時 API 後備取不到序號，設備會標示為「序號未知」。
    # str: 單一端點，所有廠牌共用；dict: 每個 device_type 各自的端點，
    # 廠牌未知時會依序嘗試。
    get_device_identity: str | dict[str, str] = ""


class AiConfig(BaseModel):
    """AI 服務（OpenAI 相容的 chat completions 介面）。

    只要設定 base_url 就會啟用；沒設定時所有 AI 功能自動退回規則判定。

    環境變數:
        AI__BASE_URL=http://<ai-host>/v1      # 也可以直接給到 /chat/completions
        AI__API_KEY=                          # 不需要金鑰就留空
        AI__MODEL=<model-name>
        AI__VERIFY_TLS=true                   # 要檢查 https 憑證時才設（預設不檢查，內部服務多半是自簽）
    """

    base_url: str = ""
    api_key: str = ""
    model: str = "default"
    timeout: float = 60.0
    verify_tls: bool = False
    # 節流：同時最多幾個請求、兩個請求之間至少隔多久
    max_concurrency: int = 2
    min_interval_seconds: float = 1.0
    # 回覆不是合格 JSON 時再問幾次
    max_retries: int = 1
    # 失敗後多久內不再問同一題（避免每次重新整理畫面都打一次）
    failure_cooldown_seconds: float = 300.0
    # 版本判定一次請求最多問幾題（不同的「型號＋標準＋回報版本」才算一題）
    version_batch_size: int = 20
    # 一般解析器有讀出資料，也再請 AI 核對一次的項目：各型號的輸出格式不一樣，
    # 解析器可能「讀得出來但讀錯」。兩邊不一樣時以 AI 為準。
    # 環境變數：AI__VERIFY_ITEMS='["get_gbic_details","get_dynamic_acl"]'
    verify_items: list[str] = ["get_gbic_details"]
    # AI 備援解析：超過這個長度的設備輸出不送（避免超出模型的上下文）
    max_input_chars: int = 60000
    # AI 備援解析：同一種輸出打包成一次請求，最多幾份、合計最多幾個字
    parse_batch_size: int = 8
    parse_batch_chars: int = 24000

    @property
    def enabled(self) -> bool:
        return bool(self.base_url.strip())


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        env_nested_delimiter="__",
    )

    # Database
    db_host: str = Field(default="localhost", description="DB host")
    db_port: int = Field(default=3306, description="DB port")
    db_name: str = Field(
        default="netmon",
        description="DB name",
    )
    db_user: str = Field(default="admin", description="DB user")
    db_password: str = Field(default="admin", description="DB password")
    db_pool_size: int = Field(
        default=10,
        description="SQLAlchemy connection pool size (base connections kept open).",
    )
    db_max_overflow: int = Field(
        default=20,
        description="SQLAlchemy max overflow connections beyond pool_size.",
    )

    # Fetcher Sources (per-source connection config)
    fetcher_source: FetcherSourceConfig = FetcherSourceConfig()

    # Fetcher Endpoints (per-fetcher endpoint templates)
    fetcher_endpoint: FetcherEndpointConfig = FetcherEndpointConfig()

    # 直接 SSH 到交換器（取代設備 API）
    ssh: SshConfig = SshConfig()

    # NMS Ping (per-tenant base_url + 統一 endpoint)
    nmsping: NmsPingConfig = NmsPingConfig()

    # NMS MacARP (批次查詢設備 client 清單)
    nms_macarp: NmsMacArpConfig = NmsMacArpConfig()

    # AI 服務（OpenAI 相容）
    ai: AiConfig = AiConfig()


    # 管理員還在用出廠密碼時，登入後是否強制先改密碼
    force_default_password_change: bool = Field(
        default=True,
        description="Force the root account to change the factory password after login.",
    )

    # Scheduling
    min_round_gap: int = Field(
        default=10,
        description="Minimum seconds between collection rounds. "
        "After a round finishes, wait at least this long before starting the next. "
        "Keeps the loop from hammering devices when rounds are very fast (few devices).",
    )
    collection_interval_seconds: int = Field(
        default=120,
        description="Default data collection interval in seconds (fallback if scheduler.yaml omits interval).",
    )
    checkpoint_interval_minutes: int = Field(
        default=60,
        description="Checkpoint snapshot interval in minutes.",
    )
    frontend_polling_interval_seconds: int = Field(
        default=60,
        description="Frontend polling interval in seconds.",
    )
    max_collection_days: int = Field(
        default=7,
        description="Days to keep collected batches that are neither the latest nor a baseline.",
    )
    log_retention_days_operations: int = Field(
        default=180, ge=1,
        description="Days to keep the record of who did what.",
    )
    log_retention_days_system: int = Field(
        default=14, ge=1,
        description="Days to keep system errors and warnings.",
    )

    # JWT / Auth
    jwt_secret: str = Field(
        default="CHANGE-THIS-IN-PRODUCTION",
        description="JWT signing secret key (use strong random string in production)",
    )
    app_env: str = Field(
        default="development",
        description="production 時會檢查 JWT_SECRET，不合格就不啟動",
    )
    cors_origins: str = Field(
        default="",
        description="允許跨來源呼叫 API 的網址（逗號分隔）。前後端同一個位址時留空。",
    )
    jwt_expire_hours: int = Field(
        default=24,
        description="JWT token expiration time in hours",
    )
    page_share_seconds: float = Field(
        default=15.0, ge=0,
        description="儀表板、清冊統計、客戶端清單算好的結果留幾秒給其他人共用（0 = 只共用同時進來的）。",
    )
    max_maintenances: int = Field(
        default=3, ge=1,
        description="最多同時幾個專案（每個專案都會定時撈設備、Ping 客戶端）。",
    )
    guest_name_days: int = Field(
        default=30, ge=1,
        description="訪客取的名字保留幾天；這麼久沒再進來，別人才可以用同一個名字。",
    )

    # Collection Mode
    collection_mode: str = Field(
        default="api",
        description="Collection mode: 'api' (REST API fetchers) or 'snmp' (direct SNMP polling)",
    )

    # SNMP Settings (only used when collection_mode=snmp)
    snmp_communities: str = Field(
        default="<your-readonly-community>,public",
        description="Comma-separated SNMP v2c community strings to try, in order",
    )
    snmp_port: int = Field(default=161, description="SNMP target port")
    snmp_timeout: float = Field(
        default=3.0,
        description="SNMP PDU timeout in seconds. "
        "LibreNMS uses 1s. Most responsive devices reply in <500ms. "
        "Combined with retries, per-PDU hard cap = timeout*(retries+1)+2.",
    )
    snmp_retries: int = Field(
        default=1,
        description="SNMP PDU retry count. With timeout=3s, retries=1: "
        "per-PDU hard cap = 3*(1+1)+2 = 8s (was 26s with 8s/2 retries).",
    )
    snmp_max_repetitions: int = Field(
        default=25, description="SNMP GETBULK max-repetitions per PDU",
    )
    snmp_engine: str = Field(
        default="subprocess",
        description="SNMP engine backend: 'subprocess' (net-snmp CLI, recommended) "
        "or 'pysnmp' (legacy, limited concurrency).",
    )
    snmp_concurrency: int = Field(
        default=50,
        description="Global max concurrent SNMP device walks across ALL jobs. "
        "subprocess engine: 50+ is safe (process-isolated). "
        "pysnmp engine: keep <=20 (shared event loop, callback races).",
    )
    snmp_walk_timeout: float = Field(
        default=30.0,
        description="Overall timeout for a single SNMP walk (seconds). "
        "Large tables (MAC on 48-port) typically complete in 5-15s. "
        "30s is generous; must be < per-device hard timeout to allow "
        "multiple collectors to complete within the hard timeout budget.",
    )
    snmp_collector_retries: int = Field(
        default=1,
        description="Collector-level retry count on walk timeout. "
        "With walk_timeout=30s, 1 retry = max 60s per collector.",
    )
    snmp_negative_ttl: float = Field(
        default=600.0,
        description="Negative cache TTL (seconds) for SNMP-unreachable devices. "
        "During this period, unreachable devices are skipped without probing. "
        "600s = skip ~3 fast_rounds before re-probing. For maintenance scenarios "
        "where most devices are unreachable, longer TTL avoids wasting ~96s/round "
        "re-probing 380+ known-down devices.",
    )
    # Discovery (ping → identify) settings
    discovery_concurrency: int = Field(
        default=30,
        description="Max devices probed for identity at the same time.",
    )
    discovery_probe_unpingable: bool = Field(
        default=False,
        description="Probe devices that do not answer ping. Off by default: "
        "a dead device costs several seconds of SNMP timeout per community. "
        "Turn on only if management IPs block ICMP but answer SNMP.",
    )

    # Per-device collection settings
    collection_per_device_parallel: int = Field(
        default=3,
        description="Max collection items run against ONE device at the same "
        "time. Kept low so a switch is never hit with a burst of parallel walks.",
    )
    collection_api_concurrency: int = Field(
        default=10,
        description="Max concurrent FAPI/DAPI requests across all devices.",
    )
    collection_device_timeout: float = Field(
        default=300.0,
        description="Hard limit (seconds) for collecting everything from one device.",
    )
    auto_collect_interval_seconds: int = Field(
        default=1200,
        description="How often client-related items (MAC table, interface "
        "status, ACL) are collected automatically for active maintenances.",
    )
    auto_full_collect_interval_seconds: int = Field(
        default=3600,
        description="How often an automatic collection also fetches the rarely "
        "changing items (version, fan, power, transceiver, error count, uplink). "
        "0 = only on manual collection.",
    )
    device_ping_interval_seconds: int = Field(
        default=30,
        description="How often device reachability is refreshed.",
    )
    # Client 位置判斷：編號小於這個值的 Port-Channel 視為往上層的連線
    client_uplink_channel_below: int = Field(default=100, ge=1)
    # Client 位置只看「最新一輪撈取」的 MAC 表：和最新那台的時間差在這個
    # 範圍內才算同一輪。沒跟上這一輪的設備（被換掉、關機）不採信。
    client_sighting_round_seconds: int = Field(default=600, ge=30)
    # 例外：設備 Ping 得到、只是這一輪撈取失敗 → 暫時沿用它上一次的 MAC 表，
    # 最多沿用這麼久，免得一次撈取失敗就讓它底下的 Client 全部變成「消失」。
    client_sighting_max_age_seconds: int = Field(default=3000, ge=60)
    client_assembly_interval_seconds: int = Field(
        default=60,
        description="How often client records / case ping status are "
        "re-assembled from already collected data (no network traffic).",
    )

    snmp_mock: bool = Field(
        default=False,
        description="Use mock SNMP engine (no real devices needed)",
    )

    @property
    def snmp_community_list(self) -> list[str]:
        """Parse comma-separated community strings into a list."""
        return [c.strip() for c in self.snmp_communities.split(",") if c.strip()]

    # Application
    app_name: str = Field(
        default="NETMON",
        description="Application name",
    )
    app_debug: bool = Field(default=False, description="Debug mode")
    api_prefix: str = Field(default="/api/v1", description="API prefix")

    # Timezone
    timezone: str = Field(
        default="Asia/Taipei",
        description="Application timezone (e.g., 'Asia/Taipei', 'UTC', 'America/New_York')",
    )

    # Indicator Thresholds — Operational Status (fan / power)
    operational_healthy_statuses: str = Field(
        default="ok,good,normal,online,active",
        description="逗號分隔的健康狀態值（fan/power 共用）",
    )

    @property
    def operational_healthy_set(self) -> set[str]:
        """解析為 set，供 fan/power indicator 使用。"""
        return {s.strip().lower() for s in self.operational_healthy_statuses.split(",") if s.strip()}

    # Indicator Thresholds — Error Count
    # 邏輯：delta = 最新變化點 - 上一個變化點，delta > 0 即異常（無閾值設定）

    # Indicator Thresholds — Transceiver (雙向閾值)
    transceiver_tx_power_min: float = Field(
        default=-12.0,
        description="Transceiver minimum TX power (dBm)",
    )
    transceiver_tx_power_max: float = Field(
        default=3.0,
        description="Transceiver maximum TX power (dBm)",
    )
    transceiver_rx_power_min: float = Field(
        default=-18.0,
        description="Transceiver minimum RX power (dBm)",
    )
    transceiver_rx_power_max: float = Field(
        default=1.0,
        description="Transceiver maximum RX power (dBm)",
    )
    transceiver_temperature_min: float = Field(
        default=0.0,
        description="Transceiver minimum temperature (°C)",
    )
    transceiver_temperature_max: float = Field(
        default=70.0,
        description="Transceiver maximum temperature (°C)",
    )
    transceiver_voltage_min: float = Field(
        default=3.0,
        description="Transceiver minimum voltage (V)",
    )
    transceiver_voltage_max: float = Field(
        default=3.6,
        description="Transceiver maximum voltage (V)",
    )

    @property
    def database_url(self) -> str:
        """Build database connection URL."""
        return (
            f"mysql+pymysql://{quote(self.db_user, safe='')}:{quote(self.db_password, safe='')}"
            f"@{self.db_host}:{self.db_port}/{self.db_name}"
        )

    @property
    def async_database_url(self) -> str:
        """Build async database connection URL."""
        return (
            f"mysql+aiomysql://{quote(self.db_user, safe='')}:{quote(self.db_password, safe='')}"
            f"@{self.db_host}:{self.db_port}/{self.db_name}"
        )


@lru_cache
def get_settings() -> Settings:
    """Get cached settings instance (Singleton pattern)."""
    return Settings()


# Global settings instance
settings = get_settings()
