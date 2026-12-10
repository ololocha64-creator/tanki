"""Заявки на призы, которые админ выдаёт вручную (сейчас — «Пас»)."""
from __future__ import annotations

import asyncio
import os
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select, update

from . import bot
from . import economy as eco
from .auth import ADMIN_IDS, Identity, current_identity, require_admin
from .catalog import CATALOG
from .db import Player, PrizeClaim, SessionLocal

router = APIRouter()
SUPPORT_URL = os.getenv("SUPPORT_URL", "")   # например https://t.me/support_username
STATUS = {"pending": "⏳ ждёт выдачи", "done": "✅ выдан", "rejected": "↩ отклонён"}


def iso(dt):
    return dt.isoformat() + "Z" if dt else None


def _asset_name(asset: str) -> str:
    if asset in CATALOG.items:
        return CATALOG.items[asset]["name"]
    return CATALOG.currencies.get(asset, {}).get("name", asset)


def claim_dict(c: PrizeClaim, p: Player | None = None) -> dict:
    amount = format(Decimal(c.amount).normalize(), "f") if c.amount is not None else None
    name = f"Вывод {amount} {_asset_name(c.item_id)}" if amount else _asset_name(c.item_id)
    d = {"id": c.id, "item_id": c.item_id, "item_name": name, "amount": amount, "status": c.status,
         "player_note": c.player_note, "admin_note": c.admin_note,
         "created_at": iso(c.created_at), "resolved_at": iso(c.resolved_at)}
    if p is not None:
        d["player"] = {"id": p.id, "nickname": p.nickname, "tg_username": p.tg_username, "first_name": p.first_name}
    return d


def _tg_chat(player_id: str) -> int | None:
    return int(player_id[3:]) if player_id.startswith("tg:") and player_id[3:].isdigit() else None


async def _notify(chat_id: int, text: str, buttons: list | None = None) -> None:
    if not bot.BOT_TOKEN:
        return
    payload = {"chat_id": chat_id, "text": text}
    if buttons:
        payload["reply_markup"] = {"inline_keyboard": buttons}
    try:
        await bot.tg("sendMessage", payload)
    except Exception as e:   # уведомление не должно ломать заявку
        print("notify failed:", e, flush=True)


def _contact_buttons(p: Player) -> list:
    if p.tg_username:
        return [[{"text": "💬 Написать игроку", "url": f"https://t.me/{p.tg_username}"}]]
    cid = _tg_chat(p.id)
    return [[{"text": "💬 Написать игроку", "url": f"tg://user?id={cid}"}]] if cid else []


class ClaimIn(BaseModel):
    item_id: str
    note: str | None = Field(default=None, max_length=200)


@router.post("/api/claims")
async def create_claim(body: ClaimIn, ident: Identity = Depends(current_identity)):
    item = CATALOG.items.get(body.item_id)
    if not item or (item.get("use") or {}).get("type") != "claim":
        raise HTTPException(400, "Этот предмет нельзя обменять через поддержку")
    note = (body.note or "").strip() or None
    now = eco.utcnow()
    try:
        with SessionLocal() as db, db.begin():
            p = eco.get_or_create_player(db, ident.id, now)
            eco.change_item(db, ident.id, body.item_id, -1, "claim", None, now)
            c = PrizeClaim(player_id=ident.id, item_id=body.item_id, status="pending", player_note=note, created_at=now)
            db.add(c)
            db.flush()
            out = claim_dict(c)
            who = f"{p.nickname or '—'}" + (f" (@{p.tg_username})" if p.tg_username else "") + f"\nID: {p.id}"
            buttons = _contact_buttons(p)
    except eco.EconomyError as e:
        raise HTTPException(e.status, e.message)
    text = (f"🎟 Заявка #{out['id']}: {out['item_name']}\n\nИгрок: {who}"
            f"\nАккаунт: {note or 'не указан — уточните у игрока'}\n\nПосле выдачи отметьте в админ-панели → Заявки.")
    for aid in ADMIN_IDS:
        cid = _tg_chat(aid)
        if cid:
            asyncio.create_task(_notify(cid, text, buttons))
    return {"claim": out, "support_url": SUPPORT_URL}


@router.get("/api/claims")
def my_claims(ident: Identity = Depends(current_identity)):
    with SessionLocal() as db:
        rows = db.execute(select(PrizeClaim).where(PrizeClaim.player_id == ident.id)
                          .order_by(PrizeClaim.id.desc()).limit(20)).scalars()
        return {"claims": [claim_dict(c) for c in rows], "support_url": SUPPORT_URL}


# ---------------- админка ----------------

@router.get("/api/admin/claims")
def admin_claims(status: str = "pending", admin: str = Depends(require_admin)):
    with SessionLocal() as db:
        q = select(PrizeClaim).order_by(PrizeClaim.id.desc()).limit(100)
        if status != "all":
            q = q.where(PrizeClaim.status == status)
        rows = list(db.execute(q).scalars())
        players = {p.id: p for p in db.execute(select(Player).where(
            Player.id.in_({c.player_id for c in rows}))).scalars()} if rows else {}
        pending = db.query(PrizeClaim).filter(PrizeClaim.status == "pending").count()
        return {"pending": pending, "claims": [claim_dict(c, players.get(c.player_id)) for c in rows]}


class ResolveIn(BaseModel):
    note: str | None = Field(default=None, max_length=200)


async def _resolve(claim_id: int, done: bool, note: str | None, admin: str) -> dict:
    now = eco.utcnow()
    with SessionLocal() as db, db.begin():
        # атомарно: обработать заявку может только один админ (второе одновременное нажатие не пройдёт)
        moved = db.execute(
            update(PrizeClaim)
            .where(PrizeClaim.id == claim_id, PrizeClaim.status == "pending")
            .values(status="done" if done else "rejected", admin_note=(note or "").strip() or None,
                    resolved_at=now, resolved_by=admin)
        ).rowcount
        c = db.get(PrizeClaim, claim_id)
        if c is None:
            raise HTTPException(404, "Заявка не найдена")
        if moved != 1:
            from .shop import admin_name
            raise HTTPException(409, f"Заявка #{claim_id} уже обработана ({admin_name(c.resolved_by or '', db)})")
        if not done:   # отклонили — возвращаем сертификат или выведенную валюту
            if c.amount is not None:
                eco.change_balance(db, c.player_id, c.item_id, Decimal(c.amount), "claim_refund", f"claim:{c.id}", now)
            else:
                eco.change_item(db, c.player_id, c.item_id, 1, "claim_refund", f"claim:{c.id}", now)
        out = claim_dict(c)
        chat = _tg_chat(c.player_id)
    if chat:
        msg = (f"✅ Заявка «{out['item_name']}» выполнена!" if done
               else f"↩ Заявка «{out['item_name']}» отклонена, " + ("валюта вернулась на баланс." if out["amount"] else "сертификат вернулся на склад."))
        if out["admin_note"]:
            msg += f"\n\nКомментарий: {out['admin_note']}"
        asyncio.create_task(_notify(chat, msg))
    return out


@router.post("/api/admin/claims/{claim_id}/done")
async def claim_done(claim_id: int, body: ResolveIn, admin: str = Depends(require_admin)):
    return {"claim": await _resolve(claim_id, True, body.note, admin)}


@router.post("/api/admin/claims/{claim_id}/reject")
async def claim_reject(claim_id: int, body: ResolveIn, admin: str = Depends(require_admin)):
    return {"claim": await _resolve(claim_id, False, body.note, admin)}


class WithdrawIn(BaseModel):
    currency: str
    amount: int = Field(gt=0)
    note: str | None = Field(default=None, max_length=200)


@router.post("/api/withdraw")
async def withdraw(body: WithdrawIn, ident: Identity = Depends(current_identity)):
    cur = CATALOG.currencies.get(body.currency)
    rule = (cur or {}).get("withdraw")
    if not rule:
        raise HTTPException(400, "Эту валюту нельзя вывести")
    if body.amount < int(rule["min"]):
        raise HTTPException(400, f"Минимум для вывода: {rule['min']} {cur['name']}")
    note = (body.note or "").strip() or None
    if not note:
        raise HTTPException(400, "Укажите ваш игровой аккаунт (ник или ID)")
    now = eco.utcnow()
    try:
        with SessionLocal() as db, db.begin():
            p = eco.get_or_create_player(db, ident.id, now)
            eco.accrue_all(db, ident.id, now)
            eco.change_balance(db, ident.id, body.currency, -Decimal(body.amount), "withdraw", None, now)
            c = PrizeClaim(player_id=ident.id, item_id=body.currency, amount=Decimal(body.amount),
                           status="pending", player_note=note, created_at=now)
            db.add(c)
            db.flush()
            out = claim_dict(c)
            who = f"{p.nickname or '—'}" + (f" (@{p.tg_username})" if p.tg_username else "") + f"\nID: {p.id}"
            buttons = _contact_buttons(p)
    except eco.EconomyError as e:
        raise HTTPException(e.status, e.message)
    text = (f"💸 Заявка #{out['id']}: {out['item_name']}\n\nИгрок: {who}\nАккаунт: {note}"
            f"\n\nПосле выдачи отметьте в админ-панели → Заявки.")
    for aid in ADMIN_IDS:
        cid = _tg_chat(aid)
        if cid:
            asyncio.create_task(_notify(cid, text, buttons))
    return {"claim": out}
