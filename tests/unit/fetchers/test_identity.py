"""Unit tests for the API identity fallback (app.fetchers.identity)."""
from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from app.core.config import settings
from app.core.enums import DeviceType, TenantGroup
from app.fetchers.base import FetchContext, FetchResult
from app.fetchers.identity import (
    IDENTITY_FETCH_TYPE,
    fetch_identity_via_api,
    identity_api_configured,
)
from app.fetchers.registry import fetcher_registry

NXOS_OUTPUT = """\
Cisco Nexus Operating System (NX-OS) Software
  cisco Nexus9000 C93180YC-FX Chassis
  Processor Board ID FDO21510JKR
  Device name: N9K-CORE-01
"""


class FakeFetcher:
    """Answers per device_type; records every call."""

    fetch_type = IDENTITY_FETCH_TYPE

    def __init__(self, responses: dict[DeviceType, FetchResult]) -> None:
        self._responses = responses
        self.calls: list[DeviceType] = []

    async def fetch(self, ctx: FetchContext) -> FetchResult:
        self.calls.append(ctx.device_type)
        return self._responses.get(
            ctx.device_type,
            FetchResult(raw_output="", success=False, error="HTTP 404"),
        )


@pytest.fixture
def registry() -> Iterator[None]:
    saved = dict(fetcher_registry._fetchers)
    fetcher_registry.clear()
    yield
    fetcher_registry.clear()
    fetcher_registry._fetchers.update(saved)


@pytest.fixture
def endpoint(monkeypatch: pytest.MonkeyPatch) -> Any:
    def _set(value: str | dict[str, str]) -> None:
        monkeypatch.setattr(
            settings.fetcher_endpoint, IDENTITY_FETCH_TYPE, value,
        )
    return _set


async def _fetch(**kwargs: Any) -> Any:
    return await fetch_identity_via_api(
        "10.0.0.1", tenant_group=TenantGroup.F18, **kwargs,
    )


async def test_not_configured_returns_none_without_calling(
    registry: None, endpoint: Any,
) -> None:
    """端點預設為空 = 功能未啟用，不應發出任何請求。"""
    endpoint("")
    fetcher = FakeFetcher({})
    fetcher_registry.register(fetcher)  # type: ignore[arg-type]

    assert identity_api_configured() is False
    assert await _fetch() is None
    assert fetcher.calls == []


async def test_endpoint_set_but_fetcher_not_registered(
    registry: None, endpoint: Any,
) -> None:
    endpoint("/identity/{switch_ip}")
    assert identity_api_configured() is False
    assert await _fetch() is None


async def test_single_endpoint_is_called_once(
    registry: None, endpoint: Any,
) -> None:
    """端點不分廠牌時，不知道廠牌也只打一次。"""
    endpoint("/identity/{switch_ip}")
    fetcher = FakeFetcher({
        t: FetchResult(raw_output=NXOS_OUTPUT) for t in DeviceType
    })
    fetcher_registry.register(fetcher)  # type: ignore[arg-type]

    identity = await _fetch()

    assert len(fetcher.calls) == 1
    assert identity.serial_number == "FDO21510JKR"
    assert identity.hostname == "N9K-CORE-01"
    # 廠牌以輸出內容為準，不是用來打 API 的那個 device_type
    assert identity.vendor == DeviceType.CISCO_NXOS


async def test_per_vendor_endpoint_tries_each_until_one_parses(
    registry: None, endpoint: Any,
) -> None:
    endpoint({"hpe": "/hpe", "ios": "/ios", "nxos": "/nxos"})
    fetcher = FakeFetcher({
        DeviceType.CISCO_NXOS: FetchResult(raw_output=NXOS_OUTPUT),
    })
    fetcher_registry.register(fetcher)  # type: ignore[arg-type]

    identity = await _fetch()

    assert identity.serial_number == "FDO21510JKR"
    assert fetcher.calls[-1] == DeviceType.CISCO_NXOS
    assert len(fetcher.calls) == 3  # HPE、IOS 失敗後才試到 NX-OS


async def test_vendor_hint_is_tried_first(
    registry: None, endpoint: Any,
) -> None:
    endpoint({"hpe": "/hpe", "ios": "/ios", "nxos": "/nxos"})
    fetcher = FakeFetcher({
        DeviceType.CISCO_NXOS: FetchResult(raw_output=NXOS_OUTPUT),
    })
    fetcher_registry.register(fetcher)  # type: ignore[arg-type]

    identity = await _fetch(vendor_hint=DeviceType.CISCO_NXOS)

    assert identity.serial_number == "FDO21510JKR"
    assert fetcher.calls == [DeviceType.CISCO_NXOS]


async def test_only_configured_vendors_are_tried(
    registry: None, endpoint: Any,
) -> None:
    endpoint({"ios": "/ios"})
    fetcher = FakeFetcher({})
    fetcher_registry.register(fetcher)  # type: ignore[arg-type]

    assert await _fetch() is None
    assert fetcher.calls == [DeviceType.CISCO_IOS]


async def test_unparseable_output_returns_none(
    registry: None, endpoint: Any,
) -> None:
    endpoint("/identity/{switch_ip}")
    fetcher = FakeFetcher({
        t: FetchResult(raw_output="% Invalid input") for t in DeviceType
    })
    fetcher_registry.register(fetcher)  # type: ignore[arg-type]

    assert await _fetch() is None
