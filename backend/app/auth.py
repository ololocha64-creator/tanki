"""Определение игрока.
- Если задан BOT_TOKEN: проверяется подпись Telegram WebApp initData (заголовок X-Telegram-Init-Data).
- Если BOT_TOKEN не задан (разработка): игрок берётся из заголовка X-Player-Id.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
from urllib.parse import parse_qsl

from fastapi import Header, HTTPException

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
INIT_DATA_MAX_AGE = int(os.getenv("INIT_DATA_MAX_AGE", "86400"))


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
        raise ValueError("initData устарели")
    return json.loads(pairs["user"])


def current_player_id(
    x_telegram_init_data: str | None = Header(default=None),
    x_player_id: str | None = Header(default=None),
) -> str:
    if BOT_TOKEN:
        if not x_telegram_init_data:
            raise HTTPException(401, "Нужен вход через Telegram")
        try:
            user = verify_init_data(x_telegram_init_data, BOT_TOKEN)
        except (ValueError, KeyError) as e:
            raise HTTPException(401, f"Ошибка авторизации: {e}")
        return f"tg:{user['id']}"
    if not x_player_id or len(x_player_id) > 60:
        raise HTTPException(401, "Нужен заголовок X-Player-Id")
    return f"dev:{x_player_id}"
