"""Regressions found by reading the backend end to end."""
from __future__ import annotations

from pathlib import Path

import pytest

from app.main import static_file
from app.services.auth_service import password_problem
from app.services.device_data import short_name
from app.snmp.collectors.arp_table import mac_from_snmp
from app.snmp.collectors.neighbor_lldp import NeighborLldpCollector as Lldp


def test_static_files_never_leave_the_static_directory(tmp_path: Path) -> None:
    static = tmp_path / "static"
    (static / "assets").mkdir(parents=True)
    (static / "assets" / "app.js").write_text("ok")
    (tmp_path / "secret.txt").write_text("no")

    assert static_file(static, "assets/app.js") == (static / "assets" / "app.js").resolve()
    for path in (
        "../secret.txt", "assets/../../secret.txt", str(tmp_path / "secret.txt"),
        "/etc/passwd", "assets", "", "missing.js", "a\x00b",
    ):
        assert static_file(static, path) is None, path


def test_password_length_is_counted_the_way_bcrypt_counts_it() -> None:
    assert password_problem("a" * 72) is None
    assert password_problem("a" * 73)
    assert password_problem("密" * 24) is None      # 72 bytes
    assert password_problem("密" * 25)              # 75 bytes


def test_special_characters_in_the_database_password_stay_in_the_password() -> None:
    from sqlalchemy.engine import make_url

    from app.core.config import Settings

    s = Settings(db_user="net mon", db_password="p@ss:w/rd#1%", db_host="db", db_name="n")
    for text in (s.database_url, s.async_database_url):
        url = make_url(text)
        assert (url.username, url.password, url.host) == ("net mon", "p@ss:w/rd#1%", "db")


def test_an_ip_used_as_a_label_is_not_cut_at_the_first_dot() -> None:
    assert short_name("SW-01.Example.com") == "sw-01"
    assert short_name("10.1.2.3") == "10.1.2.3" != short_name("10.9.9.9")
    assert short_name(None) == ""


def test_a_mac_printed_as_six_characters_keeps_its_edge_bytes() -> None:
    assert mac_from_snmp("00 0C 29 AA BB 01") == "00:0C:29:AA:BB:01"
    assert mac_from_snmp(' ABCD"') == "20:41:42:43:44:22"   # 頭是空白、尾是引號
    assert mac_from_snmp("too long to be one") is None


def test_binary_port_ids_are_recognised_in_both_spellings() -> None:
    for value in ("0x54778a1ba584", "54 77 8A 1B A5 84", "54:77:8A:1B:A5:84"):
        assert Lldp._is_hex_encoded(value), value
        assert Lldp._hex_to_mac(value) == "54:77:8a:1b:a5:84"
    for value in ("GigabitEthernet1/0/1", "Te1/1/1", "ae 12"):
        assert not Lldp._is_hex_encoded(value), value


def test_addresses_at_the_end_of_a_sentence_are_still_masked() -> None:
    from app.services.diagnostics import IPV4

    assert IPV4.search("from 10.1.2.3.").group() == "10.1.2.3"
    assert IPV4.search("10.1.2.3.in-addr.arpa").group() == "10.1.2.3"
    assert IPV4.search("version 1.2.3.4.5") is None


def test_snmp_errors_do_not_carry_the_community() -> None:
    import inspect

    from app.snmp import session_cache, subprocess_engine

    assert "tried {self._communities}" not in inspect.getsource(session_cache)
    assert "join(cmd" not in inspect.getsource(subprocess_engine)


def test_wrong_passwords_from_elsewhere_do_not_lock_the_owner_out() -> None:
    from app.services.auth_service import MAX_LOGIN_FAILURES, LoginGuard

    guard = LoginGuard()
    for _ in range(MAX_LOGIN_FAILURES):
        guard.failed("Root", "10.0.0.66")
    assert guard.locked_seconds("root", "10.0.0.66") > 0
    assert guard.locked_seconds("root", "10.0.0.5") == 0


def test_ipv6_addresses_are_masked_but_clock_times_are_not() -> None:
    from app.services.diagnostics import Scrubber

    out = Scrubber().scrub("at 12:30:45 from 2001:db8::1f and fe80::1, loopback ::1")
    assert "12:30:45" in out and "::1" in out
    assert "2001:db8" not in out and "fe80" not in out


def test_version_standards_have_a_size_limit() -> None:
    from pydantic import ValidationError

    from app.api.endpoints.inventory import VersionStandardsIn

    assert VersionStandardsIn(standards={"*": "1.0"}).standards == {"*": "1.0"}
    for bad in ({"m" * 256: "1"}, {"m": "v" * 1001}, {str(i): "1" for i in range(501)}):
        with pytest.raises(ValidationError):
            VersionStandardsIn(standards=bad)


def test_the_product_name_comes_from_settings_not_from_the_page(tmp_path, monkeypatch) -> None:
    from app import main

    (tmp_path / "index.html").write_text(
        '<head><meta name="app-title" content="NETMON" /><title>NETMON</title></head>'
    )
    monkeypatch.setattr(main.settings, "app_name", 'My <Site> "A"')
    body = main.index_page(tmp_path).body.decode()
    assert "NETMON" not in body
    assert "<title>My &lt;Site&gt; &quot;A&quot;</title>" in body
    assert 'content="My &lt;Site&gt; &quot;A&quot;"' in body


def test_the_page_carries_the_running_version(tmp_path, monkeypatch) -> None:
    from app import main

    (tmp_path / "index.html").write_text(
        '<head><meta name="app-title" content="NETMON" /><meta name="app-version" content="" /></head>'
    )
    monkeypatch.setenv("APP_VERSION", 'v9.9.9"<')
    assert 'name="app-version" content="v9.9.9&quot;&lt;"' in main.index_page(tmp_path).body.decode()

    # 沒有指定時用專案檔寫的版本，不會是 unknown
    monkeypatch.delenv("APP_VERSION")
    assert main.app_version() not in ("", "unknown")
    assert f'name="app-version" content="{main.app_version()}"' in main.index_page(tmp_path).body.decode()


def test_a_port_has_one_name_whichever_way_the_device_writes_it() -> None:
    from app.core.interfaces import normalize_interface_name as norm

    for long, short in (
        ("TwoGigabitEthernet1/0/1", "Tw1/0/1"),
        ("FiveGigabitEthernet1/0/1", "Fi1/0/1"),
        ("AppGigabitEthernet1/0/1", "Ap1/0/1"),
        ("HundredGigE1/0/49", "Hu1/0/49"),
        ("TwentyFiveGigE1/0/1", "Twe1/0/1"),
        ("GigabitEthernet1/0/1 ", "Gi1/0/1"),
    ):
        assert norm(long) == norm(short), long


def test_acl_bindings_are_read_in_the_forms_the_devices_write() -> None:
    from app.parsers.plugins.get_static_acl_hpe_fapi_parser import (
        GetStaticAclHpeFapiParser,
    )
    from app.parsers.plugins.get_static_acl_nxos_fapi_parser import (
        GetStaticAclNxosFapiParser,
    )

    nxos = GetStaticAclNxosFapiParser().parse(
        "interface Ethernet1/1\n ip port access-group CLIENT-IN in\n"
        "interface Ethernet1/2\n ip access-group 101 in\n"
    )
    assert [(r.interface_name, r.acl_number) for r in nxos] == [
        ("Ethernet1/1", "CLIENT-IN"), ("Ethernet1/2", "101"),
    ]
    hpe = GetStaticAclHpeFapiParser().parse(
        "interface GigabitEthernet1/0/1\n packet-filter ipv6 3001 inbound\n"
        " packet-filter 3330 inbound\n"
        "interface GigabitEthernet1/0/2\n packet-filter mac 4000 inbound\n"
    )
    assert [(r.interface_name, r.acl_number) for r in hpe] == [
        ("GigabitEthernet1/0/1", "3330"), ("GigabitEthernet1/0/2", None),
    ]


def test_each_authenticated_session_keeps_its_own_mac() -> None:
    from app.parsers.plugins.get_dynamic_acl_hpe_fapi_parser import (
        GetDynamicAclHpeFapiParser,
    )

    text = (
        "Slot ID: 1\nUser MAC address: aabb-ccdd-0001\n"
        "Access interface: GigabitEthernet1/0/1\n"
        "Authorization ACL number/name: 3240\n"
        "Slot ID: 1\nUser MAC address: aabb-ccdd-0002\n"
        "Access interface: GigabitEthernet1/0/1\n"
        "Authorization ACL number/name: 3999\n"
    )
    assert [(r.mac_address, r.acl_number) for r in GetDynamicAclHpeFapiParser().parse(text)] == [
        ("AA:BB:CC:DD:00:01", "3240"), ("AA:BB:CC:DD:00:02", "3999"),
    ]


def test_a_version_written_exactly_like_the_standard_needs_no_ai() -> None:
    from app.services.version_check import same_text

    assert same_text("R6723P01H02", " r6723p01h02 ")
    assert same_text("Release 6723 P01", "release 6723p01")
    assert not same_text("R6723P01", "R6723P01H02")
    assert not same_text("", "")


def test_a_ping_reply_without_a_result_table_is_not_a_crash() -> None:
    from app.services.ping_service import parse_ping_response

    assert parse_ping_response('{"result": null}') == []


def test_one_lost_ping_at_the_start_does_not_excuse_a_client_forever():
    """基準記成不通的，之後看過它通就改回通：第一次剛好掉封包不算「本來就不通」。"""
    import inspect

    from app.services.case_service import CaseService

    source = inspect.getsource(CaseService.record_first_pings)
    assert "first_ping_reachable.is_(False)" in source and "last_ping_reachable.is_(True)" in source


def test_only_port_names_reach_the_ai_from_neighbour_reports():
    from app.services.links import _port_only

    assert _port_only("Te1/0/49") == "Te1/0/49"
    assert _port_only("Eth1/1:1") == "Eth1/1:1"
    assert _port_only("to core-sw-01 uplink") == "（埠）"
    assert _port_only("aa:bb:cc:dd:ee:ff") == "（埠）"
    assert _port_only("") == ""


def test_a_report_with_unchecked_areas_is_not_called_passed():
    from app.services import report_service as r

    base = {
        "overall": {"fail_count": 0, "pending_count": 0, "total_count": 5},
        "clients": {"fail": 0, "pending": 0, "total": 3},
        "devices": {"in_scope": 2},
        "setup": {
            "version": {"models_without_standard": []}, "gateways": 1,
            "last_full_collect": "2026-12-18T08:00:00Z",
        },
    }
    assert r.conclusion(base) == r.PASSED
    for change in (
        {"version": {"models_without_standard": ["X"]}}, {"gateways": 0}, {"last_full_collect": None},
    ):
        assert r.conclusion({**base, "setup": {**base["setup"], **change}}) == r.UNFINISHED


def test_a_failed_run_is_explained_in_one_plain_sentence():
    from app.services.discovery import plain_reason

    locked = Exception(
        "(sqlite3.OperationalError) database is locked [SQL: UPDATE collection_runs SET x=?] (Background on this error at: https://x)"
    )
    assert plain_reason(locked) == "資料庫正忙，這次沒存成功；下一次撈取會再試"
    other = ValueError("bad value\n[SQL: SELECT 1]")
    assert plain_reason(other) == "ValueError：bad value"
    assert "SQL" not in plain_reason(Exception("boom [SQL: SELECT secret FROM t]"))
