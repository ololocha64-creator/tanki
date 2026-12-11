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
BOT_USERNAME = ""
WEBHOOK_SECRET = hashlib.sha256(f"wh:{BOT_TOKEN}".encode()).hexdigest()[:32]
BUTTON_TEXT = os.getenv("BOT_BUTTON_TEXT", "🎮 Играть")
WELCOME_TEXT = os.getenv("BOT_WELCOME_TEXT", "Добро пожаловать в ангар! Нажмите кнопку, чтобы открыть игру.")


async def tg(method: str, payload: dict) -> dict:
    async with httpx.AsyncClient(timeout=15) as c:
        r = await c.post(f"https://api.telegram.org/bot{BOT_TOKEN}/{method}", json=payload)
        data = r.json()
        if not data.get("ok"):
            print(f"Telegram {method} error: {data}", flush=True)
        return data


async def setup_bot(base_url: str | None = None) -> dict:
    global PUBLIC_URL, BOT_USERNAME
    if base_url and not PUBLIC_URL:
        PUBLIC_URL = base_url.rstrip("/")
    if not BOT_TOKEN:
        log.warning("BOT_TOKEN не задан — бот выключен")
        return {"error": "BOT_TOKEN не задан в Variables"}
    if not PUBLIC_URL:
        log.warning("Нет публичного адреса — откройте /tg/setup в браузере")
        return {"error": "нет публичного адреса"}
    wh = await tg("setWebhook", {"url": f"{PUBLIC_URL}/tg/webhook", "secret_token": WEBHOOK_SECRET,
                                 "allowed_updates": ["message", "my_chat_member", "pre_checkout_query", "callback_query"], "drop_pending_updates": False})  # не терять оплаты при деплое
    me = await tg("getMe", {})
    BOT_USERNAME = (me.get("result") or {}).get("username", "")
    await tg("setMyCommands", {"commands": [{"command": "start", "description": "Играть"},
                                            {"command": "profile", "description": "👤 Личный кабинет"},
                                            {"command": "rating", "description": "🏆 Рейтинг игроков"},
                                            {"command": "buy", "description": "💎 Купить Лайны"},
                                            {"command": "support", "description": "Написать в поддержку"},
                                            {"command": "paysupport", "description": "Вопросы по оплате"}]})
    mb = await tg("setChatMenuButton", {"menu_button": {"type": "web_app", "text": "Играть",
                                                        "web_app": {"url": PUBLIC_URL}}})
    print(f"Бот подключён: {PUBLIC_URL} setWebhook={wh} menu={mb}", flush=True)
    return {"setWebhook": wh, "setChatMenuButton": mb}


def main_menu() -> dict:
    return {"inline_keyboard": [
        [{"text": BUTTON_TEXT, "web_app": {"url": PUBLIC_URL}}],
        [{"text": "👤 Личный кабинет", "web_app": {"url": f"{PUBLIC_URL}/?screen=profile"}},
         {"text": "🏆 Рейтинг игроков", "callback_data": "rating"}],
        [{"text": "💎 Купить Лайны", "callback_data": "buymenu"}],
        [{"text": "💬 Поддержка", "callback_data": "support"}],
    ]}


async def send_rating(chat_id: int) -> None:
    from . import progression
    await tg("sendMessage", {"chat_id": chat_id, "text": progression.rating_text(10, f"tg:{chat_id}"),
                             "reply_markup": {"inline_keyboard": [[{"text": "🏆 Полный рейтинг в игре",
                                                                    "web_app": {"url": f"{PUBLIC_URL}/?screen=rating"}}]]}})


async def _referral(chat_id: int, user: dict, payload: str) -> None:
    """/start <ID пригласившего> — засчитать приглашение и порадовать пригласившего."""
    from . import progression
    from .economy import utcnow
    if not payload.isdigit():
        return
    res = progression.register_referral(chat_id, payload, user.get("username"), user.get("first_name"), utcnow())
    if res:
        await tg("sendMessage", {"chat_id": res["referrer_chat"],
                                 "text": f"🎉 По вашей ссылке присоединился {res['name']}!\nВсего приглашено: {res['total']}"})


@router.get("/tg/setup")
async def setup_endpoint(request: Request):
    """Открыть в браузере: подключает бота к этому адресу и показывает диагностику."""
    base = f"https://{request.headers.get('x-forwarded-host') or request.url.hostname}"
    result = await setup_bot(base)
    if BOT_TOKEN:
        me = await tg("getMe", {})
        info = await tg("getWebhookInfo", {})
        result.update({"bot": (me.get("result") or {}).get("username"), "webhook_info": info.get("result"),
                       "game_url": PUBLIC_URL})
    return result


@router.post("/tg/webhook")
async def webhook(request: Request, x_telegram_bot_api_secret_token: str | None = Header(default=None)):
    if not BOT_TOKEN or x_telegram_bot_api_secret_token != WEBHOOK_SECRET:
        raise HTTPException(403)
    update = await request.json()
    from .streams import subscribe   # локальный импорт: избегаем циклической зависимости
    mcm = update.get("my_chat_member")
    if mcm and (mcm.get("chat") or {}).get("type") == "private":
        u = mcm.get("from") or {}
        status = (mcm.get("new_chat_member") or {}).get("status")
        subscribe(mcm["chat"]["id"], u.get("username"), u.get("first_name"), active=status not in ("kicked", "left"))
        return {"ok": True}
    from . import passes, shop
    cbq = update.get("callback_query")
    if cbq:
        if cbq.get("data") == "rating":
            await send_rating(cbq["from"]["id"])
            await tg("answerCallbackQuery", {"callback_query_id": cbq["id"]})
        elif cbq.get("data") == "support":
            from . import support
            await tg("sendMessage", {"chat_id": cbq["from"]["id"], "text": support.INTRO})
            await tg("answerCallbackQuery", {"callback_query_id": cbq["id"]})
        else:
            await shop.handle_callback(cbq)
        return {"ok": True}
    pcq = update.get("pre_checkout_query")
    if pcq:   # Telegram ждёт ответа до 10 секунд
        err = passes.check_pre_checkout(pcq)
        ans = {"pre_checkout_query_id": pcq["id"], "ok": err is None}
        if err:
            ans["error_message"] = err
        await tg("answerPreCheckoutQuery", ans)
        return {"ok": True}
    msg = update.get("message") or {}
    if msg.get("successful_payment"):
        sp = msg["successful_payment"]
        u = msg.get("from") or {}
        info = {"username": u.get("username"), "first_name": u.get("first_name"), "user_id": u.get("id")}
        try:
            status, granted = passes.record_payment(msg)
        except Exception as e:   # не теряем платёж молча: админы узнают, сверка довыдаст
            log.exception("successful_payment failed")
            await passes.notify_admins(f"⚠️ Оплата {sp.get('total_amount')}⭐ от {passes.who(info)} не обработана: {e}\n"
                                       f"Откройте админку → «⭐ ОПЛАТЫ STARS», пропуск довыдастся автоматически.")
            return {"ok": True}
        if status != "duplicate":
            note = {"granted": "пропуск выдан ✅", "owned": "пропуск УЖЕ был — сделайте возврат звёзд",
                    "bad": "неизвестный товар"}[status]
            await passes.notify_admins(f"⭐ Оплата {sp.get('total_amount')}⭐ от {passes.who(info)}: {note}")
        if status == "granted":
            name = passes.CATALOG.passes[granted]["name"]
            kb = {"inline_keyboard": [[{"text": f"🎁 Забрать награду {name}", "web_app": {"url": PUBLIC_URL}}]]} if PUBLIC_URL else None
            payload = {"chat_id": msg["chat"]["id"], "text": f"✅ {name} активирован! Первая награда уже ждёт в игре."}
            if kb:
                payload["reply_markup"] = kb
            await tg("sendMessage", payload)
        return {"ok": True}
    text = (msg.get("text") or "").strip()
    chat = msg.get("chat") or {}
    chat_id = chat.get("id")
    if chat_id and chat.get("type") == "private":
        u = msg.get("from") or {}
        subscribe(chat_id, u.get("username"), u.get("first_name"))
    if not chat_id or chat.get("type") != "private":
        return {"ok": True}
    from . import support
    if text in ("/start support", "/support", "/paysupport"):
        await tg("sendMessage", {"chat_id": chat_id, "text": support.INTRO})
        return {"ok": True}
    if await shop.handle_text(chat_id, msg.get("from") or {}, text):
        return {"ok": True}
    if not text.startswith("/"):
        if chat_id in support.admin_chats():
            await support.from_admin(msg)
        else:
            await support.from_player(msg)
        return {"ok": True}
    if text.startswith(("/rating", "/top")):
        await send_rating(chat_id)
        return {"ok": True}
    if text.startswith("/profile"):
        await tg("sendMessage", {"chat_id": chat_id, "text": "👤 Ваш личный кабинет: уровень, опыт, аватар и реферальная ссылка.",
                                 "reply_markup": {"inline_keyboard": [[{"text": "👤 Открыть кабинет", "web_app": {"url": f"{PUBLIC_URL}/?screen=profile"}}]]}})
        return {"ok": True}
    if text.startswith(("/start", "/play")):
        parts = text.split(maxsplit=1)
        if text.startswith("/start") and len(parts) == 2:
            await _referral(chat_id, msg.get("from") or {}, parts[1].strip())
        await tg("sendMessage", {
            "chat_id": chat_id, "text": WELCOME_TEXT,
            "reply_markup": main_menu(),
        })
    return {"ok": True}
