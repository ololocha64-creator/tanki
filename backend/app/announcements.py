"""Объявления: админ пишет текст в игре -> плашка у всех игроков и/или рассылка в бота."""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from . import bot
from .auth import require_admin
from .db import Announcement, Broadcast, SessionLocal
from .economy import utcnow
from . import streams

router = APIRouter()


def iso(dt):
    return dt.isoformat() + "Z" if dt else None


def active_news(db, limit: int = 3) -> list[dict]:
    rows = db.execute(select(Announcement).where(Announcement.in_game.is_(True), Announcement.active.is_(True))
                      .order_by(Announcement.id.desc()).limit(limit)).scalars()
    return [{"id": a.id, "text": a.text, "at": iso(a.created_at)} for a in rows]


def _row(db, a: Announcement) -> dict:
    b = db.get(Broadcast, a.broadcast_id) if a.broadcast_id else None
    return {"id": a.id, "text": a.text, "in_game": a.in_game, "active": a.active, "created_by": a.created_by,
            "created_at": iso(a.created_at),
            "broadcast": {"status": b.status, "total": b.total, "sent": b.sent, "failed": b.failed} if b else None}


@router.get("/api/admin/announcements")
def list_announcements(admin: str = Depends(require_admin)):
    with SessionLocal() as db:
        rows = db.execute(select(Announcement).order_by(Announcement.id.desc()).limit(20)).scalars()
        return {"announcements": [_row(db, a) for a in rows],
                "recipients": len(streams._recipients(db)), "bot_enabled": bool(bot.BOT_TOKEN)}


class AnnounceIn(BaseModel):
    text: str = Field(min_length=1, max_length=3500)
    in_game: bool = True
    notify: bool = True


@router.post("/api/admin/announcements")
async def create_announcement(body: AnnounceIn, admin: str = Depends(require_admin)):
    text = body.text.strip()
    if not text:
        raise HTTPException(400, "Пустой текст")
    if not body.in_game and not body.notify:
        raise HTTPException(400, "Выберите: показать в игре и/или разослать в бота")
    now = utcnow()
    task = None
    with SessionLocal() as db, db.begin():
        a = Announcement(text=text, in_game=body.in_game, active=True, created_by=admin, created_at=now)
        db.add(a)
        if body.notify:
            if not bot.BOT_TOKEN:
                raise HTTPException(400, "BOT_TOKEN не задан — рассылка невозможна")
            if db.execute(select(Broadcast).where(Broadcast.status == "sending")).first():
                raise HTTPException(409, "Сейчас идёт другая рассылка, дождитесь окончания")
            ids = streams._recipients(db)
            b = Broadcast(stream_id=None, text=text, created_by=admin, created_at=now, status="sending",
                          total=len(ids), sent=0, failed=0)
            db.add(b)
            db.flush()
            a.broadcast_id = b.id
            task = (b.id, ids, f"📢 {text}")
    if task:
        asyncio.create_task(streams._send_all(*task))
    return list_announcements(admin)


@router.post("/api/admin/announcements/{aid}/hide")
def hide_announcement(aid: int, admin: str = Depends(require_admin)):
    with SessionLocal() as db, db.begin():
        a = db.get(Announcement, aid)
        if a is None:
            raise HTTPException(404, "Объявление не найдено")
        a.active = False
    return list_announcements(admin)
