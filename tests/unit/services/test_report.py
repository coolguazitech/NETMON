"""The acceptance report: the same numbers as the dashboard, laid out to hand over."""
from __future__ import annotations

from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api.endpoints import reports as reports_api
from app.api.endpoints.auth import get_current_user
from app.core.enums import CaseStatus, ClientDetectionStatus, TenantGroup
from app.db.base import get_async_session
from app.db.models import Case, FanRecord, MaintenanceConfig, MaintenanceMacList
from app.services import acceptance, report_service

from .test_acceptance import MID, add_device, db, put  # noqa: F401

pytest.importorskip("aiosqlite")

ROOT = {"user_id": 1, "username": "root", "role": "ROOT", "maintenance_id": None}
OTHER_PM = {"user_id": 4, "username": "pm2", "role": "PM", "maintenance_id": "OTHER"}


async def client(
    s, index: int, flags: dict[str, Any], status=CaseStatus.ASSIGNED, ping: bool | None = True,
) -> str:
    entry = MaintenanceMacList(
        maintenance_id=MID, mac_address=f"00:00:00:00:00:{index:02X}",
        ip_address=f"10.1.0.{index}", tenant_group=TenantGroup.F18,
        detection_status=ClientDetectionStatus.DETECTED,
    )
    s.add(entry)
    await s.flush()
    s.add(Case(
        maintenance_id=MID, client_id=entry.id, mac_address=entry.mac_address,
        status=status, change_flags=flags, last_ping_reachable=ping,
    ))
    return entry.mac_address


async def a_maintenance(s) -> dict[str, str]:
    """兩台列入（一台風扇壞、一台風扇壞但被略過）、一台不列入；八個客戶端。"""
    s.add(MaintenanceConfig(
        maintenance_id=MID, name="<b>年度專案</b>", tenant_group=TenantGroup.F18,
    ))
    bad = await add_device(s, "sw-bad", "10.0.0.1")
    skipped = await add_device(s, "sw-skipped", "10.0.0.2", ignored_checks=["fan"])
    good = await add_device(s, "sw-good", "10.0.0.3", is_gateway=True)
    await add_device(s, "sw-old", "10.0.0.9", in_acceptance=False)
    for device in (bad, skipped):
        await put(s, device, "get_fan", [FanRecord(fan_id="1", status="failed")])
    await put(s, good, "get_fan", [FanRecord(fan_id="1", status="ok")])
    macs = {
        "ok": await client(s, 1, {}),
        "moved": await client(s, 2, {"interface_name": True}),
        "changed": await client(s, 3, {"vlan_id": True, "_ever_ok": True}),
        "unseen": await client(s, 4, {"_unseen": True}),
        "ignored": await client(s, 5, {"missing": True}, CaseStatus.IGNORED),
        # 以前 Ping 得到、現在不通
        "fail": await client(s, 6, {"_ever_ok": True}, ping=False),
        # 從來沒通過，而且被略過
        "never": await client(s, 7, {}, CaseStatus.IGNORED, ping=False),
        # 這次 ACL 沒撈到：沒得比，待確認
        "unread": await client(s, 8, {"_not_collected": ["acl"], "_ever_ok": True}),
    }
    await s.commit()
    return macs


def section(html: str, test: str) -> str:
    start = html.index(f'data-test="{test}"')
    end = html.find("</section>", start)
    return html[start: end if end != -1 else html.index("</table>", start)]


async def test_the_report_says_fail_when_anything_fails_whatever_the_percentage(db):
    async with db() as s:
        await a_maintenance(s)
        data = await report_service.build(s, MID)
        html = report_service.render(data)

    assert data["conclusion"] == report_service.FAILED
    assert f'data-test="conclusion">{report_service.FAILED}<' in html
    # 專案名稱是使用者打的字，不能被當成 HTML
    assert "&lt;b&gt;年度專案&lt;/b&gt;" in html and "<b>年度專案</b>" not in html
    assert "Sanity" not in html and "PASS" not in html


def test_the_conclusion_follows_failures_then_pending_then_pass():
    def report(fail=0, pending=0, client_fail=0, client_pending=0, total=5):
        return {
            "overall": {"total_count": total, "fail_count": fail, "pending_count": pending},
            "clients": {"total": total, "fail": client_fail, "pending": client_pending},
        }

    assert report_service.conclusion(report()) == report_service.PASSED
    assert report_service.conclusion(report(pending=1)) == report_service.UNFINISHED
    assert report_service.conclusion(report(client_pending=1)) == report_service.UNFINISHED
    assert report_service.conclusion(report(fail=1, pending=3)) == report_service.FAILED
    assert report_service.conclusion(report(client_fail=1)) == report_service.FAILED
    assert report_service.conclusion(report(total=0)) == report_service.NO_DATA


async def test_every_count_is_accounted_for_and_skipped_items_are_listed(db):
    async with db() as s:
        await a_maintenance(s)
        data = await report_service.build(s, MID)
        html = report_service.render(data)

    fan = data["report"]["checks"]["fan"]
    assert (fan["total_count"], fan["pass_count"], fan["fail_count"], fan["ignored_count"]) == (3, 2, 1, 1)
    detail = section(html, "check-fan")
    assert "不通過 1" in detail and "已略過 1" in detail
    assert detail.index("sw-bad") < detail.index("已略過") < detail.index("sw-skipped")
    assert "sw-good" not in detail
    # 待確認有自己的欄位，數字加得起來
    counts = section(html, "check-counts")
    for title in ("總數", "通過", "不通過", "待確認", "已略過"):
        assert title in counts


async def test_long_lists_are_not_cut_off(db):
    async with db() as s:
        s.add(MaintenanceConfig(maintenance_id=MID, tenant_group=TenantGroup.F18))
        for index in range(1, 31):
            device = await add_device(s, f"sw-{index:02d}", f"10.0.0.{index}")
            await put(s, device, "get_fan", [FanRecord(fan_id="1", status="failed")])
        await s.commit()
        html = await report_service.html_report(s, MID)

    detail = section(html, "check-fan")
    assert all(f"sw-{index:02d}" in detail for index in range(1, 31))
    assert "未顯示" not in html


async def test_clients_are_part_of_the_report_but_only_the_ones_to_look_at(db):
    async with db() as s:
        macs = await a_maintenance(s)
        html = await report_service.html_report(s, MID)

    failing = section(html, "clients-fail")
    pending = section(html, "clients-pending")
    ignored = section(html, "clients-ignored")
    # 不通過：以前 Ping 得到現在不通的、指標和基準不一樣的
    assert macs["fail"] in failing and macs["changed"] in failing and "不通過 2" in failing
    assert not any(macs[k] in failing for k in ("unread", "never", "unseen", "ignored"))
    # 沒得比的：待確認。略過的不算在驗收裡，只列在「已略過」
    assert macs["unread"] in pending and macs["never"] not in pending and "待確認 1" in pending
    assert macs["fail"] not in pending and macs["changed"] not in pending
    assert macs["never"] in ignored and macs["ignored"] in ignored and "已略過 2" in ignored
    # 這次沒看到 / 消失只標出來：Ping 得到就是通過，不列在要看的裡面
    assert macs["unseen"] not in html
    assert macs["ignored"] not in failing and macs["ignored"] not in pending
    assert macs["ok"] not in html and macs["moved"] not in html
    assert (
        "客戶端 6 個：通過 3（其中換位置 1）、不通過 2、待確認 1；另外略過 2 個不計"
        in section(html, "summary")
    )


async def test_the_report_keeps_skipped_clients_out_of_the_verdict_lists(db):
    async with db() as s:
        macs = await a_maintenance(s)
        data = await report_service.build(s, MID)

    assert {r["mac_address"] for r in data["clients_fail"]} == {macs["fail"], macs["changed"]}
    assert {r["mac_address"] for r in data["clients_pending"]} == {macs["unread"]}
    assert all(r["verdict"] == "pending" for r in data["clients_pending"])
    assert {r["mac_address"] for r in data["clients_ignored"]} == {macs["never"], macs["ignored"]}
    clients = data["report"]["clients"]
    assert (clients["fail"], clients["pending"], clients["ok"], clients["moved"]) == (2, 1, 2, 1)
    assert (clients["total"], clients["ignored"]) == (6, 2)


async def test_the_device_list_shows_who_was_accepted_and_who_was_left_out(db):
    async with db() as s:
        await a_maintenance(s)
        html = await report_service.html_report(s, MID)

    accepted = section(html, "devices")
    assert all(name in accepted for name in ("sw-bad", "sw-skipped", "sw-good（Router）"))
    assert "sw-old" not in accepted and "sw-old" in section(html, "devices-excluded")
    row = accepted[accepted.index("sw-skipped"):accepted.index("</tr>", accepted.index("sw-skipped"))]
    assert ">略過<" in row


async def test_the_device_csv_has_one_row_per_device_and_check(db):
    async with db() as s:
        await a_maintenance(s)
        table = await report_service.device_table(s, MID)

    assert table[0] == ["設備", "IP", "型號", "項目", "結果", "原因", "AI"]
    fan = {row[0]: row[4] for row in table[1:] if row[3] == "風扇"}
    assert fan == {"sw-bad": "不通過", "sw-skipped": "已略過（原本不通過）", "sw-good": "通過"}
    assert not any(row[0] == "sw-old" for row in table)
    titles = [title for _, title in acceptance.CHECKS]
    assert {row[3] for row in table[1:]} <= set(titles)


async def test_anyone_can_export_any_maintenance(db):
    async with db() as s:
        await a_maintenance(s)

    async def session_dep():
        async with db() as s:
            yield s

    app = FastAPI()
    app.include_router(reports_api.router)
    app.dependency_overrides[get_async_session] = session_dep
    user = {"current": OTHER_PM}
    app.dependency_overrides[get_current_user] = lambda: user["current"]

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        # 別的專案的負責人 和沒登入的訪客都能匯出
        for path in ("export", "devices-csv"):
            assert (await http.get(f"/reports/maintenance/{MID}/{path}")).status_code == 200
        assert (await http.get(f"/reports/maintenance/{MID}/preview")).status_code == 404
        app.dependency_overrides.pop(get_current_user)
        for path in ("export", "devices-csv"):
            assert (await http.get(f"/reports/maintenance/{MID}/{path}")).status_code == 200
        app.dependency_overrides[get_current_user] = lambda: user["current"]

        user["current"] = ROOT
        page = await http.get(f"/reports/maintenance/{MID}/export")
        sheet = await http.get(f"/reports/maintenance/{MID}/devices-csv")
    assert page.status_code == 200 and "驗收報告" in page.text
    assert page.headers["content-disposition"].startswith(f'attachment; filename="acceptance_report_{MID}_')
    assert sheet.status_code == 200 and sheet.text.startswith("﻿設備,IP")
