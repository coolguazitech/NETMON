"""
Unit tests for Cases API endpoints.

Tests case listing, stats, sync, detail, update, notes, and change timeline
with mocked CaseService and DB sessions.
"""
from __future__ import annotations

import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from datetime import datetime, timezone

from httpx import AsyncClient, ASGITransport
from fastapi import FastAPI

from app.api.endpoints.auth import get_current_user
from app.api.endpoints.cases import router
from app.db.base import get_async_session

ROOT_USER = {
    "user_id": 1,
    "username": "root",
    "role": "ROOT",
    "maintenance_id": None,
    "display_name": "系統管理員",
    "is_root": True,
}
PM_USER = {
    "user_id": 2,
    "username": "pm1",
    "role": "PM",
    "maintenance_id": "MAINT-001",
    "display_name": "PM User",
    "is_root": False,
}
GUEST_USER = {
    "user_id": 3,
    "username": "guest1",
    "role": "GUEST",
    "maintenance_id": "MAINT-001",
    "display_name": "Guest",
    "is_root": False,
}

NOW_ISO = datetime(2026, 1, 15, 10, 0, 0, tzinfo=timezone.utc).isoformat()


def _make_mock_session():
    """Create a mock async session."""
    session = AsyncMock()
    session.execute = AsyncMock()
    session.commit = AsyncMock()
    session.refresh = AsyncMock()
    session.add = MagicMock()
    session.delete = AsyncMock()
    return session


def _build_app(user: dict, session: AsyncMock) -> FastAPI:
    """Build a minimal FastAPI app with auth and session overrides."""
    app = FastAPI()
    app.include_router(router)

    async def _override_current_user():
        return user

    async def _override_session():
        return session

    app.dependency_overrides[get_current_user] = _override_current_user
    app.dependency_overrides[get_async_session] = _override_session

    return app


# ========== TestListCases ==========


# ========== TestGetCaseStats ==========


# ========== TestSyncCases ==========


# ========== TestGetCaseDetail ==========


# ========== TestUpdateCase ==========


# ========== TestNotes ==========


class TestNotes:
    """Tests for case note CRUD endpoints."""

    @pytest.mark.asyncio
    async def test_add_note(self):
        """POST notes returns 200 with created note."""
        session = _make_mock_session()
        app = _build_app(PM_USER, session)

        mock_result = {
            "id": 10,
            "author": "PM User",
            "content": "Device rebooted",
            "created_at": NOW_ISO,
        }

        with patch(
            "app.api.endpoints.cases._svc.add_note",
            new_callable=AsyncMock,
            return_value=mock_result,
        ):
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as ac:
                resp = await ac.post(
                    "/cases/MAINT-001/1/notes",
                    json={"content": "Device rebooted"},
                )

        assert resp.status_code == 200
        data = resp.json()
        assert data["success"] is True
        assert data["note"]["id"] == 10
        assert data["note"]["content"] == "Device rebooted"

    @pytest.mark.asyncio
    async def test_update_note(self):
        """PUT note returns 200 with updated note."""
        session = _make_mock_session()
        app = _build_app(PM_USER, session)

        mock_result = {
            "id": 10,
            "author": "PM User",
            "content": "Device rebooted successfully",
            "created_at": NOW_ISO,
        }

        with patch(
            "app.api.endpoints.cases._svc.update_note",
            new_callable=AsyncMock,
            return_value=mock_result,
        ):
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as ac:
                resp = await ac.put(
                    "/cases/MAINT-001/1/notes/10",
                    json={"content": "Device rebooted successfully"},
                )

        assert resp.status_code == 200
        data = resp.json()
        assert data["success"] is True
        assert data["note"]["content"] == "Device rebooted successfully"

    @pytest.mark.asyncio
    async def test_delete_note(self):
        """DELETE note returns 200."""
        session = _make_mock_session()
        app = _build_app(PM_USER, session)

        mock_result = {"deleted": True}

        with patch(
            "app.api.endpoints.cases._svc.delete_note",
            new_callable=AsyncMock,
            return_value=mock_result,
        ):
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as ac:
                resp = await ac.delete("/cases/MAINT-001/1/notes/10")

        assert resp.status_code == 200
        data = resp.json()
        assert data["success"] is True


# ========== TestChangeTimeline ==========
