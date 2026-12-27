"""Notes are capped per client and per author, so nobody can fill the database."""
from __future__ import annotations

import pytest

from app.core.enums import CaseStatus
from app.db.models import Case
from app.services import case_service
from app.services.case_service import CaseService

from .test_acceptance import MID, db  # noqa: F401

pytest.importorskip("aiosqlite")


async def test_notes_stop_at_the_per_client_cap_and_at_a_burst(db, monkeypatch):
    monkeypatch.setattr(case_service, "NOTES_PER_CASE", 3)
    monkeypatch.setattr(case_service, "NOTE_BURST", 2)
    svc = CaseService()
    async with db() as s:
        s.add(Case(id=1, maintenance_id=MID, client_id=1, mac_address="AA:00:00:00:00:01", status=CaseStatus.ASSIGNED))
        await s.commit()

        async def add(author_id):
            return await svc.add_note(
                case_id=1, maintenance_id=MID, author="amy", user_role="pm",
                content=" hi ", session=s, author_id=author_id,
            )

        assert (await add(7))["content"] == "hi"
        assert "id" in await add(7)
        # 同一個人一分鐘內寫太多則
        assert "太頻繁" in (await add(7))["error"]
        # 別人還可以寫，直到這個客戶端滿了
        assert "id" in await add(8)
        assert "已經有 3 則" in (await add(9))["error"]


async def test_a_note_can_be_changed_by_its_author_or_a_moderator_and_two_edits_never_clobber(db):
    svc = CaseService()
    async with db() as s:
        s.add(Case(id=1, maintenance_id=MID, client_id=1, mac_address="AA:00:00:00:00:01", status=CaseStatus.ASSIGNED))
        await s.commit()
        note = await svc.add_note(
            case_id=1, maintenance_id=MID, author="小明（訪客）", user_role="GUEST",
            content="已通知", session=s, author_id=None,
        )

        async def edit(name, content, previous=None, user_id=None, moderator=False):
            return await svc.update_note(
                note_id=note["id"], case_id=1, user_display_name=name, user_role="",
                content=content, session=s, maintenance_id=MID, user_id=user_id,
                moderator=moderator, previous=previous,
            )

        # 訪客沒有帳號：取同一個名字的才算作者
        assert "error" in await edit("小華（訪客）", "亂改")
        assert (await edit("小明（訪客）", "已換線", previous="已通知"))["content"] == "已換線"
        # 另一個人還拿著舊內容在改：不蓋掉，請他看最新的
        assert await edit("小明（訪客）", "我的版本", previous="已通知") == {"conflict": True}
        # root 和這個專案的負責人 誰的都能改、能刪
        assert (await edit("Root", "整理過", previous="已換線", user_id=1, moderator=True))["content"] == "整理過"
        gone = await svc.delete_note(
            note_id=note["id"], case_id=1, user_display_name="Root", user_role="",
            session=s, maintenance_id=MID, user_id=1, moderator=True,
        )
        assert gone == {"deleted": True}
        assert await edit("小明（訪客）", "太晚了", previous="整理過") is None
