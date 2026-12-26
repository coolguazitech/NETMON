"""
Parser for 'get_device_identity' API — 設備身分（序號 / hostname / 廠牌 / 型號）。

當設備無法用 SNMP 取得身分時，改由 API 取回 CLI 輸出再解析。
這是通用型 parser（device_type = None）：呼叫當下還不知道設備廠牌，
所以由輸出內容自行判斷，三種廠牌共用同一支。

可解析的 CLI 輸出（可以是多個指令輸出接在一起）：
    Cisco IOS / IOS-XE : show version
    Cisco NX-OS        : show version
    HPE Comware        : display version + display device manuinfo
                         （Comware 的 display version 不含序號，
                           序號在 display device manuinfo）

=== ParsedData Model (DO NOT REMOVE) ===
class DeviceIdentityData(ParsedData):
    serial_number: str | None = None         # 設備唯一識別
    hostname: str | None = None
    vendor: DeviceType | None = None
    model: str | None = None
=== End ParsedData Model ===

注意：以下格式依公開的 CLI 文件與範例撰寫，尚未以公司實際 API 回傳驗證。
"""
from __future__ import annotations

import re

from app.core.enums import DeviceType
from app.core.identity import detect_device_type, normalize_serial
from app.parsers.protocols import BaseParser, DeviceIdentityData
from app.parsers.registry import parser_registry

# ── Cisco IOS / IOS-XE ──
# "System serial number  : FDO1234A5BC"（堆疊時每台成員各一行，第一行是 active）
_IOS_SYSTEM_SERIAL = re.compile(
    r"^\s*System [Ss]erial [Nn]umber\s*:\s*(\S+)", re.MULTILINE,
)
# "Model number          : WS-C3750X-48PF-L"
_IOS_MODEL_NUMBER = re.compile(
    r"^\s*Model [Nn]umber\s*:\s*(\S+)", re.MULTILINE,
)
# "cisco C9300-48P (X86) processor with ..."
_IOS_PROCESSOR_MODEL = re.compile(
    r"^\s*[Cc]isco\s+(\S+)\s+\(.*?\)\s+processor", re.MULTILINE,
)
# "SW-ACCESS-01 uptime is 30 weeks, ..."
_IOS_HOSTNAME = re.compile(r"^(\S+)\s+uptime is\s", re.MULTILINE)

# ── Cisco（IOS 與 NX-OS 共用）──
# "Processor board ID FJC2345G0CD" / "  Processor Board ID FDO21510JKR"
_PROCESSOR_BOARD_ID = re.compile(
    r"^\s*Processor [Bb]oard ID\s+(\S+)", re.MULTILINE,
)

# ── Cisco NX-OS ──
# "  Device name: N9K-CORE-01"
_NXOS_DEVICE_NAME = re.compile(r"^\s*Device name:\s*(\S+)", re.MULTILINE)
# "  cisco Nexus9000 C93180YC-FX Chassis"
_NXOS_CHASSIS = re.compile(
    r"^\s*cisco\s+(.+?)\s+[Cc]hassis\b", re.MULTILINE,
)

# ── HPE Comware ──
# display device manuinfo: "DEVICE_SERIAL_NUMBER : CN12345678"
_HPE_SERIAL = re.compile(
    r"^\s*DEVICE_SERIAL_NUMBER\s*:\s*(\S+)", re.MULTILINE,
)
# display device manuinfo: "DEVICE_NAME          : FF 5710 48SFP+ 6QS 2SL"
_HPE_DEVICE_NAME = re.compile(
    r"^\s*DEVICE_NAME\s*:\s*(.+?)\s*$", re.MULTILINE,
)
# display version: "HPE FF 5710 48SFP+ 6QS 2SL Switch uptime is 0 weeks, ..."
_HPE_UPTIME_MODEL = re.compile(
    r"^\s*(?:HPE|H3C)\s+(.+?)\s+uptime is\s", re.MULTILINE,
)
# CLI prompt, when the API includes it: "<SW-EDGE-01>display version"
_HPE_PROMPT = re.compile(r"^<([A-Za-z0-9._-]+)>", re.MULTILINE)
# ArubaOS-style key/value
_KV_SERIAL = re.compile(r"^\s*Serial Number\s*:\s*(\S+)", re.MULTILINE)
_KV_MODEL = re.compile(r"^\s*Model\s*:\s*(.+?)\s*$", re.MULTILINE)


def _first(pattern: re.Pattern[str], text: str) -> str | None:
    match = pattern.search(text)
    if not match:
        return None
    return match.group(1).strip() or None


class GetDeviceIdentityParser(BaseParser[DeviceIdentityData]):
    """由 CLI 輸出解析設備身分，自動判斷廠牌。"""

    device_type = None
    command = "get_device_identity"

    def parse(self, raw_output: str) -> list[DeviceIdentityData]:
        if not raw_output or not raw_output.strip():
            return []

        vendor = detect_device_type(raw_output)
        if vendor == DeviceType.CISCO_NXOS:
            identity = self._parse_nxos(raw_output)
        elif vendor == DeviceType.CISCO_IOS:
            identity = self._parse_ios(raw_output)
        elif vendor == DeviceType.HPE:
            identity = self._parse_hpe(raw_output)
        else:
            return []

        # 什麼都沒解析出來，視為「這不是身分輸出」
        if not (identity.serial_number or identity.hostname or identity.model):
            return []
        return [identity]

    @staticmethod
    def _parse_ios(text: str) -> DeviceIdentityData:
        serial = _first(_IOS_SYSTEM_SERIAL, text) or _first(
            _PROCESSOR_BOARD_ID, text,
        )
        model = _first(_IOS_MODEL_NUMBER, text) or _first(
            _IOS_PROCESSOR_MODEL, text,
        )
        return DeviceIdentityData(
            serial_number=normalize_serial(serial),
            hostname=_first(_IOS_HOSTNAME, text),
            vendor=DeviceType.CISCO_IOS,
            model=model,
        )

    @staticmethod
    def _parse_nxos(text: str) -> DeviceIdentityData:
        return DeviceIdentityData(
            serial_number=normalize_serial(_first(_PROCESSOR_BOARD_ID, text)),
            hostname=_first(_NXOS_DEVICE_NAME, text),
            vendor=DeviceType.CISCO_NXOS,
            model=_first(_NXOS_CHASSIS, text),
        )

    @staticmethod
    def _parse_hpe(text: str) -> DeviceIdentityData:
        serial = _first(_HPE_SERIAL, text) or _first(_KV_SERIAL, text)
        model = (
            _first(_HPE_DEVICE_NAME, text)
            or _first(_HPE_UPTIME_MODEL, text)
            or _first(_KV_MODEL, text)
        )
        return DeviceIdentityData(
            serial_number=normalize_serial(serial),
            hostname=_first(_HPE_PROMPT, text),
            vendor=DeviceType.HPE,
            model=model,
        )


# Register parser
parser_registry.register(GetDeviceIdentityParser())
