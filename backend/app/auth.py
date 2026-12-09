"""Определение игрока и админа.
- Если задан BOT_TOKEN: проверяется подпись Telegram WebApp initData (заголовок X-Telegram-Init-Data).
- Если BOT_TOKEN не задан (разработка): игрок берётся из заголовка X-Player-Id.
- Админы: Telegram ID из ADMIN_TG_IDS (по умолчанию 738123050) или запрос с заголовком X-Admin-Token.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
from dataclasses import dataclass
from urllib.parse import parse_qsl

from fastapi import Header, HTTPException

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
ADMIN_TOKEN = os.getenv("ADMIN_TOKEN", "")
INIT_DATA_MAX_AGE = int(os.getenv("INIT_DATA_MAX_AGE", "86400"))
# полные id игроков-админов: "tg:738123050"; можно перечислить через запятую
ADMIN_IDS = {
    (x if ":" in x else f"tg:{x}")
    for x in (i.strip() for i in os.getenv("ADMIN_TG_IDS", "738123050,7614326577").split(",")) if x
}


@dataclass
class Identity:
    id: str
    username: str | None = None
    first_name: str | None = None

    @property
    def is_admin(self) -> bool:
        return self.id in ADMIN_IDS


def verify_init_data(init_data: str, bot_token: str) -> dict:
    pairs = dict(parse_qsl(init_data, keep_blank_values=True))
    received_hash = pairs.pop("hash", None)
    if not received_hash:
        raise ValueError("нет hash")
    check_string = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    calc = hmac.new(secret, check_string.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(calc, received_hash):
        raise ValueError("неверная подпись")
    if time.time() - int(pairs.get("auth_date", 0)) > INIT_DATA_MAX_AGE:
        raise ValueError("initData устарели — перезапустите игру")
    return json.loads(pairs["user"])


def identify(init_data: str | None, dev_player_id: str | None) -> Identity:
    if BOT_TOKEN:
        if not init_data:
            raise HTTPException(401, "Откройте игру через Telegram-бота")
        try:
            user = verify_init_data(init_data, BOT_TOKEN)
        except (ValueError, KeyError) as e:
            raise HTTPException(401, f"Ошибка авторизации: {e}")
        name = " ".join(x for x in (user.get("first_name"), user.get("last_name")) if x) or None
        return Identity(f"tg:{user['id']}", user.get("username"), name)
    if not dev_player_id or len(dev_player_id) > 60:
        raise HTTPException(401, "Нужен заголовок X-Player-Id")
    return Identity(f"dev:{dev_player_id}")


def current_identity(
    x_telegram_init_data: str | None = Header(default=None),
    x_player_id: str | None = Header(default=None),
) -> Identity:
    return identify(x_telegram_init_data, x_player_id)


def current_player_id(
    x_telegram_init_data: str | None = Header(default=None),
    x_player_id: str | None = Header(default=None),
) -> str:
    return identify(x_telegram_init_data, x_player_id).id


def require_admin(
    x_admin_token: str | None = Header(default=None),
    x_telegram_init_data: str | None = Header(default=None),
    x_player_id: str | None = Header(default=None),
) -> str:
    """Возвращает, кто действует: id админа или 'token'."""
    if ADMIN_TOKEN and x_admin_token and hmac.compare_digest(x_admin_token, ADMIN_TOKEN):
        return "token"
    ident = identify(x_telegram_init_data, x_player_id)
    if not ident.is_admin:
        raise HTTPException(403, "Нет доступа")
    return ident.id
