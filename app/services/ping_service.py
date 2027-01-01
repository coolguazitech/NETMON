"""
Ping 服務客戶端。

把一批 IP 送給 NMS Ping 服務，回傳每個 IP 通不通。
只負責「問」和「解讀回應」，不碰資料庫 — 結果要存到哪裡由呼叫端決定。
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import time
from typing import Any

import httpx

from app.core.config import settings
from app.core.enums import TenantGroup
from app.parsers.protocols import PingResultData

logger = logging.getLogger(__name__)

# 一次請求送幾個 IP、同時最多送幾個請求：見 settings.nmsping
# 同一種失敗多久才再寫一次系統紀錄（Ping 每十幾秒一輪，不能每輪都寫）
FAILURE_LOG_EVERY = 600.0
_failure_logged: dict[tuple[str, str], float] = {}


def _why(error: Exception) -> str:
    if isinstance(error, httpx.HTTPStatusError):
        return f"HTTP {error.response.status_code}：{error.response.text[:200]}"
    return type(error).__name__


async def _report_failures(tenant_group: TenantGroup, reasons: list[str], total: int) -> None:
    """Ping 服務有請求失敗：寫進系統紀錄，使用者才看得到原因。"""
    reason = reasons[0]
    key = (tenant_group.value, reason.split("：")[0])
    now = time.monotonic()
    if now - _failure_logged.get(key, -FAILURE_LOG_EVERY) < FAILURE_LOG_EVERY:
        return
    _failure_logged[key] = now
    try:
        from app.services.system_log import write_log

        await write_log(
            level="WARNING", source="scheduler", module="ping",
            summary=f"Ping 服務（{tenant_group.value}）{total} 個請求裡有 {len(reasons)} 個失敗：{reason}"[:500],
        )
    except Exception:
        logger.exception("could not write the ping failure to the system log")
# 一批裡有請求被 Ping 服務退回時，最多再拆開重送幾次
SPLIT_BUDGET = 40


def pingable(address: str) -> bool:
    """能不能送去 Ping：只有一般的 IPv4 位址可以。

    一批裡混進一個 Ping 服務不收的位址，整批都拿不到結果。
    """
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return (
        ip.version == 4
        and not ip.is_unspecified
        and not ip.is_multicast
        and not ip.is_loopback
        and not ip.is_link_local
        and address != "255.255.255.255"
    )


# 一批 IP 裡失敗的請求到這麼多個、而且是成功的兩倍以上，就不再送剩下的
GIVE_UP_AFTER = 8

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


def _alive(stats: dict[str, Any], min_ratio: float | None) -> bool:
    """這個 IP 算不算通。

    min_ratio 有給、回應裡又有封包數（或遺失率）時，收到的比例要到那個門檻才算通：
    掉一兩個封包不算通，偶爾的抖動才不會被當成正常。沒有那些數字就只看 is_alive。
    """
    alive = bool(stats.get("is_alive", False))
    if min_ratio is None or not alive:
        return alive
    try:
        sent, received = stats.get("packets_sent"), stats.get("packets_received")
        if sent and received is not None:
            return float(received) / float(sent) >= min_ratio
        loss = stats.get("packet_loss")
        if loss is not None:
            return 1.0 - float(loss) >= min_ratio
    except (TypeError, ValueError):
        pass
    return alive


def parse_ping_response(raw_output: str, min_ratio: float | None = None) -> list[PingResultData]:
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
                is_alive = _alive(stats, min_ratio) if isinstance(stats, dict) else False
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
    min_ratio: float | None = None,
) -> dict[str, bool]:
    """Ping 一批 IP。

    Returns:
        {ip: 通不通}。**只包含 Ping 服務有回答的 IP** — 該廠區沒設定網址、
        請求失敗、或回應裡沒有的 IP 都不會出現在結果中，呼叫端應把它們
        當成「不知道」，而不是「不通」。
    """
    unique = sorted({a.strip() for a in addresses if a and pingable(a.strip())})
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
    size = max(1, cfg.chunk_size)
    slots = asyncio.Semaphore(max(1, cfg.chunk_concurrency))
    failures: list[str] = []

    budget = [SPLIT_BUDGET]
    # [成功幾個請求, 失敗幾個]：失敗的比成功的多很多，表示服務答不出來了，剩下的不再送。
    # 不然每個請求都等到逾時，幾百個請求排下來，一輪 Ping 要等幾十分鐘，後面的工作全卡住
    score = [0, 0]

    async def one(chunk: list[str]) -> None:
        async with slots:
            if score[1] >= GIVE_UP_AFTER and score[1] > 2 * score[0]:
                return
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
                        "concurrent_tasks": min(100, len(chunk)),
                        "family": 4,
                        "privileged": True,
                    },
                )
                resp.raise_for_status()
            except Exception as e:
                logger.error(
                    "Ping request failed for fab %s (%d IPs): %s",
                    tenant_group.value, len(chunk), e,
                )
                failures.append(_why(e))
                score[1] += 1
                # 502／503／504 是 Ping 服務忙不過來，不是位址有問題：拆開再送只會更忙
                rejected = (
                    isinstance(e, httpx.HTTPStatusError)
                    and e.response.status_code not in (502, 503, 504)
                )
            else:
                rejected = None
                score[0] += 1
        if rejected is not None:
            # 被退回（不是連不上）：可能只是其中一個位址有問題，拆開再送，
            # 其他位址才不會跟著沒有結果
            if rejected and len(chunk) > 1 and budget[0] > 0:
                budget[0] -= 1
                half = len(chunk) // 2
                await asyncio.gather(one(chunk[:half]), one(chunk[half:]))
            return
        wanted = set(chunk)
        for item in parse_ping_response(resp.text, min_ratio):
            if item.target in wanted:
                results[item.target] = item.is_reachable

    try:
        await asyncio.gather(*(
            one(unique[start:start + size]) for start in range(0, len(unique), size)
        ))
    finally:
        if owns_client:
            await client.aclose()
    if failures:
        await _report_failures(tenant_group, failures, -(-len(unique) // size))

    return results
