"""Платный пропуск PRYDE+ (Telegram Stars): покупка, награды по дням, выдача админом."""
from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import bot
from . import economy as eco
from .auth import Identity, current_identity, require_admin
from .catalog import CATALOG
from .db import PlayerPass, SessionLocal, StarPayment

router = APIRouter()


# ---------------- логика ----------------

def _pp(db: Session, player_id: str, pass_id: str) -> PlayerPass | None:
    return db.execute(select(PlayerPass).where(PlayerPass.player_id == player_id,
                                               PlayerPass.pass_id == pass_id)).scalar_one_or_none()


def available_count(pp: PlayerPass, ps: dict, now: datetime) -> int:
    hours = Decimal(str(ps.get("unlock_every_hours", 24)))
    passed = Decimal((now - pp.purchased_at).total_seconds()) / (hours * 3600)
    return min(len(ps["rewards"]), 1 + int(passed))


def pass_status(db: Session, player_id: str, now: datetime) -> list[dict]:
    out = []
    for pid, ps in CATALOG.passes.items():
        pp = _pp(db, player_id, pid)
        row = {"id": pid, "owned": pp is not None, "claimed": 0, "available": 0, "next_unlock_at": None}
        if pp:
            avail = available_count(pp, ps, now)
            row.update(claimed=pp.claimed, available=avail)
            if avail < len(ps["rewards"]):
                nxt = pp.purchased_at + timedelta(hours=float(ps.get("unlock_every_hours", 24)) * avail)
                row["next_unlock_at"] = nxt.isoformat() + "Z"
        out.append(row)
    return out


def activate(db: Session, player_id: str, pass_id: str, now: datetime, source: str, charge_id: str | None = None) -> PlayerPass:
    if pass_id not in CATALOG.passes:
        raise eco.EconomyError("unknown_pass", "Пропуск не найден", 404)
    if _pp(db, player_id, pass_id):
        raise eco.EconomyError("pass_owned", "Пропуск уже активирован", 409)
    pp = PlayerPass(player_id=player_id, pass_id=pass_id, purchased_at=now, claimed=0, source=source, charge_id=charge_id)
    db.add(pp)
    db.flush()
    return pp


def claim(db: Session, player_id: str, pass_id: str, now: datetime) -> dict:
    ps = CATALOG.passes.get(pass_id)
    pp = _pp(db, player_id, pass_id) if ps else None
    if pp is None:
        raise eco.EconomyError("pass_not_owned", "Сначала купите пропуск", 409)
    if pp.claimed >= len(ps["rewards"]):
        raise eco.EconomyError("pass_done", "Все награды уже получены", 409)
    if pp.claimed >= available_count(pp, ps, now):
        raise eco.EconomyError("pass_locked", "Следующая награда откроется позже", 409)
    idx = pp.claimed
    r = ps["rewards"][idx]
    ref = f"pass:{pass_id}#{idx + 1}"
    if "item" in r:
        eco.change_item(db, player_id, r["item"], int(r.get("qty", 1)), "pass", ref, now)
        name = CATALOG.items[r["item"]]["name"]
        amount = str(r.get("qty", 1))
    else:
        eco.change_balance(db, player_id, r["currency"], Decimal(r["amount"]), "pass", ref, now)
        name = CATALOG.currencies[r["currency"]]["name"]
        amount = r["amount"]
    pp.claimed += 1
    return {"pass": pass_id, "reward_index": idx, "name": name, "amount": amount}


# ---------------- оплата Stars ----------------

def make_payload(pass_id: str, player_id: str) -> str:
    return f"pass|{pass_id}|{player_id}"


def parse_payload(payload: str) -> tuple[str, str] | None:
    parts = (payload or "").split("|")
    return (parts[1], parts[2]) if len(parts) == 3 and parts[0] == "pass" else None


def check_pre_checkout(q: dict) -> str | None:
    """None — платёж можно принять, иначе текст ошибки для покупателя."""
    parsed = parse_payload(q.get("invoice_payload", ""))
    if not parsed:
        return "Неизвестный товар"
    pass_id, player_id = parsed
    ps = CATALOG.passes.get(pass_id)
    if not ps:
        return "Пропуск больше недоступен"
    if player_id != f"tg:{(q.get('from') or {}).get('id')}":
        return "Оплатить можно только со своего аккаунта"
    if q.get("currency") != "XTR" or int(q.get("total_amount", 0)) != int(ps["price_stars"]):
        return "Цена изменилась, откройте покупку заново"
    with SessionLocal() as db:
        if _pp(db, player_id, pass_id):
            return "Пропуск уже активирован"
    return None


def record_payment(msg: dict) -> str | None:
    """Обрабатывает successful_payment. Возвращает id пропуска, если он выдан сейчас."""
    sp = msg.get("successful_payment") or {}
    parsed = parse_payload(sp.get("invoice_payload", ""))
    charge = sp.get("telegram_payment_charge_id")
    if not parsed or not charge:
        return None
    pass_id, player_id = parsed
    now = eco.utcnow()
    with SessionLocal() as db, db.begin():
        if db.execute(select(StarPayment).where(StarPayment.charge_id == charge)).first():
            return None   # повторная доставка обновления
        eco.get_or_create_player(db, player_id, now)
        db.add(StarPayment(charge_id=charge, player_id=player_id, payload=sp.get("invoice_payload", ""),
                           amount=int(sp.get("total_amount", 0)), created_at=now))
        try:
            activate(db, player_id, pass_id, now, "stars", charge)
        except eco.EconomyError:
            print(f"payment {charge}: pass already owned by {player_id} — нужен возврат", flush=True)
            return None
    return pass_id


# ---------------- API ----------------

@router.post("/api/passes/{pass_id}/invoice")
async def invoice(pass_id: str, ident: Identity = Depends(current_identity)):
    ps = CATALOG.passes.get(pass_id)
    if not ps:
        raise HTTPException(404, "Пропуск не найден")
    if not bot.BOT_TOKEN or not ident.id.startswith("tg:"):
        raise HTTPException(400, "Оплата Stars работает только в Telegram")
    with SessionLocal() as db:
        if _pp(db, ident.id, pass_id):
            raise HTTPException(409, "Пропуск уже активирован")
    r = await bot.tg("createInvoiceLink", {
        "title": ps["name"], "description": ps.get("description", ps["name"])[:255],
        "payload": make_payload(pass_id, ident.id), "currency": "XTR",
        "prices": [{"label": ps["name"], "amount": int(ps["price_stars"])}],
    })
    if not r.get("ok"):
        raise HTTPException(502, "Telegram не создал счёт, попробуйте ещё раз")
    return {"link": r["result"]}


class PassIn(BaseModel):
    pass_id: str


@router.post("/api/admin/players/{player_id}/pass")
def admin_give_pass(player_id: str, body: PassIn, admin: str = Depends(require_admin)):
    from .main import run   # локальный импорт: main подключает этот роутер
    return run(player_id, lambda db, now: {"pass": activate(db, player_id, body.pass_id, now, f"admin:{admin}").pass_id},
               must_exist=True)
