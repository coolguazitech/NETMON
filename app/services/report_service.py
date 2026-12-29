"""驗收報告：和總覽頁同一份驗收結果，整理成可以列印、可以交出去的一頁。

build() 取資料，render() 產生 HTML，device_table() 是設備驗收的表格（匯出 CSV 用）。
"""
from __future__ import annotations

from datetime import datetime, timezone
from html import escape
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.timezone import get_app_timezone
from app.db.models import Device, MaintenanceConfig
from app.services import acceptance, client_timeline, links
from app.services.case_service import VERDICT_FAIL, VERDICT_PENDING

PASSED = "通過"
FAILED = "不通過"
UNFINISHED = "尚未完成"
NO_DATA = "沒有資料"

_STATE_LABELS = {
    acceptance.PASS: "通過", acceptance.FAIL: "不通過", acceptance.PENDING: "待確認",
}


def _local(value: datetime | str | None) -> str:
    if not value:
        return ""
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(get_app_timezone()).strftime("%Y-%m-%d %H:%M")


def conclusion(report: dict[str, Any]) -> str:
    """有任何不通過就是不通過；沒有不通過但還有待確認的是尚未完成。"""
    overall, clients = report["overall"], report["clients"]
    if overall["fail_count"] or clients["fail"]:
        return FAILED
    if overall["pending_count"] or clients["pending"]:
        return UNFINISHED
    if not overall["total_count"] and not clients["total"]:
        return NO_DATA
    # 有東西根本沒驗到，就不能寫「通過」
    setup = report.get("setup") or {}
    scoped = (report.get("devices") or {}).get("in_scope", 0)
    unchecked = (
        (setup.get("version") or {}).get("models_without_standard")
        or (scoped and not setup.get("last_full_collect"))
        or (clients["total"] and scoped and not setup.get("gateways"))
    )
    return UNFINISHED if unchecked else PASSED


def _result_text(unit: dict[str, Any]) -> str:
    label = _STATE_LABELS[unit["state"]]
    return f"已略過（原本{label}）" if unit.get("ignored") else label


async def build(session: AsyncSession, maintenance_id: str) -> dict[str, Any]:
    report = await acceptance.evaluate(session, maintenance_id)
    maintenance = (
        await session.execute(
            select(MaintenanceConfig).where(
                MaintenanceConfig.maintenance_id == maintenance_id,
            )
        )
    ).scalars().first()
    devices = (
        await session.execute(
            select(Device)
            .where(Device.maintenance_id == maintenance_id)
            .order_by(Device.id)
        )
    ).scalars().all()

    # 每台設備每個項目的結果（沒有這個項目的留空）
    by_device: dict[int, dict[str, dict[str, Any]]] = {}
    for key, check in report["checks"].items():
        # 設備清單一台一列：細項（介面、電源…）收成這台的一個結果
        for device_id, unit in acceptance.by_device(check).items():
            by_device.setdefault(device_id, {})[key] = unit

    def entry(device: Device) -> dict[str, Any]:
        return {
            "device": links.device_label(device), "ip": device.ip_address,
            "model": device.model or "", "gateway": bool(device.is_gateway),
            "results": by_device.get(device.id, {}),
        }

    ordered = sorted(devices, key=lambda d: links.device_label(d).lower())
    rows, _ = await client_timeline._ranked(session, maintenance_id, "", "")
    for row in rows:
        row["attention"] = client_timeline._attention(row)
    return {
        "maintenance_id": maintenance_id,
        "name": (maintenance.name if maintenance else None) or "",
        "generated_at": _local(datetime.now(timezone.utc)),
        "conclusion": conclusion(report),
        "report": report,
        "in_scope": [entry(d) for d in ordered if d.in_acceptance],
        "not_in_scope": [entry(d) for d in ordered if not d.in_acceptance],
        # 略過的不算在驗收裡，另外列
        "clients_fail": [r for r in rows if r["verdict"] == VERDICT_FAIL and not r["ignored"]],
        "clients_pending": [
            r for r in rows if r["verdict"] == VERDICT_PENDING and not r["ignored"]
        ],
        "clients_ignored": [r for r in rows if r["ignored"]],
    }


async def device_table(session: AsyncSession, maintenance_id: str) -> list[list[str]]:
    """設備驗收：每台設備每個項目一列（第一列是標題）。"""
    data = await build(session, maintenance_id)
    safe = client_timeline._safe
    table = [["設備", "IP", "型號", "項目", "結果", "原因", "AI"]]
    for device in data["in_scope"]:
        for key, title in acceptance.CHECKS:
            unit = device["results"].get(key)
            if unit is None:
                continue
            table.append([
                safe(device["device"]), device["ip"], safe(device["model"]), title,
                _result_text(unit), safe(unit["reason"]), unit.get("ai") or "",
            ])
    return table


# ── HTML ─────────────────────────────────────────────────────────

_STYLE = """
*{box-sizing:border-box}
body{margin:0;padding:2rem;background:#f1f5f9;color:#0f172a;
 font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang TC","Microsoft JhengHei",sans-serif;
 font-size:14px;line-height:1.5}
.page{max-width:1100px;margin:0 auto;background:#fff;padding:2rem 2.5rem;border:1px solid #e2e8f0;border-radius:8px}
h1{font-size:1.6rem;margin:0 0 .25rem}
h2{font-size:1.15rem;margin:2rem 0 .6rem;padding-bottom:.3rem;border-bottom:2px solid #e2e8f0}
h3{font-size:.95rem;margin:1.2rem 0 .4rem}
.meta{color:#475569;font-size:.85rem}
.verdict{display:inline-block;margin:1rem 0 .25rem;padding:.4rem 1.1rem;border-radius:6px;font-size:1.25rem;font-weight:700;border:2px solid}
.v-pass{color:#047857;border-color:#047857;background:#ecfdf5}
.v-fail{color:#b91c1c;border-color:#b91c1c;background:#fef2f2}
.v-wait{color:#b45309;border-color:#b45309;background:#fffbeb}
table{width:100%;border-collapse:collapse;margin:.3rem 0 .8rem}
th,td{text-align:left;padding:.3rem .5rem;border-bottom:1px solid #e2e8f0;vertical-align:top}
th{font-size:.8rem;color:#475569;background:#f8fafc;white-space:nowrap}
td.num,th.num{text-align:right;font-variant-numeric:tabular-nums}
td.name{white-space:nowrap}
td.mono{font-family:ui-monospace,Menlo,Consolas,monospace;font-size:.85em;white-space:nowrap}
.pass{color:#047857}.fail{color:#b91c1c;font-weight:600}.wait{color:#b45309}.skip{color:#64748b}
.none{color:#94a3b8}
td.pass,td.fail,td.wait,td.skip{white-space:nowrap}
.note{color:#475569;font-size:.85rem;margin:.2rem 0}
ul{margin:.3rem 0;padding-left:1.3rem}
footer{margin-top:2rem;padding-top:.8rem;border-top:1px solid #e2e8f0;color:#64748b;font-size:.8rem}
@media print{body{background:#fff;padding:0}.page{border:0;padding:0;max-width:none}
 h2{break-after:avoid}tr{break-inside:avoid}}
"""

_CELL = {
    acceptance.PASS: ("pass", "通過"), acceptance.FAIL: ("fail", "不通過"),
    acceptance.PENDING: ("wait", "待確認"),
}


def _table(headers: list[str], rows: list[list[str]], test: str = "") -> str:
    """rows 的每一格是已經處理好的 <td>…</td>。"""
    head = "".join(
        f'<th class="num">{escape(h[1:])}</th>' if h.startswith("#") else f"<th>{escape(h)}</th>"
        for h in headers
    )
    body = "".join(f"<tr>{''.join(row)}</tr>" for row in rows)
    attr = f' data-test="{test}"' if test else ""
    return f"<table{attr}><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def _td(text: Any, cls: str = "") -> str:
    attr = f' class="{cls}"' if cls else ""
    return f"<td{attr}>{escape('' if text is None else str(text))}</td>"


def _unit_rows(units: list[dict[str, Any]]) -> list[list[str]]:
    rows = []
    for unit in units:
        reason = unit["reason"] + (f"（{unit['ai']}）" if unit.get("ai") else "")
        rows.append([
            _td(unit["device"], "name"), _td(unit["ip"], "mono"),
            _td(unit.get("part") or "", "mono"), _td(reason),
        ])
    return rows


def _client_rows(clients: list[dict[str, Any]]) -> list[list[str]]:
    return [
        [
            _td(row["mac_address"], "mono"), _td(row["ip_address"] or "沒有 IP", "mono"),
            _td(row["description"] or ""), _td(row["attention"]),
        ]
        for row in clients
    ]


def render(data: dict[str, Any]) -> str:
    report = data["report"]
    overall, clients, setup = report["overall"], report["clients"], report["setup"]
    verdict = data["conclusion"]
    verdict_class = {PASSED: "v-pass", FAILED: "v-fail"}.get(verdict, "v-wait")
    title = data["name"] or data["maintenance_id"]
    out: list[str] = []
    add = out.append

    add(f"<h1>驗收報告</h1>")
    add(
        f'<div class="meta">專案：<b>{escape(title)}</b>'
        + (f"（{escape(data['maintenance_id'])}）" if data["name"] else "")
        + f"　產生時間：{escape(data['generated_at'])}"
        + "　設備資料時間："
        + (escape(_local(setup.get("last_full_collect"))) or "還沒有完整撈取過")
        + "</div>"
    )
    add(f'<div class="verdict {verdict_class}" data-test="conclusion">{escape(verdict)}</div>')
    summary = [
        f"設備驗收 {overall['total_count']} 項：通過 {overall['pass_count']}、"
        f"不通過 {overall['fail_count']}、待確認 {overall['pending_count']}",
        f"客戶端 {clients['total']} 個：通過 {clients['pass_count']}"
        f"（其中換位置 {clients['moved']}）、不通過 {clients['fail']}、待確認 {clients['pending']}"
        + (f"；另外略過 {clients['ignored']} 個不計" if clients.get("ignored") else ""),
    ]
    add('<div class="note" data-test="summary">' + "；".join(escape(s) for s in summary) + "</div>")

    # ── 設備驗收 ──
    add("<h2>設備驗收</h2>")
    add(
        f'<div class="note">列入驗收 {report["devices"]["in_scope"]} 台'
        f'，不列入 {report["devices"]["not_in_scope"]} 台。'
        "已略過的項目算通過，下面另外列出。</div>"
    )
    add(_table(
        ["項目", "#總數", "#通過", "#不通過", "#待確認", "#已略過"],
        [
            [
                _td(check["title"]), _td(check["total_count"], "num"),
                _td(check["pass_count"], "num pass"),
                _td(check["fail_count"], "num fail" if check["fail_count"] else "num"),
                _td(check["pending_count"], "num wait" if check["pending_count"] else "num"),
                _td(check["ignored_count"], "num skip"),
            ]
            for check in report["checks"].values()
        ],
        "check-counts",
    ))
    for key, check in report["checks"].items():
        groups = (
            ("不通過", "fail", [u for u in check["items"] if not u["ignored"] and u["state"] == acceptance.FAIL]),
            ("待確認", "wait", [u for u in check["items"] if not u["ignored"] and u["state"] == acceptance.PENDING]),
            ("已略過", "skip", [u for u in check["items"] if u["ignored"]]),
        )
        if not any(units for _, _, units in groups):
            continue
        add(f'<section data-test="check-{key}">')
        for label, cls, units in groups:
            if units:
                add(f'<h3>{escape(check["title"])}：<span class="{cls}">{label} {len(units)}</span></h3>')
                add(_table(["設備", "IP", "細項", "原因"], _unit_rows(units)))
        add("</section>")

    # ── 客戶端驗收 ──
    add("<h2>客戶端驗收</h2>")
    add(_table(
        ["#總數", "#沒變", "#換位置（通過）", "#不通過", "#待確認", "#已略過"],
        [[
            _td(clients["total"], "num"), _td(clients["ok"], "num pass"),
            _td(clients["moved"], "num pass"),
            _td(clients["fail"], "num fail" if clients["fail"] else "num"),
            _td(clients["pending"], "num wait" if clients["pending"] else "num"),
            _td(len(data["clients_ignored"]), "num skip"),
        ]],
        "client-counts",
    ))
    add('<div class="note">這裡只列不通過、待確認和已略過的；完整清單請在「客戶端」頁匯出 CSV。</div>')
    for label, cls, key in (
        ("不通過", "fail", "clients_fail"), ("待確認", "wait", "clients_pending"),
        ("已略過", "skip", "clients_ignored"),
    ):
        if data[key]:
            add(f'<section data-test="{key.replace("_", "-")}">')
            add(f'<h3><span class="{cls}">{label} {len(data[key])}</span></h3>')
            add(_table(["MAC", "IP", "說明", "狀況"], _client_rows(data[key])))
            add("</section>")

    # ── 設備清單 ──
    add("<h2>設備清單</h2>")
    titles = [title for _, title in acceptance.CHECKS]

    def matrix(device: dict[str, Any]) -> list[str]:
        cells = [
            _td(device["device"] + ("（Router）" if device["gateway"] else ""), "name"),
            _td(device["ip"], "mono"), _td(device["model"]),
        ]
        for key, _ in acceptance.CHECKS:
            unit = device["results"].get(key)
            if unit is None:
                cells.append(_td("—", "none"))
            elif unit.get("ignored"):
                cells.append(_td("略過", "skip"))
            else:
                cls, text = _CELL[unit["state"]]
                cells.append(_td(text, cls))
        return cells

    add(f"<h3>列入驗收（{len(data['in_scope'])} 台）</h3>")
    add(_table(["設備", "IP", "型號", *titles], [matrix(d) for d in data["in_scope"]], "devices"))
    if data["not_in_scope"]:
        add(f"<h3>不列入驗收（{len(data['not_in_scope'])} 台）</h3>")
        add(_table(
            ["設備", "IP", "型號"],
            [[_td(d["device"], "name"), _td(d["ip"], "mono"), _td(d["model"])] for d in data["not_in_scope"]],
            "devices-excluded",
        ))

    # ── 附註 ──
    notes: list[str] = []
    without = setup["version"]["models_without_standard"]
    if without:
        notes.append("這些型號還沒設定版本標準，版本無法判定：" + "、".join(without))
    link_counts = setup["links"]
    if link_counts.get("to_confirm"):
        notes.append(f"有 {link_counts['to_confirm']} 台設備的 UPLINK 還沒有人核對")
    if not setup["gateways"]:
        notes.append("還沒有指定 Router：客戶端的 IP 查不到，也不會 Ping")
    for check in report["checks"].values():
        if check["ai_count"]:
            notes.append(f"{check['title']}：有 {check['ai_count']} 台的結果有 AI 參與（AI 判定或 AI 解析）")
    if clients.get("ai"):
        notes.append(f"客戶端：有 {clients['ai']} 個的 ACL 或 IP 是 AI 從設備輸出解析出來的")
    waiting = setup["ai"]["waiting_parse"] + setup["ai"]["waiting_version"]
    if waiting:
        notes.append(f"還有 {waiting} 筆資料在等 AI 處理，結果可能還會變")
    if clients.get("no_ip"):
        notes.append(f"有 {clients['no_ip']} 個客戶端沒有 IP（沒辦法 Ping，算待確認）")
    if clients.get("uncertain"):
        notes.append(f"有 {clients['uncertain']} 個客戶端位置不確定（同時出現在不只一個介面）")
    if notes:
        add('<h2>附註</h2><ul data-test="notes">')
        out.extend(f"<li>{escape(n)}</li>" for n in notes)
        add("</ul>")

    add("<footer>由系統依最新撈取的資料自動產生。</footer>")
    return (
        '<!DOCTYPE html>\n<html lang="zh-Hant"><head><meta charset="UTF-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1.0">'
        f"<title>驗收報告 - {escape(title)}</title><style>{_STYLE}</style></head>"
        f'<body><div class="page">{"".join(out)}</div></body></html>'
    )


async def html_report(session: AsyncSession, maintenance_id: str) -> str:
    return render(await build(session, maintenance_id))
