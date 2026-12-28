"""撈資料的進度以項目計：設備同時撈，照台數會很久不動。"""
from __future__ import annotations

from app.services import device_collection
from app.services.device_collection import ItemResult, collect_device


async def test_each_finished_item_moves_the_progress(monkeypatch) -> None:
    async def collect_item(target, api_name, **_):
        return ItemResult(api_name=api_name, status="ok")

    monkeypatch.setattr(device_collection, "collect_item", collect_item)
    seen: list[int] = []
    result = await collect_device(
        object(), ("a", "b", "c"), snmp=None, api=None, parallel=2,
        on_item=lambda: seen.append(len(seen) + 1),
    )
    assert seen == [1, 2, 3] and len(result.items) == 3


def test_progress_is_a_fraction_only_while_collecting() -> None:
    assert device_collection.item_progress("M") is None
    device_collection._item_progress["M"] = [3, 12]
    try:
        assert device_collection.item_progress("M") == 0.25
    finally:
        device_collection._item_progress.pop("M")
    device_collection._item_progress["M"] = [0, 0]
    try:
        assert device_collection.item_progress("M") is None
    finally:
        device_collection._item_progress.pop("M")
