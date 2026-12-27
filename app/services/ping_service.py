"""
Ping 服務客戶端。

把一批 IP 送給 NMS Ping 服務，回傳每個 IP 通不通。
只負責「問」和「解讀回應」，不碰資料庫 — 結果要存到哪裡由呼叫端決定。
"""
from __future__ import annotations

import asyncio
import json
import logging

import httpx

from app.core.config import settings
from app.core.enums import TenantGroup
from app.parsers.protocols import PingResultData

logger = logging.getLogger(__name__)

# 一次請求最多送幾個 IP
CHUNK_SIZE = 500
# 同時最多送幾批（太多會把 Ping 服務壓垮）
CHUNK_CONCURRENCY = 4
# 連線到 Ping 服務本身的逾時（秒）
CONNECT_TIMEOUT = 5.0


def ping_url(tenant_group: TenantGroup) -> str | None:
    """該廠區 Ping 服務的完整網址；沒設定回傳 None。"""
    cfg = settings.nmsping
    base_url = (
        cfg.base_urls.get(tenant_group.value)
        or cfg.base_urls.get(tenant_group.value.lower())
    )
    if not base_url:
        return None
    return base_url.rstrip("/") + cfg.endpoint


def parse_ping_response(raw_output: str) -> list[PingResultData]:
    """解讀 Ping 服務的回應。

    支援兩種格式：

    1. JSON（真實的 NMS Ping API）::

        {"result": {"10.1.1.1": {"is_alive": true, ...}, ...}}

    2. CSV（mock server）::

        IP,Reachable,Latency_ms
        10.1.1.1,True,1.2
    """
    stripped = raw_output.strip()
    if not stripped:
        return []

    try:
        data = json.loads(stripped)
        if isinstance(data, dict) and isinstance(data.get("result"), dict):
            results = []
            for ip, stats in data["result"].items():
                is_alive = (
                    bool(stats.get("is_alive", False))
                    if isinstance(stats, dict) else False
                )
                results.append(
                    PingResultData(target=str(ip), is_reachable=is_alive)
                )
            return results
    except (json.JSONDecodeError, ValueError):
        pass

    results = []
    for line in stripped.splitlines():
        line = line.strip()
        if not line or line.startswith("IP,"):
            continue
        parts = line.split(",")
        if len(parts) < 2:
            continue
        results.append(PingResultData(
            target=parts[0].strip(),
            is_reachable=parts[1].strip().lower() == "true",
        ))
    return results


async def ping_addresses(
    tenant_group: TenantGroup,
    addresses: list[str],
    *,
    http: httpx.AsyncClient | None = None,
    count: int = 2,
    timeout: float = 1,
) -> dict[str, bool]:
    """Ping 一批 IP。

    Returns:
        {ip: 通不通}。**只包含 Ping 服務有回答的 IP** — 該廠區沒設定網址、
        請求失敗、或回應裡沒有的 IP 都不會出現在結果中，呼叫端應把它們
        當成「不知道」，而不是「不通」。
    """
    unique = sorted(set(addresses))
    if not unique:
        return {}

    # 模擬模式的設備與 Client 都不存在，真的 Ping 服務答不出來，由模擬資料回答
    if settings.snmp_mock and http is None:
        from app.snmp.mock_data import mock_ping

        return mock_ping(unique)

    url = ping_url(tenant_group)
    if url is None:
        logger.warning(
            "No ping service URL for fab %s, reachability unknown for %d IPs",
            tenant_group.value, len(unique),
        )
        return {}

    cfg = settings.nmsping
    owns_client = http is None
    # 連不上 Ping 服務要很快知道（幾秒），不要讓整次探索卡在這裡等完整逾時；
    # 連上之後等它 Ping 完一大批 IP 則可以久一點。
    client = http or httpx.AsyncClient(
        timeout=httpx.Timeout(cfg.timeout, connect=CONNECT_TIMEOUT),
        verify=False,
    )
    results: dict[str, bool] = {}
    # 幾千個 IP 分成好幾批；一批一批排隊送的話，很多不通時一輪要將近一分鐘
    slots = asyncio.Semaphore(CHUNK_CONCURRENCY)

    async def one(start: int) -> None:
        chunk = unique[start:start + CHUNK_SIZE]
        async with slots:
            try:
                resp = await client.post(
                    url,
                    json={
                        "app_name": "network-change-orchestrator",
                        "token": cfg.token,
                        "addresses": chunk,
                        "count": count,
                        "interval": 0.1,
                        "timeout": timeout,
                        "concurrent_tasks": 100,
                        "family": 4,
                        "privileged": True,
                    },
                )
                resp.raise_for_status()
            except Exception as e:
                logger.error(
                    "Ping request failed for fab %s (%d IPs from #%d): %s",
                    tenant_group.value, len(chunk), start, e,
                )
                return
        wanted = set(chunk)
        for item in parse_ping_response(resp.text):
            if item.target in wanted:
                results[item.target] = item.is_reachable

    try:
        await asyncio.gather(*(one(start) for start in range(0, len(unique), CHUNK_SIZE)))
    finally:
        if owns_client:
            await client.aclose()

    return results
