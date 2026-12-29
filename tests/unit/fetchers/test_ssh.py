"""SSH 撈取：對一台假的交換器（本機的 SSH 伺服器）真的登入、下指令、登出。"""
from __future__ import annotations

import asyncio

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
                    process.stdout.write(self.prompt)
                    continue
                if self.delay:
                    await asyncio.sleep(self.delay)
                screen = self.screens.get(command)
                if screen is None:
                    process.stdout.write("% Unrecognized command found at '^' position.\r\n" + self.prompt)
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


async def test_a_command_the_device_refuses_is_an_error_not_empty_data(switch):
    result = await SshFetcher("get_dynamic_acl", switch.pool).fetch(ctx())

    assert not result.success and not result.unresponsive
    assert "設備不接受這個指令：display mac-authentication connection" in result.error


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
