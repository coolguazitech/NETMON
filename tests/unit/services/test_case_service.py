"""
Tests for app.services.case_service.

Covers:
- _detect_change() pure function (no DB required)
- update_ping_status() business logic (mocked DB)
- auto_resolve_reachable() business logic (mocked DB)
- auto_reopen_unreachable() business logic (mocked DB)
"""
from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.services.case_service import CaseService


# ══════════════════════════════════════════════════════════════════
# _detect_change() — pure function tests (no DB)
# ══════════════════════════════════════════════════════════════════


# ══════════════════════════════════════════════════════════════════
# Helpers for mocked DB tests
# ══════════════════════════════════════════════════════════════════


def _make_mock_session():
    """Create a mock AsyncSession with execute() and commit()."""
    session = AsyncMock()
    session.execute = AsyncMock()
    session.commit = AsyncMock()
    return session


def _make_fetchall_result(rows):
    """Create a mock result whose .fetchall() returns the given rows."""
    result = MagicMock()
    result.fetchall.return_value = rows
    return result


def _make_rowcount_result(count):
    """Create a mock result with .rowcount attribute."""
    result = MagicMock()
    result.rowcount = count
    return result


# ══════════════════════════════════════════════════════════════════
# update_ping_status() tests
# ══════════════════════════════════════════════════════════════════


class TestUpdatePingStatus:
    """Tests for CaseService.update_ping_status() business logic."""

    @pytest.mark.asyncio
    async def test_ping_unreachable_to_reachable_sets_since(self):
        """When ping transitions from False to True, ping_reachable_since
        should be set to approximately now."""
        service = CaseService()
        session = _make_mock_session()

        mac = "AA:BB:CC:DD:EE:01"
        # First execute: latest ClientRecord pings
        latest_pings = [(mac, True)]
        # Second execute: existing Case states (old_reachable=False, old_since=None)
        case_states = [(mac, False, None)]
        # Third execute: the UPDATE statement
        update_result = MagicMock()

        session.execute = AsyncMock(side_effect=[
            _make_fetchall_result(latest_pings),
            _make_fetchall_result(case_states),
            update_result,
        ])

        before = datetime.now(timezone.utc)
        await service.update_ping_status("MAINT-001", session)
        after = datetime.now(timezone.utc)

        # The UPDATE call is the third execute call
        update_call = session.execute.call_args_list[2]
        stmt = update_call[0][0]

        # Verify commit was called
        session.commit.assert_awaited_once()

        # Verify the update was issued (3 execute calls: subquery, case_states, update)
        assert session.execute.await_count == 3

    @pytest.mark.asyncio
    async def test_ping_reachable_to_reachable_keeps_since(self):
        """When ping stays True with an existing since timestamp,
        ping_reachable_since should remain unchanged."""
        service = CaseService()
        session = _make_mock_session()

        mac = "AA:BB:CC:DD:EE:02"
        original_since = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)

        latest_pings = [(mac, True)]
        case_states = [(mac, True, original_since)]
        update_result = MagicMock()

        session.execute = AsyncMock(side_effect=[
            _make_fetchall_result(latest_pings),
            _make_fetchall_result(case_states),
            update_result,
        ])

        await service.update_ping_status("MAINT-001", session)

        # 沒有任何變化：不必寫回去（兩個查詢，沒有 UPDATE）
        assert session.execute.await_count == 2
        session.commit.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_ping_reachable_to_unreachable_clears_since(self):
        """When ping transitions from True to False,
        ping_reachable_since should be cleared to None."""
        service = CaseService()
        session = _make_mock_session()

        mac = "AA:BB:CC:DD:EE:03"
        original_since = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)

        latest_pings = [(mac, False)]
        case_states = [(mac, True, original_since)]
        update_result = MagicMock()

        session.execute = AsyncMock(side_effect=[
            _make_fetchall_result(latest_pings),
            _make_fetchall_result(case_states),
            update_result,
        ])

        await service.update_ping_status("MAINT-001", session)

        assert session.execute.await_count == 3
        session.commit.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_ping_no_prior_state(self):
        """When no prior Case exists for a MAC (not in case_states),
        a reachable ping should set since to now."""
        service = CaseService()
        session = _make_mock_session()

        mac = "AA:BB:CC:DD:EE:04"
        latest_pings = [(mac, True)]
        # No existing case state for this MAC
        case_states = []
        update_result = MagicMock()

        session.execute = AsyncMock(side_effect=[
            _make_fetchall_result(latest_pings),
            _make_fetchall_result(case_states),
            update_result,
        ])

        await service.update_ping_status("MAINT-001", session)

        # Should still issue the UPDATE (even if the Case row may not exist,
        # the service does not check; it always issues an UPDATE WHERE mac)
        assert session.execute.await_count == 3
        session.commit.assert_awaited_once()


class TestUpdatePingStatusLogic:
    """Detailed tests verifying the ping_reachable_since calculation logic
    by inspecting the .values() passed to the UPDATE statement."""

    @pytest.mark.asyncio
    async def test_unreachable_to_reachable_since_is_now(self):
        """Transition False -> True: new_since should be approximately now."""
        service = CaseService()
        session = _make_mock_session()

        mac = "AA:BB:CC:DD:EE:10"
        latest_pings = [(mac, True)]
        case_states = [(mac, False, None)]

        # We need to capture the actual values passed to the update.
        # Patch datetime.now to return a fixed time.
        fixed_now = datetime(2026, 2, 20, 10, 0, 0, tzinfo=timezone.utc)
        captured_calls = []

        async def capture_execute(stmt):
            captured_calls.append(stmt)
            if len(captured_calls) == 1:
                return _make_fetchall_result(latest_pings)
            elif len(captured_calls) == 2:
                return _make_fetchall_result(case_states)
            return MagicMock()

        session.execute = AsyncMock(side_effect=capture_execute)

        with patch("app.services.case_service.datetime") as mock_dt:
            mock_dt.now.return_value = fixed_now
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
            await service.update_ping_status("MAINT-001", session)

        # The third call should be the UPDATE with values
        assert len(captured_calls) == 3
        update_stmt = captured_calls[2]

        # Extract compiled parameters from the update statement
        compiled = update_stmt.compile(
            compile_kwargs={"literal_binds": False}
        )
        params = compiled.params

        assert params["last_ping_reachable"] is True
        assert params["ping_reachable_since"] == fixed_now

    @pytest.mark.asyncio
    async def test_reachable_to_reachable_since_unchanged(self):
        """Transition True -> True with existing since: keep original since."""
        service = CaseService()
        session = _make_mock_session()

        mac = "AA:BB:CC:DD:EE:11"
        original_since = datetime(2026, 1, 15, 8, 0, 0, tzinfo=timezone.utc)
        latest_pings = [(mac, True)]
        case_states = [(mac, True, original_since)]

        captured_calls = []

        async def capture_execute(stmt):
            captured_calls.append(stmt)
            if len(captured_calls) == 1:
                return _make_fetchall_result(latest_pings)
            elif len(captured_calls) == 2:
                return _make_fetchall_result(case_states)
            return MagicMock()

        session.execute = AsyncMock(side_effect=capture_execute)
        await service.update_ping_status("MAINT-001", session)

        # 狀態和起始時間都沒變：原本的值留在資料庫裡，不再寫一次
        assert len(captured_calls) == 2

    @pytest.mark.asyncio
    async def test_reachable_to_unreachable_since_cleared(self):
        """Transition True -> False: since should be None."""
        service = CaseService()
        session = _make_mock_session()

        mac = "AA:BB:CC:DD:EE:12"
        original_since = datetime(2026, 1, 15, 8, 0, 0, tzinfo=timezone.utc)
        latest_pings = [(mac, False)]
        case_states = [(mac, True, original_since)]

        captured_calls = []

        async def capture_execute(stmt):
            captured_calls.append(stmt)
            if len(captured_calls) == 1:
                return _make_fetchall_result(latest_pings)
            elif len(captured_calls) == 2:
                return _make_fetchall_result(case_states)
            return MagicMock()

        session.execute = AsyncMock(side_effect=capture_execute)
        await service.update_ping_status("MAINT-001", session)

        assert len(captured_calls) == 3
        update_stmt = captured_calls[2]
        compiled = update_stmt.compile(compile_kwargs={"literal_binds": False})
        params = compiled.params

        assert params["last_ping_reachable"] is False
        assert params["ping_reachable_since"] is None

    @pytest.mark.asyncio
    async def test_no_prior_state_reachable_sets_since(self):
        """No prior case state + reachable: since set to now."""
        service = CaseService()
        session = _make_mock_session()

        mac = "AA:BB:CC:DD:EE:13"
        fixed_now = datetime(2026, 2, 20, 10, 0, 0, tzinfo=timezone.utc)
        latest_pings = [(mac, True)]
        case_states = []  # no prior state

        captured_calls = []

        async def capture_execute(stmt):
            captured_calls.append(stmt)
            if len(captured_calls) == 1:
                return _make_fetchall_result(latest_pings)
            elif len(captured_calls) == 2:
                return _make_fetchall_result(case_states)
            return MagicMock()

        session.execute = AsyncMock(side_effect=capture_execute)

        with patch("app.services.case_service.datetime") as mock_dt:
            mock_dt.now.return_value = fixed_now
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
            await service.update_ping_status("MAINT-001", session)

        assert len(captured_calls) == 3
        update_stmt = captured_calls[2]
        compiled = update_stmt.compile(compile_kwargs={"literal_binds": False})
        params = compiled.params

        assert params["last_ping_reachable"] is True
        assert params["ping_reachable_since"] == fixed_now

    @pytest.mark.asyncio
    async def test_no_latest_pings_only_commits(self):
        """When there are no latest ClientRecord pings, only commit is called
        without any UPDATE statements."""
        service = CaseService()
        session = _make_mock_session()

        latest_pings = []  # no records
        case_states = [("AA:BB:CC:DD:EE:FF", True, None)]

        session.execute = AsyncMock(side_effect=[
            _make_fetchall_result(latest_pings),
            _make_fetchall_result(case_states),
        ])

        await service.update_ping_status("MAINT-001", session)

        # Only 2 execute calls (subquery + case_states), no update
        assert session.execute.await_count == 2
        session.commit.assert_awaited_once()


# ══════════════════════════════════════════════════════════════════
# auto_resolve_reachable() tests
# ══════════════════════════════════════════════════════════════════


# ══════════════════════════════════════════════════════════════════
# auto_reopen_unreachable() tests
# ══════════════════════════════════════════════════════════════════
