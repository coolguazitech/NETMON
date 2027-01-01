"""SSH 撈取：對一台假的交換器（本機的 SSH 伺服器）真的登入、下指令、登出。"""
from __future__ import annotations

import asyncio
import re

import pytest

asyncssh = pytest.importorskip("asyncssh")

from app.core.config import settings  # noqa: E402
from app.core.enums import DeviceType, TenantGroup  # noqa: E402
from app.fetchers.base import FetchContext  # noqa: E402
from app.fetchers.ssh import COMMANDS, SshError, SshFetcher, SshPool  # noqa: E402

USER, PASSWORD = "collector", "not-a-real-password"


class FakeSwitch:
    """一台假的交換器：記下收到的指令、同時有幾個人登入。"""

    def __init__(self, prompt: str = "<SW-1>") -> None:
        self.prompt = prompt
        self.delay = 0.0
        # 登入後、提示字元之前設備先說的話；question 是要人回答才往下走的問題
        self.banner = "\r\n*** Authorized users only ***\r\n"
        self.question = ""
        self.answers: list[str] = []
        self.interactive_only = False      # 只收鍵盤互動式驗證（TACACS 常見）
        self.commands: list[str] = []
        self.logins = 0
        self.tries = 0             # 送來幾次帳密（對的錯的都算）
        self.slow_login = 0.0      # 登入後過多久才給提示字元
        self.auth_delay = 0.0      # Telnet：送出密碼後，驗證要多久（TACACS 慢的時候）
        self.paging = False        # 關分頁的指令這台不認得：畫面一頁一頁給，要按鍵才有下一頁
        self.pages = 0
        self.live = 0
        self.most_live = 0
        self.logouts = 0
        self.screens = {
            "display install active": "Active packages on slot 1:\n  flash:/boot-r6728.bin\n  flash:/system-r6728.bin",
            "show install active": "Active Packages:\n  cat9k_iosxe.17.09.04a.SPA.bin",
            "display transceiver diagnosis interface": "\n".join(
                f"Ten-GigabitEthernet1/0/{n} transceiver diagnostic information:" for n in range(1, 61)
            ),
        }

    # 設備說沒有這個指令時的畫面：一行指著出錯位置的 ^，再一行說明
    unknown = "                 ^\r\n % Unrecognized command found at '^' position.\r\n"

    async def handle(self, process) -> None:
        self.logins += 1
        self.live += 1
        self.most_live = max(self.most_live, self.live)
        process.stdout.write(self.banner)
        try:
            if self.question:
                process.stdout.write(self.question)
                self.answers.append((await process.stdin.readline()).strip())
                process.stdout.write("\r\n")
            if self.slow_login:
                await asyncio.sleep(self.slow_login)
            process.stdout.write(self.prompt)
            async for line in process.stdin:
                command = line.strip()
                process.stdout.write(command + "\r\n")     # 設備會回顯
                if not command:
                    process.stdout.write(self.prompt)
                    continue
                self.commands.append(command)
                if command in ("quit", "exit"):
                    self.logouts += 1
                    break
                if command.startswith(("screen-length", "terminal ")):
                    if self.paging:
                        process.stdout.write(self.unknown + self.prompt)
                    else:
                        process.stdout.write(self.prompt)
                    continue
                if self.delay:
                    await asyncio.sleep(self.delay)
                screen = self.screens.get(command)
                if screen is None:
                    process.stdout.write(self.unknown + self.prompt)
                    continue
                if self.paging:
                    lines = screen.split("\n")
                    for start in range(0, len(lines), 20):
                        if start:
                            process.stdout.write("  ---- More ----")
                            await process.stdin.read(1)
                            self.pages += 1
                            process.stdout.write("\x1b[16D                \x1b[16D")
                        process.stdout.write("\r\n".join(lines[start:start + 20]) + "\r\n")
                    process.stdout.write(self.prompt)
                    continue
                process.stdout.write(screen.replace("\n", "\r\n") + "\r\n" + self.prompt)
        except (asyncssh.BreakReceived, asyncssh.TerminalSizeChanged, ConnectionError):
            pass
        finally:
            self.live -= 1
            process.exit(0)


def _auth(fake: FakeSwitch):
    class Auth(asyncssh.SSHServer):
        def begin_auth(self, username: str) -> bool:
            return True

        def password_auth_supported(self) -> bool:
            return not fake.interactive_only

        def validate_password(self, username: str, password: str) -> bool:
            fake.tries += 1
            return (username, password) == (USER, PASSWORD)

        def kbdint_auth_supported(self) -> bool:
            return fake.interactive_only

        def get_kbdint_challenge(self, username: str, lang: str, submethods: str):
            return "", "", "", [("Password: ", False)]

        def validate_kbdint_response(self, username: str, responses) -> bool:
            return (username, list(responses)) == (USER, [PASSWORD])

    return Auth


@pytest.fixture
async def switch(monkeypatch: pytest.MonkeyPatch):
    fake = FakeSwitch()
    server = await asyncssh.listen(
        "127.0.0.1", 0, server_factory=_auth(fake),
        server_host_keys=[asyncssh.generate_private_key("ssh-ed25519")],
        process_factory=fake.handle, encoding="utf-8", line_editor=False,
    )
    port = server.sockets[0].getsockname()[1]
    for name, value in {
        "enabled": True, "username": USER, "password": PASSWORD, "enable_password": "", "keyboard_interactive": False, "port": port,
        "protocol": "ssh",
        "connect_timeout": 5.0, "command_timeout": 5.0, "max_sessions": 2,
        "idle_seconds": 0.2, "rest_seconds": 60.0, "auth_failure_limit": 2,
        "auth_cooldown_seconds": 300,
    }.items():
        monkeypatch.setattr(settings.ssh, name, value)
    fake.pool = SshPool()
    yield fake
    await fake.pool.close_all()
    server.close()
    await server.wait_closed()


def ctx(ip: str = "127.0.0.1", vendor: DeviceType = DeviceType.HPE) -> FetchContext:
    return FetchContext(
        switch_ip=ip, switch_hostname="SW-1", device_type=vendor, tenant_group=TenantGroup.F18,
    )


async def test_it_logs_in_turns_paging_off_runs_the_command_and_gives_the_clean_screen(switch):
    result = await SshFetcher("get_version", switch.pool).fetch(ctx())

    assert result.success, result.error
    # 只有設備的畫面：沒有回顯的指令、沒有提示字元、沒有歡迎畫面
    assert result.raw_output == (
        "Active packages on slot 1:\n  flash:/boot-r6728.bin\n  flash:/system-r6728.bin"
    )
    assert switch.commands == ["screen-length disable", "display install active"]


async def test_items_of_one_device_share_a_login_and_it_logs_out_when_idle(switch):
    version, optics = await asyncio.gather(
        SshFetcher("get_version", switch.pool).fetch(ctx()),
        SshFetcher("get_gbic_details", switch.pool).fetch(ctx()),
    )

    assert version.success and optics.success
    assert len(optics.raw_output.split("\n")) == 60
    # 登入一次、同時只有一條連線
    assert (switch.logins, switch.most_live) == (1, 1)
    assert switch.pool.open_sessions == 1
    # 閒置一下就登出，不留 session 在設備上
    await asyncio.sleep(0.8)
    assert (switch.pool.open_sessions, switch.logouts, switch.live) == (0, 1, 0)


async def test_a_cisco_device_is_asked_the_cisco_way(switch):
    switch.prompt = "SW-1#"

    result = await SshFetcher("get_version", switch.pool).fetch(ctx(vendor=DeviceType.CISCO_IOS))

    assert result.success, result.error
    assert result.raw_output == "Active Packages:\n  cat9k_iosxe.17.09.04a.SPA.bin"
    assert "terminal length 0" in switch.commands and switch.commands[-1] == "show install active"


async def test_a_device_that_asks_to_continue_at_login_gets_its_answer(switch):
    """Comware 登入後可能先問一句要不要繼續。"""
    switch.question = "Press Y or ENTER to continue, N to exit."

    result = await SshFetcher("get_version", switch.pool).fetch(ctx())

    assert result.success, result.error
    assert switch.answers == [""] and result.raw_output.startswith("Active packages on slot 1:")


async def test_a_device_that_only_takes_the_password_as_a_question_still_logs_in(switch, monkeypatch):
    """帳密轉給認證伺服器的設備，常常只收鍵盤互動式驗證。"""
    switch.interactive_only = True
    # 假交換器不讓同一條連線換方法再試一次（真設備大多可以），所以直接用問答式
    monkeypatch.setattr(settings.ssh, "keyboard_interactive", True)

    result = await SshFetcher("get_version", switch.pool).fetch(ctx())

    assert result.success, result.error
    assert switch.logins == 1


async def test_a_long_login_banner_is_not_taken_for_the_screen(switch):
    switch.banner = (
        "\r\n" + "*" * 70 + "\r\n* WARNING: authorised access only > all activity is logged #\r\n"
        "* Last login: Tue Dec 29 <console>\r\n" + "*" * 70 + "\r\n\r\n"
    )

    result = await SshFetcher("get_version", switch.pool).fetch(ctx())

    assert result.success, result.error
    assert result.raw_output == (
        "Active packages on slot 1:\n  flash:/boot-r6728.bin\n  flash:/system-r6728.bin"
    )


async def test_a_question_nobody_expected_fails_and_hangs_up_instead_of_waiting_forever(switch, monkeypatch):
    """例如設備要求先改密碼：不亂回答，放棄並關掉連線。"""
    monkeypatch.setattr(settings.ssh, "connect_timeout", 2.0)
    switch.question = "Your password has expired. Enter new password:"
    switch.prompt = ""

    started = asyncio.get_running_loop().time()
    result = await SshFetcher("get_version", switch.pool).fetch(ctx())

    assert not result.success and result.unresponsive
    assert asyncio.get_running_loop().time() - started < 60
    await asyncio.sleep(0.3)
    assert (switch.pool.open_sessions, switch.live) == (0, 0)
    assert switch.commands == []


async def test_a_command_the_device_refuses_still_hands_back_the_screen(switch):
    result = await SshFetcher("get_dynamic_acl", switch.pool).fetch(ctx())

    assert result.success and "Unrecognized command" in result.raw_output


async def test_a_device_that_does_not_answer_is_left_alone_for_a_while(switch, monkeypatch):
    monkeypatch.setattr(settings.ssh, "command_timeout", 0.3)
    switch.delay = 2.0

    slow = await SshFetcher("get_version", switch.pool).fetch(ctx())
    again = await SshFetcher("get_version", switch.pool).fetch(ctx())

    assert not slow.success and slow.unresponsive and "沒有回到提示字元" in slow.error
    # 連線關掉了，而且短時間內不再登入這台
    assert switch.pool.open_sessions == 0
    assert not again.success and again.unresponsive and "先不再問" in again.error
    assert switch.logins == 1


async def test_refused_logins_stop_everything_before_the_account_is_locked(switch, monkeypatch):
    monkeypatch.setattr(settings.ssh, "password", "wrong")
    fetcher = SshFetcher("get_version", switch.pool)

    first = await fetcher.fetch(ctx("127.0.0.1"))
    second = await fetcher.fetch(ctx("localhost"))
    third = await fetcher.fetch(ctx("127.0.0.1"))

    assert "帳號或密碼不對" in first.error and "帳號或密碼不對" in second.error
    # 連續兩台被拒：整個暫停，不再去試第三次
    assert "先暫停 SSH" in third.error
    assert (switch.logins, switch.tries) == (0, 2)


async def test_one_device_that_cannot_be_logged_into_does_not_stop_the_others(switch, monkeypatch):
    """預設：哪一台不行就跳過那一台。換設備的空窗期好幾台登不進去是正常的。"""
    import app.fetchers.ssh as ssh

    monkeypatch.setattr(settings.ssh, "auth_failure_limit", 0)
    monkeypatch.setattr(settings.ssh, "max_sessions", 20)
    monkeypatch.setattr(settings.ssh, "connect_timeout", 2.0)
    real = ssh._login

    def login(ip: str, vendor: DeviceType):
        host, _, n = ip.partition("#")
        if n in ("1", "2", "3", "4"):
            raise SshError("SSH 登入被拒絕：帳號或密碼不對", refused=True)
        if n == "5":
            raise SshError("SSH 連不上：連線逾時", unresponsive=True)
        return real(host, vendor)

    monkeypatch.setattr(ssh, "_login", login)
    results = await asyncio.gather(*(
        switch.pool.run(f"127.0.0.1#{n}", DeviceType.HPE, ["display install active"])
        for n in range(1, 13)
    ), return_exceptions=True)

    failed = [n for n, r in enumerate(results, 1) if isinstance(r, Exception)]
    assert failed == [1, 2, 3, 4, 5]
    assert all(isinstance(r, str) and r.startswith("Active packages") for r in results[5:])
    assert switch.logins == 7


async def test_a_wrong_password_is_tried_on_one_device_at_a_time_not_on_all_at_once(switch, monkeypatch):
    """帳密錯的時候，同時要撈的幾十台不能一起送出登入：那會直接把帳號鎖住。"""
    monkeypatch.setattr(settings.ssh, "password", "wrong")
    monkeypatch.setattr(settings.ssh, "max_sessions", 20)
    monkeypatch.setattr(settings.ssh, "auth_failure_limit", 3)
    # 30 台「不同的設備」同時撈（都連到同一台假交換器）
    import app.fetchers.ssh as ssh

    real = ssh._login
    monkeypatch.setattr(ssh, "_login", lambda ip, vendor: real(ip.split("#")[0], vendor))
    pool = switch.pool
    results = await asyncio.gather(*(
        pool.run("127.0.0.1" if n == 0 else f"127.0.0.1#{n}", DeviceType.HPE, ["display install active"])
        for n in range(30)
    ), return_exceptions=True)

    assert all(isinstance(r, SshError) for r in results)
    assert switch.tries == 3 and switch.logins == 0
    assert sum("帳號或密碼不對" in str(r) for r in results) == 3


async def test_a_device_that_refused_the_login_rests_briefly_and_is_tried_again_next_round(switch, monkeypatch):
    monkeypatch.setattr(settings.ssh, "password", "wrong")
    monkeypatch.setattr(settings.ssh, "auth_failure_limit", 99)
    fetcher = SshFetcher("get_version", switch.pool)

    first = await fetcher.fetch(ctx())
    again = await fetcher.fetch(ctx())

    assert "帳號或密碼不對" in first.error and "這台拒絕登入" in again.error
    assert switch.tries == 1
    # 只放一下子：換設備的空窗期登不進去是正常的，下一輪就要再試
    monkeypatch.setattr(settings.ssh, "password", PASSWORD)
    switch.pool._resting["127.0.0.1"] = (0.0, "這台拒絕登入")   # 休息時間過了
    assert (await fetcher.fetch(ctx())).success


async def test_a_login_nobody_waits_for_any_more_is_logged_out_not_left_on_the_device(switch):
    """整台設備逾時被取消時，登入可能正做到一半：做完要馬上登出。"""
    switch.slow_login = 0.6
    task = asyncio.create_task(SshFetcher("get_version", switch.pool).fetch(ctx()))
    await asyncio.sleep(0.2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    for _ in range(60):
        await asyncio.sleep(0.1)
        if switch.logins and not switch.live:
            break
    assert (switch.logins, switch.live, switch.pool.open_sessions) == (1, 0, 0)
    assert switch.commands[-1] == "quit"
    # 位子有還回去：之後照常可以撈
    switch.slow_login = 0.0
    assert (await SshFetcher("get_version", switch.pool).fetch(ctx())).success


async def test_a_command_cut_short_closes_the_session_and_gives_the_slot_back(switch, monkeypatch):
    monkeypatch.setattr(settings.ssh, "max_sessions", 1)
    switch.delay = 1.0
    task = asyncio.create_task(SshFetcher("get_version", switch.pool).fetch(ctx()))
    await asyncio.sleep(0.5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    for _ in range(60):
        await asyncio.sleep(0.1)
        if not switch.live:
            break
    assert (switch.live, switch.pool.open_sessions) == (0, 0)
    switch.delay = 0.0
    assert (await SshFetcher("get_version", switch.pool).fetch(ctx("localhost"))).success


def test_only_reading_commands_are_ever_sent() -> None:
    """指令是寫死的唯讀指令：沒有任何會改設定、存檔、重開的字。"""
    for by_vendor in COMMANDS.values():
        for commands in by_vendor.values():
            for command in commands:
                assert command.split()[0] in ("display", "show"), command
                assert not any(
                    word in command.split()
                    for word in ("configure", "system-view", "save", "write", "reload", "reboot",
                                 "delete", "reset", "clear", "undo", "no", "copy", "shutdown")
                ), command


async def test_without_credentials_nothing_is_attempted(switch, monkeypatch):
    monkeypatch.setattr(settings.ssh, "password", "")

    result = await SshFetcher("get_version", switch.pool).fetch(ctx())

    assert not result.success and "SSH__USERNAME / SSH__PASSWORD" in result.error
    assert switch.logins == 0


async def test_a_device_that_is_done_logs_out_at_once_without_waiting_to_be_idle(switch, monkeypatch):
    monkeypatch.setattr(settings.ssh, "idle_seconds", 30.0)
    assert (await SshFetcher("get_version", switch.pool).fetch(ctx())).success
    assert switch.pool.open_sessions == 1

    await switch.pool.done_with("127.0.0.1")

    assert (switch.pool.open_sessions, switch.logouts, switch.live) == (0, 1, 0)


async def test_never_more_sessions_than_the_limit(switch, monkeypatch):
    monkeypatch.setattr(settings.ssh, "max_sessions", 1)
    monkeypatch.setattr(settings.ssh, "idle_seconds", 0.05)
    switch.delay = 0.1
    fetcher = SshFetcher("get_version", switch.pool)

    # 兩台「不同的設備」（同一台假交換器的兩個位址）同時撈
    results = await asyncio.gather(fetcher.fetch(ctx("127.0.0.1")), fetcher.fetch(ctx("localhost")))

    assert all(r.success for r in results), [r.error for r in results]
    assert switch.logins == 2 and switch.most_live == 1


def test_every_item_has_a_command_for_every_vendor() -> None:
    for item, by_vendor in COMMANDS.items():
        assert set(by_vendor) == set(DeviceType), item
        assert all(commands and all(commands) for commands in by_vendor.values())


def test_an_ssh_error_says_whether_the_device_is_worth_asking_again() -> None:
    assert SshError("x").unresponsive is False
    assert SshError("x", unresponsive=True).unresponsive is True


def test_the_reason_keeps_what_comes_after_the_first_line() -> None:
    from app.fetchers.ssh import _reason

    error = RuntimeError("\nA paramiko SSHException occurred during connection creation:\n\nError reading SSH protocol banner\n\n")
    assert _reason(error).endswith("connection creation: Error reading SSH protocol banner")
    assert _reason(RuntimeError("")) == "RuntimeError"


# ── Telnet ───────────────────────────────────────────────────────


class _TelnetLines:
    """把 Telnet 連線包成假交換器看得懂的樣子：一次讀一行、寫字串。"""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._reader, self._writer = reader, writer
        self._buffer = ""
        self._skip_lf = False
        self.stdin = self
        self.stdout = self

    def write(self, text: str) -> None:
        self._writer.write(text.encode())

    async def readline(self) -> str:
        while True:
            for index, char in enumerate(self._buffer):
                if char in "\r\n":
                    line, self._buffer = self._buffer[:index], self._buffer[index + 1:]
                    if char == "\r":
                        if self._buffer[:1] in ("\n", "\x00"):
                            self._buffer = self._buffer[1:]
                        elif not self._buffer:
                            self._skip_lf = True
                    return line
            data = await self._reader.read(4096)
            if not data:
                raise ConnectionError
            # 客戶端回的 Telnet 協商（IAC 開頭的三個位元組）不是使用者打的字
            data = re.sub(rb"\xff[\xfb-\xfe].", b"", data, flags=re.S)
            chunk = data.decode(errors="ignore")
            if self._skip_lf and chunk[:1] in ("\n", "\x00"):
                chunk = chunk[1:]
            self._skip_lf = False
            self._buffer += chunk

    async def read(self, n: int) -> str:
        while not self._buffer:
            data = await self._reader.read(4096)
            if not data:
                raise ConnectionError
            self._buffer += re.sub(rb"\xff[\xfb-\xfe].", b"", data, flags=re.S).decode(errors="ignore")
        text, self._buffer = self._buffer[:n], self._buffer[n:]
        return text

    def __aiter__(self):
        return self

    async def __anext__(self) -> str:
        try:
            return await self.readline()
        except ConnectionError:
            raise StopAsyncIteration from None

    def exit(self, code: int) -> None:
        self._writer.close()


@pytest.fixture
async def telnet(switch, monkeypatch: pytest.MonkeyPatch):
    """同一台假交換器，另外開一個 Telnet 的門：先問帳號密碼，對了才進去。"""

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        lines = _TelnetLines(reader, writer)
        # 真的設備一連上就先送 Telnet 協商：WILL ECHO、WILL SGA、DO TERMINAL-TYPE
        writer.write(b"\xff\xfb\x01\xff\xfb\x03\xff\xfd\x18")
        try:
            while True:
                lines.write("\r\nlogin: ")
                user = await lines.readline()
                lines.write(user + "\r\nPassword: ")
                password = await lines.readline()
                switch.tries += 1
                if (user, password) == (USER, PASSWORD):
                    await asyncio.sleep(switch.auth_delay)
                    break
                lines.write("\r\nLogin failed\r\n")
        except ConnectionError:
            writer.close()
            return
        await switch.handle(lines)

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    monkeypatch.setattr(settings.ssh, "telnet_port", server.sockets[0].getsockname()[1])
    monkeypatch.setattr(settings.ssh, "protocol", "telnet")
    monkeypatch.setattr("app.fetchers.ssh._telnet_devices", set())
    yield switch
    await switch.pool.close_all()
    server.close()


async def test_telnet_logs_in_runs_the_command_and_logs_out(telnet):
    version, optics = await asyncio.gather(
        SshFetcher("get_version", telnet.pool).fetch(ctx()),
        SshFetcher("get_gbic_details", telnet.pool).fetch(ctx()),
    )

    assert version.success, version.error
    assert version.raw_output == (
        "Active packages on slot 1:\n  flash:/boot-r6728.bin\n  flash:/system-r6728.bin"
    )
    assert optics.success and len(optics.raw_output.split("\n")) == 60
    assert (telnet.logins, telnet.most_live) == (1, 1)
    await telnet.pool.done_with("127.0.0.1")
    await asyncio.sleep(0.3)
    assert (telnet.pool.open_sessions, telnet.logouts, telnet.live) == (0, 1, 0)


async def test_telnet_the_cisco_way(telnet):
    telnet.prompt = "SW-1#"

    result = await SshFetcher("get_version", telnet.pool).fetch(ctx(vendor=DeviceType.CISCO_NXOS))

    assert result.success, result.error
    assert result.raw_output == "Active Packages:\n  cat9k_iosxe.17.09.04a.SPA.bin"


async def test_telnet_with_a_wrong_password_says_so(telnet, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(settings.ssh, "password", "wrong")

    result = await SshFetcher("get_version", telnet.pool).fetch(ctx())

    assert not result.success
    assert "Telnet 登入沒有成功" in result.error
    assert telnet.logins == 0 and telnet.pool.open_sessions == 0
    assert telnet.tries == 1        # 密碼只送一次，不會一直重試


async def test_auto_falls_back_to_telnet_when_ssh_is_closed_and_remembers(
    telnet, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import socket

    from app.fetchers import ssh as module

    with socket.socket() as closed:
        closed.bind(("127.0.0.1", 0))
        monkeypatch.setattr(settings.ssh, "port", closed.getsockname()[1])   # 沒人在聽
    monkeypatch.setattr(settings.ssh, "protocol", "auto")

    first = await SshFetcher("get_version", telnet.pool).fetch(ctx())
    await telnet.pool.done_with("127.0.0.1")
    assert first.success, first.error
    assert module._telnet_devices == {"127.0.0.1"}

    tried: list[bool] = []
    real = module._connect
    monkeypatch.setattr(
        module, "_connect", lambda ip, vendor, telnet: (tried.append(telnet), real(ip, vendor, telnet))[1],
    )
    second = await SshFetcher("get_version", telnet.pool).fetch(ctx())
    assert second.success and tried == [True]      # 第二次不再先試 SSH


async def test_auto_uses_ssh_when_ssh_works(telnet, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.fetchers import ssh as module

    monkeypatch.setattr(settings.ssh, "protocol", "auto")

    result = await SshFetcher("get_version", telnet.pool).fetch(ctx())

    assert result.success and module._telnet_devices == set()


async def test_auto_does_not_resend_a_refused_password_over_telnet(
    telnet, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings.ssh, "protocol", "auto")
    monkeypatch.setattr(settings.ssh, "password", "wrong")

    result = await SshFetcher("get_version", telnet.pool).fetch(ctx())

    assert not result.success and "SSH 登入被拒絕" in result.error


async def test_telnet_waits_for_a_slow_login_and_sends_the_password_once(telnet):
    """驗證慢（TACACS 要幾秒）、登入後還有一段提到 password 和 login 的公告。"""
    telnet.auth_delay = 2.5
    telnet.banner = (
        "\r\n******************************************\r\n"
        "* Unauthorized login is prohibited.      *\r\n"
        "* Your password will expire in 30 days.  *\r\n"
        "******************************************\r\n"
    )

    result = await SshFetcher("get_version", telnet.pool).fetch(ctx())

    assert result.success, result.error
    assert telnet.tries == 1
    # 帳號密碼沒有被當成指令送進設備
    assert USER not in telnet.commands and PASSWORD not in telnet.commands


async def test_telnet_answers_the_comware_continue_question(telnet):
    telnet.question = "Press Y or ENTER to continue, N to exit."

    result = await SshFetcher("get_version", telnet.pool).fetch(ctx())

    assert result.success, result.error
    assert telnet.answers == [""]


async def test_telnet_hangs_up_on_a_question_it_does_not_know(telnet, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(settings.ssh, "connect_timeout", 1.5)
    telnet.question = "Your password has expired. Enter new password: "

    result = await SshFetcher("get_version", telnet.pool).fetch(ctx())

    assert not result.success
    assert telnet.answers == [] and telnet.commands == []     # 什麼都沒回答
    await asyncio.sleep(0.2)
    assert telnet.live == 0


# ── 設備回的不是預期的畫面 ───────────────────────────────────────


async def test_a_device_that_pages_its_output_is_paged_through(switch):
    """關分頁的指令這台不認得：畫面停在 More，要自己按下一頁，不能等到逾時。"""
    switch.paging = True
    started = asyncio.get_running_loop().time()

    result = await SshFetcher("get_gbic_details", switch.pool).fetch(ctx())

    assert result.success, result.error
    lines = result.raw_output.split("\n")
    assert len(lines) == 60 and switch.pages == 2
    # More 那一行和擦掉它的控制碼都不留在畫面裡，每一行都從第一個字開始
    assert all(line.startswith("Ten-GigabitEthernet1/0/") for line in lines)
    assert asyncio.get_running_loop().time() - started < 4


async def test_telnet_pages_through_too(telnet):
    telnet.paging = True

    result = await SshFetcher("get_gbic_details", telnet.pool).fetch(ctx())

    assert result.success, result.error
    assert len(result.raw_output.split("\n")) == 60


async def test_an_unknown_command_comes_back_at_once_and_the_next_one_still_works(switch):
    started = asyncio.get_running_loop().time()

    acl = await SshFetcher("get_dynamic_acl", switch.pool).fetch(ctx())
    version = await SshFetcher("get_version", switch.pool).fetch(ctx())

    assert acl.success and version.success
    assert switch.logins == 1                       # 同一條連線繼續用
    assert asyncio.get_running_loop().time() - started < 4
