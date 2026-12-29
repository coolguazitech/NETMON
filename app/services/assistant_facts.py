"""小助手回答「哪一台、為什麼」用的現況：把驗收結果和客戶端清單整理成幾行文字。

只放畫面上本來就看得到的東西（名稱、位址、狀態、原因），不放任何密碼或金鑰。
有問題的全部列出（有上限）；問題裡提到的設備、MAC、IP 另外查出來，沒問題的也會列。
"""
from __future__ import annotations

import re
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.services import acceptance, client_timeline

# 每一段最多列幾筆：太多的話 AI 讀不完，也會超過它一次能吃的長度
MAX_DEVICE_LINES = 40
MAX_CLIENT_LINES = 20
MAX_NAMED = 5

_STATE = {acceptance.FAIL: "不通過", acceptance.PENDING: "待確認", acceptance.PASS: "通過"}
_HEX = "0-9A-Fa-f"
_MAC = re.compile(
    rf"(?<![{_HEX}])(?:[{_HEX}]{{2}}[:. -]){{5}}[{_HEX}]{{2}}(?![{_HEX}])"
    rf"|(?<![{_HEX}.])(?:[{_HEX}]{{4}}[.-]){{2}}[{_HEX}]{{4}}(?![{_HEX}.-])"
    rf"|(?<![{_HEX}])[{_HEX}]{{6}}-[{_HEX}]{{6}}(?![{_HEX}])"
)
_IPV4 = re.compile(r"(?<!\d)(?:\d{1,3}\.){3}\d{1,3}(?!\d)")
# 問題裡長得像設備名稱（或名稱的一段）的字
_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{3,}")


def _state_of(item: dict[str, Any]) -> str:
    return "已略過" if item.get("ignored") else _STATE.get(item["state"], item["state"])


def _with_reason(text: str, reason: Any) -> str:
    reason = str(reason or "").strip()
    return f"{text}（{reason}）" if reason else text


def device_lines(report: dict[str, Any], text: str) -> list[str]:
    checks = report.get("checks") or {}
    lines = [f"設備：列入驗收 {report['devices']['in_scope']} 台。"]
    tally = []
    for check in checks.values():
        tally.append(
            f"{check['title']} 通過{check['pass_count']}"
            f"／不通過{check['fail_count']}／待確認{check['pending_count']}"
        )
    if tally:
        lines.append("各項目：" + "；".join(tally))

    problems = [
        f"- {item['device']}（{item['ip']}）{check['title']} "
        + (f"{item['part']} " if item.get("part") else "")
        + _with_reason(_STATE[item["state"]], item.get("reason"))
        for check in checks.values()
        for item in check["items"]
        if not item.get("ignored") and item["state"] in (acceptance.FAIL, acceptance.PENDING)
    ]
    # 不通過的排前面
    problems.sort(key=lambda line: "不通過" not in line)
    if problems:
        lines.append("有問題的設備項目：")
        lines += problems[:MAX_DEVICE_LINES]
        if len(problems) > MAX_DEVICE_LINES:
            lines.append(f"（還有 {len(problems) - MAX_DEVICE_LINES} 筆沒列出，到「總覽」點卡片看全部）")
    else:
        lines.append("設備的驗收項目目前沒有不通過或待確認的。")

    named = _named_devices(checks, text)
    if named:
        lines.append("問題裡提到的設備，每一項的結果：")
        for label, results in named:
            lines.append(f"- {label}：" + "；".join(results))
    return lines


def _named_devices(
    checks: dict[str, Any], text: str,
) -> list[tuple[str, list[str]]]:
    lowered = text.lower()
    tokens = {t.lower() for t in _TOKEN.findall(text)}
    addresses = set(_IPV4.findall(text))
    found: dict[int, tuple[str, list[str]]] = {}
    for check in checks.values():
        # 一台設備一個結果：細項（介面、電源…）有問題的才寫進原因
        for item in acceptance.by_device({"passed": [], **check}).values():
            name, ip = str(item["device"]), str(item["ip"])
            mentioned = (
                ip in addresses
                or name.lower() in lowered
                or any(t in name.lower() for t in tokens)
            )
            if not mentioned:
                continue
            entry = found.setdefault(item["device_id"], (f"{name}（{ip}）", []))
            entry[1].append(f"{check['title']} " + _with_reason(_state_of(item), item.get("reason")))
    return list(found.values())[:MAX_NAMED]


def _client_line(row: dict[str, Any]) -> str:
    notes = []
    if row["ping"] == "fail":
        notes.append("現在 Ping 不通")
    elif row["ping"] == "none":
        notes.append("沒有 Ping 結果" if row.get("ip_address") else "沒有 IP，沒辦法 Ping")
    else:
        notes.append("Ping 通")
    for label, change in (row.get("changes") or {}).items():
        notes.append(f"{label} {change['from'] or '沒有值'} → {change['to'] or '沒有值'}")
    if row.get("missing"):
        notes.append("這次沒看到")
    if row.get("outside"):
        notes.append("不在這批設備底下")
    if row.get("moved"):
        notes.append("換了位置（不影響驗收）")
    if row.get("switch_hostname"):
        notes.append(f"接在 {row['switch_hostname']} {row.get('interface_name') or ''}".strip())
    if row.get("ignored"):
        notes.append("已略過")
    if row.get("watchers"):
        notes.append(f"{row['watchers']} 人關注")
    if row.get("note_count"):
        notes.append(f"備註 {row['note_count']} 則")
    status = client_timeline.STATUS_LABELS.get(row["status"], row["status"])
    return f"- {row['mac_address']}（{row.get('ip_address') or '沒有 IP'}）{status}：" + "；".join(notes)


async def client_lines(session: AsyncSession, maintenance_id: str, text: str) -> list[str]:
    lines: list[str] = []
    seen: set[str] = set()
    for status in (client_timeline.STATUS_FAIL, client_timeline.STATUS_PENDING):
        page = await client_timeline.list_clients(
            session, maintenance_id, status=status, limit=MAX_CLIENT_LINES, columns=1,
        )
        if not lines:
            counts = page["counts"]
            lines.append("客戶端：" + "、".join(
                f"{label} {counts.get(key, 0)}"
                for key, label in client_timeline.STATUS_LABELS.items()
            ) + "。")
        if not page["items"]:
            continue
        lines.append(f"{client_timeline.STATUS_LABELS[status]}的客戶端：")
        for row in page["items"]:
            seen.add(row["mac_address"])
            lines.append(_client_line(row))
        if page["total"] > len(page["items"]):
            lines.append(f"（還有 {page['total'] - len(page['items'])} 個沒列出，到「客戶端」頁看全部）")

    named: list[str] = []
    # MAC 不管問的人怎麼寫，都換成清單裡存的寫法再找
    macs = [
        ":".join(digits[i:i + 2] for i in range(0, 12, 2))
        for digits in (re.sub(rf"[^{_HEX}]", "", m).upper() for m in _MAC.findall(text))
    ]
    for token in [*macs, *_IPV4.findall(text)][:MAX_NAMED]:
        page = await client_timeline.list_clients(
            session, maintenance_id, search=token, limit=3, columns=1,
        )
        for row in page["items"]:
            if row["mac_address"] not in seen:
                seen.add(row["mac_address"])
                named.append(_client_line(row))
    if named:
        lines.append("問題裡提到的客戶端：")
        lines += named
    return lines


async def gather(
    session: AsyncSession, maintenance_id: str, text: str,
    report: dict[str, Any] | None = None,
) -> str:
    """text：這次的問題加上前幾句，用來認出提到了哪些設備和客戶端。"""
    if report is None:
        report = await acceptance.evaluate(session, maintenance_id)
    lines = device_lines(report, text)
    lines.append("")
    lines += await client_lines(session, maintenance_id, text)
    return "\n".join(lines)
