from __future__ import annotations

import os
from contextlib import asynccontextmanager
from decimal import Decimal
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from . import economy as eco
from .auth import current_player_id
from .bot import router as bot_router, setup_bot
from .catalog import CATALOG
from .db import InventoryItem, PlayerTank, SessionLocal, UpgradeLog, init_db, Balance

ADMIN_TOKEN = os.getenv("ADMIN_TOKEN", "")
FRONTEND_DIR = Path(os.getenv("FRONTEND_DIR", Path(__file__).resolve().parents[2] / "frontend"))


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    try:
        await setup_bot()
    except Exception as e:  # бот не должен ронять игру
        print("bot setup failed:", e)
    yield


app = FastAPI(title="Tank Economy", lifespan=lifespan)


app.include_router(bot_router)


@app.exception_handler(eco.EconomyError)
async def economy_error(_, exc: eco.EconomyError):
    return JSONResponse({"error": exc.code, "message": exc.message}, status_code=exc.status)


def s(x) -> str:
    """Decimal -> строка без хвостовых нулей (клиент не считает деньги во float)."""
    d = Decimal(x or 0)
    return format(d.normalize(), "f") if d else "0"


def build_state(db, player_id: str, now) -> dict:
    balances = {b.currency: s(b.amount) for b in db.execute(
        select(Balance).where(Balance.player_id == player_id)).scalars()}
    for cid in CATALOG.currencies:
        balances.setdefault(cid, "0")

    tanks = []
    for pt in db.execute(select(PlayerTank).where(PlayerTank.player_id == player_id)
                         .order_by(PlayerTank.id)).scalars():
        tdef = CATALOG.tanks[pt.tank_id]
        nxt = tdef.levels.get(pt.level + 1)
        tanks.append({
            "id": pt.id, "tank_id": pt.tank_id, "name": tdef.name, "image": tdef.image,
            "level": pt.level, "max_level": tdef.max_level,
            "income_per_day": s(tdef.levels[pt.level].income_per_day),
            "income_currency": tdef.income_currency,
            "total_earned": s(pt.total_earned),
            "last_accrual_at": pt.last_accrual_at.isoformat() + "Z",
            "next": None if not nxt else {
                "level": nxt.level, "income_per_day": s(nxt.income_per_day),
                "cost_currency": nxt.cost_currency, "cost_amount": s(nxt.cost_amount),
            },
        })

    inventory = {i.item_id: i.quantity for i in db.execute(
        select(InventoryItem).where(InventoryItem.player_id == player_id)).scalars()}

    upgrades = [{
        "tank_id": u.tank_id, "from": u.from_level, "to": u.to_level,
        "cost_currency": u.cost_currency, "cost_amount": s(u.cost_amount),
        "at": u.created_at.isoformat() + "Z",
    } for u in db.execute(select(UpgradeLog).where(UpgradeLog.player_id == player_id)
                          .order_by(UpgradeLog.id.desc()).limit(50)).scalars()]

    return {"server_time": now.isoformat() + "Z", "balances": balances,
            "tanks": tanks, "inventory": inventory, "upgrades": upgrades}


def run(player_id: str, action=None) -> dict:
    """Одна транзакция: блокировка игрока -> начисление дохода -> действие -> состояние."""
    for attempt in range(2):
        now = eco.utcnow()
        try:
            with SessionLocal() as db:
                with db.begin():
                    eco.get_or_create_player(db, player_id, now)
                    eco.accrue_all(db, player_id, now)
                    extra = action(db, now) if action else None
                    state = build_state(db, player_id, now)
            break
        except IntegrityError:
            # два первых запроса нового игрока одновременно: второй повторяем, игрок уже создан
            if attempt:
                raise
    if extra:
        state["result"] = extra
    return state


@app.get("/api/catalog")
def catalog():
    return CATALOG.raw


@app.get("/api/state")
def state(player_id: str = Depends(current_player_id)):
    return run(player_id)


@app.post("/api/tanks/{player_tank_id}/upgrade")
def upgrade(player_tank_id: int, player_id: str = Depends(current_player_id)):
    def act(db, now):
        pt = eco.upgrade_tank(db, player_id, player_tank_id, now)
        return {"upgraded": pt.id, "level": pt.level}
    return run(player_id, act)


@app.post("/api/items/{item_id}/use")
def use(item_id: str, player_id: str = Depends(current_player_id)):
    return run(player_id, lambda db, now: eco.use_item(db, player_id, item_id, now))


class GrantIn(BaseModel):
    player_id: str              # полный id: "tg:123" или "dev:test"
    asset: str                  # id валюты или предмета
    amount: str                 # строка, чтобы не терять точность


@app.post("/api/admin/grant")
def admin_grant(body: GrantIn, x_admin_token: str | None = Header(default=None)):
    """Выдача валют/предметов вручную (тесты, компенсации). Только с ADMIN_TOKEN."""
    if not ADMIN_TOKEN or x_admin_token != ADMIN_TOKEN:
        raise HTTPException(403, "Нет доступа")

    def act(db, now):
        if body.asset in CATALOG.currencies:
            eco.change_balance(db, body.player_id, body.asset, Decimal(body.amount), "grant", "admin", now)
        else:
            eco.change_item(db, body.player_id, body.asset, int(body.amount), "grant", "admin", now)
        return {"granted": body.asset, "amount": body.amount}
    return run(body.player_id, act)


if FRONTEND_DIR.exists():
    app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")
