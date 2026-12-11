from __future__ import annotations

import os
from contextlib import asynccontextmanager
from decimal import Decimal
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from . import economy as eco
from .auth import Identity, current_identity, current_player_id, require_admin
from . import profile as prof
from .leaderboard import leaderboard as build_leaderboard
from .bot import router as bot_router, setup_bot
from .streams import router as streams_router
from .claims import router as claims_router
from . import passes
from .passes import router as passes_router
from .shop import router as shop_router
from . import donations
from .donations import router as donations_router
from . import announcements
from .announcements import router as announcements_router
from . import progression
from . import bonus
from .catalog import CATALOG
from .db import Balance, Broadcast, InventoryItem, Player, PlayerTank, SessionLocal, UpgradeLog, init_db

FRONTEND_DIR = Path(os.getenv("FRONTEND_DIR", Path(__file__).resolve().parents[2] / "frontend"))


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    with SessionLocal() as db, db.begin():   # рассылка, прерванная перезапуском, не должна блокировать новые
        db.execute(update(Broadcast).where(Broadcast.status == "sending").values(status="interrupted"))
    try:
        await setup_bot()
    except Exception as e:  # бот не должен ронять игру
        print("bot setup failed:", e)
    yield


app = FastAPI(title="Tank Economy", lifespan=lifespan)


app.include_router(bot_router)
app.include_router(streams_router)
app.include_router(claims_router)
app.include_router(passes_router)
app.include_router(shop_router)
app.include_router(donations_router)
app.include_router(announcements_router)
app.include_router(progression.router)
app.include_router(bonus.router)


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

    owned_ids = {t["tank_id"] for t in tanks}
    locked = [{"tank_id": t.id, "name": t.name, "image": t.image, "max_level": t.max_level,
               "income_per_day": s(t.levels[1].income_per_day), "income_currency": t.income_currency,
               "hint": CATALOG.raw_tank(t.id).get("locked_hint", "")}
              for t in CATALOG.tanks.values() if t.id not in owned_ids and CATALOG.raw_tank(t.id).get("show_locked")]

    inventory = {i.item_id: i.quantity for i in db.execute(
        select(InventoryItem).where(InventoryItem.player_id == player_id)).scalars()}

    upgrades = [{
        "tank_id": u.tank_id, "from": u.from_level, "to": u.to_level,
        "cost_currency": u.cost_currency, "cost_amount": s(u.cost_amount),
        "at": u.created_at.isoformat() + "Z",
    } for u in db.execute(select(UpgradeLog).where(UpgradeLog.player_id == player_id)
                          .order_by(UpgradeLog.id.desc()).limit(50)).scalars()]

    return {"server_time": now.isoformat() + "Z", "balances": balances, "passes": passes.pass_status(db, player_id, now),
            "milestones": eco.milestones_status(db, player_id),
            "tree": eco.tree_state(db, player_id),
            "news": announcements.active_news(db),
            "tanks": tanks, "locked_tanks": locked, "inventory": inventory, "upgrades": upgrades}


def run(player_id: str, action=None, ident: Identity | None = None, must_exist: bool = False) -> dict:
    """Одна транзакция: блокировка игрока -> начисление дохода -> действие -> состояние."""
    for attempt in range(2):
        now = eco.utcnow()
        try:
            with SessionLocal() as db:
                with db.begin():
                    if must_exist and db.get(Player, player_id) is None:
                        raise eco.EconomyError("player_not_found", "Игрок не найден", 404)
                    player = eco.get_or_create_player(db, player_id, now)
                    if ident is not None:
                        prof.touch(db, player, ident.username, ident.first_name, now)
                    eco.accrue_all(db, player_id, now)
                    extra = action(db, now) if action else None
                    state = build_state(db, player_id, now)
                    state["profile"] = prof.profile_dict(player, ident.is_admin if ident else False) | \
                        progression.profile_extra(db, player)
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
    from . import bot
    from .claims import SUPPORT_URL
    support = SUPPORT_URL or (f"https://t.me/{bot.BOT_USERNAME}?start=support" if bot.BOT_USERNAME else "")
    bot_url = f"https://t.me/{bot.BOT_USERNAME}" if bot.BOT_USERNAME else ""
    return {**CATALOG.raw, "support_url": support, "buy_url": f"{bot_url}?start=buy" if bot_url else ""}


@app.get("/api/state")
def state(ident: Identity = Depends(current_identity)):
    return run(ident.id, ident=ident)


@app.post("/api/tanks/{player_tank_id}/upgrade")
def upgrade(player_tank_id: int, ident: Identity = Depends(current_identity)):
    def act(db, now):
        pt = eco.upgrade_tank(db, ident.id, player_tank_id, now)
        return {"upgraded": pt.id, "level": pt.level}
    return run(ident.id, act, ident=ident)


class ManyIn(BaseModel):
    count: int = 0          # 0 — «все» (для сертификатов)


@app.post("/api/items/{item_id}/use_many")
def use_many(item_id: str, body: ManyIn, ident: Identity = Depends(current_identity)):
    return run(ident.id, lambda db, now: eco.use_many(db, ident.id, item_id, body.count, now), ident=ident)


@app.post("/api/wheel/spin")
def wheel_spin(ident: Identity = Depends(current_identity)):
    return run(ident.id, lambda db, now: eco.spin_wheel(db, ident.id, now), ident=ident)


class TreeIn(BaseModel):
    slot: int
    item_id: str | None = None


@app.post("/api/tree/place")
def tree_place(body: TreeIn, ident: Identity = Depends(current_identity)):
    return run(ident.id, lambda db, now: eco.tree_place(db, ident.id, body.slot, body.item_id, now), ident=ident)


class TapsIn(BaseModel):
    taps: int


@app.post("/api/clicker")
def clicker(body: TapsIn, ident: Identity = Depends(current_identity)):
    return run(ident.id, lambda db, now: eco.clicker_taps(db, ident.id, body.taps, now), ident=ident)


@app.get("/api/admin/purchases")
def admin_purchases(days: int = 0, admin: str = Depends(require_admin)):
    from datetime import timedelta
    since = eco.utcnow() - timedelta(days=days) if days > 0 else None
    with SessionLocal() as db:
        return {"days": days, **eco.purchase_stats(db, since)}


@app.post("/api/items/{item_id}/use")
def use(item_id: str, ident: Identity = Depends(current_identity)):
    return run(ident.id, lambda db, now: eco.use_item(db, ident.id, item_id, now), ident=ident)


class BuyIn(BaseModel):
    qty: int = 1


@app.post("/api/items/{item_id}/buy")
def buy(item_id: str, body: BuyIn, ident: Identity = Depends(current_identity)):
    return run(ident.id, lambda db, now: eco.buy_item(db, ident.id, item_id, body.qty, now), ident=ident)


@app.post("/api/passes/{pass_id}/claim")
def pass_claim(pass_id: str, ident: Identity = Depends(current_identity)):
    return run(ident.id, lambda db, now: passes.claim(db, ident.id, pass_id, now), ident=ident)


class ExchangeIn(BaseModel):
    from_currency: str
    to_currency: str
    amount: int


@app.post("/api/exchange")
def do_exchange(body: ExchangeIn, ident: Identity = Depends(current_identity)):
    return run(ident.id, lambda db, now: eco.exchange(db, ident.id, body.from_currency, body.to_currency,
                                                      body.amount, now), ident=ident)


class NicknameIn(BaseModel):
    nickname: str


@app.post("/api/profile/nickname")
def set_my_nickname(body: NicknameIn, ident: Identity = Depends(current_identity)):
    def act(db, now):
        return {"nickname": prof.set_nickname(db, ident.id, body.nickname, ident.id, now)}
    return run(ident.id, act, ident=ident)


@app.get("/api/leaderboard")
def leaderboard(currency: str = "", ident: Identity = Depends(current_identity)):
    currency = currency or CATALOG.raw.get("leaderboard_currency", "line")
    if currency not in CATALOG.currencies:
        raise HTTPException(404, "Неизвестная валюта")
    with SessionLocal() as db:
        return build_leaderboard(db, currency, ident.id, eco.utcnow())


# ---------------- админка ----------------

class GrantIn(BaseModel):
    player_id: str              # полный id: "tg:123" или "dev:test"
    asset: str                  # id валюты или предмета
    amount: str                 # строка, чтобы не терять точность; минус — списать


@app.post("/api/admin/grant")
def admin_grant(body: GrantIn, admin: str = Depends(require_admin)):
    """Выдача (или списание при отрицательном amount) валют и предметов."""
    try:
        amount = Decimal(body.amount.replace(",", "."))
    except Exception:
        raise HTTPException(400, "Неверное количество")
    if amount == 0:
        raise HTTPException(400, "Количество не может быть 0")

    def act(db, now):
        ref = f"admin:{admin}"
        if body.asset in CATALOG.currencies:
            eco.change_balance(db, body.player_id, body.asset, amount, "grant", ref, now)
        else:
            if amount != amount.to_integral_value():
                raise eco.EconomyError("bad_amount", "Предметы выдаются целым числом")
            eco.change_item(db, body.player_id, body.asset, int(amount), "grant", ref, now)
        return {"granted": body.asset, "amount": format(amount.normalize(), "f")}
    return run(body.player_id, act, must_exist=True)


class TankIn(BaseModel):
    tank_id: str


@app.post("/api/admin/players/{player_id}/tank/give")
def admin_give_tank(player_id: str, body: TankIn, admin: str = Depends(require_admin)):
    def act(db, now):
        if body.tank_id not in CATALOG.tanks:
            raise eco.EconomyError("unknown_tank", "Неизвестный танк", 404)
        if eco._has_tank(db, player_id, body.tank_id):
            raise eco.EconomyError("tank_owned", "Этот танк уже есть у игрока", 409)
        db.add(PlayerTank(player_id=player_id, tank_id=body.tank_id, level=1, acquired_at=now, last_accrual_at=now,
                          total_earned=Decimal(0), accrual_remainder=Decimal(0)))
        db.add(eco.Transaction(player_id=player_id, kind="grant", asset=body.tank_id, delta=Decimal(1),
                               ref=f"admin:{admin}", created_at=now))
        return {"tank_given": body.tank_id}
    run(player_id, act, must_exist=True)
    return admin_player(player_id, admin)


@app.post("/api/admin/players/{player_id}/tank/take")
def admin_take_tank(player_id: str, body: TankIn, admin: str = Depends(require_admin)):
    def act(db, now):
        pt = db.execute(select(PlayerTank).where(PlayerTank.player_id == player_id,
                                                 PlayerTank.tank_id == body.tank_id)).scalar_one_or_none()
        if pt is None:
            raise eco.EconomyError("tank_missing", "У игрока нет этого танка", 404)
        # доход до этого момента уже начислен в run(); удаляем историю улучшений танка и сам танк
        db.query(UpgradeLog).filter(UpgradeLog.player_tank_id == pt.id).delete()
        db.add(eco.Transaction(player_id=player_id, kind="grant", asset=body.tank_id, delta=Decimal(-1),
                               ref=f"admin:{admin}:level{pt.level}", created_at=now))
        db.delete(pt)
        return {"tank_taken": body.tank_id}
    run(player_id, act, must_exist=True)
    return admin_player(player_id, admin)


@app.post("/api/admin/players/{player_id}/pass/revoke")
def admin_revoke_pass(player_id: str, body: dict, admin: str = Depends(require_admin)):
    from .db import PlayerPass
    def act(db, now):
        pp = db.execute(select(PlayerPass).where(PlayerPass.player_id == player_id,
                                                 PlayerPass.pass_id == body.get("pass_id"))).scalar_one_or_none()
        if pp is None:
            raise eco.EconomyError("pass_missing", "У игрока нет этого пропуска", 404)
        db.add(eco.Transaction(player_id=player_id, kind="grant", asset=pp.pass_id, delta=Decimal(-1),
                               ref=f"admin:{admin}:claimed{pp.claimed}", created_at=now))
        db.delete(pp)
        return {"pass_revoked": pp.pass_id}
    run(player_id, act, must_exist=True)
    return admin_player(player_id, admin)


def _player_row(p: Player, balances: dict) -> dict:
    return {
        "id": p.id, "nickname": p.nickname, "tg_username": p.tg_username, "first_name": p.first_name,
        "created_at": p.created_at.isoformat() + "Z",
        "last_seen_at": p.last_seen_at.isoformat() + "Z" if p.last_seen_at else None,
        "balances": balances,
    }


@app.get("/api/admin/players")
def admin_players(q: str = "", sort: str = "recent", admin: str = Depends(require_admin)):
    with SessionLocal() as db:
        if sort == "donate" and not q:
            t = donations.totals(db)
            ranked = sorted(t, key=lambda pid: (-t[pid]["uah"], -t[pid]["stars"]))[:100]
            found = {p.id: p for p in db.execute(select(Player).where(Player.id.in_(ranked))).scalars()}
            players = [found[i] for i in ranked if i in found]
        else:
            players = prof.search_players(db, q)
            if sort == "donate":
                t = donations.totals(db, [p.id for p in players])
                players.sort(key=lambda p: (-t[p.id]["uah"], -t[p.id]["stars"]) if p.id in t else (0, 0))
        ids = [p.id for p in players]
        bal: dict[str, dict] = {i: {} for i in ids}
        if ids:
            for b in db.execute(select(Balance).where(Balance.player_id.in_(ids))).scalars():
                bal[b.player_id][b.currency] = s(b.amount)
        total = db.query(Player).count()
        don = donations.totals(db, ids) if ids else {}
        rows = []
        for p in players:
            r = _player_row(p, bal[p.id])
            r["donated"] = don.get(p.id, {"uah": 0, "stars": 0, "count": 0})
            rows.append(r)
        return {"total": total, "players": rows}


@app.get("/api/admin/players/{player_id}")
def admin_player(player_id: str, admin: str = Depends(require_admin)):
    state = run(player_id, must_exist=True)
    with SessionLocal() as db:
        p = db.get(Player, player_id)
        state["player"] = _player_row(p, state["balances"])
        state["nickname_history"] = prof.nickname_history(db, player_id)
        state["donated"] = donations.totals(db, [player_id]).get(player_id, {"uah": 0, "stars": 0, "count": 0})
        state["donations"] = donations.history(db, player_id)
    return state


@app.post("/api/admin/players/{player_id}/nickname")
def admin_set_nickname(player_id: str, body: NicknameIn, admin: str = Depends(require_admin)):
    def act(db, now):
        return {"nickname": prof.set_nickname(db, player_id, body.nickname, f"admin:{admin}", now)}
    run(player_id, act, must_exist=True)
    return admin_player(player_id, admin)


def _asset_version() -> str:
    """Версия клиента: меняется при каждом изменении app.js/style.css — Telegram не будет держать старую копию."""
    import hashlib
    h = hashlib.sha1()
    for name in ("app.js", "style.css"):
        f = FRONTEND_DIR / name
        if f.exists():
            h.update(f.read_bytes())
    return h.hexdigest()[:10]


ASSET_VERSION = _asset_version() if FRONTEND_DIR.exists() else "dev"
NO_CACHE = {"Cache-Control": "no-cache, no-store, must-revalidate", "Pragma": "no-cache", "Expires": "0"}


@app.get("/", include_in_schema=False)
@app.get("/index.html", include_in_schema=False)
def index():
    html = (FRONTEND_DIR / "index.html").read_text(encoding="utf-8")
    html = html.replace('href="style.css"', f'href="style.css?v={ASSET_VERSION}"')
    html = html.replace('src="app.js"', f'src="app.js?v={ASSET_VERSION}"')
    return HTMLResponse(html, headers=NO_CACHE)


if FRONTEND_DIR.exists():
    app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")
