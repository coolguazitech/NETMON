"""
診斷報告：把「出了什麼問題」整理成一段可以複製貼上的純文字。

部署的環境不能把檔案帶出來，只能複製文字，所以：
- 內容要短：錯誤依內容分組計數，只留每組最後一筆的細節。
- 內容要乾淨：設備名稱、IP、MAC、帳號、專案名稱、網址、密碼一律換成代號，
  同一個東西在整份報告裡代號相同，仍然看得出「是不是同一台」。

去識別化分三層（scrub()）：
1. 已知的值：設定裡的密碼 / token、資料庫裡的設備名稱、專案、帳號。
2. 格式：網址、電子郵件、MAC、IPv4、長得像設備名稱的字串。
3. 現場自訂的黑名單（選用）：data/diag_denylist.txt，每行一個正規表示式。

用法：
    畫面：日誌頁 →「診斷報告」
    指令：docker exec netmon_app python -m app.services.diagnostics
          docker logs netmon_app 2>&1 | docker exec -i netmon_app \\
              python -m app.services.diagnostics --scrub-stdin
"""
from __future__ import annotations

import logging
import os
import platform
import ipaddress
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import roles
from app.core.config import settings
from app.db.models import (
    CollectionRun,
    Device,
    DeviceIdentity,
    MaintenanceConfig,
    NeighborRecord,
    SystemLog,
    User,
)

logger = logging.getLogger(__name__)

REPORT_VERSION = 1
MAX_GROUPS = 40          # 最多列幾組錯誤
MAX_DETAIL_LINES = 14    # 每組錯誤的細節留最後幾行（traceback 的重點在最後）
MAX_LOG_LINES = 60       # 檔案日誌留最後幾行
MAX_REASONS = 8          # 每個驗收項目最多列幾種原因

SECRET_KEY = re.compile(r"token|api_key|secret|password|communit", re.I)
URL_KEY = re.compile(r"url", re.I)

URL = re.compile(r"\b[a-z][a-z0-9+.-]*://[^\s'\"<>)\]]+", re.I)
EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")
MAC = re.compile(
    r"\b(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}\b"
    r"|\b[0-9a-f]{4}\.[0-9a-f]{4}\.[0-9a-f]{4}\b"
    r"|\b[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}\b",
    re.I,
)
IPV4 = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?!\d|\.\d)")
KEEP_IPS = {"127.0.0.1", "0.0.0.0", "255.255.255.255"}
# 檔名（韌體映像檔之類）不算：版本資訊要留著才查得了問題
IPV6 = re.compile(r"(?<![0-9A-Za-z])[0-9A-Fa-f:]*::?[0-9A-Fa-f:]*(?![0-9A-Za-z])")
LONG_NAME = re.compile(r"(?<![\w/:-])\w+(?:-\w+){3,}(?![\w-]|\.(?:bin|ipe|tar|pkg|py)\b)")
ALIAS_DOMAIN = re.compile(r"((?:dev|nbr|name)-\d+(?:-[A-Z]+)?)\.<domain>")
TRAILING_DOMAIN = re.compile(r"((?:dev|nbr|name)-\d+(?:-[A-Z]+)?)(?:\.[A-Za-z0-9-]+)+")


class Scrubber:
    """把文字裡認得出現場的東西換成代號。"""

    def __init__(
        self,
        names: dict[str, str] | None = None,
        secrets: list[str] | None = None,
        domains: list[str] | None = None,
        denylist: list[str] | None = None,
    ) -> None:
        self.counts: Counter[str] = Counter()
        self._seen: dict[str, dict[str, str]] = defaultdict(dict)

        known = {k: v for k, v in (names or {}).items() if k and len(k) >= 2}
        self._names = {k.lower(): v for k, v in known.items()}
        self._name_re = self._union(known)
        self._secret_re = self._union(s for s in (secrets or []) if s and len(s) >= 4)
        self._domain_re = self._union(d for d in (domains or []) if d)
        self._deny: list[re.Pattern[str]] = []
        for pattern in denylist or []:
            try:
                self._deny.append(re.compile(pattern, re.I))
            except re.error:
                self.counts["黑名單規則寫錯（已略過）"] += 1

    @staticmethod
    def _union(values: Any) -> re.Pattern[str] | None:
        ordered = sorted(set(values), key=len, reverse=True)
        if not ordered:
            return None
        return re.compile("|".join(re.escape(v) for v in ordered), re.I)

    def _alias(self, kind: str, value: str) -> str:
        seen = self._seen[kind]
        key = value.lower()
        if key not in seen:
            seen[key] = f"{kind}-{len(seen) + 1}"
        return seen[key]

    def _sub(self, pattern: re.Pattern[str] | None, label: str, make: Any, value: str) -> str:
        if pattern is None:
            return value

        def swap(match: re.Match[str]) -> str:
            replacement = make(match)
            if replacement != match.group(0):
                self.counts[label] += 1
            return replacement

        return pattern.sub(swap, value)

    def _long_name(self, match: re.Match[str]) -> str:
        role = roles.role_of(match.group(0))
        alias = self._alias("name", match.group(0))
        return f"{alias}-{role}" if role else alias

    def _ipv6(self, match: re.Match[str]) -> str:
        text = match.group(0)
        # 前面可能黏著一個分隔用的冒號（"addr:2001:db8::1"）
        for lead, body in (("", text), (text[:1], text[1:])):
            if lead not in ("", ":") or body.count(":") < 2:
                continue
            try:
                address = ipaddress.IPv6Address(body)
            except ValueError:
                continue
            if address.is_loopback or address.is_unspecified:
                return text
            return lead + self._alias("ip", address.compressed)
        return text

    def scrub(self, value: str | None) -> str:
        if not value:
            return ""
        out = str(value)
        out = self._sub(self._secret_re, "密碼 / token", lambda m: "<secret>", out)
        for pattern in self._deny:
            out = self._sub(pattern, "黑名單", lambda m: "<redacted>", out)
        out = self._sub(self._name_re, "已知名稱", lambda m: self._names[m.group(0).lower()], out)
        out = self._sub(URL, "網址", lambda m: self._url(m.group(0)), out)
        out = self._sub(EMAIL, "電子郵件", lambda m: "<email>", out)
        out = self._sub(self._domain_re, "網域", lambda m: "<domain>", out)
        out = self._sub(IPV6, "IP", self._ipv6, out)  # 先於 MAC：位址後半段長得像 MAC
        out = self._sub(MAC, "MAC", lambda m: self._alias("mac", re.sub(r"[^0-9a-f]", "", m.group(0).lower())), out)
        out = self._sub(
            IPV4, "IP",
            lambda m: m.group(0) if m.group(0) in KEEP_IPS else self._alias("ip", m.group(0)),
            out,
        )
        out = self._sub(LONG_NAME, "像設備名稱的字串", self._long_name, out)
        out = TRAILING_DOMAIN.sub(r"\1", out)
        return ALIAS_DOMAIN.sub(r"\1", out)

    def _url(self, url: str) -> str:
        try:
            parts = urlsplit(url)
        except ValueError:
            return "<url>"
        host = parts.hostname or ""
        if host in ("localhost", "127.0.0.1"):
            return url
        path = parts.path if len(parts.path) <= 80 else parts.path[:80] + "…"
        return f"{parts.scheme}://{self._alias('host', host)}{path}"


# ── 從設定和資料庫收集「已知的值」 ─────────────────────────────


def _walk(value: Any, key: str = "") -> Any:
    if isinstance(value, dict):
        for k, v in value.items():
            yield from _walk(v, str(k) if not key or not isinstance(k, str) else f"{key}.{k}")
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _walk(item, key)
    elif isinstance(value, str) and value.strip():
        yield key, value.strip()


def _settings_values() -> tuple[list[str], list[str]]:
    """(密碼 / token, 設定裡出現的主機名稱)。"""
    secrets: list[str] = []
    hosts: list[str] = []
    try:
        dumped = settings.model_dump()
    except Exception:  # 設定讀不出來也要能出報告
        return secrets, hosts
    # 在畫面上設定的 AI key 與網址不在 .env 裡，一樣要遮
    try:
        from app.services import ai_settings

        saved = ai_settings.effective()
        if saved.api_key:
            secrets.append(saved.api_key)
        if saved.base_url:
            host = urlsplit(saved.base_url).hostname
            if host and host not in ("localhost", "127.0.0.1"):
                hosts.append(host)
    except Exception:
        pass
    for key, value in _walk(dumped):
        if SECRET_KEY.search(key):
            secrets.extend(part.strip() for part in value.split(","))
        elif URL_KEY.search(key) or "://" in value:
            try:
                host = urlsplit(value if "://" in value else f"//{value}").hostname
            except ValueError:
                host = None
            if host and host not in ("localhost", "127.0.0.1"):
                hosts.append(host)
    return secrets, hosts


def _domain_of(host: str) -> str | None:
    """主機名稱去掉第一段，例如 a.b.example → b.example；IP 或單段名稱沒有網域。"""
    if IPV4.fullmatch(host) or "." not in host:
        return None
    return host.split(".", 1)[1]


def _denylist() -> list[str]:
    path = Path(os.getenv("DIAG_DENYLIST_FILE", "data/diag_denylist.txt"))
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    return [line.strip() for line in lines if line.strip() and not line.lstrip().startswith("#")]


def _device_alias(device_id: int, hostname: str | None) -> str:
    role = roles.role_of(hostname) if hostname else None
    return f"dev-{device_id}-{role}" if role else f"dev-{device_id}"


async def build_scrubber(session: AsyncSession) -> Scrubber:
    names: dict[str, str] = {}
    domains: set[str] = set()

    def learn(name: str | None, alias: str) -> None:
        if not name:
            return
        names[name] = alias
        if "." in name and not IPV4.fullmatch(name):
            names[name.split(".", 1)[0]] = alias
            domains.add(name.split(".", 1)[1])

    for device_id, hostname in (await session.execute(select(Device.id, Device.hostname))).all():
        learn(hostname, _device_alias(device_id, hostname))
    for device_id, hostname in (
        await session.execute(select(DeviceIdentity.device_id, DeviceIdentity.hostname))
    ).all():
        if hostname and hostname not in names:
            learn(hostname, _device_alias(device_id, hostname))
    # 鄰居表裡看過、但不在清單裡的設備
    for (hostname,) in (
        await session.execute(select(NeighborRecord.remote_hostname).distinct())
    ).all():
        if hostname and hostname not in names and hostname.split(".", 1)[0] not in names:
            role = roles.role_of(hostname)
            learn(hostname, f"nbr-{len(names) + 1}" + (f"-{role}" if role else ""))
    for index, (mid, name) in enumerate(
        (await session.execute(
            select(MaintenanceConfig.maintenance_id, MaintenanceConfig.name)
            .order_by(MaintenanceConfig.id)
        )).all(), start=1,
    ):
        names[mid] = f"mnt-{index}"
        if name:
            names[name] = f"mnt-{index}"
    for index, (username, display) in enumerate(
        (await session.execute(select(User.username, User.display_name).order_by(User.id))).all(),
        start=1,
    ):
        if username and username.lower() != "root":
            names[username] = f"user-{index}"
        if display and display.lower() != "root":
            names[display] = f"user-{index}"

    secrets, hosts = _settings_values()
    for host in hosts:
        domain = _domain_of(host)
        if domain:
            domains.add(domain)
    return Scrubber(names=names, secrets=secrets, domains=sorted(domains), denylist=_denylist())


# ── 報告內容 ─────────────────────────────────────────────


def _fmt(value: datetime | None) -> str:
    return value.strftime("%m-%d %H:%M:%S") if value else "—"


def _tail(detail: str | None, lines: int = MAX_DETAIL_LINES) -> list[str]:
    rows = [row.rstrip() for row in (detail or "").splitlines() if row.strip()]
    if len(rows) > lines:
        rows = [f"…（前面省略 {len(rows) - lines} 行）", *rows[-lines:]]
    return [row[:300] for row in rows]


NUMBERS = re.compile(r"\d+")


async def _system(session: AsyncSession) -> list[str]:
    from importlib.metadata import version as pkg_version

    try:
        app_version = os.getenv("APP_VERSION") or pkg_version("network-dashboard")
    except Exception:
        app_version = "?"
    try:
        revision = (await session.execute(text("SELECT version_num FROM alembic_version"))).scalar()
    except Exception:
        revision = "讀不到"
    try:
        from alembic.config import Config
        from alembic.script import ScriptDirectory

        head = ScriptDirectory.from_config(Config("alembic.ini")).get_heads()[0]
    except Exception:
        head = "?"
    ai = getattr(settings, "ai", None)
    ping_urls = getattr(getattr(settings, "nmsping", None), "base_urls", {}) or {}
    return [
        f"程式版本 {app_version}　Python {platform.python_version()}",
        f"資料庫版本 {revision}（程式要求 {head}）{'' if revision == head else '　← 不一致'}",
        f"環境 {getattr(settings, 'app_env', '?')}　debug={getattr(settings, 'app_debug', '?')}　"
        f"撈取方式 {getattr(settings, 'collection_mode', '?')}　"
        f"SNMP 模擬={getattr(settings, 'snmp_mock', '?')}",
        f"AI {'啟用' if ai is not None and ai.enabled else '未啟用'}"
        f"　Ping 服務設定了 {len(ping_urls)} 個區域",
    ]


async def _maintenance(session: AsyncSession, mid: str) -> list[str]:
    from app.services import acceptance

    devices = (
        await session.execute(select(Device).where(Device.maintenance_id == mid))
    ).scalars().all()
    by_role = Counter(roles.role_of(d.hostname) or "未知" for d in devices)
    lines = [
        f"設備 {len(devices)} 台（"
        + "、".join(f"{role} {n}" for role, n in sorted(by_role.items()))
        + f"）　Router {sum(1 for d in devices if d.is_gateway)}"
        f"　不列入驗收 {sum(1 for d in devices if not d.in_acceptance)}",
    ]
    try:
        result = await acceptance.evaluate(session, mid)
    except Exception as exc:  # 驗收本身壞掉正是要回報的事
        logger.exception("diagnostics: evaluate failed")
        return [*lines, f"驗收結果算不出來：{type(exc).__name__}: {exc}"]

    for key, check in result["checks"].items():
        lines.append(
            f"[{key}] 通過 {check['pass_count']}/{check['total_count']}"
            f"　不通過 {check['fail_count']}　待確認 {check['pending_count']}"
            f"　略過 {check['ignored_count']}"
        )
        # 同一種原因只列一次：數字換成 N 再分組
        reasons: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for item in check["items"]:
            if not item["ignored"]:
                reasons[(item["state"], NUMBERS.sub("N", item["reason"] or ""))].append(item)
        ranked = sorted(reasons.items(), key=lambda kv: -len(kv[1]))
        for (state, _), members in ranked[:MAX_REASONS]:
            first = members[0]
            lines.append(
                f"    {state} ×{len(members)}　例 {first['device']}："
                f"{(first['reason'] or '（沒有原因）')[:220]}"
            )
        if len(ranked) > MAX_REASONS:
            lines.append(f"    …還有 {len(ranked) - MAX_REASONS} 種原因")

    clients = result["clients"]
    lines.append(
        "[客戶端] " + "　".join(
            f"{label} {clients.get(key, 0)}" for key, label in (
                ("total", "共"), ("ok", "沒變"), ("moved", "換位置"), ("fail", "不通過"),
                ("pending", "待確認"), ("missing", "消失"), ("uncertain", "位置不確定"), ("outside", "不在這批設備底下"),
                ("no_ip", "沒有 IP"),
            )
        )
    )
    setup = result["setup"]
    lines.append(
        f"[設定] Router {setup['gateways']}　沒有版本標準的型號 "
        f"{len(setup['version']['models_without_standard'])}　等 AI 判版本 "
        f"{setup['ai']['waiting_version']}　等 AI 解析 {setup['ai']['waiting_parse']}"
        f"　疑似被換掉 {len(setup['replaced'])}"
    )
    return lines


async def _runs(session: AsyncSession, since: datetime) -> list[str]:
    runs = (
        await session.execute(
            select(CollectionRun)
            .where(CollectionRun.started_at >= since)
            .order_by(CollectionRun.id.desc())
            .limit(12)
        )
    ).scalars().all()
    lines = []
    for run in runs:
        finished = getattr(run, "finished_at", None)
        took = f"{int((finished - run.started_at).total_seconds())}s" if finished else "未結束"
        lines.append(
            f"#{run.id} {_fmt(run.started_at)} {run.maintenance_id} {run.trigger}/{run.scope or '探索'}"
            f" {run.status}@{run.stage} {run.processed_devices}/{run.total_devices} {took}"
            f" {run.summary or ''}"
        )
        if run.error:
            lines.append(f"    錯誤：{run.error[:400]}")
    return lines or ["（這段時間沒有撈取紀錄）"]


async def _errors(session: AsyncSession, since: datetime) -> list[str]:
    rows = (
        await session.execute(
            select(SystemLog)
            .where(SystemLog.created_at >= since, SystemLog.level.in_(("ERROR", "WARNING")))
            .order_by(SystemLog.id.desc())
            .limit(3000)
        )
    ).scalars().all()
    groups: dict[tuple[str, str, str], list[SystemLog]] = defaultdict(list)
    for row in rows:
        groups[(row.level, row.source, NUMBERS.sub("N", row.summary or ""))].append(row)
    # 分組用「數字換成 N」的摘要，顯示用最後一筆原本的摘要
    ranked = sorted(groups.items(), key=lambda kv: (kv[0][0] != "ERROR", -len(kv[1])))
    lines: list[str] = []
    for (level, source, _), members in ranked[:MAX_GROUPS]:
        latest = members[0]
        summary = latest.summary or ""
        lines.append(
            f"{level} ×{len(members)}　[{source}/{latest.module or '-'}]　{summary[:200]}"
            f"　最後 {_fmt(latest.created_at)}"
            + (f"　{latest.request_method} {latest.request_path}" if latest.request_path else "")
        )
        lines.extend(f"    {row}" for row in _tail(latest.detail))
    if len(ranked) > MAX_GROUPS:
        lines.append(f"…還有 {len(ranked) - MAX_GROUPS} 組")
    total = (
        await session.execute(
            select(func.count()).select_from(SystemLog).where(SystemLog.created_at >= since)
        )
    ).scalar()
    return [f"（這段時間共 {total} 筆日誌，其中錯誤 / 警告 {len(rows)} 筆）", *lines]


def log_file() -> Path:
    return Path(os.getenv("LOG_DIR", "data/logs")) / "netmon.log"


def _file_log() -> list[str]:
    try:
        with log_file().open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            handle.seek(max(0, handle.tell() - 200_000))
            rows = handle.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return ["（沒有檔案日誌）"]
    kept = [row for row in rows if " WARNING " in row or " ERROR " in row or row.startswith((" ", "Traceback"))]
    return [row[:300] for row in kept[-MAX_LOG_LINES:]] or ["（檔案日誌裡沒有錯誤或警告）"]


async def build_report(
    session: AsyncSession, hours: int = 72, maintenance_id: str | None = None,
) -> dict[str, Any]:
    """整份診斷報告：{"text": 可以直接複製的文字, "replaced": 各類被換掉的次數}。"""
    hours = max(1, min(hours, 24 * 14))
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    since = now - timedelta(hours=hours)
    scrubber = await build_scrubber(session)

    sections: list[tuple[str, list[str]]] = [("系統", await _system(session))]
    maintenance_ids = [maintenance_id] if maintenance_id else [
        mid for (mid,) in (
            await session.execute(
                select(MaintenanceConfig.maintenance_id).order_by(MaintenanceConfig.id.desc()).limit(3)
            )
        ).all()
    ]
    for mid in maintenance_ids:
        try:
            sections.append((f"專案 {mid}", await _maintenance(session, mid)))
        except Exception as exc:
            logger.exception("diagnostics: maintenance section failed")
            sections.append((f"專案 {mid}", [f"整理失敗：{type(exc).__name__}: {exc}"]))
    for title, build in (
        (f"最近的撈取（{hours} 小時內）", _runs),
        (f"錯誤與警告（{hours} 小時內，同樣的合併）", _errors),
    ):
        try:
            sections.append((title, await build(session, since)))
        except Exception as exc:
            logger.exception("diagnostics: section failed")
            sections.append((title, [f"整理失敗：{type(exc).__name__}: {exc}"]))
    sections.append(("檔案日誌（最後的錯誤與警告）", _file_log()))

    body = [f"=== NETMON 診斷報告 v{REPORT_VERSION}　{_fmt(now)} UTC ==="]
    for title, lines in sections:
        body.append(f"\n## {title}")
        body.extend(lines)
    cleaned = scrubber.scrub("\n".join(body))
    replaced = dict(scrubber.counts)
    footer = "\n## 去識別化\n" + (
        "　".join(f"{label} {count}" for label, count in sorted(replaced.items())) or "沒有換掉任何東西"
    ) + ("" if _denylist() else "\n（沒有設定現場黑名單 data/diag_denylist.txt）")
    return {"text": cleaned + footer + "\n=== 結束 ===\n", "replaced": replaced}


async def _main(argv: list[str]) -> int:
    from app.db.base import get_session_context

    async with get_session_context() as session:
        if "--scrub-stdin" in argv:
            scrubber = await build_scrubber(session)
            for line in sys.stdin:
                sys.stdout.write(scrubber.scrub(line.rstrip("\n")) + "\n")
            return 0
        hours = next((int(a) for a in argv if a.isdigit()), 72)
        sys.stdout.write((await build_report(session, hours))["text"])
    return 0


if __name__ == "__main__":
    import asyncio

    raise SystemExit(asyncio.run(_main(sys.argv[1:])))
