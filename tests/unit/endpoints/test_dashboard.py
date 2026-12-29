"""
Unit tests for Dashboard API endpoints.

Tests /config/frontend, /maintenance/{id}/summary, and
/maintenance/{id}/indicator/{type}/details routes.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api.endpoints.auth import get_current_user
from app.api.endpoints.dashboard import router
from app.db.base import get_async_session

# ── Helpers ──────────────────────────────────────────────────────


def _create_app(user_override=None, session_override=None):
    """Build a throwaway FastAPI app wired to the dashboard router."""
    app = FastAPI()
    # dashboard router has no prefix in the source
    app.include_router(router)
    if user_override is not None:
        app.dependency_overrides[get_current_user] = lambda: user_override
    if session_override is not None:
        app.dependency_overrides[get_async_session] = lambda: session_override
    return app


def _mock_session():
    s = AsyncMock()
    s.execute = AsyncMock()
    s.commit = AsyncMock()
    s.refresh = AsyncMock()
    return s


# ══════════════════════════════════════════════════════════════════
# TestGetFrontendConfig
# ══════════════════════════════════════════════════════════════════


class TestGetFrontendConfig:
    """GET /config/frontend"""

    @pytest.mark.anyio
    async def test_returns_config(self, root_user):
        app = _create_app(user_override=root_user)

        with patch("app.api.endpoints.dashboard.settings") as mock_settings:
            mock_settings.frontend_polling_interval_seconds = 10
            mock_settings.checkpoint_interval_minutes = 5
            mock_settings.collection_interval_seconds = 30

            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                resp = await client.get("/config/frontend")

        assert resp.status_code == 200
        data = resp.json()
        assert data["polling_interval_seconds"] == 10
        assert data["checkpoint_interval_minutes"] == 5
        assert data["collection_interval_seconds"] == 30

    @pytest.mark.anyio
    async def test_returns_all_expected_keys(self, pm_user):
        app = _create_app(user_override=pm_user)

        with patch("app.api.endpoints.dashboard.settings") as mock_settings:
            mock_settings.frontend_polling_interval_seconds = 15
            mock_settings.checkpoint_interval_minutes = 10
            mock_settings.collection_interval_seconds = 60

            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                resp = await client.get("/config/frontend")

        assert resp.status_code == 200
        data = resp.json()
        expected_keys = {
            "polling_interval_seconds",
            "checkpoint_interval_minutes",
            "collection_interval_seconds",
        }
        assert set(data.keys()) == expected_keys


# ══════════════════════════════════════════════════════════════════
# TestGetMaintenanceSummary
# ══════════════════════════════════════════════════════════════════


class TestGetMaintenanceSummary:
    """GET /maintenance/{maintenance_id}/summary"""

    @pytest.mark.anyio
    async def test_returns_indicators(self, root_user):
        session = _mock_session()

        fake_summary = {
            "maintenance_id": "MAINT-001",
            "indicators": {
                "transceiver": {
                    "total_count": 100,
                    "pass_count": 95,
                    "fail_count": 5,
                    "pass_rate": 95.0,
                    "status": "warning",
                    "summary": "95% pass",
                    "collection_errors": 0,
                },
                "version": {
                    "total_count": 50,
                    "pass_count": 50,
                    "fail_count": 0,
                    "pass_rate": 100.0,
                    "status": "success",
                    "summary": "all pass",
                    "collection_errors": 0,
                },
            },
            "overall": {
                "total_count": 150,
                "pass_count": 145,
                "fail_count": 5,
                "pass_rate": 96.0,
                "status": "warning",
            },
        }

        app = _create_app(user_override=root_user, session_override=session)

        with patch(
            "app.api.endpoints.dashboard.acceptance.dashboard_summary",
            AsyncMock(return_value=fake_summary),
        ):

            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                resp = await client.get("/maintenance/MAINT-001/summary")

        assert resp.status_code == 200
        data = resp.json()
        assert data["maintenance_id"] == "MAINT-001"
        assert "transceiver" in data["indicators"]
        assert "version" in data["indicators"]
        assert data["overall"]["pass_rate"] == 96.0

    @pytest.mark.anyio
    async def test_owner_of_another_maintenance_can_read(self, pm_user):
        """Reading is open to everyone: a PM of MAINT-001 can look at MAINT-999."""
        session = _mock_session()
        app = _create_app(user_override=pm_user, session_override=session)

        with patch(
            "app.api.endpoints.dashboard.acceptance.dashboard_summary",
            AsyncMock(return_value={}),
        ):

            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                resp = await client.get("/maintenance/MAINT-999/summary")

        assert resp.status_code == 200

    @pytest.mark.anyio
    async def test_guest_without_token_can_read(self):
        """No Authorization header = guest: the summary is still readable."""
        session = _mock_session()

        fake_summary = {
            "maintenance_id": "MAINT-001",
            "indicators": {},
            "overall": {
                "total_count": 0,
                "pass_count": 0,
                "fail_count": 0,
                "pass_rate": 0.0,
                "status": "error",
            },
        }

        app = _create_app(session_override=session)  # no user override: no token

        with patch(
            "app.api.endpoints.dashboard.acceptance.dashboard_summary",
            AsyncMock(return_value=fake_summary),
        ):

            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                resp = await client.get("/maintenance/MAINT-001/summary")

        assert resp.status_code == 200


# ══════════════════════════════════════════════════════════════════
# TestGetIndicatorDetails
# ══════════════════════════════════════════════════════════════════


class TestGetIndicatorDetails:
    """GET /maintenance/{maintenance_id}/indicator/{indicator_type}/details"""

    @staticmethod
    def _report() -> dict:
        return {
            "maintenance_id": "MAINT-001",
            "checks": {
                "transceiver": {
                    "title": "光模組",
                    "total_count": 10, "pass_count": 7, "fail_count": 2,
                    "pending_count": 1, "ignored_count": 0,
                    "pass_rate": 70, "status": "error",
                    "items": [
                        {"device_id": 1, "device": "SW01", "ip": "10.0.0.1",
                         "state": "fail", "reason": "Te1/1/1：Rx 過低", "ignored": False},
                        {"device_id": 2, "device": "SW02", "ip": "10.0.0.2",
                         "state": "fail", "reason": "Te1/1/2：溫度過高", "ignored": False},
                        {"device_id": 3, "device": "SW03", "ip": "10.0.0.3",
                         "state": "pending", "reason": "等待 AI 解析", "ignored": False},
                    ],
                    "passed": [
                        {"device_id": 5, "device": "sw05", "ip": "10.0.0.5",
                         "state": "pass", "reason": "", "ignored": False},
                        {"device_id": 4, "device": "SW04", "ip": "10.0.0.4",
                         "state": "pass", "reason": "", "ignored": False},
                    ],
                },
            },
        }

    @pytest.mark.anyio
    async def test_returns_details(self, root_user):
        """明細來自驗收計算：不通過和待判定的都列出來，各自標明狀態。"""
        app = _create_app(user_override=root_user, session_override=_mock_session())

        with patch(
            "app.api.endpoints.dashboard.acceptance.evaluate",
            AsyncMock(return_value=self._report()),
        ):
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                resp = await client.get(
                    "/maintenance/MAINT-001/indicator/transceiver/details"
                )

        assert resp.status_code == 200
        data = resp.json()
        assert data["indicator_type"] == "transceiver"
        assert data["total_count"] == 10
        assert data["pass_count"] == 7
        assert data["fail_count"] == 2
        assert data["pending_count"] == 1
        # 沒指定分頁：有不通過就先看不通過；每個分頁各有幾項一起給
        assert data["tab"] == "fail" and data["total"] == 2
        assert data["tabs"] == {"fail": 2, "pending": 1, "passed": 2, "skipped": 0, "all": 5}
        assert [f["key"] for f in data["items"]] == ["1:", "2:"]

    @pytest.mark.anyio
    async def test_details_are_searched_and_paged(self, root_user):
        app = _create_app(user_override=root_user, session_override=_mock_session())
        with patch(
            "app.api.endpoints.dashboard.acceptance.evaluate",
            AsyncMock(return_value=self._report()),
        ):
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                base = "/maintenance/MAINT-001/indicator/transceiver/details"
                paged = (await client.get(base, params={"tab": "all", "limit": 2, "page": 3})).json()
                found = (await client.get(base, params={"tab": "all", "q": "溫度"})).json()

        assert (paged["total"], paged["page"], len(paged["items"])) == (5, 3, 1)
        # 搜尋也找原因；分頁的數量跟著搜尋結果
        assert [i["device"] for i in found["items"]] == ["SW02"]
        assert found["tabs"]["all"] == 1 and found["tabs"]["fail"] == 1

    @pytest.mark.anyio
    async def test_unknown_indicator_returns_error(self, root_user):
        app = _create_app(user_override=root_user, session_override=_mock_session())

        with patch(
            "app.api.endpoints.dashboard.acceptance.evaluate",
            AsyncMock(return_value=self._report()),
        ):
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                resp = await client.get(
                    "/maintenance/MAINT-001/indicator/nonexistent/details"
                )

        assert resp.status_code == 200
        assert "error" in resp.json()

    @pytest.mark.anyio
    async def test_guest_can_read_details_of_any_maintenance(self):
        """No token (guest) can read the details of any maintenance."""
        session = _mock_session()
        app = _create_app(session_override=session)

        with patch(
            "app.api.endpoints.dashboard.acceptance.evaluate",
            AsyncMock(return_value=self._report()),
        ):
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                resp = await client.get(
                    "/maintenance/MAINT-999/indicator/transceiver/details"
                )

        assert resp.status_code == 200
        assert "error" not in resp.json()
