"""對一台真的設備試一次 SSH 撈取：登入、每個項目下一次指令、登出。

用法（帳密照正式環境一樣放環境變數，不要寫在指令列）：

    SSH__ENABLED=true SSH__USERNAME=... SSH__PASSWORD=... \
        python scripts/ssh_check.py <設備 IP> <hpe|ios|nxos> [--show]

每個項目印一行：成功（幾行、花幾秒）或失敗的原因。加 --show 會把設備回的畫面印出來
（畫面裡有設備設定，注意不要外流）。
"""
from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core.config import settings
from app.core.enums import DeviceType, TenantGroup
from app.fetchers.base import FetchContext
from app.fetchers.ssh import COMMANDS, SshFetcher, ssh_pool

VENDORS = {"hpe": DeviceType.HPE, "ios": DeviceType.CISCO_IOS, "nxos": DeviceType.CISCO_NXOS}


async def main(ip: str, vendor: DeviceType, show: bool) -> int:
    if not settings.ssh.username or not settings.ssh.password:
        print("沒有設定 SSH__USERNAME / SSH__PASSWORD")
        return 2
    ctx = FetchContext(
        switch_ip=ip, switch_hostname=ip, device_type=vendor, tenant_group=next(iter(TenantGroup)),
    )
    failed = 0
    try:
        for item in COMMANDS:
            started = time.monotonic()
            result = await SshFetcher(item).fetch(ctx)
            took = time.monotonic() - started
            command = "; ".join(COMMANDS[item][vendor])
            if result.success:
                lines = result.raw_output.count("\n") + 1 if result.raw_output else 0
                print(f"✓ {item}（{command}）：{lines} 行，{took:.1f} 秒")
                if show:
                    print(result.raw_output)
            else:
                failed += 1
                print(f"✗ {item}（{command}）：{result.error}（{took:.1f} 秒）")
    finally:
        await ssh_pool.close_all()
        print("已登出")
    return 1 if failed else 0


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != "--show"]
    if len(args) != 2 or args[1] not in VENDORS:
        print(__doc__)
        sys.exit(2)
    sys.exit(asyncio.run(main(args[0], VENDORS[args[1]], "--show" in sys.argv)))
