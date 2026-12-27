"""診斷報告：帶得出去的文字裡不能有認得出現場的東西。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.core.enums import TenantGroup, UserRole
from app.db.models import CollectionRun, Device, MaintenanceConfig, SystemLog, User
from app.services import diagnostics
from app.services.diagnostics import Scrubber

from ._db import make_database

pytest.importorskip("aiosqlite")

MID = "SITE-ANNUAL-2026"
EDGE = "X00A1-00A1_B_R01-M1000-40-31-EDGE-LAB"
SECRET = "s3cr3t-community"


def test_known_names_secrets_and_formats_are_replaced_consistently() -> None:
    s = Scrubber(
        names={EDGE: "dev-7-EDGE", "alice": "user-2"},
        secrets=[SECRET],
        domains=["corp.example"],
    )
    out = s.scrub(
        f"{EDGE.lower()}.corp.example (10.9.8.7) failed, community={SECRET}, by alice; "
        "peer 00:0C:29:AA:BB:CC / 000c-29aa-bbcc via http://ping01.corp.example:8001/api/v1/ping "
        "and again 10.9.8.7, mail bob@corp.example, 127.0.0.1 stays"
    )
    assert "dev-7-EDGE (ip-1) failed, community=<secret>, by user-2" in out
    assert out.count("ip-1") == 2 and out.count("mac-1") == 2  # 同一個東西同一個代號
    assert "http://host-1/api/v1/ping" in out and "<email>" in out
    assert "127.0.0.1 stays" in out
    for leaked in ("corp.example", SECRET, "10.9.8.7", "alice", "X00A1", "0C:29", "bob"):
        assert leaked.lower() not in out.lower()


def test_names_the_system_has_never_seen_are_still_hidden() -> None:
    out = Scrubber().scrub("neighbor X00A1-00A1_B_R02-M2000-40-1-AGG-LAB is down; app.services.links ok")
    assert out == "neighbor name-1-AGG is down; app.services.links ok"


def test_firmware_file_names_survive_so_versions_can_still_be_debugged() -> None:
    line = "目前 flash:/s6850-cmw710-boot-r6710.bin，標準 R6710"
    assert Scrubber().scrub(line) == line


def test_site_denylist_is_applied_and_bad_rules_do_not_break_the_report() -> None:
    s = Scrubber(denylist=[r"project\s+falcon", "("])
    assert s.scrub("Project  Falcon rollout") == "<redacted> rollout"
    assert s.counts["黑名單"] == 1


@pytest.fixture
async def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    engine, factory = await make_database(tmp_path)
    monkeypatch.setenv("LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("DIAG_DENYLIST_FILE", str(tmp_path / "deny.txt"))
    monkeypatch.setattr(diagnostics, "_settings_values", lambda: ([SECRET], ["ping01.corp.example"]))
    yield factory
    await engine.dispose()


async def test_the_report_is_short_grouped_and_free_of_site_details(db, tmp_path: Path) -> None:
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    async with db() as s:
        s.add(MaintenanceConfig(maintenance_id=MID, name="年度專案甲", tenant_group=TenantGroup.F18))
        s.add(User(username="alice", password_hash="x", display_name="Alice Wang", role=UserRole.PM))
        s.add(Device(
            maintenance_id=MID, ip_address="10.9.8.7", tenant_group=TenantGroup.F18,
            hostname=EDGE, vendor="HPE", is_reachable=False,
        ))
        s.add(CollectionRun(
            maintenance_id=MID, trigger="manual", status="failed", stage="collect",
            total_devices=1, processed_devices=0, started_at=now - timedelta(minutes=5),
            error=f"timeout talking to {EDGE} (10.9.8.7) community {SECRET}",
        ))
        for index in range(25):
            s.add(SystemLog(
                level="ERROR", source="scheduler", module="client_ping",
                summary=f"Ping 失敗：第 {index} 次，{EDGE}",
                detail="Traceback (most recent call last):\n" + "\n".join(
                    f'  File "/app/app/services/x.py", line {n}, in f' for n in range(30)
                ) + f"\nConnectionError: http://ping01.corp.example:8001 refused for {EDGE}",
                username="alice", maintenance_id=MID, created_at=now - timedelta(minutes=index),
            ))
        s.add(SystemLog(
            level="INFO", source="api", summary="登入", created_at=now,
        ))
        await s.commit()
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "netmon.log").write_text(
        f"2026-12-20 10:00:00 INFO app.x: fine\n"
        f"2026-12-20 10:00:01 ERROR app.x: {EDGE} 10.9.8.7 exploded\n", encoding="utf-8",
    )

    async with db() as s:
        report = await diagnostics.build_report(s, hours=24)
    text = report["text"]

    for leaked in (EDGE, "X00A1", "10.9.8.7", SECRET, "corp.example", MID, "年度專案甲", "alice", "Alice"):
        assert leaked.lower() not in text.lower(), leaked
    assert "## 專案 mnt-1" in text and "EDGE 1" in text
    assert "ERROR ×25" in text                       # 25 筆同樣的錯誤合併成一組
    assert text.count("ConnectionError") == 1        # 只留最後一筆的細節
    assert "前面省略" in text                         # traceback 只留尾巴
    assert "failed@collect" in text and "dev-1-EDGE" in text
    assert "ERROR app.x: dev-1-EDGE ip-1 exploded" in text and "fine" not in text
    assert "沒有設定現場黑名單" in text
    assert len(text) < 6000
    assert report["replaced"]["已知名稱"] > 0
