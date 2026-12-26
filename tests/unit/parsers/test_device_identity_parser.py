"""Unit tests for the vendor-sniffing device identity parser."""
from __future__ import annotations

from app.core.enums import DeviceType
from app.parsers.plugins.get_device_identity_parser import (
    GetDeviceIdentityParser,
)
from app.parsers.registry import parser_registry

IOS_SHOW_VERSION = """\
Cisco IOS Software, C3750E Software (C3750E-UNIVERSALK9-M), Version 15.2(4)E10, RELEASE SOFTWARE (fc2)
Technical Support: http://www.cisco.com/techsupport
Copyright (c) 1986-2020 by Cisco Systems, Inc.

ROM: Bootstrap program is C3750E boot loader
BOOTLDR: C3750E Boot Loader (C3750X-HBOOT-M) Version 12.2(58r)SE, RELEASE SOFTWARE (fc1)

SW-ACCESS-01 uptime is 30 weeks, 2 days, 14 hours, 5 minutes
System returned to ROM by power-on

cisco WS-C3750X-48PF-L (PowerPC405) processor (revision W0) with 262144K bytes of memory.
Processor board ID FDO1234A5BC
Last reset from power-on

Model revision number           : W0
Model number                    : WS-C3750X-48PF-L
System serial number            : FDO1234A5BC
Top Assembly Part Number        : 800-31324-05
"""

IOS_STACK_SHOW_VERSION = IOS_SHOW_VERSION + """\

Switch 02
---------
Model number                    : WS-C3750X-48PF-L
System serial number            : FDO9999Z9ZZ
"""

IOSXE_SHOW_VERSION = """\
Cisco IOS XE Software, Version 17.09.04a
Cisco IOS Software [Cupertino], Catalyst L3 Switch Software (CAT9K_IOSXE), Version 17.9.4a, RELEASE SOFTWARE (fc3)

C9300-EDGE-07 uptime is 12 weeks, 1 day, 2 hours, 9 minutes

cisco C9300-48P (X86) processor with 1419044K/6147K bytes of memory.
Processor board ID FJC2345G0CD
"""

NXOS_SHOW_VERSION = """\
Cisco Nexus Operating System (NX-OS) Software
TAC support: http://www.cisco.com/tac
Copyright (c) 2002-2022, Cisco Systems, Inc. All rights reserved.

Software
  BIOS: version 05.45
  NXOS: version 9.3(8)

Hardware
  cisco Nexus9000 C93180YC-FX Chassis
  Intel(R) Xeon(R) CPU D-1528 @ 1.90GHz with 24576712 kB of memory.
  Processor Board ID FDO21510JKR

  Device name: N9K-CORE-01
  bootflash:   53298520 kB
Kernel uptime is 60 day(s), 5 hour(s), 30 minute(s), 22 second(s)
"""

HPE_DISPLAY_VERSION = """\
HPE Comware Platform Software
Comware Software, Version 7.1.070, Release 6635P07
Copyright (c) 2010-2024 Hewlett Packard Enterprise Development LP
HPE FF 5710 48SFP+ 6QS 2SL Switch uptime is 0 weeks, 1 day, 3 hours, 22 minutes
"""

HPE_MANUINFO = """\
Slot 1 CPU 0:
DEVICE_NAME          : FF 5710 48SFP+ 6QS 2SL JL587A
DEVICE_SERIAL_NUMBER : cn12345678
MAC_ADDRESS          : 00E0-FC00-5800
MANUFACTURING_DATE   : 2021-03-15
VENDOR_NAME          : HPE
"""

parser = GetDeviceIdentityParser()


def _one(raw: str):
    result = parser.parse(raw)
    assert len(result) == 1
    return result[0]


def test_registered_as_generic_parser() -> None:
    """身分探測時還不知道廠牌，所以必須能用任何 device_type 查到。"""
    for device_type in DeviceType:
        found = parser_registry.get(
            command="get_device_identity", device_type=device_type,
        )
        assert isinstance(found, GetDeviceIdentityParser)


def test_ios() -> None:
    identity = _one(IOS_SHOW_VERSION)
    assert identity.vendor == DeviceType.CISCO_IOS
    assert identity.serial_number == "FDO1234A5BC"
    assert identity.hostname == "SW-ACCESS-01"
    assert identity.model == "WS-C3750X-48PF-L"


def test_ios_stack_uses_first_member_serial() -> None:
    """堆疊：取第一台（active）成員的序號，與 SNMP 取最小 index 的規則對齊。"""
    assert _one(IOS_STACK_SHOW_VERSION).serial_number == "FDO1234A5BC"


def test_iosxe_falls_back_to_processor_board_id() -> None:
    identity = _one(IOSXE_SHOW_VERSION)
    assert identity.vendor == DeviceType.CISCO_IOS
    assert identity.serial_number == "FJC2345G0CD"
    assert identity.hostname == "C9300-EDGE-07"
    assert identity.model == "C9300-48P"


def test_nxos() -> None:
    identity = _one(NXOS_SHOW_VERSION)
    assert identity.vendor == DeviceType.CISCO_NXOS
    assert identity.serial_number == "FDO21510JKR"
    assert identity.hostname == "N9K-CORE-01"
    assert identity.model == "Nexus9000 C93180YC-FX"


def test_hpe_version_and_manuinfo_together() -> None:
    identity = _one(HPE_DISPLAY_VERSION + "\n" + HPE_MANUINFO)
    assert identity.vendor == DeviceType.HPE
    assert identity.serial_number == "CN12345678"  # normalized to upper case
    assert identity.model == "FF 5710 48SFP+ 6QS 2SL JL587A"
    assert identity.hostname is None  # Comware 的輸出裡沒有 hostname


def test_hpe_display_version_alone_has_no_serial() -> None:
    """Comware 的 display version 不含序號 — 這是預期行為，不是解析失敗。"""
    identity = _one(HPE_DISPLAY_VERSION)
    assert identity.vendor == DeviceType.HPE
    assert identity.serial_number is None
    assert identity.model == "FF 5710 48SFP+ 6QS 2SL Switch"


def test_hpe_hostname_from_prompt() -> None:
    identity = _one("<SW-EDGE-01>display version\n" + HPE_DISPLAY_VERSION)
    assert identity.hostname == "SW-EDGE-01"


def test_empty_or_unrecognised_output() -> None:
    assert parser.parse("") == []
    assert parser.parse("   \n ") == []
    assert parser.parse("% Invalid input detected at '^' marker.") == []
    assert parser.parse("Connection timed out") == []
