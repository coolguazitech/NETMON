"""
設備身分的共用判斷 — SNMP 與 API 兩種來源都會用到。

放在 core 而不是 snmp/ 或 parsers/ 底下，是因為兩邊必須用同一套規則：
同一台設備不論從哪個來源取得身分，序號與廠牌的判定結果都要一致，
否則會被誤判成換機。
"""
from __future__ import annotations

from typing import Any

from app.core.enums import DeviceType

# 企業 OID 前綴（結尾的點是必要的，避免 "…4.1.9" 誤配 "…4.1.90"）
_ENTERPRISE_PREFIX = "1.3.6.1.4.1."
_HPE_ENTERPRISES = frozenset({"11", "25506", "47196"})  # HP、H3C、Aruba
_CISCO_ENTERPRISE = "9"

# 設備回報但實際上沒有意義的序號
_PLACEHOLDER_SERIALS = frozenset({
    "", "0", "N/A", "NA", "NONE", "NULL", "UNKNOWN", "NOT SPECIFIED",
    "TO BE FILLED BY O.E.M.",
})

def normalize_serial(raw: Any) -> str | None:
    """清理序號：去空白與引號、轉大寫；無意義的值回傳 None。

    轉大寫是為了讓 SNMP 與 CLI 兩種來源取得的同一個序號能比對成功。
    """
    if raw is None:
        return None
    value = str(raw).strip().strip('"').strip().upper()
    if value in _PLACEHOLDER_SERIALS:
        return None
    return value


def detect_device_type(
    sys_descr: str | None,
    sys_object_id: str | None = None,
) -> DeviceType | None:
    """由 sysDescr（優先）與 sysObjectID 判斷廠牌 / OS。

    sysDescr 的文字比 sysObjectID 可靠：Cisco 的 IOS 與 NX-OS 共用企業編號 9，
    只有 sysDescr 能分辨。無法判斷時回傳 None，不猜測。
    """
    descr = (sys_descr or "").lower()
    if "nx-os" in descr or "nexus operating system" in descr:
        return DeviceType.CISCO_NXOS
    if "cisco ios" in descr or "ios-xe" in descr or "ios xe" in descr:
        return DeviceType.CISCO_IOS
    if "comware" in descr or "h3c" in descr or "arubaos" in descr:
        return DeviceType.HPE

    oid = (sys_object_id or "").strip().lstrip(".")
    if oid.startswith(_ENTERPRISE_PREFIX):
        enterprise = oid[len(_ENTERPRISE_PREFIX):].split(".", 1)[0]
        if enterprise in _HPE_ENTERPRISES:
            return DeviceType.HPE
        if enterprise == _CISCO_ENTERPRISE:
            # 企業編號是 Cisco 但 sysDescr 沒提到 NX-OS → 視為 IOS
            return DeviceType.CISCO_IOS

    if "hpe" in descr or "hewlett" in descr:
        return DeviceType.HPE
    if "cisco" in descr:
        return DeviceType.CISCO_IOS
    return None
