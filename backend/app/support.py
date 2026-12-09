"""Поддержка через бота: игрок пишет боту -> сообщение уходит админам;
админ отвечает (Reply) на это сообщение -> бот пересылает ответ игроку. Личный аккаунт админа скрыт."""
from __future__ import annotations

import time

from sqlalchemy import select

from . import bot
from .auth import ADMIN_IDS
from .db import Player, SessionLocal, SupportLink
from .economy import utcnow

INTRO = ("💬 Поддержка\n\nНапишите ваш вопрос прямо сюда, можно с фото или скриншотом. "
         "Администрация ответит в этом чате.")
_last_ack: dict[int, float] = {}
ACK_EVERY = 600   # подтверждение «передано» не чаще раза в 10 минут


def admin_chats() -> list[int]:
    return [int(a[3:]) for a in ADMIN_IDS if a.startswith("tg:") and a[3:].isdigit()]


def _link(admin_chat: int, admin_msg: int | None, player_chat: int) -> None:
    if not admin_msg:
        return
    with SessionLocal() as db, db.begin():
        db.add(SupportLink(admin_chat_id=admin_chat, admin_message_id=admin_msg,
                           player_chat_id=player_chat, created_at=utcnow()))


async def from_player(msg: dict) -> None:
    chat_id = msg["chat"]["id"]
    u = msg.get("from") or {}
    with SessionLocal() as db:
        p = db.get(Player, f"tg:{chat_id}")
        nick = p.nickname if p and p.nickname else "без ника"
    who = f"{nick}" + (f" (@{u['username']})" if u.get("username") else "") + f" · tg:{chat_id}"
    delivered = False
    for admin in admin_chats():
        h = await bot.tg("sendMessage", {"chat_id": admin, "text": f"💬 Поддержка · {who}\n↩ Ответьте (Reply) на сообщение ниже — ответ уйдёт игроку."})
        c = await bot.tg("copyMessage", {"chat_id": admin, "from_chat_id": chat_id, "message_id": msg["message_id"]})
        _link(admin, (h.get("result") or {}).get("message_id"), chat_id)
        _link(admin, (c.get("result") or {}).get("message_id"), chat_id)
        delivered = delivered or c.get("ok", False)
    now = time.monotonic()
    if not delivered:
        await bot.tg("sendMessage", {"chat_id": chat_id, "text": "⚠️ Не удалось передать сообщение, попробуйте позже."})
    elif chat_id not in _last_ack or now - _last_ack[chat_id] > ACK_EVERY:
        _last_ack[chat_id] = now
        await bot.tg("sendMessage", {"chat_id": chat_id, "text": "✉️ Сообщение передано в поддержку. Ответ придёт в этот чат."})


async def from_admin(msg: dict) -> None:
    admin = msg["chat"]["id"]
    reply = msg.get("reply_to_message")
    if not reply:
        if not (msg.get("text") or "").startswith("/"):
            await bot.tg("sendMessage", {"chat_id": admin, "text": "Чтобы ответить игроку, нажмите «Ответить» (Reply) на его сообщение."})
        return
    with SessionLocal() as db:
        link = db.execute(select(SupportLink).where(SupportLink.admin_chat_id == admin,
                                                    SupportLink.admin_message_id == reply["message_id"])).scalar_one_or_none()
    if not link:
        await bot.tg("sendMessage", {"chat_id": admin, "text": "Не нашёл, какому игроку это ответ. Ответьте на сообщение игрока из поддержки."})
        return
    player = int(link.player_chat_id)
    if msg.get("text"):
        r = await bot.tg("sendMessage", {"chat_id": player, "text": f"💬 Поддержка:\n\n{msg['text']}"})
    else:
        r = await bot.tg("copyMessage", {"chat_id": player, "from_chat_id": admin, "message_id": msg["message_id"]})
    note = "✅ Доставлено игроку" if r.get("ok") else "⚠️ Не доставлено (игрок мог заблокировать бота)"
    await bot.tg("sendMessage", {"chat_id": admin, "text": note, "reply_to_message_id": msg["message_id"]})
