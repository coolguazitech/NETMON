"""小助手：目前有哪些事要人注意（規則算的），以及用 AI 整理重點、回答怎麼用。

提醒本身不靠 AI：AI 沒設定或連不上時照樣有。
送給 AI 的內容只有「哪個項目、幾台」這種數字，以及使用者問的話；
問題裡出現的 IP 和設備名稱先換成代號，回覆再換回來。
"""
from __future__ import annotations

import hashlib
import re
import time
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Device, MaintenanceConfig, NeighborRecord
from app.services import acceptance, auto_collect
from app.services.ai_client import AiUnavailable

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

GUIDE = """你是維修驗收系統裡的小助手，名字叫 Ora。用繁體中文回答，簡短、直接，最多五句；不知道就說不知道，不要編。

這個系統怎麼用：
0. 專案建好後先到「設備」加入 IP，然後做第一次快照（按「撈取全部」；加入 IP 時也會自動做一次）。第一次快照就是維修前的基準。做過之後系統才會照「自動撈取」設定的頻率自己撈，也可以隨時手動撈；Ping 一直自動在跑，不用設定。沒有暫停；專案數量有上限，做完請 root 刪除。
1. 「設備」頁：選廠區，按「加入 IP」，把 IP 貼進「設備 IP 清單」，會提供 ARP 的閘道另外貼進「閘道 IP 清單」，再按「撈取全部」。系統會自己撈版本、風扇、電源、光模組、介面錯誤、鄰居、MAC 表；之後照設定的間隔自動撈。
2. 版本：每個型號設一條標準版本。和標準一模一樣的直接算符合，其他由 AI 判；AI 也看不準的列為「待確認」，在總覽的版本明細可以按「算符合 / 算不符合」。
3. UPLINK：系統把每台設備往上游的連線照實列出來，依可疑程度排好；哪兩台是一對上游由系統自己推測，推測得不對可以在「上游對」那一行改。正常的可以整批通過；紅色是可疑、黃色是留意，出問題的那一格會直接上色。按「不通過」時要選每一組應該接到哪一台，還沒看到正確的那一台就選「目前都沒看到正確的鄰居」；之後它出現了，這台會回到待確認。
4. 「客戶端」頁：以 MAC 為準，比較維修前後。Ping、連線、速率、雙工、VLAN、ACL 變了算不通過，「消失」和「不在這批設備底下」也算不通過；只是換了交換器或介面不算；一開始就 Ping 不通的不算這次維修造成的。每個指標一格，有顏色的那一格就是有問題的。
5. 不用驗收的東西有三種做法：整台設備不驗收，在「設備」頁點那一台的「明細」按「不列入驗收」；某台設備的某一項不驗收，在總覽明細勾「略過這項」（算通過）；客戶端不驗收，在「客戶端」勾選後按「略過所選」（不列入統計）。
6. 「總覽」頁：每個驗收項目一張卡片，紅色是有不通過、黃色是有待確認，點卡片看是哪幾台、原因是什麼。全部通過的項目縮成下面的小標籤。標題旁邊可以匯出報告。
7. 客戶端的「待確認」表示這次沒看到或沒撈到，通常等下一次撈取就有結果，不是不通過；但同時出現在好幾個介面（位置不確定）的不會自己消失，要到客戶端頁確認後略過。設備的「待確認」可能是等你核對、等 AI、或這次沒撈到。
8. 介面錯誤是和基準比有沒有增加；確認沒問題可以按「重新起算」。
9. 「設備」頁的角色欄是紅色，表示那台的名稱不符合命名規則，系統認不出它的角色。
10. 版本、ACL、光模組一直沒有資料，通常是設備 API 連不到或設定不對，請找 root 看日誌。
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

_HEX = "0-9A-Fa-f"
_MAC = re.compile(
    rf"(?<![{_HEX}])(?:[{_HEX}]{{2}}[:. -]){{5}}[{_HEX}]{{2}}(?![{_HEX}])"
    rf"|(?<![{_HEX}.])(?:[{_HEX}]{{4}}[.-]){{2}}[{_HEX}]{{4}}(?![{_HEX}.-])"
    rf"|(?<![{_HEX}])[{_HEX}]{{6}}-[{_HEX}]{{6}}(?![{_HEX}])"
    rf"|(?<![A-Za-z0-9])(?=[{_HEX}]*[A-Fa-f])[{_HEX}]{{12}}(?![A-Za-z0-9])"
)
_IPV6 = re.compile(rf"(?<![{_HEX}:])(?:[{_HEX}]{{0,4}}:){{2,7}}[{_HEX}]{{0,4}}(?![{_HEX}:])")
_IPV4 = re.compile(r"(?<!\d)(?:\d{1,3}\.){3}\d{1,3}(?!\d)")
# 信箱、網址、帶網域的全名：整段遮掉（網域本身就是公司資訊）
_DOMAIN = re.compile(
    r"(?:[A-Za-z][A-Za-z0-9+.-]*://)?(?:[A-Za-z0-9._%+-]+@)?"
    r"(?<![A-Za-z0-9.-])[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)*\.[A-Za-z]{2,}(?![A-Za-z0-9-])"
    r"(?::\d+)?(?:/[^\s，。？！、）]*)?"
)
# 清單裡沒有、但長得像設備名稱的字：好幾段用 - 或 _ 接起來，
# 或只有兩段但帶數字（sw-01）
_NAMELIKE = re.compile(
    r"(?<![A-Za-z0-9_-])(?:[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+){2,}"
    r"|(?=[A-Za-z0-9_-]*\d)(?=[A-Za-z0-9_-]*[A-Za-z])[A-Za-z0-9]+[-_][A-Za-z0-9]+)"
    r"(?:\.[A-Za-z0-9-]+)*(?![A-Za-z0-9_-])"
)
# 代號用平常不會打出來的括號，使用者自己寫「設備1」不會被當成代號。
# AI 回覆時可能把括號換成別種、或中間多空白：一樣認得
_CODE = re.compile(r"[⟦〚\[【［]\s*((?:設備|位址)\s*\d+)\s*[⟧〛\]】］]")
_BRACKETS = str.maketrans("", "", "⟦⟧")
_DASHES = str.maketrans({c: "-" for c in "‐‑‒–—―−"})
# 全形的英數字換成半形（標點不動）
_FULLWIDTH = str.maketrans({
    chr(c + 0xFEE0): chr(c) for c in range(0x30, 0x7B) if chr(c).isalnum()
})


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
                f"check:{key}:fail", BAD, f"{check['title']} {len(failed)} 台不通過",
                f"/?check={key}&show=fail", [u["device_id"] for u in failed],
            ))
        if waiting:
            found.append(_alert(
                f"check:{key}:pending", WARN, f"{check['title']} {len(waiting)} 台待確認",
                f"/?check={key}&show=pending", [u["device_id"] for u in waiting],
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
            "setup:gateway", WARN, "還沒有閘道：客戶端會沒有 IP、不會 Ping", "/inventory",
        ))
    wrong_role = setup.get("gateways_wrong_role") or []
    if wrong_role:
        found.append(_alert(
            "setup:gateway_role", BAD, f"{len(wrong_role)} 台閘道的角色不是 RT",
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
            "setup:gateway_pair", WARN, f"{len(unmarked)} 台設備和閘道是一對，卻沒有列為閘道",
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
            "還沒有閘道：到「設備」把閘道的 IP 填進「閘道 IP 清單」，不然客戶端會沒有 IP",
            "/inventory",
        ))
    elif setup.get("gateways_wrong_role"):
        devices.append(todo(
            "gateway-role",
            f"{'、'.join(setup['gateways_wrong_role'])} 被列為閘道，但角色不是 RT：到「設備」取消它的閘道",
            "/inventory",
        ))
    elif unmarked:
        devices.append(todo(
            "gateway-pair",
            f"{'、'.join(unmarked)} 和現有的閘道是一對，請把它也加進「閘道 IP 清單」",
            "/inventory",
        ))
    elif setup["gateways"] == 1 and in_scope > 1:
        devices.append(todo(
            "gateway-pair",
            "閘道只有 1 台：是一對時兩台都要填（閘道也汰換時，新舊四台都要）",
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


class Scrubber:
    """把設備名稱、IP、MAC 換成代號再送給 AI；回覆裡的代號換回來。"""

    def __init__(self, names: list[str]) -> None:
        keys: set[str] = set()
        for name in names:
            # 存的可能是「名稱 (IP)」或帶網域的全名：只取名稱本身那一段
            # 鄰居回報的可能是一句描述（「某某 IP Phone 8845」）：只認第一個字，
            # 而且要長得像名稱，不然會把問題裡的普通字也遮掉
            parts = [p for p in re.split(r"[\s()]+", name or "") if p]
            head = parts[0].split(".")[0] if parts else ""
            named = len(head) >= 4 or bool(re.search(r"\d|[-_]", head))
            if len(head) >= 2 and not head.isdigit() and named:
                keys.add(head.lower())
        # 長的先換，免得短名稱吃掉長名稱的一部分
        ordered = sorted(keys, key=len, reverse=True)
        self._known = re.compile(
            r"(?<![A-Za-z0-9])(?:" + "|".join(re.escape(k) for k in ordered)
            + r")(?:\.[A-Za-z0-9-]+)*(?![A-Za-z0-9])",
            re.IGNORECASE,
        ) if ordered else None
        self._code: dict[str, str] = {}
        self._back: dict[str, str] = {}

    def _of(self, text: str, prefix: str) -> str:
        key = text.lower()
        if key not in self._code:
            count = sum(1 for c in self._code.values() if c.startswith(prefix)) + 1
            self._code[key] = f"{prefix}{count}"
            self._back[self._code[key]] = text
        return f"⟦{self._code[key]}⟧"

    def hide(self, text: str) -> str:
        # 全形字、各種長短的橫線先換成一般的，不然同一個名稱換個寫法就認不出來
        text = text.translate(_DASHES).translate(_FULLWIDTH)
        text = text.translate(_BRACKETS)
        for pattern in (_MAC, _IPV4, _IPV6):
            text = pattern.sub(lambda m: self._of(m.group(0), "位址"), text)
        if self._known:
            text = self._known.sub(lambda m: self._of(m.group(0), "設備"), text)
        text = _DOMAIN.sub(lambda m: self._of(m.group(0), "位址"), text)
        return _NAMELIKE.sub(lambda m: self._of(m.group(0), "設備"), text)

    def restore(self, text: str) -> str:
        def back(match: re.Match[str]) -> str:
            code = re.sub(r"\s+", "", match.group(1))
            return self._back.get(code, code)

        return _CODE.sub(back, text)


async def ask(
    session: AsyncSession, maintenance_id: str, ai: Any,
    question: str, history: list[dict[str, str]] | None = None,
) -> str:
    """回答「怎麼用」和「現在該看什麼」。"""
    if not ai.enabled:
        raise AiUnavailable("AI 服務未設定")
    names = [
        row[0] for row in (
            await session.execute(
                select(Device.hostname).where(Device.maintenance_id == maintenance_id)
            )
        ).all() if row[0]
    ]
    # 鄰居回報的名稱（清單以外的設備也可能被問到）
    names += [
        row[0] for row in (
            await session.execute(
                select(NeighborRecord.remote_hostname).where(
                    NeighborRecord.maintenance_id == maintenance_id,
                ).distinct()
            )
        ).all() if row[0]
    ]
    scrub = Scrubber(names)
    alerts = (await overview(session, maintenance_id))["alerts"]
    # 等 AI 的時候不佔著資料庫連線
    await session.close()

    messages = [{
        "role": "system",
        "content": f"{GUIDE}\n目前要注意的事項：\n{_lines(alerts)}",
    }]
    for turn in (history or [])[-MAX_HISTORY:]:
        role = "assistant" if turn.get("role") == "assistant" else "user"
        # 先換代號再截斷：先截的話，名稱可能被切成一半而認不出來
        messages.append({"role": role, "content": scrub.hide(str(turn.get("text", "")))[:MAX_QUESTION * 2]})
    messages.append({"role": "user", "content": scrub.hide(question)[:MAX_QUESTION * 2]})
    reply = await ai.chat(messages)
    return scrub.restore(reply.strip())[:2000]
