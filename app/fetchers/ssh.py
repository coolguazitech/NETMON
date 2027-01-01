"""直接 SSH 到交換器下指令（取代設備 API）。

設備 API 很慢，所以改成自己登入交換器。重點是「不要把交換器打掛」：

- 一台交換器同時只開一條連線，指令一個一個下。同一輪要撈好幾個項目時共用同一條
  連線（登入一次），閒置幾秒沒人用就登出關掉，不留 session 在交換器上。
- 全部加起來同時開著的連線有上限（SSH__MAX_SESSIONS）。
- 帳號密碼錯的時候不能一台一台試下去（會把帳號鎖住）：連續幾台都登入失敗就整個
  停一陣子。單一台連不上或逾時，也先讓它休息一下再問。

指令照廠牌寫在 COMMANDS。登入、等提示字元、關分頁、登出用 Netmiko 各廠牌的驅動
（它是同步的，所以每條連線在自己的執行緒裡跑）。回來的畫面交給原本解析設備 API 畫面的解析器（內容是同一種
CLI 畫面）。
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from app.core.config import settings
from app.core.enums import DeviceType
from app.fetchers.base import BaseFetcher, FetchContext, FetchResult
from app.fetchers.clean import clean

logger = logging.getLogger(__name__)

# 項目 → 廠牌 → 要下的指令（照順序，畫面接在一起）
COMMANDS: dict[str, dict[DeviceType, list[str]]] = {
    "get_static_acl": {
        DeviceType.HPE: ["display current-configuration | include interface|filter|#"],
        DeviceType.CISCO_NXOS: ["show running-config | include interface|access-group|!"],
        DeviceType.CISCO_IOS: ["show running-config | include interface|access-group|!"],
    },
    "get_dynamic_acl": {
        DeviceType.HPE: ["display mac-authentication connection"],
        DeviceType.CISCO_NXOS: ["show dot1x all det"],
        DeviceType.CISCO_IOS: ["show authentication sessions method mab details"],
    },
    "get_gbic_details": {
        DeviceType.HPE: ["display transceiver diagnosis interface"],
        DeviceType.CISCO_NXOS: ["show interface transceiver details"],
        DeviceType.CISCO_IOS: ["show interfaces transceiver detail"],
    },
    "get_version": {
        DeviceType.HPE: ["display install active"],
        DeviceType.CISCO_NXOS: ["show install active"],
        DeviceType.CISCO_IOS: ["show install active"],
    },
}

# 各廠牌的登入、提示字元、關分頁、登出都交給 Netmiko 的驅動
_PLATFORM: dict[DeviceType, str] = {
    DeviceType.HPE: "hp_comware",
    DeviceType.CISCO_NXOS: "cisco_nxos",
    DeviceType.CISCO_IOS: "cisco_ios",
}
# 設備說這個指令不能下
_REFUSED = re.compile(
    r"% ?(?:Invalid|Incomplete|Ambiguous|Unrecognized|Unknown|Too many|Wrong parameter)"
    r"|Invalid command|Syntax error", re.I,
)


# 這個指令的答案裡一定會有的字（指令本身就是篩出這些行）：一個都沒有，就表示這個畫面
# 不是在回答這個指令，不能當成「這台沒有資料」
_ANSWER: dict[str, re.Pattern[str]] = {
    "get_static_acl": re.compile(r"^\s*interface\s", re.I | re.M),
}


def answers(item: str, screen: str) -> bool:
    """畫面像不像這個項目的答案。沒有辦法判斷的項目一律當成像。"""
    expected = _ANSWER.get(item)
    return expected is None or bool(expected.search(screen))


def rejected(screen: str) -> bool:
    """畫面開頭像是設備在說「這個指令不能下」。只在解析不出資料時拿來參考。"""
    return bool(_REFUSED.search(screen[:300]))


class SshError(Exception):
    """SSH 撈取失敗。unresponsive：這台短時間內再問也一樣。refused：設備不讓這個帳號登入。"""

    def __init__(
        self, message: str, unresponsive: bool = False, refused: bool = False,
    ) -> None:
        super().__init__(message)
        self.unresponsive = unresponsive
        self.refused = refused


_drivers: dict[str, Any] = {}


def _hang_up(conn: Any) -> None:
    """不說再見直接關連線。"""
    if getattr(conn, "protocol", "ssh") == "telnet":
        if conn.remote_conn is not None:
            conn.remote_conn.close()
    else:
        conn.paramiko_cleanup()


_ASKS_USER = re.compile(r"(?:user ?name|login|user)\s*:\s*$", re.I)
_ASKS_PASSWORD = re.compile(r"password\s*:\s*$", re.I)
_PROMPT = re.compile(r"[>#\]]\s*$")
_ASKS_TO_CONTINUE = re.compile(r"to continue", re.I)


def _telnet_login(conn: Any) -> str:
    """Telnet 登入：只看畫面最後一行是不是在問帳號或密碼，各只回答一次。

    Netmiko 內建的作法是整段畫面裡有 login、password 字樣就送，公告裡剛好有這些字時
    會把帳號密碼當成指令送進設備，密碼錯的時候還會一直重試。
    """
    from netmiko.exceptions import NetmikoAuthenticationException, NetmikoTimeoutException

    wait = max(1.0, settings.ssh.connect_timeout)
    deadline = time.monotonic() + wait
    seen = ""
    sent_user = sent_password = False

    def refuse(why: str) -> NetmikoAuthenticationException:
        _hang_up(conn)
        return NetmikoAuthenticationException(why)

    while time.monotonic() < deadline:
        try:
            chunk = conn.read_channel()
        except EOFError:
            raise refuse("the device closed the connection during login") from None
        if not chunk:
            time.sleep(0.05)
            continue
        seen += chunk
        last = seen.replace("\r", "\n").rsplit("\n", 1)[-1]
        if _ASKS_PASSWORD.search(last):
            if sent_password:
                raise refuse("the device asked for the password again")
            conn.write_channel(f"{conn.password}\r")
            sent_password, seen, deadline = True, "", time.monotonic() + wait
        elif _ASKS_USER.search(last):
            if sent_user:
                raise refuse("the device asked for the user name again")
            conn.write_channel(f"{conn.username}\r")
            sent_user, seen, deadline = True, "", time.monotonic() + wait
        elif sent_password and _ASKS_TO_CONTINUE.search(last) and "comware" in conn.device_type:
            # Comware 登入後可能先問「Press Y or ENTER to continue」
            conn.write_channel(conn.RETURN)
            seen, deadline = "", time.monotonic() + wait
        elif sent_password and _PROMPT.search(last):
            # 像提示字元：再等一下，確定後面沒有東西了（公告的框線也可能長這樣）
            time.sleep(0.3)
            try:
                more = conn.read_channel()
            except EOFError:
                raise refuse("the device closed the connection during login") from None
            if not more:
                return seen
            seen += more
    _hang_up(conn)
    if sent_password:
        raise NetmikoTimeoutException("no prompt after the password was sent")
    raise NetmikoTimeoutException("the device did not ask for a user name or password")


def _driver(platform: str) -> Any:
    """Netmiko 這個廠牌的驅動（名稱以 _telnet 結尾的走 Telnet），改兩個登入時的行為。"""
    if platform in _drivers:
        return _drivers[platform]
    import paramiko
    from netmiko.ssh_dispatcher import ssh_dispatcher

    class Client(paramiko.SSHClient):
        def _auth(self, username: str, password: str, *args: Any, **kwargs: Any) -> None:
            if not settings.ssh.keyboard_interactive:
                # 先試密碼；設備只收問答式的話 Paramiko 會自己改用問答式再試一次
                return super()._auth(username, password, *args, **kwargs)
            # 一開始就用問答式：設備問什麼都回密碼（帳號已經給了）
            self._transport.auth_interactive(
                username, lambda title, instructions, prompts: [password for _ in prompts],
            )

    class Driver(ssh_dispatcher(platform)):  # type: ignore[misc]
        def _get_ssh_client_instance(self) -> Any:
            return Client()

        def telnet_login(self, *args: Any, **kwargs: Any) -> str:
            return _telnet_login(self)

        def _try_session_preparation(self, force_data: bool = True) -> None:
            # 登入後沒等到提示字元（例如設備要求先改密碼）：直接掛斷。
            # Netmiko 原本會先送登出指令，那等於對著一個不認得的問題亂回答
            try:
                if force_data:
                    self.write_channel(self.RETURN)
                    time.sleep(0.1)
                self.session_preparation()
            except Exception:
                _hang_up(self)
                raise

    _drivers[platform] = Driver
    return Driver


def _reason(error: BaseException) -> str:
    """錯誤訊息縮成一行。Netmiko 的訊息第一行常常只是標題，真正的原因在後面幾行。"""
    text = " ".join(str(error).split())
    return f"{type(error).__name__}: {text}"[:240] if text else type(error).__name__


# auto 模式下，SSH 連不上、改用 Telnet 登入成功過的設備：之後直接走 Telnet
_telnet_devices: set[str] = set()


def _connect(ip: str, vendor: DeviceType, telnet: bool) -> Any:
    from netmiko.exceptions import NetmikoAuthenticationException
    from paramiko.ssh_exception import AuthenticationException

    cfg = settings.ssh
    platform = _PLATFORM[vendor] + ("_telnet" if telnet else "")
    how = "Telnet" if telnet else "SSH"
    try:
        return _driver(platform)(
            device_type=platform, host=ip, port=cfg.telnet_port if telnet else cfg.port,
            username=cfg.username, password=cfg.password, secret=cfg.enable_password,
            use_keys=False, allow_agent=False, ssh_strict=False, system_host_keys=False,
            conn_timeout=cfg.connect_timeout, auth_timeout=cfg.connect_timeout,
            banner_timeout=cfg.connect_timeout, keepalive=0,
        )
    except (NetmikoAuthenticationException, AuthenticationException) as e:
        if telnet:
            raise SshError(
                "Telnet 登入沒有成功：帳號或密碼不對，或設備登入時問了系統不認得的問題", refused=True,
            ) from e
        raise SshError("SSH 登入被拒絕：帳號或密碼不對", refused=True) from e
    except Exception as e:
        raise SshError(f"{how} 連不上或登入後沒有拿到提示字元：{_reason(e)}", unresponsive=True) from e


def _login(ip: str, vendor: DeviceType) -> Any:
    """登入一台交換器（會卡住，要在執行緒裡跑）：等提示字元、關分頁。"""
    cfg = settings.ssh
    if cfg.protocol == "telnet" or (cfg.protocol == "auto" and ip in _telnet_devices):
        conn = _connect(ip, vendor, telnet=True)
    elif cfg.protocol == "auto":
        try:
            conn = _connect(ip, vendor, telnet=False)
        except SshError as ssh_error:
            if ssh_error.refused:
                raise       # 帳密不對：換一種連法也一樣，不要再送一次
            try:
                conn = _connect(ip, vendor, telnet=True)
            except SshError as telnet_error:
                raise SshError(
                    f"{ssh_error}；{telnet_error}",
                    unresponsive=telnet_error.unresponsive, refused=telnet_error.refused,
                ) from telnet_error
            _telnet_devices.add(ip)
    else:
        conn = _connect(ip, vendor, telnet=False)
    try:
        if cfg.enable_password and not conn.check_enable_mode():
            conn.enable()
    except Exception as e:
        _logout(conn)
        raise SshError("進不了特權模式（SSH__ENABLE_PASSWORD）") from e
    return conn


# 設備一頁一頁給、等人按鍵才給下一頁（關分頁的指令這台不支援或沒權限時會這樣）
_MORE = re.compile(r"[ \t]*(?:-{2,} ?More ?-{2,}|<--- More --->)[ \t]*", re.I)
# 按了鍵之後，設備把「More」那一行擦掉用的控制碼
_ERASE = re.compile(r"\x1b\[\d*D *\x1b\[\d*D|\x08+ *\x08+|\r +\r")
_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def _prompt_line(conn: Any) -> re.Pattern[str]:
    return re.compile(rf"^[<\[]?{re.escape(conn.base_prompt)}[^\r\n]{{0,40}}[>#\]]\s*$")


def _ask(conn: Any, command: str, timeout: float) -> str:
    """下一個指令，讀到提示字元回來為止。設備一頁一頁給的話自己按下一頁。

    不管設備回什麼（正常畫面、說沒有這個指令、分頁）都要在時限內結束，不能卡住。
    畫面讀不讀得懂不在這裡判斷：有回到提示字元就把畫面交出去。
    """
    prompt = _prompt_line(conn)
    echo = command[:20]
    deadline = time.monotonic() + timeout
    seen = ""
    try:
        conn.clear_buffer()
        conn.write_channel(conn.normalize_cmd(command))
        while True:
            if time.monotonic() >= deadline:
                raise SshError(f"等了 {timeout:g} 秒，設備沒有回到提示字元", unresponsive=True)
            chunk = conn.read_channel()
            if not chunk:
                time.sleep(0.02)
                continue
            seen += chunk
            tail = seen[-80:]
            if _MORE.search(tail):
                seen = seen[:-80] + _MORE.sub("", tail)
                conn.write_channel(" ")
                continue
            last = seen.replace("\r", "\n").rsplit("\n", 1)[-1]
            # 要先看到自己下的指令被回顯，才認提示字元：上一個指令留下來的提示字元不算
            if echo in seen and "\n" in seen[seen.index(echo):] and prompt.match(_ANSI.sub("", last)):
                break
    except SshError:
        raise
    except Exception as e:
        raise SshError(f"連線中斷：{_reason(e)}", unresponsive=True) from e
    screen = _ANSI.sub("", _ERASE.sub("", seen)).replace("\r\n", "\n").replace("\r", "\n")
    # 第一行是回顯的指令、最後一行是提示字元
    screen = screen[screen.index(echo):]
    screen = screen.split("\n", 1)[1] if "\n" in screen else ""
    screen = screen.rsplit("\n", 1)[0] if "\n" in screen else ""
    return screen


def _logout(conn: Any) -> None:
    """登出再關連線：不留 session 在交換器上。"""
    if getattr(conn, "protocol", "ssh") == "telnet":
        try:
            conn.cleanup()      # 送出登出指令
            time.sleep(0.2)     # 讓登出指令送到設備
        except Exception:
            pass
        try:
            _hang_up(conn)
        except Exception:
            pass
        return
    try:
        conn.cleanup()      # 送出登出指令
        # 給設備一點時間自己把 session 收掉，再關連線
        channel = conn.remote_conn
        until = time.monotonic() + 1.5
        while (
            channel is not None and not channel.closed
            and not channel.exit_status_ready() and time.monotonic() < until
        ):
            time.sleep(0.05)
    except Exception:
        pass
    try:
        conn.paramiko_cleanup()
    except Exception:
        try:
            conn.remote_conn_pre.close()
        except Exception:
            pass


@dataclass
class _Session:
    """一台交換器上的一條連線（登入之後）。"""

    conn: Any
    last_used: float = field(default_factory=time.monotonic)


_AUTH_PAUSED = "好幾台設備都拒絕登入，先暫停 SSH，免得把帳號鎖住；請確認帳號密碼"
# 多久內登入成功過，才算「帳密是對的」
_AUTH_PROVEN_SECONDS = 900.0


class SshPool:
    """所有交換器的 SSH 連線：一台一條、總數有上限、閒置就關。"""

    def __init__(self) -> None:
        self._sessions: dict[str, _Session] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._slots: asyncio.Semaphore | None = None
        self._closers: dict[str, asyncio.Task[None]] = {}
        # 這台什麼時候之前先不要再問（連不上、逾時）
        self._resting: dict[str, tuple[float, str]] = {}
        # 連續幾台登入失敗；到上限就整個停到這個時間
        self._auth_failures = 0
        self._auth_blocked_until = 0.0
        self._pool: ThreadPoolExecutor | None = None
        self._auth_trips = 0
        # 上一次登入成功的時間：近期成功過才放心同時登入很多台
        self._auth_ok_at = float("-inf")
        self._canary = asyncio.Lock()

    def _slot(self) -> asyncio.Semaphore:
        if self._slots is None:
            self._slots = asyncio.Semaphore(max(1, settings.ssh.max_sessions))
        return self._slots

    def _threads(self) -> ThreadPoolExecutor:
        # Netmiko 是同步的：一條連線佔一條執行緒，另外留幾條給登出
        if self._pool is None:
            self._pool = ThreadPoolExecutor(
                max_workers=max(1, settings.ssh.max_sessions) + 4, thread_name_prefix="ssh",
            )
        return self._pool

    async def _in_thread(self, func: Any, *args: Any) -> Any:
        return await asyncio.get_running_loop().run_in_executor(self._threads(), func, *args)

    async def _login_cancel_safe(self, ip: str, vendor: DeviceType) -> Any:
        """登入。等的人中途放棄（整台設備逾時被取消）的話，登入成功後馬上登出，
        不把一條沒人管的 session 留在交換器上。"""
        work = self._threads().submit(_login, ip, vendor)
        try:
            return await asyncio.wrap_future(work)
        except asyncio.CancelledError:
            def hang_up(done: Any) -> None:
                if not done.cancelled() and done.exception() is None:
                    self._threads().submit(_logout, done.result())
            work.add_done_callback(hang_up)
            raise

    def _auth_proven(self) -> bool:
        return time.monotonic() - self._auth_ok_at < _AUTH_PROVEN_SECONDS

    async def _open(self, ip: str, vendor: DeviceType) -> _Session:
        cfg = settings.ssh
        if not cfg.username or not cfg.password:
            raise SshError("沒有設定 SSH 帳號密碼（SSH__USERNAME / SSH__PASSWORD）")
        if cfg.auth_failure_limit <= 0 or self._auth_proven():
            return await self._open_once(ip, vendor)
        # 還不知道帳密對不對（剛啟動、剛被拒絕過、很久沒登入）：一次只試一台。
        # 不然帳密錯的時候，同時送出去的幾十個登入會一起失敗，直接把帳號鎖住
        async with self._canary:
            if time.monotonic() < self._auth_blocked_until:
                raise SshError(_AUTH_PAUSED)
            return await self._open_once(ip, vendor)

    async def _open_once(self, ip: str, vendor: DeviceType) -> _Session:
        cfg = settings.ssh
        try:
            conn = await self._login_cancel_safe(ip, vendor)
        except SshError as e:
            if e.refused:
                self._auth_ok_at = float("-inf")
                self._auth_failures += 1
                # 這一台先放一下（和沒回應的一樣久），下一輪照常再試：
                # 換設備的空窗期登不進去是正常的，不能久久不試
                self._resting[ip] = (time.monotonic() + cfg.rest_seconds, "這台拒絕登入")
                if 0 < cfg.auth_failure_limit <= self._auth_failures:
                    # 每暫停一次就加倍，最長一小時；之後每次暫停結束只再試一台
                    pause = min(3600.0, cfg.auth_cooldown_seconds * 2 ** self._auth_trips)
                    self._auth_trips += 1
                    self._auth_blocked_until = time.monotonic() + pause
                    logger.error(
                        "SSH login refused by %d devices in a row; pausing all SSH logins for %ds "
                        "so the account is not locked out",
                        self._auth_failures, pause,
                    )
            raise
        self._auth_failures = 0
        self._auth_trips = 0
        self._auth_ok_at = time.monotonic()
        return _Session(conn=conn)

    async def _close(self, ip: str) -> None:
        session = self._sessions.pop(ip, None)
        if session is not None:
            try:
                await self._in_thread(_logout, session.conn)
            finally:
                self._slot().release()

    async def _close_when_idle(self, ip: str) -> None:
        idle = max(0.0, settings.ssh.idle_seconds)
        while True:
            await asyncio.sleep(idle or 0.01)
            session = self._sessions.get(ip)
            if session is None:
                return
            lock = self._locks[ip]
            if lock.locked() or time.monotonic() - session.last_used < idle:
                continue
            async with lock:
                await self._close(ip)
            return

    async def run(self, ip: str, vendor: DeviceType, commands: list[str]) -> str:
        """在這台交換器上照順序下這幾個指令，回傳接在一起的畫面。"""
        cfg = settings.ssh
        now = time.monotonic()
        if now < self._auth_blocked_until:
            raise SshError(_AUTH_PAUSED)
        resting = self._resting.get(ip)
        if resting and now < resting[0]:
            raise SshError(f"這台先不再問（{resting[1]}）", unresponsive=True)

        lock = self._locks.setdefault(ip, asyncio.Lock())
        async with lock:
            session = self._sessions.get(ip)
            try:
                if session is None:
                    await self._slot().acquire()
                    try:
                        session = await self._open(ip, vendor)
                    except BaseException:
                        self._slot().release()
                        raise
                    self._sessions[ip] = session
                screens = []
                for command in commands:
                    screens.append(await self._in_thread(_ask, session.conn, command, cfg.command_timeout))
                    session.last_used = time.monotonic()
            except SshError as e:
                if e.unresponsive:
                    self._resting[ip] = (time.monotonic() + cfg.rest_seconds, str(e))
                    await self._close(ip)   # 這條連線的畫面已經對不上了，不能再用
                raise
            except BaseException:
                await self._close(ip)
                raise
            self._resting.pop(ip, None)
        task = self._closers.get(ip)
        if task is None or task.done():
            self._closers[ip] = asyncio.create_task(self._close_when_idle(ip))
        return "\n".join(screens)

    async def done_with(self, ip: str) -> None:
        """這台這一輪問完了：馬上登出，位子讓給下一台（不等閒置時間）。"""
        if ip not in self._sessions:
            return
        lock = self._locks.setdefault(ip, asyncio.Lock())
        async with lock:
            await self._close(ip)

    async def close_all(self) -> None:
        """全部登出（一輪撈完、或程式要關的時候）。"""
        for task in self._closers.values():
            task.cancel()
        self._closers.clear()
        for ip in list(self._sessions):
            lock = self._locks.setdefault(ip, asyncio.Lock())
            async with lock:
                await self._close(ip)

    @property
    def open_sessions(self) -> int:
        return len(self._sessions)


ssh_pool = SshPool()


def uses_ssh(fetch_type: str) -> bool:
    """這個項目現在是不是走 SSH。"""
    return settings.ssh.enabled and fetch_type in COMMANDS


class SshFetcher(BaseFetcher):
    """用 SSH 下指令撈一個項目。"""

    def __init__(self, fetch_type: str, pool: SshPool | None = None) -> None:
        self.fetch_type = fetch_type
        self._pool = pool or ssh_pool

    async def fetch(self, ctx: FetchContext) -> FetchResult:
        commands = COMMANDS.get(self.fetch_type, {}).get(ctx.device_type)
        if not commands:
            return FetchResult(
                raw_output="", success=False,
                error=f"{self.fetch_type}: {ctx.device_type.value} 沒有設定 SSH 指令",
            )
        try:
            screen = await self._pool.run(ctx.switch_ip, ctx.device_type, commands)
        except SshError as e:
            return FetchResult(
                raw_output="", success=False, error=str(e), unresponsive=e.unresponsive,
            )
        return FetchResult(raw_output=clean(screen))
