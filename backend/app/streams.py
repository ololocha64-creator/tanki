"""Стримы: список, статус «в эфире» и рассылка в бота при начале стрима."""
from __future__ import annotations

import asyncio
from datetime import datetime

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select

from . import bot
from .auth import Identity, current_identity, require_admin
from .catalog import CATALOG
from .db import BotSubscriber, Broadcast, Player, SessionLocal, StreamState
from .economy import utcnow

router = APIRouter()
SEND_DELAY = 0.05   # ~20 сообщений в секунду — в пределах лимитов Telegram


def iso(dt: datetime | None) -> str | None:
    return dt.isoformat() + "Z" if dt else None


def subscribe(chat_id: int, username: str | None, first_name: str | None, active: bool = True) -> None:
    with SessionLocal() as db, db.begin():
        sub = db.get(BotSubscriber, chat_id)
        if sub is None:
            db.add(BotSubscriber(chat_id=chat_id, username=username, first_name=first_name,
                                 started_at=utcnow(), active=active))
        else:
            sub.active = active
            if username:
                sub.username = username
            if first_name:
                sub.first_name = first_name


def _states(db) -> dict[str, StreamState]:
    return {s.stream_id: s for s in db.execute(select(StreamState)).scalars()}


def _public_stream(st: dict, state: StreamState | None) -> dict:
    return {"id": st["id"], "name": st["name"], "platform": st["platform"], "handle": st.get("handle"),
            "url": st["url"], "image": st.get("image"),
            "live": bool(state and state.live), "started_at": iso(state.started_at) if state else None}


@router.get("/api/streams")
def streams(ident: Identity = Depends(current_identity)):
    with SessionLocal() as db:
        states = _states(db)
        return {"streams": [_public_stream(st, states.get(sid)) for sid, st in CATALOG.streams.items()]}


# ---------------- админка ----------------

def _recipients(db) -> list[int]:
    ids = {s.chat_id for s in db.execute(select(BotSubscriber).where(BotSubscriber.active.is_(True))).scalars()}
    blocked = {s.chat_id for s in db.execute(select(BotSubscriber).where(BotSubscriber.active.is_(False))).scalars()}
    for (pid,) in db.execute(select(Player.id).where(Player.id.like("tg:%"))):
        try:
            cid = int(pid[3:])
        except ValueError:
            continue
        if cid not in blocked:
            ids.add(cid)
    return sorted(ids)


def _last_broadcast(db, stream_id: str) -> dict | None:
    b = db.execute(select(Broadcast).where(Broadcast.stream_id == stream_id)
                   .order_by(Broadcast.id.desc()).limit(1)).scalar_one_or_none()
    if not b:
        return None
    return {"id": b.id, "status": b.status, "total": b.total, "sent": b.sent, "failed": b.failed,
            "created_at": iso(b.created_at)}


@router.get("/api/admin/streams")
def admin_streams(admin: str = Depends(require_admin)):
    with SessionLocal() as db:
        states = _states(db)
        out = []
        for sid, st in CATALOG.streams.items():
            row = _public_stream(st, states.get(sid))
            row["live_message"] = st.get("live_message", "")
            row["last_broadcast"] = _last_broadcast(db, sid)
            out.append(row)
        return {"streams": out, "recipients": len(_recipients(db)), "bot_enabled": bool(bot.BOT_TOKEN)}


class LiveIn(BaseModel):
    text: str | None = None
    notify: bool = True


async def _send_all(broadcast_id: int, chat_ids: list[int], text: str, stream: dict | None = None) -> None:
    """Рассылка в бота (стримы и объявления). Учитывает лимиты Telegram, помечает заблокировавших бота."""
    markup = {"inline_keyboard": []}
    if stream:
        markup["inline_keyboard"].append([{"text": "📺 Смотреть стрим", "url": stream["url"]}])
    if bot.PUBLIC_URL:
        markup["inline_keyboard"].append([{"text": "🎮 Играть", "web_app": {"url": bot.PUBLIC_URL}}])
    sent = failed = 0
    async with httpx.AsyncClient(timeout=15) as client:
        for n, cid in enumerate(chat_ids, 1):
            for _ in range(3):
                try:
                    payload = {"chat_id": cid, "text": text}
                    if markup["inline_keyboard"]:
                        payload["reply_markup"] = markup
                    r = await client.post(f"https://api.telegram.org/bot{bot.BOT_TOKEN}/sendMessage", json=payload)
                    data = r.json()
                except Exception:
                    data = {"ok": False}
                if data.get("ok"):
                    sent += 1
                    break
                retry = (data.get("parameters") or {}).get("retry_after")
                if retry is not None:           # лимит Telegram — подождать и повторить
                    await asyncio.sleep(int(retry) + 1)
                    continue
                failed += 1
                if data.get("error_code") == 403:   # пользователь заблокировал бота
                    subscribe(cid, None, None, active=False)
                break
            await asyncio.sleep(SEND_DELAY)
            if n % 20 == 0 or n == len(chat_ids):
                with SessionLocal() as db, db.begin():
                    b = db.get(Broadcast, broadcast_id)
                    b.sent, b.failed = sent, failed
                    if n == len(chat_ids):
                        b.status = "done"
    if not chat_ids:
        with SessionLocal() as db, db.begin():
            db.get(Broadcast, broadcast_id).status = "done"


@router.post("/api/admin/streams/{stream_id}/live")
async def stream_live(stream_id: str, body: LiveIn, admin: str = Depends(require_admin)):
    stream = CATALOG.streams.get(stream_id)
    if not stream:
        raise HTTPException(404, "Стрим не найден")
    text = (body.text or stream.get("live_message") or "").strip()
    if body.notify and not text:
        raise HTTPException(400, "Пустой текст сообщения")
    now = utcnow()
    task_args = None
    with SessionLocal() as db, db.begin():
        st = db.get(StreamState, stream_id) or StreamState(stream_id=stream_id)
        st.live, st.started_at, st.ended_at = True, now, None
        db.add(st)
        if body.notify:
            if not bot.BOT_TOKEN:
                raise HTTPException(400, "BOT_TOKEN не задан — рассылка невозможна")
            running = db.execute(select(Broadcast).where(Broadcast.status == "sending")).first()
            if running:
                raise HTTPException(409, "Рассылка уже идёт, дождитесь окончания")
            ids = _recipients(db)
            b = Broadcast(stream_id=stream_id, text=text, created_by=admin, created_at=now,
                          status="sending", total=len(ids), sent=0, failed=0)
            db.add(b)
            db.flush()
            task_args = (b.id, ids, text, stream)
    if task_args:
        asyncio.create_task(_send_all(*task_args))
    return admin_streams(admin)


@router.post("/api/admin/streams/{stream_id}/end")
def stream_end(stream_id: str, admin: str = Depends(require_admin)):
    if stream_id not in CATALOG.streams:
        raise HTTPException(404, "Стрим не найден")
    with SessionLocal() as db, db.begin():
        st = db.get(StreamState, stream_id) or StreamState(stream_id=stream_id)
        st.live, st.ended_at = False, utcnow()
        db.add(st)
    return admin_streams(admin)
