"""config/scheduler.yaml loading (app.main.load_fetcher_config)."""
from __future__ import annotations

from app.main import load_fetcher_config


def test_identity_fetcher_is_registered_but_not_scheduled() -> None:
    """scheduled: false 的 fetcher 要註冊（才能被呼叫），但不能進排程。

    若它進了排程，採集迴圈會把它當一般採集項目跑，找不到對應的資料表而失敗。
    """
    config = load_fetcher_config()

    assert "get_device_identity" in config["fetchers"]
    assert "get_device_identity" not in {j["name"] for j in config["jobs"]}


def test_regular_fetchers_are_still_scheduled() -> None:
    config = load_fetcher_config()
    job_names = {j["name"] for j in config["jobs"]}

    for name in ("get_fan", "get_mac_table", "get_version"):
        assert name in config["fetchers"]
        assert name in job_names
