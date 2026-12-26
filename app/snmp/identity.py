"""
SNMP 設備身分探測 — 「這個 IP 現在是哪一台設備」。

採集是以 IP 出發的，但 IP 背後的實體設備可能被換掉。
每次採集前先呼叫 probe_identity() 取得序號、hostname、廠牌、型號，
再由 app.services.device_identity 判斷是同一台、改名還是換機。

這裡不繼承 BaseSnmpCollector：一般 collector 需要事先知道 device_type
才能決定要走哪些 OID，而身分探測正是用來「找出」device_type 的，
所以只使用跨廠牌的標準 MIB（SNMPv2-MIB、ENTITY-MIB）。

堆疊設備（IRF / stack / VSS）有多個成員序號。依產品決定不為它特別設計：
固定取 entPhysicalIndex 最小的那個機箱序號。代價是該成員被更換時，
整台會被判定為換機。
"""
from __future__ import annotations

import logging
from typing import Any

from app.core.identity import detect_device_type, normalize_serial
from app.parsers.protocols import DeviceIdentityData
from app.snmp.engine import SnmpError, SnmpTarget, SnmpTimeoutError
from app.snmp.oid_maps import (
    ENT_PHYSICAL_CLASS,
    ENT_PHYSICAL_CLASS_CHASSIS,
    ENT_PHYSICAL_CLASS_MODULE,
    ENT_PHYSICAL_CLASS_STACK,
    ENT_PHYSICAL_MODEL_NAME,
    ENT_PHYSICAL_SERIAL_NUM,
    SYS_DESCR,
    SYS_NAME,
    SYS_OBJECT_ID,
)

logger = logging.getLogger(__name__)

# 找主序號時的實體類別優先順序：機箱 → 堆疊 → 模組
_SERIAL_CLASS_PRIORITY = (
    ENT_PHYSICAL_CLASS_CHASSIS,
    ENT_PHYSICAL_CLASS_STACK,
    ENT_PHYSICAL_CLASS_MODULE,
)


def _index_of(oid: str, prefix: str) -> int | None:
    """取出 OID 結尾的 entPhysicalIndex。"""
    try:
        return int(oid[len(prefix) + 1:])
    except ValueError:
        return None


def _table(varbinds: list[tuple[str, str]], prefix: str) -> dict[int, str]:
    table: dict[int, str] = {}
    for oid, value in varbinds:
        idx = _index_of(oid, prefix)
        if idx is not None:
            table[idx] = value
    return table


def pick_primary_entity(
    classes: dict[int, str],
    serials: dict[int, str],
    models: dict[int, str],
) -> tuple[str | None, str | None]:
    """從 ENTITY-MIB 的實體清單選出代表整台設備的 (序號, 型號)。

    依序找機箱、堆疊、模組類別中，index 最小且序號有效的實體；
    都沒有時退而取任何一個序號有效的實體。固定取 index 最小者，
    是為了讓同一台設備每次探測都得到同一個序號。
    """
    valid: dict[int, str] = {}
    for idx, raw in serials.items():
        serial = normalize_serial(raw)
        if serial:
            valid[idx] = serial
    if not valid:
        return None, None

    chosen: int | None = None
    for wanted in _SERIAL_CLASS_PRIORITY:
        candidates = [
            idx for idx in valid
            if classes.get(idx, "").strip() == str(wanted)
        ]
        if candidates:
            chosen = min(candidates)
            break
    if chosen is None:
        chosen = min(valid)

    model = (models.get(chosen) or "").strip().strip('"').strip() or None
    return valid[chosen], model


async def probe_identity(target: SnmpTarget, engine: Any) -> DeviceIdentityData:
    """探測一台設備的身分。

    Raises:
        SnmpTimeoutError: 設備對基本的 system 群組都沒有回應（視為不可達）。

    ENTITY-MIB 取不到（設備不支援或逾時）不算失敗：仍回傳 hostname 與廠牌，
    serial_number 為 None，由呼叫端決定是否改用 API 補序號。
    """
    system = await engine.get(target, SYS_NAME, SYS_DESCR, SYS_OBJECT_ID)

    sys_descr = str(system.get(SYS_DESCR) or "")
    hostname = str(system.get(SYS_NAME) or "").strip() or None
    vendor = detect_device_type(sys_descr, str(system.get(SYS_OBJECT_ID) or ""))

    serial: str | None = None
    model: str | None = None
    try:
        serial_rows = await engine.walk(target, ENT_PHYSICAL_SERIAL_NUM)
        if serial_rows:
            class_rows = await engine.walk(target, ENT_PHYSICAL_CLASS)
            model_rows = await engine.walk(target, ENT_PHYSICAL_MODEL_NAME)
            serial, model = pick_primary_entity(
                _table(class_rows, ENT_PHYSICAL_CLASS),
                _table(serial_rows, ENT_PHYSICAL_SERIAL_NUM),
                _table(model_rows, ENT_PHYSICAL_MODEL_NAME),
            )
    except SnmpTimeoutError as e:
        logger.warning(
            "Identity probe: ENTITY-MIB timed out for %s, serial unknown — %s",
            target.ip, e,
        )
    except SnmpError as e:
        logger.warning(
            "Identity probe: ENTITY-MIB failed for %s, serial unknown — %s",
            target.ip, e,
        )

    if serial is None:
        logger.info(
            "Identity probe: no usable serial from %s (hostname=%s, vendor=%s)",
            target.ip, hostname, vendor.value if vendor else None,
        )

    return DeviceIdentityData(
        serial_number=serial,
        hostname=hostname,
        vendor=vendor,
        model=model,
    )
