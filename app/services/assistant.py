"""小助手：目前有哪些事要人注意（規則算的），以及用 AI 整理重點、回答怎麼用。

提醒本身不靠 AI：AI 沒設定或連不上時照樣有。
回答問題時，除了使用說明和提醒，還會附上目前有問題的設備和客戶端（名稱、位址、
狀態、原因），所以問得到「哪一台、為什麼」。這些都是畫面上本來就有的，不含任何密碼或金鑰。
"""
from __future__ import annotations

import hashlib
import logging
import time
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import MaintenanceConfig
from app.services import acceptance, assistant_facts, auto_collect
from app.services.ai_client import AiUnavailable

logger = logging.getLogger(__name__)

BAD = "bad"
WARN = "warn"
INFO = "info"
_ORDER = {BAD: 0, WARN: 1, INFO: 2}

MAX_QUESTION = 500
MAX_HISTORY = 6
# 每個開著的畫面每分鐘都來問一次：同一個專案的結果短時間內共用，不重算
CACHE_SECONDS = 20
# 設備資料超過這麼久沒更新就提醒（自動撈取停了、或一直失敗）
STALE_HOURS = 3

GUIDE = """你是維修驗收系統裡的小助手，名字叫 Ora。用繁體中文回答，簡短、直接；要列好幾台時一行一個。

你能回答三種問題：
- 這個系統怎麼用：照下面的說明回答。
- 這個專案的設備和客戶端現在怎樣（哪一台有問題、為什麼、某個 MAC 接在哪）：只能根據最後面「目前的狀況」裡的資料回答，照實引用名稱、位址和原因。那裡沒有的就說這裡查不到，並告訴對方到哪一頁看；不要猜、不要編數字。
- 一般的網路知識（協定、名詞、指令、怎麼排查）：照你知道的回答，和現況有關就一起講。沒把握就說沒把握。

這個系統怎麼用：
0. 專案建好後先到「設備」加入 IP，然後做第一次快照（按「撈取全部」；加入 IP 時也會自動做一次）。第一次快照就是維修前的基準。做過之後系統才會照「自動撈取」設定的頻率自己撈，也可以隨時手動撈；Ping 一直自動在跑，不用設定。沒有暫停；專案數量有上限，做完請 root 刪除。
1. 「設備」頁：選廠區，按「加入 IP」，把 IP 貼進「設備 IP 清單」，會提供 ARP 的 Router 另外貼進「Router IP 清單」，再按「撈取全部」。系統會自己撈版本、風扇、電源、光模組、介面錯誤、鄰居、MAC 表；之後照設定的間隔自動撈。
2. 版本：每個型號設一條標準版本。和標準一模一樣的直接算符合，其他由 AI 判；AI 也看不準的列為「待確認」，在總覽的版本明細可以按「算符合 / 算不符合」。
3. UPLINK：系統把每台設備往上游的連線照實列出來，依可疑程度排好；哪兩台是一對上游由系統自己推測，推測得不對可以在「上游對」那一行改。正常的可以整批通過；紅色是可疑、黃色是留意，出問題的那一格會直接上色。按「不通過」時要選每一組應該接到哪一台，還沒看到正確的那一台就選「目前都沒看到正確的鄰居」；之後它出現了，這台會回到待確認。
4. 「客戶端」頁：以 MAC 為準，比較維修前後，分三種狀態。不通過 = 以前 Ping 得到、現在 Ping 不到。待確認 = Ping 得到但 VLAN、連線、速率、雙工、ACL 和第一次不一樣（或後來沒有值），或是從來沒 Ping 通過、沒有 IP。通過 = Ping 得到而且這些都一樣。換了交換器或介面只會標出來，不影響通過與否。確認沒問題的可以按「通過」，先不管的按「略過」。
5. 不用驗收的東西有三種做法：整台設備不驗收，在「設備」頁點那一台的「明細」按「不列入驗收」；某台設備的某一項不驗收，在總覽明細勾「略過這項」（算通過）；客戶端不驗收，在「客戶端」勾選後按「略過所選」（不列入統計）。
6. 「總覽」頁：每個驗收項目一張卡片，紅色是有不通過、黃色是有待確認，點卡片看是哪幾台、原因是什麼。全部通過的項目縮成下面的小標籤。標題旁邊可以匯出報告。
7. 設備的「待確認」可能是等你核對、等 AI、或這次沒撈到。
8. 介面錯誤是和基準比有沒有增加；確認沒問題可以按「重新起算」。
9. 「設備」頁的角色欄是紅色，表示那台的名稱不符合命名規則，系統認不出它的角色。
10. 版本、ACL、光模組一直沒有資料，通常是 SSH 帳密沒設、不對，或系統連不到設備的 SSH，請找 root 看日誌。
11. 總覽的趨勢圖每 10 分鐘記一點；剛啟用的專案要等一下才有線。
12. 客戶端的處理狀況可以寫備註：到「客戶端」點那一列，右邊面板最下面的「備註」。誰都可以寫（訪客也可以，進入時取的名字會記在備註上）；自己寫的可以改、可以刪，root 和這個專案的負責人 可以改刪所有備註。
13. 身分有三種：root（帳號密碼登入，可以建立專案和專案負責人 的帳號，所有專案都能改）、專案負責人（只能改自己的專案）、訪客（不用帳號，進來取個名字，可以選任何專案看，只能看和寫備註）。右上角可以切換要看的專案，標「唯讀」表示這個專案你不能改。
15. 有問題的客戶端不用指派：誰在處理就到「客戶端」點那一列按「關注」，大家就看得到誰在關注。越多人關注、備註越多的排越前面。問題排除、驗收通過之後，它自己會排到後面。
14. 對系統有建議，點我面板下方的「給開發者建議」寫下來，開發者會看到。

顏色：紅 = 不通過或可疑（包含指標變了、突然沒資料）；黃 = 待確認、留意；綠 = 通過；灰 = 不影響驗收。
"""

BRIEF_PROMPT = (
    "下面是維修驗收系統目前要人注意的事項（已依嚴重程度排序）。"
    "用繁體中文寫最多三句話，告訴忙碌的工程師現在最該先處理哪一兩件、為什麼。"
    "只能用下面列出的資訊，不要加數字以外的推測，不要客套話。"
)

def _version_not_set(setup: dict[str, Any]) -> list[str]:
    """還沒設版本標準的型號。

    標準留空 = 這個型號不檢查，所以只要已經設過任何一個型號，剩下留空的就當成是故意的，
    不再一直提醒；一個都沒設才算「還沒設定」。
    """
    version = setup["version"]
    without = list(version["models_without_standard"])
    total = version.get("models")
    if total is not None and len(without) < total:
        return []
    return without


def _alert(
    key: str, level: str, title: str, to: str, members: Any = (), count: int = 0,
) -> dict[str, Any]:
    """sig 用來認「這則是不是使用者看過的那一則」：成員或數量變了就算新的。"""
    basis = ",".join(str(m) for m in sorted(members)) or str(count)
    return {
        "key": key, "level": level, "title": title, "to": to,
        "sig": hashlib.sha1(f"{key}|{basis}".encode()).hexdigest()[:12],
    }


def _hours_since(iso: str | None, now: datetime) -> float | None:
    if not iso:
        return None
    try:
        then = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return None
    if then.tzinfo is None:
        then = then.replace(tzinfo=timezone.utc)
    return (now - then).total_seconds() / 3600


def build_alerts(
    report: dict[str, Any], *, paused: bool = False, now: datetime | None = None,
    interval_minutes: int | None = None,
) -> list[dict[str, Any]]:
    """從驗收結果整理出要人注意的事項，最嚴重的在前。"""
    found: list[dict[str, Any]] = []
    now = now or datetime.now(timezone.utc)
    setup = report["setup"]
    in_scope = report["devices"]["in_scope"]

    if paused:
        found.append(_alert(
            "state:paused", WARN, "這個專案暫停中：畫面上的資料不會更新", "/",
        ))

    clients = report["clients"]
    # 略過的不提醒：使用者已經說過先不管它
    waiting = clients.get("open") or {"fail": clients["fail"], "pending": clients["pending"]}
    if waiting["fail"]:
        found.append(_alert(
            "clients:fail", BAD,
            f"客戶端 {waiting['fail']} 個不通過（以前 Ping 得到，現在不通）",
            "/clients?show=fail",
            # 一個好了、另一個壞了，數量一樣也要算新的
            [clients["fail_sig"]] if clients.get("fail_sig") else (), waiting["fail"],
        ))
    if waiting["pending"]:
        found.append(_alert(
            "clients:pending", WARN, f"客戶端 {waiting['pending']} 個待確認",
            "/clients?show=pending", count=waiting["pending"],
        ))

    # 連不到的設備只講一次（Ping 不通）；它其他項目「沒資料」是同一件事，不重複提醒
    unreachable = {
        u["device_id"] for u in report["checks"].get("ping", {}).get("items", [])
        if not u["ignored"] and u["state"] == acceptance.FAIL
    }
    for key, check in report["checks"].items():
        active = [u for u in check["items"] if not u["ignored"]]
        failed = [u for u in active if u["state"] == acceptance.FAIL]
        waiting = [
            u for u in active
            if u["state"] != acceptance.FAIL and (key == "ping" or u["device_id"] not in unreachable)
        ]

        if failed:
            found.append(_alert(
                f"check:{key}:fail", BAD,
                f"{check['title']} {len({u['device_id'] for u in failed})} 台不通過",
                f"/?check={key}&show=fail", sorted({u["device_id"] for u in failed}),
            ))
        if waiting:
            found.append(_alert(
                f"check:{key}:pending", WARN,
                f"{check['title']} {len({u['device_id'] for u in waiting})} 台待確認",
                f"/?check={key}&show=pending", sorted({u["device_id"] for u in waiting}),
            ))

    links_state = setup.get("links") or {}
    if links_state.get("changed"):
        found.append(_alert(
            "uplink:changed", BAD,
            f"UPLINK {links_state['changed']} 台跟你核對時不一樣了", "/?check=uplink&show=pending",
            count=links_state["changed"],
        ))

    age = _hours_since(setup.get("last_full_collect"), now)
    if in_scope and not paused:
        if age is None:
            found.append(_alert(
                "collect:never", BAD,
                "還沒做第一次快照（維修前的基準）：到「設備」按「撈取全部」，之後才會自動撈",
                "/inventory",
            ))
        elif interval_minutes != 0 and age >= max(
            STALE_HOURS, 2 * (interval_minutes or 0) / 60,
        ):
            # 使用者關掉自動撈取（0）就不提醒；間隔設得長，門檻跟著放寬
            found.append(_alert(
                "collect:stale", WARN,
                f"設備資料已經 {int(age)} 小時沒更新：自動撈取可能停了", "/inventory",
                # 每多一小時不重複提醒，只在跨過門檻那次講
            ))

    if setup.get("list_changed") and not paused:
        found.append(_alert(
            "collect:list_changed", WARN,
            "設備清單改過，資料還是改之前的：調整完到「設備」按「撈取全部」", "/inventory",
        ))

    ai = setup.get("ai") or {}
    stuck = (ai.get("waiting_parse") or 0) + (ai.get("waiting_version") or 0)
    if stuck and not ai.get("enabled"):
        found.append(_alert(
            "ai:off", WARN, f"{stuck} 筆資料在等 AI，但 AI 沒有開：這些項目不會有結果", "/",
            count=stuck,
        ))

    if in_scope and not setup["gateways"]:
        found.append(_alert(
            "setup:gateway", WARN, "還沒有 Router：客戶端會沒有 IP、不會 Ping", "/inventory",
        ))
    wrong_role = setup.get("gateways_wrong_role") or []
    if wrong_role:
        found.append(_alert(
            "setup:gateway_role", BAD, f"{len(wrong_role)} 台 Router 的角色不是 RT",
            "/inventory", wrong_role,
        ))
    without = _version_not_set(setup)
    if without:
        found.append(_alert(
            "setup:version", WARN, f"{len(without)} 個型號還沒設標準版本", "/?check=version", without,
        ))
    unmarked = links_state.get("unmarked_gateways") or []
    if unmarked:
        found.append(_alert(
            "setup:gateway_pair", WARN, f"{len(unmarked)} 台設備和 Router 是一對，卻沒有列為 Router",
            "/?check=uplink", unmarked,
        ))
    replaced = setup["replaced"]
    if replaced:
        found.append(_alert(
            "setup:replaced", INFO, f"{len(replaced)} 台設備看起來被換掉了，可以移出驗收",
            "/", [r["hostname"] for r in replaced],
        ))

    found.sort(key=lambda a: _ORDER[a["level"]])
    return found


# 和「客戶端」頁的分類、順序、叫法一樣


def build_steps(report: dict[str, Any]) -> list[dict[str, Any]]:
    """一個專案開始時照順序要做的三件事，每一件還差什麼。第一件沒做完的是「下一步」。

    只管「準備好了沒」。準備好之後才出現的狀況（不通過、核對後又變了、你判定不通過的）
    是一般的問題，列在「要注意的事」，不會讓步驟退回沒做完。
    """
    setup = report["setup"]
    links = setup.get("links") or {}
    in_scope = report["devices"]["in_scope"]

    def todo(key: str, text: str, to: str) -> dict[str, str]:
        return {"key": key, "text": text, "to": to}

    devices: list[dict[str, str]] = []
    unmarked = links.get("unmarked_gateways") or []
    if not in_scope:
        devices.append(todo("devices", "到「設備」加入 IP 並撈取", "/inventory"))
    elif not setup.get("last_full_collect"):
        devices.append(todo(
            "baseline", "還沒做第一次快照（維修前的基準）：到「設備」按「撈取全部」", "/inventory",
        ))
    elif setup["gateways"] == 0:
        devices.append(todo(
            "gateways",
            "還沒有 Router：到「設備」把 Router 的 IP 填進「Router IP 清單」，不然客戶端會沒有 IP",
            "/inventory",
        ))
    elif setup.get("gateways_wrong_role"):
        devices.append(todo(
            "gateway-role",
            f"{'、'.join(setup['gateways_wrong_role'])} 被列為 Router，但角色不是 RT：到「設備」取消它的 Router",
            "/inventory",
        ))
    elif unmarked:
        devices.append(todo(
            "gateway-pair",
            f"{'、'.join(unmarked)} 和現有的 Router 是一對，請把它也加進「Router IP 清單」",
            "/inventory",
        ))
    elif setup["gateways"] == 1 and in_scope > 1:
        devices.append(todo(
            "gateway-pair",
            "Router 只有 1 台：是一對時兩台都要填（Router 也汰換時，新舊四台都要）",
            "/inventory",
        ))

    version: list[dict[str, str]] = []
    without = _version_not_set(setup)
    if without:
        version.append(todo("version", f"{len(without)} 個型號還沒設定", "/?check=version"))
    blank = len(setup["version"]["models_without_standard"])
    version_done = f"{blank} 個型號留空，不檢查版本" if blank else "每個型號都設定了"

    uplink: list[dict[str, str]] = []
    to_uplink = "/?check=uplink&show=pending"
    # 可疑的也在等你核對的那幾台裡：寫成一句，不要像是兩批
    if links.get("to_confirm"):
        suspect = f"（其中 {links['suspect']} 台可疑）" if links.get("suspect") else ""
        uplink.append(todo("links", f"{links['to_confirm']} 台等你核對{suspect}", to_uplink))
    elif links.get("suspect"):
        uplink.append(todo(
            "uplink-suspect", f"{links['suspect']} 台的 UPLINK 被標成可疑", to_uplink,
        ))
    if setup["gateways"] != 0 and links.get("no_upstream"):
        uplink.append(todo(
            "upstream", f"{links['no_upstream']} 台設備沒有看到 UPLINK", to_uplink,
        ))

    steps = [
        ("devices", "加入設備並撈取", devices, f"{in_scope} 台列入驗收"),
        ("version", "設定版本標準", version, version_done),
        ("uplink", "核對 UPLINK", uplink, "都核對過了"),
    ]
    out: list[dict[str, Any]] = []
    current_found = False
    for key, title, todos, summary in steps:
        # 還沒有設備時，後面的步驟都還不能做
        done = not todos and (key == "devices" or in_scope > 0)
        current = not done and not current_found
        current_found = current_found or current
        out.append({
            "key": key, "title": title, "done": done, "current": current,
            "summary": summary if done else "", "todos": todos,
        })
    return out


_cache: dict[str, tuple[float, dict[str, Any]]] = {}


async def overview(
    session: AsyncSession, maintenance_id: str, fresh: bool = False,
) -> dict[str, Any]:
    """fresh：使用者剛改了東西，不要給他 20 秒前算的結果。"""
    kept = None if fresh else _cache.get(maintenance_id)
    if kept and time.monotonic() - kept[0] < CACHE_SECONDS:
        return kept[1]
    report = await acceptance.evaluate(session, maintenance_id)
    maintenance = (
        await session.execute(
            select(MaintenanceConfig).where(
                MaintenanceConfig.maintenance_id == maintenance_id,
            )
        )
    ).scalars().first()
    interval = auto_collect.full_minutes_of(maintenance) if maintenance else None
    active = maintenance.is_active if maintenance else None
    result = {
        "alerts": build_alerts(
            report, paused=active is False, interval_minutes=interval,
        ),
        "steps": build_steps(report),
        "ai_enabled": bool(report["setup"]["ai"]["enabled"]),
        "last_full_collect": report["setup"]["last_full_collect"],
    }
    _cache[maintenance_id] = (time.monotonic(), result)
    return result


def _lines(alerts: list[dict[str, Any]]) -> str:
    if not alerts:
        return "目前沒有要注意的事項。"
    words = {BAD: "不通過", WARN: "待確認", INFO: "提醒"}
    return "\n".join(f"- [{words[a['level']]}] {a['title']}" for a in alerts)


_briefs: dict[str, tuple[str, str]] = {}


async def brief(session: AsyncSession, maintenance_id: str, ai: Any) -> str:
    """請 AI 把目前的提醒濃縮成兩三句。送出去的只有項目名稱和數量。"""
    if not ai.enabled:
        raise AiUnavailable("AI 服務未設定")
    alerts = (await overview(session, maintenance_id))["alerts"]
    if not alerts:
        return "目前沒有要注意的事項。"
    # 狀況沒變就用上一次的回答，不重問
    state = ",".join(a["sig"] for a in alerts)
    kept = _briefs.get(maintenance_id)
    if kept and kept[0] == state:
        return kept[1]
    # 等 AI 的時候不佔著資料庫連線
    await session.close()
    reply = await ai.chat([
        {"role": "system", "content": BRIEF_PROMPT},
        {"role": "user", "content": _lines(alerts)},
    ])
    text = reply.strip()[:600]
    _briefs[maintenance_id] = (state, text)
    return text


async def ask(
    session: AsyncSession, maintenance_id: str, ai: Any,
    question: str, history: list[dict[str, str]] | None = None,
) -> str:
    """回答「怎麼用」「現在該看什麼」「哪一台、為什麼」，以及一般的網路問題。"""
    if not ai.enabled:
        raise AiUnavailable("AI 服務未設定")
    recent = (history or [])[-MAX_HISTORY:]
    alerts = (await overview(session, maintenance_id))["alerts"]
    # 前幾句提到的設備也算：接著問「那它的版本呢」時才知道在講哪一台
    mentioned = "\n".join([*(str(t.get("text", "")) for t in recent), question])
    try:
        facts = await assistant_facts.gather(session, maintenance_id, mentioned)
    except Exception:  # 現況整理不出來時照樣回答怎麼用，不要整個問不了
        logger.exception("assistant facts failed for %s", maintenance_id)
        facts = "（現況資料這次沒有整理出來，設備和客戶端的問題請對方到畫面上看。）"
    # 等 AI 的時候不佔著資料庫連線
    await session.close()

    messages = [{
        "role": "system",
        "content": (
            f"{GUIDE}\n目前要注意的事項：\n{_lines(alerts)}"
            f"\n\n目前的狀況（{maintenance_id}）：\n{facts}"
        ),
    }]
    for turn in recent:
        role = "assistant" if turn.get("role") == "assistant" else "user"
        messages.append({"role": role, "content": str(turn.get("text", ""))[:MAX_QUESTION * 2]})
    messages.append({"role": "user", "content": question[:MAX_QUESTION * 2]})
    reply = await ai.chat(messages)
    return reply.strip()[:2000]
