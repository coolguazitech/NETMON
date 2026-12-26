"""
API 設備身分探測 — SNMP 取不到身分時的後備。

與 app.snmp.identity.probe_identity() 對應，回傳同樣的 DeviceIdentityData，
讓呼叫端不必在意身分是從哪個來源取得的。
"""
from __future__ import annotations

import logging

import httpx

from app.core.config import settings
from app.core.enums import DeviceType, TenantGroup
from app.fetchers.base import FetchContext
from app.fetchers.registry import fetcher_registry
from app.parsers.plugins.get_device_identity_parser import (
    GetDeviceIdentityParser,
)
from app.parsers.protocols import DeviceIdentityData

logger = logging.getLogger(__name__)

IDENTITY_FETCH_TYPE = "get_device_identity"

_parser = GetDeviceIdentityParser()


def identity_api_configured() -> bool:
    """身分 API 是否可用（有設定端點，且 fetcher 已註冊）。"""
    endpoint = getattr(settings.fetcher_endpoint, IDENTITY_FETCH_TYPE, "")
    return bool(endpoint) and IDENTITY_FETCH_TYPE in fetcher_registry


def _candidate_types(hint: DeviceType | None) -> list[DeviceType]:
    """決定要用哪些 device_type 去打 API。

    端點是單一字串時，廠牌不影響路徑，打一次就好。
    端點依廠牌區分時，若不知道廠牌就得每種都試；有提示則先試提示的那種。
    """
    endpoint = getattr(settings.fetcher_endpoint, IDENTITY_FETCH_TYPE, "")
    if not isinstance(endpoint, dict):
        return [hint or DeviceType.HPE]

    configured = [t for t in DeviceType if t.api_value in endpoint]
    if hint in configured:
        configured.remove(hint)
        configured.insert(0, hint)
    return configured


async def fetch_identity_via_api(
    ip: str,
    *,
    tenant_group: TenantGroup,
    http: httpx.AsyncClient | None = None,
    vendor_hint: DeviceType | None = None,
    hostname: str = "",
    maintenance_id: str | None = None,
) -> DeviceIdentityData | None:
    """透過 API 取得設備身分。

    Returns:
        DeviceIdentityData；身分 API 未設定、設備不可達、
        或輸出解析不出任何身分資訊時回傳 None。
    """
    if not identity_api_configured():
        return None

    fetcher = fetcher_registry.get_or_raise(IDENTITY_FETCH_TYPE)

    for device_type in _candidate_types(vendor_hint):
        ctx = FetchContext(
            switch_ip=ip,
            switch_hostname=hostname,
            device_type=device_type,
            tenant_group=tenant_group,
            http=http,
            maintenance_id=maintenance_id,
        )
        result = await fetcher.fetch(ctx)
        if not result.success:
            logger.debug(
                "Identity API failed for %s as %s: %s",
                ip, device_type.value, result.error,
            )
            continue

        parsed = _parser.parse(result.raw_output)
        if parsed:
            return parsed[0]
        logger.debug(
            "Identity API output for %s (as %s) had no identity fields",
            ip, device_type.value,
        )

    return None
