"""Telegram-бот: на /start присылает кнопку, открывающую игру (Mini App).
Вебхук ставится автоматически при старте сервера, если заданы BOT_TOKEN и публичный адрес."""
from __future__ import annotations

import hashlib
import logging
import os

import httpx
from fastapi import APIRouter, Header, HTTPException, Request

log = logging.getLogger("bot")
router = APIRouter()

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
_domain = os.getenv("PUBLIC_URL") or os.getenv("RAILWAY_PUBLIC_DOMAIN", "")
PUBLIC_URL = ("" if not _domain else _domain if _domain.startswith("http") else f"https://{_domain}").rstrip("/")
WEBHOOK_SECRET = hashlib.sha256(f"wh:{BOT_TOKEN}".encode()).hexdigest()[:32]
BUTTON_TEXT = os.getenv("BOT_BUTTON_TEXT", "🎮 Играть")
WELCOME_TEXT = os.getenv("BOT_WELCOME_TEXT", "Добро пожаловать в ангар! Нажмите кнопку, чтобы открыть игру.")


async def tg(method: str, payload: dict) -> dict:
    async with httpx.AsyncClient(timeout=15) as c:
        r = await c.post(f"https://api.telegram.org/bot{BOT_TOKEN}/{method}", json=payload)
        data = r.json()
        if not data.get("ok"):
            log.warning("Telegram %s: %s", method, data)
        return data


async def setup_bot() -> None:
    if not BOT_TOKEN:
        log.info("BOT_TOKEN не задан — бот выключен")
        return
    if not PUBLIC_URL:
        log.warning("Нет публичного адреса (Generate Domain в Railway или PUBLIC_URL) — вебхук не установлен")
        return
    await tg("setWebhook", {"url": f"{PUBLIC_URL}/tg/webhook", "secret_token": WEBHOOK_SECRET,
                            "allowed_updates": ["message"], "drop_pending_updates": False})
    await tg("setChatMenuButton", {"menu_button": {"type": "web_app", "text": "Играть",
                                                   "web_app": {"url": PUBLIC_URL}}})
    log.info("Бот подключён: %s", PUBLIC_URL)


@router.post("/tg/webhook")
async def webhook(request: Request, x_telegram_bot_api_secret_token: str | None = Header(default=None)):
    if not BOT_TOKEN or x_telegram_bot_api_secret_token != WEBHOOK_SECRET:
        raise HTTPException(403)
    update = await request.json()
    msg = update.get("message") or {}
    text = (msg.get("text") or "").strip()
    chat_id = (msg.get("chat") or {}).get("id")
    if chat_id and text.startswith(("/start", "/play")):
        await tg("sendMessage", {
            "chat_id": chat_id, "text": WELCOME_TEXT,
            "reply_markup": {"inline_keyboard": [[{"text": BUTTON_TEXT, "web_app": {"url": PUBLIC_URL}}]]},
        })
    return {"ok": True}
