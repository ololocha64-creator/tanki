"""Ники игроков и данные профиля."""
from __future__ import annotations

import re
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .db import NicknameLog, Player
from .economy import EconomyError

NICK_RE = re.compile(r"^[0-9A-Za-zА-Яа-яЁёІіЇїЄєҐґ_\-. ]{3,20}$")


def touch(db: Session, player: Player, username: str | None, first_name: str | None, now: datetime) -> None:
    """Обновляет данные из Telegram и время последнего входа."""
    if username is not None and player.tg_username != username:
        player.tg_username = username
    if first_name is not None and player.first_name != first_name:
        player.first_name = first_name
    player.last_seen_at = now


def set_nickname(db: Session, player_id: str, nickname: str, changed_by: str, now: datetime) -> str:
    nick = " ".join((nickname or "").split())  # убрать лишние пробелы
    if not NICK_RE.match(nick):
        raise EconomyError("bad_nickname", "Ник: от 3 до 20 символов — буквы, цифры, пробел, _ - .")
    key = nick.lower()
    player = db.get(Player, player_id)
    if player is None:
        raise EconomyError("player_not_found", "Игрок не найден", 404)
    if player.nickname == nick:
        return nick
    taken = db.execute(select(Player.id).where(Player.nickname_key == key, Player.id != player_id)).first()
    if taken:
        raise EconomyError("nickname_taken", "Этот ник уже занят", 409)
    db.add(NicknameLog(player_id=player_id, old_nickname=player.nickname, new_nickname=nick,
                       changed_by=changed_by, created_at=now))
    player.nickname, player.nickname_key = nick, key
    return nick


def profile_dict(player: Player, is_admin: bool) -> dict:
    return {
        "id": player.id,
        "nickname": player.nickname,
        "needs_nickname": not player.nickname,
        "tg_username": player.tg_username,
        "is_admin": is_admin,
    }


def nickname_history(db: Session, player_id: str, limit: int = 30) -> list[dict]:
    rows = db.execute(select(NicknameLog).where(NicknameLog.player_id == player_id)
                      .order_by(NicknameLog.id.desc()).limit(limit)).scalars()
    return [{"old": r.old_nickname, "new": r.new_nickname, "by": r.changed_by,
             "at": r.created_at.isoformat() + "Z"} for r in rows]


def search_players(db: Session, q: str, limit: int = 100) -> list[Player]:
    stmt = select(Player)
    q = (q or "").strip().lower().lstrip("@")
    if q:
        like = f"%{q}%"
        stmt = stmt.where(
            func.coalesce(Player.nickname_key, "").like(like)  # уже в нижнем регистре (SQLite не умеет lower() для кириллицы)
            | func.lower(func.coalesce(Player.tg_username, "")).like(like)
            | func.lower(func.coalesce(Player.first_name, "")).like(like)
            | func.lower(Player.id).like(like)
        )
    stmt = stmt.order_by(Player.last_seen_at.desc().nulls_last(), Player.created_at.desc()).limit(limit)
    return list(db.execute(stmt).scalars())
