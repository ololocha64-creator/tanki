"""Развитие игрока: опыт и уровни, аватары, реферальная система, рейтинг по приглашениям.

Все правила — в catalog.json → "progression": источники опыта, требования уровней, награды,
аватары. Новые уровни/аватары/награды добавляются там же, без изменения кода.
Новый способ получить опыт: вызвать add_xp_raw(db, player_id, xp, now) из нужного места.
"""
from __future__ import annotations

import os
import time
from datetime import datetime, timedelta
from decimal import ROUND_DOWN, Decimal

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .auth import Identity, current_identity
from .catalog import CATALOG, Catalog
from .db import BotSubscriber, Player, Referral, SessionLocal
from .economy import EconomyError

router = APIRouter()
Q = Decimal("0.00000001")
# пользователь, который уже давно нажимал /start, — не «новый», даже если пришёл по чужой ссылке
NEW_USER_WINDOW = timedelta(minutes=int(os.getenv("REFERRAL_NEW_WINDOW_MIN", "10")))


def cfg(cat: Catalog = CATALOG) -> dict:
    return cat.progression or {}


# ---------- уровни ----------

def level_info(xp: Decimal, cat: Catalog = CATALOG) -> dict:
    """Уровень по суммарному опыту. levels — опыт на каждый следующий уровень, дальше level_xp_after."""
    pg = cfg(cat)
    levels = [Decimal(x) for x in pg.get("levels", [1000])]
    after = Decimal(pg.get("level_xp_after", levels[-1]))
    max_level = pg.get("max_level")
    xp = max(Decimal(xp or 0), Decimal(0))
    lvl, rest = 0, xp
    while lvl < len(levels) and rest >= levels[lvl] and (max_level is None or lvl < max_level):
        rest -= levels[lvl]
        lvl += 1
    if lvl >= len(levels) and (max_level is None or lvl < max_level):
        extra = int(rest // after)
        if max_level is not None:
            extra = min(extra, max_level - lvl)
        lvl += extra
        rest -= after * extra
    need = None if max_level is not None and lvl >= max_level else (levels[lvl] if lvl < len(levels) else after)
    return {"level": lvl, "xp_in_level": rest, "xp_for_next": need}


def xp_for_currency(currency: str, amount: Decimal, kind: str, cat: Catalog = CATALOG) -> Decimal:
    pg = cfg(cat)
    src = pg.get("xp_sources", {}).get(currency)
    if not src or amount <= 0 or kind in pg.get("xp_exclude_kinds", []):
        return Decimal(0)
    return (Decimal(amount) * Decimal(str(src["xp"])) / Decimal(str(src["per"]))).quantize(Q, ROUND_DOWN)


def on_balance_change(db: Session, player_id: str, currency: str, delta: Decimal, kind: str,
                      now: datetime, cat: Catalog = CATALOG) -> None:
    """Вызывается из economy.change_balance — в той же транзакции, что и само начисление,
    поэтому опыт за одну операцию начисляется ровно один раз (откат операции откатывает и опыт)."""
    xp = xp_for_currency(currency, delta, kind, cat)
    if xp > 0:
        add_xp_raw(db, player_id, xp, now, cat)


def add_xp_raw(db: Session, player_id: str, xp: Decimal, now: datetime, cat: Catalog = CATALOG) -> int:
    """Добавляет опыт, повышает уровень и выдаёт награды за новые уровни. Возвращает уровень."""
    player = db.execute(select(Player).where(Player.id == player_id).with_for_update()
                        .execution_options(populate_existing=True)).scalar_one_or_none()
    if player is None:
        return 0
    player.xp = Decimal(player.xp or 0) + xp
    new_level = level_info(player.xp, cat)["level"]
    old_level = player.level or 0
    if new_level > old_level:
        player.level = new_level  # до выдачи наград: награды тоже дают опыт, повторно уровень не выдаётся
        for lvl in range(old_level + 1, new_level + 1):
            grant_rewards(db, player_id, cfg(cat).get("level_rewards", {}).get(str(lvl), []),
                          "level", f"level:{lvl}", now, cat)
    return player.level or 0


def grant_rewards(db: Session, player_id: str, rewards: list[dict], kind: str, ref: str,
                  now: datetime, cat: Catalog = CATALOG) -> None:
    from . import economy as eco
    for r in rewards:
        if "currency" in r:
            eco.change_balance(db, player_id, r["currency"], Decimal(str(r["amount"])), kind, ref, now, cat)
        elif "item" in r:
            eco.change_item(db, player_id, r["item"], int(r.get("qty", 1)), kind, ref, now, cat)


# ---------- аватары ----------

def avatars(cat: Catalog = CATALOG) -> dict[str, dict]:
    return {a["id"]: a for a in cfg(cat).get("avatars", [])}


def avatar_of(player: Player, cat: Catalog = CATALOG) -> str | None:
    av = avatars(cat)
    if player.avatar in av:
        return player.avatar
    return cfg(cat).get("default_avatar")


def set_avatar(db: Session, player_id: str, avatar_id: str, cat: Catalog = CATALOG) -> str:
    a = avatars(cat).get(avatar_id)
    if a is None:
        raise EconomyError("unknown_avatar", "Такого аватара нет")
    player = db.get(Player, player_id)
    lvl = player.level or 0
    if lvl < int(a.get("min_level", 0)):
        raise EconomyError("avatar_locked", f"Аватар откроется на {a['min_level']} уровне", 409)
    player.avatar = avatar_id
    return avatar_id


# ---------- рефералы ----------

def tg_number(player_id: str) -> str:
    return player_id.split(":", 1)[1] if player_id.startswith("tg:") else player_id


def bot_username() -> str:
    from . import bot
    return bot.BOT_USERNAME or os.getenv("BOT_USERNAME", "").lstrip("@")


def ref_link(player_id: str) -> str | None:
    name = bot_username()
    return f"https://t.me/{name}?start={tg_number(player_id)}" if name and player_id.startswith("tg:") else None


def invited_count(db: Session, player_id: str) -> int:
    return db.execute(select(func.count()).select_from(Referral)
                      .where(Referral.referrer_id == player_id)).scalar_one()


def register_referral(invited_tg: int, payload: str, username: str | None, first_name: str | None,
                      now: datetime) -> dict | None:
    """Засчитывает приглашение при /start <ID>. Возвращает данные для уведомления или None.
    Правила: только новый пользователь; не сам себя; один приглашённый — один раз (unique в БД)."""
    from . import economy as eco
    if not payload.isdigit() or len(payload) > 20:
        return None
    invited_id, referrer_id = f"tg:{invited_tg}", f"tg:{payload}"
    if invited_id == referrer_id:
        return None
    try:
        with SessionLocal() as db, db.begin():
            if db.get(Player, referrer_id) is None:
                return None
            if db.get(Player, invited_id) is not None:
                return None   # уже играл — не новый
            if db.execute(select(Referral.id).where(Referral.invited_id == invited_id)).first():
                return None
            sub = db.get(BotSubscriber, invited_tg)
            if sub is not None and sub.started_at < now - NEW_USER_WINDOW:
                return None   # давно пользуется ботом — не новый
            player = eco.get_or_create_player(db, invited_id, now)
            player.tg_username, player.first_name = username, first_name
            player.referred_by = referrer_id
            db.add(Referral(invited_id=invited_id, referrer_id=referrer_id, created_at=now))
            db.flush()
            rw = cfg().get("referral_rewards", {})
            grant_rewards(db, referrer_id, rw.get("referrer", []), "referral", f"ref:{invited_id}", now)
            grant_rewards(db, invited_id, rw.get("invited", []), "referral", f"ref:{invited_id}", now)
            total = invited_count(db, referrer_id)
            _rating_cache.clear()
            return {"referrer_chat": int(payload), "total": total,
                    "name": first_name or (f"@{username}" if username else "Новый игрок")}
    except IntegrityError:
        return None   # параллельный повторный /start — уже засчитан


# ---------- рейтинг по приглашениям ----------

_rating_cache: dict[str, tuple[float, list[dict]]] = {}
RATING_CACHE_SECONDS = 15   # новое приглашение сбрасывает кэш сразу


def _rating_rows(db: Session) -> list[dict]:
    hit = _rating_cache.get("all")
    if hit and time.monotonic() - hit[0] < RATING_CACHE_SECONDS:
        return hit[1]
    q = (select(Referral.referrer_id, func.count().label("n"), func.max(Referral.created_at).label("at"))
         .group_by(Referral.referrer_id))
    agg = list(db.execute(q))
    ids = [r.referrer_id for r in agg]
    players = {p.id: p for p in db.execute(select(Player).where(Player.id.in_(ids))).scalars()} if ids else {}
    rows = []
    for r in agg:
        p = players.get(r.referrer_id)
        if p is None:
            continue
        # равное число приглашений: выше тот, кто набрал его раньше
        rows.append({"id": p.id, "nickname": p.nickname or p.first_name or "Без ника", "has_nickname": bool(p.nickname),
                     "avatar": avatar_of(p), "level": p.level or 0, "invited": int(r.n), "at": r.at})
    rows.sort(key=lambda x: (-x["invited"], x["at"], x["id"]))
    for i, r in enumerate(rows, 1):
        r["rank"] = i
    _rating_cache["all"] = (time.monotonic(), rows)
    return rows


def rating(db: Session, me: str | None, limit: int = 100) -> dict:
    rows = _rating_rows(db)
    pub = lambda r: {k: r[k] for k in ("rank", "nickname", "has_nickname", "avatar", "level", "invited")} | {"me": r["id"] == me}
    mine = next((r for r in rows if r["id"] == me), None)
    return {"total": len(rows), "top": [pub(r) for r in rows[:limit]], "me": pub(mine) if mine else None}


def rating_text(limit: int = 10, me: str | None = None) -> str:
    with SessionLocal() as db:
        d = rating(db, me, limit)
    if not d["top"]:
        return "🏆 РЕЙТИНГ ИГРОКОВ\n\nПока никто никого не пригласил — станьте первым!\nВаша ссылка — в игре: 👤 Личный кабинет."
    medals = {1: "🥇", 2: "🥈", 3: "🥉"}
    lines = ["🏆 РЕЙТИНГ ИГРОКОВ", "по приглашённым друзьям", ""]
    for r in d["top"]:
        lines.append(f"{medals.get(r['rank'], '▫️')} {r['rank']}. {r['nickname']} — {r['invited']} {plural(r['invited'])}")
    if d["me"] and all(not r["me"] for r in d["top"]):
        lines += ["", f"Вы: {d['me']['rank']} место — {d['me']['invited']} {plural(d['me']['invited'])}"]
    return "\n".join(lines)


def plural(n: int) -> str:
    return "приглашённый" if n % 10 == 1 and n % 100 != 11 else "приглашённых"


# ---------- профиль ----------

def profile_extra(db: Session, player: Player) -> dict:
    li = level_info(Decimal(player.xp or 0))
    ref_name = None
    if player.referred_by:
        rp = db.get(Player, player.referred_by)
        ref_name = (rp.nickname or rp.first_name) if rp else None
    return {
        "tg_id": tg_number(player.id),
        "avatar": avatar_of(player),
        "xp": _s(player.xp),
        "level": player.level or 0,
        "xp_in_level": _s(li["xp_in_level"]),
        "xp_for_next": _s(li["xp_for_next"]) if li["xp_for_next"] is not None else None,
        "ref_link": ref_link(player.id),
        "invited": invited_count(db, player.id),
        "referred_by": ref_name,
        "registered_at": player.created_at.isoformat() + "Z" if player.created_at else None,
    }


def _s(x) -> str:
    d = Decimal(x or 0)
    return format(d.normalize(), "f") if d else "0"


# ---------- API ----------

class AvatarIn(BaseModel):
    avatar: str


@router.post("/api/profile/avatar")
def api_set_avatar(body: AvatarIn, ident: Identity = Depends(current_identity)):
    from .main import run
    return run(ident.id, lambda db, now: {"avatar": set_avatar(db, ident.id, body.avatar)}, ident=ident)


@router.get("/api/rating")
def api_rating(ident: Identity = Depends(current_identity)):
    with SessionLocal() as db:
        return rating(db, ident.id)
