"""Таблица лидеров по валюте (по умолчанию ЛАЙН).
Баланс считается с учётом дохода, накопленного с последнего начисления (только чтение, без записи),
чтобы место не зависело от того, когда игрок последний раз заходил."""
from __future__ import annotations

import time
from datetime import datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from .catalog import CATALOG
from .db import Balance, Player, PlayerTank
from .progression import avatar_of

_cache: dict[str, tuple[float, list[dict]]] = {}
CACHE_SECONDS = 20


def _compute(db: Session, currency: str, now: datetime) -> list[dict]:
    amounts: dict[str, Decimal] = {}
    for b in db.execute(select(Balance).where(Balance.currency == currency)).scalars():
        amounts[b.player_id] = Decimal(b.amount or 0)
    for pt in db.execute(select(PlayerTank)).scalars():
        tdef = CATALOG.tanks.get(pt.tank_id)
        if not tdef or tdef.income_currency != currency or now <= pt.last_accrual_at:
            continue
        secs = Decimal((now - pt.last_accrual_at).total_seconds())
        pending = tdef.levels[pt.level].income_per_day * secs / Decimal(86400)
        amounts[pt.player_id] = amounts.get(pt.player_id, Decimal(0)) + pending
    players = {p.id: p for p in db.execute(select(Player)).scalars()}
    rows = []
    for pid, amt in amounts.items():
        p = players.get(pid)
        if p is None:
            continue
        rows.append({"id": pid, "nickname": p.nickname or p.first_name or "Без ника",
                     "has_nickname": bool(p.nickname), "amount": amt,
                     "avatar": avatar_of(p), "level": p.level or 0})
    rows.sort(key=lambda r: (-r["amount"], r["id"]))
    for i, r in enumerate(rows, 1):
        r["rank"] = i
        r["amount"] = format(r["amount"].quantize(Decimal("0.0001")).normalize(), "f")
    return rows


def leaderboard(db: Session, currency: str, me: str, now: datetime, limit: int = 100) -> dict:
    hit = _cache.get(currency)
    if hit and time.monotonic() - hit[0] < CACHE_SECONDS:
        rows = hit[1]
    else:
        rows = _compute(db, currency, now)
        _cache[currency] = (time.monotonic(), rows)
    public = lambda r: {k: r[k] for k in ("rank", "nickname", "has_nickname", "amount", "avatar", "level")} | {"me": r["id"] == me}
    mine = next((r for r in rows if r["id"] == me), None)
    return {"currency": currency, "total": len(rows), "top": [public(r) for r in rows[:limit]],
            "me": public(mine) if mine else None, "updated_at": now.isoformat() + "Z"}
