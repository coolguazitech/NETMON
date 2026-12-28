"""AI fallback parsing: outputs the regular parser cannot read."""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from app.core.enums import DeviceType, TenantGroup
from app.db.models import (
    AiParseJob,
    CollectionError,
    Device,
    DeviceIdentity,
    LatestCollectionBatch,
    StaticAclRecord,
    TransceiverRecord,
)
from app.parsers.protocols import AclData
from app.services import ai_parse
from app.services.ai_client import AiError
from app.services.device_collection import (
    ApiItems,
    CollectTarget,
    DeviceCollectResult,
    ItemResult,
    ItemUnsupported,
    ParseFailed,
    collect_item,
    save_device_result,
)

from ._db import make_database, session_context

pytest.importorskip("aiosqlite")

MID = "M1"
ACL_RAW = """Interface            Direction  ACL
GigabitEthernet1/0/1 inbound    3001
GigabitEthernet1/0/2 inbound    3002
GigabitEthernet1/0/3 --         --
"""
DOM_RAW = """Port Te1/1/1 optical diagnostics
  temp 30.5 C  volt 3.30 V  tx -2.10 dBm  rx -3.40 dBm
  alarm limits: tx -9.50 .. 0.50   rx -14.40 .. 0.50
"""


class FakeAi:
    enabled = True
    model = "fake"

    def __init__(self, items: list[dict] | None = None, fail: bool = False) -> None:
        self.items = items or []
        self.fail = fail
        self.prompts: list[str] = []

    async def ask(self, system: str, user: str, schema):
        self.prompts.append(user)
        if self.fail:
            raise AiError("down")
        return schema(items=self.items)


ACL_ANSWER = [
    {"interface_name": "GigabitEthernet1/0/1", "acl_number": "3001"},
    {"interface_name": "GigabitEthernet1/0/2", "acl_number": "3002"},
    {"interface_name": "GigabitEthernet1/0/3", "acl_number": None},
]


@pytest.fixture
async def db(tmp_path: Path):
    engine, factory = await make_database(tmp_path)
    yield factory
    await engine.dispose()


async def make_target(factory, ip: str = "10.0.0.1") -> CollectTarget:
    async with factory() as s:
        device = Device(
            maintenance_id=MID, ip_address=ip, tenant_group=TenantGroup.F18,
            hostname=f"sw-{ip}", vendor="HPE",
        )
        s.add(device)
        await s.flush()
        identity = DeviceIdentity(
            device_id=device.id, serial_number=f"SN-{ip}",
            is_current=True, first_seen_at=datetime(2026, 12, 18), last_seen_at=datetime(2026, 12, 18),
        )
        s.add(identity)
        await s.commit()
        return CollectTarget(
            device_id=device.id, identity_id=identity.id, ip=ip,
            storage_name=device.hostname, hostname=device.hostname,
            vendor=DeviceType.HPE, access="snmp",
            tenant_group=TenantGroup.F18, maintenance_id=MID,
        )


async def save(factory, target: CollectTarget, item: ItemResult, monkeypatch) -> None:
    monkeypatch.setattr(ai_parse, "_enabled", lambda: True)
    async with factory() as s:
        await save_device_result(s, DeviceCollectResult(target=target, items=[item]))
        await s.commit()


def unreadable(api_name: str = "get_static_acl", raw: str = ACL_RAW) -> ItemResult:
    return ItemResult(
        api_name=api_name, status="ok", via="api", items=[], raw=raw, parse_problem="empty",
    )


async def jobs(factory) -> list[AiParseJob]:
    async with factory() as s:
        return list((await s.execute(select(AiParseJob).order_by(AiParseJob.id))).scalars())


# ── 驗證：AI 的答案必須有原文依據 ─────────────────────────────────


def test_answers_must_be_found_in_the_raw_output():
    kept, dropped = ai_parse.validate_answer("get_static_acl", ACL_RAW, [
        *ACL_ANSWER,
        {"interface_name": "GigabitEthernet1/0/9", "acl_number": "3001"},  # 介面是編的
        {"interface_name": "GigabitEthernet1/0/1", "acl_number": "4000"},  # ACL 是編的
        {"acl_number": "3001"},                                            # 格式不對
    ])
    assert [i.interface_name[-1] for i in kept] == ["1", "2", "3"]
    assert dropped == 3


def test_transceiver_numbers_must_be_found_in_the_raw_output():
    good = {
        "interface_name": "Te1/1/1", "temperature": 30.5, "voltage": 3.3,
        "channels": [{"channel": 1, "tx_power": -2.1, "rx_power": -3.4}],
        "tx_power_low": -9.5, "tx_power_high": 0.5,
        "rx_power_low": -14.4, "rx_power_high": 0.5,
    }
    invented = {**good, "channels": [{"channel": 1, "tx_power": -2.1, "rx_power": -7.7}]}

    kept, dropped = ai_parse.validate_answer("get_gbic_details", DOM_RAW, [good, invented])

    assert dropped == 1
    assert kept[0].channels[0].rx_power == -3.4
    assert kept[0].rx_power_low == -14.4


def test_tiny_or_huge_outputs_are_not_sent():
    assert not ai_parse.worth_asking("   \n", 1000)
    assert not ai_parse.worth_asking("% Invalid input", 1000)
    assert ai_parse.worth_asking(ACL_RAW, 1000)
    assert not ai_parse.worth_asking(ACL_RAW * 100, 1000)


def test_prompt_carries_vendor_fields_and_the_raw_output():
    prompt = ai_parse.build_prompt("get_gbic_details", "HPE", DOM_RAW)
    assert "HPE" in prompt and "rx_power_low" in prompt and DOM_RAW in prompt


# ── 撈取：什麼時候把原始輸出留下來 ───────────────────────────────


def target_stub(access: str = "snmp") -> CollectTarget:
    return CollectTarget(
        device_id=1, identity_id=1, ip="10.0.0.1", storage_name="sw", hostname="sw",
        vendor=DeviceType.HPE, access=access, tenant_group=TenantGroup.F18,
        maintenance_id=MID,
    )


async def unsupported(target, name):
    raise ItemUnsupported(name)


async def test_empty_parse_keeps_the_raw_output_for_the_ai():
    async def api(target, name):
        items = ApiItems([])
        items.raw = ACL_RAW
        return items

    result = await collect_item(target_stub(), "get_static_acl", snmp=unsupported, api=api)

    assert (result.status, result.items) == ("ok", [])
    assert (result.raw, result.parse_problem) == (ACL_RAW, "empty")


async def test_parser_crash_keeps_the_raw_output_for_the_ai():
    async def api(target, name):
        raise ParseFailed(ACL_RAW, ValueError("boom"))

    result = await collect_item(target_stub(), "get_static_acl", snmp=unsupported, api=api)

    assert result.status == "failed"
    assert (result.raw, result.parse_problem) == (ACL_RAW, "error")


async def test_parsed_data_needs_no_ai():
    async def api(target, name):
        items = ApiItems([AclData(interface_name="GE1/0/1", acl_number="3001")])
        items.raw = ACL_RAW
        return items

    result = await collect_item(target_stub(), "get_static_acl", snmp=unsupported, api=api)

    assert result.parse_problem is None and len(result.items) == 1


async def test_empty_api_result_is_left_to_ai_not_to_snmp():
    """光模組只走 API；API 讀不出東西就交給 AI，不改用 SNMP 的資料。"""
    asked: list[str] = []

    async def api(target, name):
        items = ApiItems([])
        items.raw = DOM_RAW
        return items

    async def snmp(target, name):
        asked.append(name)
        return [AclData(interface_name="x", acl_number=None)]

    result = await collect_item(target_stub(), "get_gbic_details", snmp=snmp, api=api)

    assert (result.via, result.items) == ("api", [])
    assert (result.raw, result.parse_problem) == (DOM_RAW, "empty")
    assert asked == []


# ── 佇列與背景處理 ───────────────────────────────────────────────


async def test_unreadable_output_is_queued_then_parsed_and_saved(db, monkeypatch):
    target = await make_target(db)
    await save(db, target, unreadable(), monkeypatch)

    [job] = await jobs(db)
    assert (job.status, job.reason, job.raw) == ("pending", "empty", ACL_RAW)

    ai = FakeAi(ACL_ANSWER)
    stats = await ai_parse.run_pending(session_context(db), ai)

    assert stats == {"done": 1}
    [job] = await jobs(db)
    assert (job.status, job.item_count, job.model) == ("done", 3, "fake")
    async with db() as s:
        rows = (await s.execute(select(StaticAclRecord).order_by(StaticAclRecord.id))).scalars().all()
        assert [(r.interface_name[-1], r.acl_number) for r in rows] == [
            ("1", "3001"), ("2", "3002"), ("3", None),
        ]
        latest = (await s.execute(select(LatestCollectionBatch))).scalar_one()
        assert job.saved_batch_id == latest.batch_id == rows[0].batch_id
        assert latest.device_id == target.device_id


async def test_same_output_is_never_sent_twice(db, monkeypatch):
    first = await make_target(db, "10.0.0.1")
    second = await make_target(db, "10.0.0.2")
    await save(db, first, unreadable(), monkeypatch)
    ai = FakeAi(ACL_ANSWER)
    await ai_parse.run_pending(session_context(db), ai)

    # 另一台設備回了一模一樣的輸出 → 直接用上次的結果，不排隊、不問 AI
    await save(db, second, unreadable(), monkeypatch)
    stats = await ai_parse.run_pending(session_context(db), ai)

    assert stats == {} and len(ai.prompts) == 1
    assert len(await jobs(db)) == 1
    async with db() as s:
        names = (await s.execute(select(StaticAclRecord.switch_hostname))).scalars().all()
        assert sorted(set(names)) == ["sw-10.0.0.1", "sw-10.0.0.2"]


async def test_a_parser_crash_is_repaired_and_the_error_cleared(db, monkeypatch):
    target = await make_target(db)
    failed = ItemResult(
        api_name="get_static_acl", status="failed", error="API: 解析失敗",
        raw=ACL_RAW, parse_problem="error",
    )
    await save(db, target, failed, monkeypatch)
    async with db() as s:
        assert (await s.execute(select(CollectionError))).scalar_one().collection_type == "get_static_acl"

    await ai_parse.run_pending(session_context(db), FakeAi(ACL_ANSWER))

    async with db() as s:
        assert (await s.execute(select(CollectionError))).first() is None
        assert len((await s.execute(select(StaticAclRecord))).scalars().all()) == 3


async def test_only_the_newest_output_of_a_device_stays_queued(db, monkeypatch):
    target = await make_target(db)
    await save(db, target, unreadable(raw=ACL_RAW), monkeypatch)
    await save(db, target, unreadable(raw=ACL_RAW + "GigabitEthernet1/0/4 inbound 3004\n"), monkeypatch)

    [job] = await jobs(db)
    assert "1/0/4" in job.raw


async def test_ai_failure_marks_the_job_failed_and_changes_no_data(db, monkeypatch):
    target = await make_target(db)
    await save(db, target, unreadable(), monkeypatch)

    stats = await ai_parse.run_pending(session_context(db), FakeAi(fail=True))

    assert stats == {"failed": 1}
    [job] = await jobs(db)
    assert (job.status, job.error) == ("failed", "down")
    async with db() as s:
        assert (await s.execute(select(StaticAclRecord))).first() is None

    # 剛失敗過：下一輪不再排進去問；過一陣子才再試
    await save(db, target, unreadable(), monkeypatch)
    assert [j.status for j in await jobs(db)] == ["failed"]
    monkeypatch.setattr(ai_parse, "RETRY_AFTER", ai_parse.timedelta(0))
    await save(db, target, unreadable(), monkeypatch)
    assert sorted(j.status for j in await jobs(db)) == ["failed", "pending"]


async def test_ai_finding_nothing_is_remembered_but_saves_nothing(db, monkeypatch):
    target = await make_target(db)
    await save(db, target, unreadable(), monkeypatch)
    ai = FakeAi([])
    await ai_parse.run_pending(session_context(db), ai)

    await save(db, target, unreadable(), monkeypatch)  # 下一輪，輸出一樣
    await ai_parse.run_pending(session_context(db), ai)

    assert len(ai.prompts) == 1
    [job] = await jobs(db)
    assert (job.status, job.item_count, job.saved_batch_id) == ("done", 0, None)


async def test_a_late_answer_does_not_overwrite_newer_data(db, monkeypatch):
    target = await make_target(db)
    await save(db, target, unreadable(), monkeypatch)
    # 等 AI 的期間，這台設備又撈了一次而且解析成功
    async with db() as s:
        latest = (await s.execute(select(LatestCollectionBatch))).scalar_one()
        latest.last_checked_at = datetime.utcnow() + timedelta(minutes=10)
        await s.commit()

    stats = await ai_parse.run_pending(session_context(db), FakeAi(ACL_ANSWER))

    assert stats == {"stale": 1}
    async with db() as s:
        assert (await s.execute(select(StaticAclRecord))).first() is None


async def test_answer_for_a_replaced_device_is_discarded(db, monkeypatch):
    target = await make_target(db)
    await save(db, target, unreadable(), monkeypatch)
    async with db() as s:
        identity = await s.get(DeviceIdentity, target.identity_id)
        identity.is_current = False
        await s.commit()

    stats = await ai_parse.run_pending(session_context(db), FakeAi(ACL_ANSWER))

    assert stats == {"stale": 1}


async def test_nothing_is_queued_when_ai_is_off_or_the_item_has_no_spec(db, monkeypatch):
    target = await make_target(db)
    monkeypatch.setattr(ai_parse, "_enabled", lambda: False)
    async with db() as s:
        await save_device_result(s, DeviceCollectResult(target=target, items=[unreadable()]))
        await s.commit()
    await save(db, target, unreadable(api_name="get_fan"), monkeypatch)

    assert await jobs(db) == []


async def test_transceiver_thresholds_from_the_ai_are_stored(db, monkeypatch):
    target = await make_target(db)
    await save(db, target, unreadable("get_gbic_details", DOM_RAW), monkeypatch)
    answer = [{
        "interface_name": "Te1/1/1", "temperature": 30.5, "voltage": 3.3,
        "channels": [{"channel": 1, "tx_power": -2.1, "rx_power": -3.4}],
        "tx_power_low": -9.5, "tx_power_high": 0.5,
        "rx_power_low": -14.4, "rx_power_high": 0.5,
    }]

    await ai_parse.run_pending(session_context(db), FakeAi(answer))

    async with db() as s:
        row = (await s.execute(select(TransceiverRecord))).scalar_one()
        assert (row.rx_power, row.rx_power_low, row.rx_power_high) == (-3.4, -14.4, 0.5)


async def test_identical_outputs_queued_together_are_asked_once(db, monkeypatch):
    """一輪撈取裡很多台回一樣的輸出：全部先排進佇列，但只問一次。"""
    targets = [await make_target(db, f"10.0.0.{n}") for n in range(1, 5)]
    for target in targets:
        await save(db, target, unreadable(), monkeypatch)
    assert len(await jobs(db)) == 4

    ai = FakeAi(ACL_ANSWER)
    stats = await ai_parse.run_pending(session_context(db), ai)

    assert stats == {"done": 4} and len(ai.prompts) == 1
    async with db() as s:
        names = (await s.execute(select(StaticAclRecord.switch_hostname))).scalars().all()
        assert len(set(names)) == 4


async def test_ai_result_replaces_data_collected_another_way(db, monkeypatch):
    """SNMP 拿到了數值但沒有門檻；AI 從 API 輸出解出門檻後取代它。"""
    from app.parsers.protocols import TransceiverChannelData, TransceiverData

    target = await make_target(db)
    via_snmp = ItemResult(
        api_name="get_gbic_details", status="ok", via="snmp", raw=DOM_RAW, parse_problem="empty",
        items=[TransceiverData(
            interface_name="Te1/1/1", temperature=30.5, voltage=3.3,
            channels=[TransceiverChannelData(channel=1, tx_power=-2.1, rx_power=-3.4)],
        )],
    )
    await save(db, target, via_snmp, monkeypatch)
    async with db() as s:
        assert (await s.execute(select(TransceiverRecord))).scalar_one().rx_power_low is None

    answer = [{
        "interface_name": "Te1/1/1", "temperature": 30.5, "voltage": 3.3,
        "channels": [{"channel": 1, "tx_power": -2.1, "rx_power": -3.4}],
        "rx_power_low": -14.4, "rx_power_high": 0.5,
    }]
    await ai_parse.run_pending(session_context(db), FakeAi(answer))

    async with db() as s:
        latest = (await s.execute(select(LatestCollectionBatch))).scalar_one()
        row = (await s.execute(
            select(TransceiverRecord).where(TransceiverRecord.batch_id == latest.batch_id)
        )).scalar_one()
        assert row.rx_power_low == -14.4


# ── 打包：同一種輸出一次問好幾份 ─────────────────────────────────


def acl_raw(n: int) -> str:
    return f"""interface GigabitEthernet1/0/{n}
 packet-filter {3000 + n} inbound
 description uplink-{n} padding padding
"""


class BatchAi:
    """照編號回答每一份；skip 裡的編號故意漏答，wrong 裡的答成別份的內容。"""

    enabled = True
    model = "fake"

    def __init__(self, skip=(), wrong=(), fail: Exception | None = None, bad_batch=False) -> None:
        self.skip, self.wrong, self.fail, self.bad_batch = set(skip), set(wrong), fail, bad_batch
        self.batches: list[int] = []
        self.singles = 0

    @staticmethod
    def _items(raw: str) -> list[dict]:
        import re
        return [
            {"interface_name": f"GigabitEthernet1/0/{n}", "acl_number": str(3000 + int(n))}
            for n in re.findall(r"GigabitEthernet1/0/(\d+)", raw)
        ]

    async def ask(self, system: str, user: str, schema):
        import re
        if self.fail:
            raise self.fail
        docs = re.findall(r"【第 (\d+) 份】\n<<<\n(.*?)\n>>>", user, flags=re.S)
        if not docs:
            self.singles += 1
            return schema(items=self._items(user))
        self.batches.append(len(docs))
        if self.bad_batch:
            raise AiError("回覆不符合格式")
        answers = []
        for number, raw in docs:
            if int(number) in self.skip:
                continue
            items = self._items(docs[0][1] if int(number) in self.wrong else raw)
            answers.append({"id": int(number), "items": items})
        return schema(answers=answers)


async def queue_many(db, monkeypatch, count: int) -> None:
    for n in range(1, count + 1):
        target = await make_target(db, f"10.0.0.{n}")
        await save(db, target, unreadable(raw=acl_raw(n)), monkeypatch)


async def saved_acls(db) -> dict[str, str]:
    async with db() as s:
        rows = (await s.execute(select(StaticAclRecord))).scalars().all()
        return {r.switch_hostname: r.acl_number for r in rows}


def test_pack_respects_count_and_size():
    assert ai_parse.pack([10, 10, 10, 10, 10], 2, 1000) == [[0, 1], [2, 3], [4]]
    assert ai_parse.pack([600, 300, 300, 900], 8, 1000) == [[0, 1], [2], [3]]
    # 單獨一份就超過上限：自己一包，不會卡住
    assert ai_parse.pack([5000, 10], 8, 1000) == [[0], [1]]
    assert ai_parse.pack([], 8, 1000) == []


async def test_different_outputs_of_one_kind_go_out_in_one_request(db, monkeypatch):
    await queue_many(db, monkeypatch, 5)
    ai = BatchAi()
    stats = await ai_parse.run_pending(session_context(db), ai, batch_size=8, batch_chars=20000)

    assert stats == {"done": 5} and ai.batches == [5] and ai.singles == 0
    # 每台拿到的是自己那一份的答案
    assert await saved_acls(db) == {f"sw-10.0.0.{n}": str(3000 + n) for n in range(1, 6)}


async def test_batches_are_limited_by_count_and_by_size(db, monkeypatch):
    await queue_many(db, monkeypatch, 5)
    ai = BatchAi()
    await ai_parse.run_pending(session_context(db), ai, batch_size=2, batch_chars=20000)
    assert ai.batches == [2, 2] and ai.singles == 1

    await queue_many(db, monkeypatch, 0)
    one = len(acl_raw(1))
    for n in range(6, 11):
        target = await make_target(db, f"10.0.0.{n}")
        await save(db, target, unreadable(raw=acl_raw(n)), monkeypatch)
    ai = BatchAi()
    await ai_parse.run_pending(session_context(db), ai, batch_size=8, batch_chars=one * 3 + 5)
    assert ai.batches == [3, 2]


async def test_batch_size_one_asks_one_by_one(db, monkeypatch):
    await queue_many(db, monkeypatch, 3)
    ai = BatchAi()
    stats = await ai_parse.run_pending(session_context(db), ai, batch_size=1)
    assert stats == {"done": 3} and ai.batches == [] and ai.singles == 3


async def test_an_answer_the_ai_left_out_is_asked_again_alone(db, monkeypatch):
    await queue_many(db, monkeypatch, 4)
    ai = BatchAi(skip={3})
    stats = await ai_parse.run_pending(session_context(db), ai, batch_size=8, batch_chars=20000)
    assert stats == {"done": 4} and ai.batches == [4] and ai.singles == 1
    assert (await saved_acls(db))["sw-10.0.0.3"] == "3003"


async def test_content_from_another_document_is_thrown_away(db, monkeypatch):
    await queue_many(db, monkeypatch, 3)
    ai = BatchAi(wrong={2})  # 第 2 份答成第 1 份的內容
    await ai_parse.run_pending(session_context(db), ai, batch_size=8, batch_chars=20000)
    acls = await saved_acls(db)
    assert "sw-10.0.0.2" not in acls and acls["sw-10.0.0.1"] == "3001"
    job = (await jobs(db))[1]
    assert job.status == "done" and job.item_count == 0 and "丟棄 1 筆" in job.error


async def test_an_unusable_batch_reply_falls_back_to_one_by_one(db, monkeypatch):
    await queue_many(db, monkeypatch, 3)
    ai = BatchAi(bad_batch=True)
    stats = await ai_parse.run_pending(session_context(db), ai, batch_size=8, batch_chars=20000)
    assert stats == {"done": 3} and ai.batches == [3] and ai.singles == 3


async def test_when_the_service_is_down_the_batch_fails_without_asking_again(db, monkeypatch):
    from app.services.ai_client import AiUnavailable

    await queue_many(db, monkeypatch, 3)
    ai = BatchAi(fail=AiUnavailable("連不上 AI 服務：ConnectError"))
    calls = 0
    original = ai.ask

    async def counting(*args, **kwargs):
        nonlocal calls
        calls += 1
        return await original(*args, **kwargs)

    ai.ask = counting
    stats = await ai_parse.run_pending(session_context(db), ai, batch_size=8, batch_chars=20000)
    assert stats == {"failed": 3} and calls == 1
    assert all("連不上" in j.error for j in await jobs(db))
    assert await saved_acls(db) == {}


# ── 解析器有讀出資料，AI 再核對一次 ──────────────────────────────

DOM_ANSWER = [{
    "interface_name": "Te1/1/1", "temperature": 30.5, "voltage": 3.3,
    "channels": [{"channel": 1, "tx_power": -2.1, "rx_power": -3.4}],
    "tx_power_low": -9.5, "tx_power_high": 0.5,
    "rx_power_low": -14.4, "rx_power_high": 0.5,
}]


def parsed_dom(**changes):
    from app.parsers.protocols import TransceiverData

    return [TransceiverData.model_validate({**DOM_ANSWER[0], **changes})]


async def test_parsed_transceivers_are_still_handed_to_the_ai_to_check():
    async def api(target, name):
        items = ApiItems(parsed_dom())
        items.raw = DOM_RAW
        return items

    result = await collect_item(target_stub(), "get_gbic_details", snmp=unsupported, api=api)

    assert (result.parse_problem, len(result.items), result.raw) == ("verify", 1, DOM_RAW)


async def check(db, monkeypatch, parsed, answer):
    """解析器讀到 parsed、AI 回 answer：回傳（工作, 存下來的光模組列, 系統紀錄）。"""
    logged: list[str] = []

    async def write_log(**entry) -> None:
        logged.append(entry["summary"])

    monkeypatch.setattr("app.services.system_log.write_log", write_log)
    monkeypatch.setattr(ai_parse, "parse_again", lambda *a: parsed)
    target = await make_target(db)
    await save(db, target, ItemResult(
        api_name="get_gbic_details", status="ok", via="api", items=list(parsed),
        raw=DOM_RAW, parse_problem="verify",
    ), monkeypatch)
    await ai_parse.run_pending(session_context(db), FakeAi(answer))
    [job] = await jobs(db)
    async with db() as s:
        latest = (await s.execute(select(LatestCollectionBatch))).scalar_one()
        rows = (
            await s.execute(
                select(TransceiverRecord).where(TransceiverRecord.batch_id == latest.batch_id)
            )
        ).scalars().all()
    return job, rows, logged


async def test_when_the_ai_agrees_nothing_changes(db, monkeypatch):
    job, rows, logged = await check(db, monkeypatch, parsed_dom(), DOM_ANSWER)

    assert (job.status, job.reason, job.saved_batch_id, job.error) == ("done", "verify", None, None)
    assert [r.rx_power_low for r in rows] == [-14.4] and logged == []


async def test_when_the_ai_reads_it_differently_its_answer_is_used_and_noted(db, monkeypatch):
    # 解析器把 Rx 的下限讀成了 Tx 的
    job, rows, logged = await check(db, monkeypatch, parsed_dom(rx_power_low=-9.5), DOM_ANSWER)

    assert job.saved_batch_id is not None and "不一樣" in job.error
    assert [r.rx_power_low for r in rows] == [-14.4]
    assert logged == ["sw-10.0.0.1 的 get_gbic_details：一般解析器和 AI 的結果不一樣，已改用 AI 的結果"]


async def test_an_answer_that_lost_a_module_is_not_used(db, monkeypatch):
    from app.parsers.protocols import TransceiverData

    two = parsed_dom() + [TransceiverData.model_validate({**DOM_ANSWER[0], "interface_name": "Te1/1/2"})]
    job, rows, logged = await check(db, monkeypatch, two, DOM_ANSWER)

    assert job.saved_batch_id is None and "少了介面" in job.error
    assert sorted(r.interface_name.lower() for r in rows) == ["te1/1/1", "te1/1/2"]
    assert len(logged) == 1
