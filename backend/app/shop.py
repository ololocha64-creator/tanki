"""Покупка Лайнов за гривны: заказ в боте -> оплата на карту / в банку monobank -> админ зачисляет."""
from __future__ import annotations

import os
from html import escape as esc
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select, update

from . import bot
from . import economy as eco
from .auth import ADMIN_IDS, Identity, current_identity, require_admin
from .catalog import CATALOG
from .db import LineOrder, Player, SessionLocal

router = APIRouter()
PAYMENT_JAR_URL = os.getenv("PAYMENT_JAR_URL", "")   # ссылка на банку monobank: https://send.monobank.ua/jar/...
PAYMENT_CARD = os.getenv("PAYMENT_CARD", "")         # номер карты monobank для перевода (показывается игроку)


def payment_methods() -> list[dict]:
    """Способы оплаты из переменных окружения. Пустые — не показываются.
    Ссылка (*_URL) станет кнопкой, номер карты (*_CARD) — кнопкой «скопировать»."""
    m = [("monobank", "🐈‍⬛", PAYMENT_JAR_URL or os.getenv("PAYMENT_MONO_URL", ""), PAYMENT_CARD),
         ("Приват24", "🟩", os.getenv("PAYMENT_PRIVAT_URL", ""), os.getenv("PAYMENT_PRIVAT_CARD", "")),
         ("A-Bank", "🟥", os.getenv("PAYMENT_ABANK_URL", ""), os.getenv("PAYMENT_ABANK_CARD", ""))]
    return [{"name": n, "emoji": e, "url": u.strip(), "card": " ".join(c.split())} for n, e, u, c in m if u.strip() or c.strip()]
STATUS = {"created": "ждёт оплаты", "paid": "💰 игрок оплатил — проверьте", "done": "✅ зачислено", "rejected": "✖ отклонено"}
_awaiting_amount: set[int] = set()                     # чаты, где ждём ввод своей суммы


def cfg() -> dict:
    return CATALOG.raw.get("line_shop") or {"currency": "line", "per_uah": 2, "packages_uah": [50, 100, 250, 500],
                                            "min_uah": 10, "max_uah": 20000}


def cur_name() -> str:
    return CATALOG.currencies[cfg()["currency"]]["name"]


def admin_chats() -> list[int]:
    return [int(a[3:]) for a in ADMIN_IDS if a.startswith("tg:") and a[3:].isdigit()]


def iso(dt):
    return dt.isoformat() + "Z" if dt else None


def order_dict(o: LineOrder, p: Player | None = None) -> dict:
    d = {"id": o.id, "player_id": o.player_id, "uah": o.uah, "amount": format(Decimal(o.amount).normalize(), "f"),
         "currency": cfg()["currency"], "status": o.status, "created_at": iso(o.created_at),
         "paid_at": iso(o.paid_at), "resolved_at": iso(o.resolved_at)}
    if p is not None:
        d["player"] = {"nickname": p.nickname, "tg_username": p.tg_username, "first_name": p.first_name}
    return d


# ---------------- бот ----------------

async def send_menu(chat_id: int) -> None:
    c = cfg()
    rows = [[{"text": f"{u} грн → {u * c['per_uah']} {cur_name()}", "callback_data": f"buy:{u}"}] for u in c["packages_uah"]]
    rows.append([{"text": "✏️ Другая сумма", "callback_data": "buy:custom"}])
    await bot.tg("sendMessage", {"chat_id": chat_id, "reply_markup": {"inline_keyboard": rows},
                                 "text": f"💎 Покупка {cur_name()}\n\nКурс: 1 грн = {c['per_uah']} {cur_name()}\nВыберите пакет:"})


async def create_order(chat_id: int, user: dict, uah: int) -> None:
    c = cfg()
    if not c["min_uah"] <= uah <= c["max_uah"]:
        await bot.tg("sendMessage", {"chat_id": chat_id, "text": f"Сумма от {c['min_uah']} до {c['max_uah']} грн."})
        return
    now = eco.utcnow()
    with SessionLocal() as db, db.begin():
        p = eco.get_or_create_player(db, f"tg:{chat_id}", now)
        if user.get("username") and not p.tg_username:
            p.tg_username = user["username"]
        o = LineOrder(player_id=p.id, uah=uah, amount=Decimal(uah * c["per_uah"]), status="created", created_at=now)
        db.add(o)
        db.flush()
        oid, amount = o.id, o.amount
    methods = payment_methods()
    pay = []
    for m in methods:
        line = f"{m['emoji']} <b>{esc(m['name'])}</b>"
        if m["card"]:
            line += f": <code>{esc(m['card'])}</code>"
        if m["url"]:
            line += " (или кнопка ниже)" if m["card"] else " — кнопка ниже"
        pay.append(line)
    text = (f"🧾 Заказ №{oid}: {uah} грн → {esc(str(amount))} {esc(cur_name())}\n\n"
            f"1. Оплатите <b>{uah} грн</b> любым удобным способом:\n" +
            ("\n".join(pay) or "• Реквизиты уточните в поддержке") +
            f"\n\n2. В комментарии к платежу укажите: <b>№{oid}</b>\n"
            f"3. Нажмите «✅ Я оплатил» и пришлите сюда скриншот оплаты.\n\n"
            f"Администратор проверит платёж и зачислит {esc(cur_name())} в игру.")
    kb = []
    for m in methods:
        row = []
        if m["url"]:
            row.append({"text": f"💳 {m['name']}: оплатить", "url": m["url"]})
        if m["card"]:
            row.append({"text": f"📋 Карта {m['name']}", "copy_text": {"text": m["card"].replace(" ", "")}})
        kb.append(row)
    kb.append([{"text": "✅ Я оплатил", "callback_data": f"paid:{oid}"}, {"text": "✖ Отменить", "callback_data": f"cancel:{oid}"}])
    await bot.tg("sendMessage", {"chat_id": chat_id, "text": text, "parse_mode": "HTML",
                                 "reply_markup": {"inline_keyboard": kb}})


async def handle_text(chat_id: int, user: dict, text: str) -> bool:
    """True — сообщение обработано магазином (не отправлять в поддержку)."""
    if text in ("/buy", "/start buy", "💎 Купить Лайны"):
        _awaiting_amount.discard(chat_id)
        await send_menu(chat_id)
        return True
    if chat_id in _awaiting_amount:
        digits = text.replace(" ", "").replace("грн", "")
        if digits.isdigit():
            _awaiting_amount.discard(chat_id)
            await create_order(chat_id, user, int(digits))
            return True
        _awaiting_amount.discard(chat_id)
    return False


async def handle_callback(cq: dict) -> None:
    data = cq.get("data", "")
    chat_id = (cq.get("message") or {}).get("chat", {}).get("id") or cq["from"]["id"]
    user = cq.get("from") or {}
    note = None
    if data == "buymenu":
        await send_menu(chat_id)
    elif data == "buy:custom":
        _awaiting_amount.add(chat_id)
        await bot.tg("sendMessage", {"chat_id": chat_id, "text": f"Напишите сумму в гривнах (от {cfg()['min_uah']}), например: 300"})
    elif data.startswith("buy:") and data[4:].isdigit():
        await create_order(chat_id, user, int(data[4:]))
    elif data.startswith(("paid:", "cancel:")):
        oid = int(data.split(":")[1])
        note = await _player_action(chat_id, oid, data.startswith("paid:"))
    elif data.startswith(("credit:", "reject:")) and chat_id in admin_chats():
        oid = int(data.split(":")[1])
        try:
            o = await resolve(oid, data.startswith("credit:"), f"tg:{chat_id}")
            note = f"Заказ №{oid}: {STATUS[o['status']]}"
        except HTTPException as e:
            note = e.detail
    await bot.tg("answerCallbackQuery", {"callback_query_id": cq["id"], **({"text": note} if note else {})})


async def _player_action(chat_id: int, oid: int, paid: bool) -> str:
    now = eco.utcnow()
    with SessionLocal() as db, db.begin():
        o = db.get(LineOrder, oid)
        if o is None or o.player_id != f"tg:{chat_id}":
            return "Заказ не найден"
        if o.status not in ("created", "paid"):
            return f"Заказ уже {STATUS[o.status]}"
        if not paid:
            o.status, o.resolved_at, o.resolved_by = "rejected", now, "player"
            return "Заказ отменён"
        if o.status == "paid":
            return "Уже отмечено, ждите зачисления"
        o.status, o.paid_at = "paid", now
        p = db.get(Player, o.player_id)
        info = order_dict(o, p)
    who = (info["player"]["nickname"] or "без ника") + (f" (@{info['player']['tg_username']})" if info["player"]["tg_username"] else "")
    for a in admin_chats():
        await bot.tg("sendMessage", {"chat_id": a, "text":
            f"💰 Заказ №{oid}: {info['uah']} грн → {info['amount']} {cur_name()}\nИгрок: {who} · {info['player_id']}\n\n"
            f"Проверьте поступление с комментарием №{oid} и зачислите.",
            "reply_markup": {"inline_keyboard": [[{"text": f"✅ Зачислить {info['amount']} {cur_name()}", "callback_data": f"credit:{oid}"},
                                                  {"text": "✖ Отклонить", "callback_data": f"reject:{oid}"}]]}})
    await bot.tg("sendMessage", {"chat_id": chat_id, "text":
        f"Спасибо! Заказ №{oid} передан администратору.\nПришлите сюда скриншот оплаты — после проверки {cur_name()} придут в игру."})
    return "Отмечено как оплачено"


def admin_name(admin: str, db=None) -> str:
    """Как показать админа другим админам: ник в игре или id."""
    if not admin or admin in ("token", "player"):
        return {"token": "через API", "player": "игрок"}.get(admin, "—")
    pid = admin.split("admin:")[-1]
    if db is None:
        with SessionLocal() as s2:
            p = s2.get(Player, pid)
    else:
        p = db.get(Player, pid)
    return (p.nickname or (f"@{p.tg_username}" if p.tg_username else pid)) if p else pid


async def resolve(oid: int, credit: bool, admin: str) -> dict:
    now = eco.utcnow()
    new_status = "done" if credit else "rejected"
    with SessionLocal() as db, db.begin():
        # Атомарный переход: из «ждёт/оплачено» в итоговый статус может перевести только один запрос.
        # UPDATE блокирует строку; второй одновременный запрос дождётся и уже не пройдёт по условию WHERE.
        moved = db.execute(
            update(LineOrder)
            .where(LineOrder.id == oid, LineOrder.status.in_(["created", "paid"]))
            .values(status=new_status, resolved_at=now, resolved_by=admin)
        ).rowcount
        o = db.get(LineOrder, oid)
        if o is None:
            raise HTTPException(404, "Заказ не найден")
        if moved != 1:
            who = admin_name(o.resolved_by, db) if o.resolved_by else "—"
            raise HTTPException(409, f"Заказ №{oid} уже {STATUS[o.status]} ({who})")
        eco.get_or_create_player(db, o.player_id, now)
        if credit:
            eco.change_balance(db, o.player_id, cfg()["currency"], Decimal(o.amount), "purchase", f"order:{oid}", now)
        out = order_dict(o)
        who_did = admin_name(admin, db)
    chat = int(out["player_id"][3:]) if out["player_id"].startswith("tg:") else None
    if chat and bot.BOT_TOKEN:
        msg = (f"✅ Зачислено {out['amount']} {cur_name()} по заказу №{oid}. Спасибо за покупку!" if credit
               else f"✖ Заказ №{oid} отклонён. Если это ошибка — напишите в поддержку.")
        kb = {"inline_keyboard": [[{"text": "🎮 Играть", "web_app": {"url": bot.PUBLIC_URL}}]]} if (credit and bot.PUBLIC_URL) else None
        await bot.tg("sendMessage", {"chat_id": chat, "text": msg, **({"reply_markup": kb} if kb else {})})
    # сообщаем всем админам, кто обработал заказ — чтобы второй не делал то же самое
    if bot.BOT_TOKEN:
        note = (f"{'✅ Зачислен' if credit else '✖ Отклонён'} заказ №{oid}: {out['uah']} грн → {out['amount']} {cur_name()}"
                f"\nОбработал: {who_did}")
        for a in admin_chats():
            await bot.tg("sendMessage", {"chat_id": a, "text": note})
    return out


@router.post("/api/shop/menu")
async def menu_from_game(ident: Identity = Depends(current_identity)):
    """Кнопка в игре: бот присылает меню покупки в личный чат игрока."""
    if not bot.BOT_TOKEN or not ident.id.startswith("tg:"):
        raise HTTPException(400, "Покупка доступна в Telegram")
    await send_menu(int(ident.id[3:]))
    return {"ok": True, "bot_url": f"https://t.me/{bot.BOT_USERNAME}" if bot.BOT_USERNAME else ""}


# ---------------- админка ----------------

@router.get("/api/admin/orders")
def admin_orders(status: str = "open", admin: str = Depends(require_admin)):
    with SessionLocal() as db:
        q = select(LineOrder).order_by(LineOrder.id.desc()).limit(100)
        if status == "open":
            q = q.where(LineOrder.status.in_(["created", "paid"]))
        elif status != "all":
            q = q.where(LineOrder.status == status)
        rows = list(db.execute(q).scalars())
        rows.sort(key=lambda o: (o.status != "paid", -o.id))      # оплаченные — первыми
        players = {p.id: p for p in db.execute(select(Player).where(
            Player.id.in_({o.player_id for o in rows}))).scalars()} if rows else {}
        paid = db.query(LineOrder).filter(LineOrder.status == "paid").count()
        return {"paid": paid, "orders": [order_dict(o, players.get(o.player_id)) for o in rows]}


@router.post("/api/admin/orders/{oid}/credit")
async def admin_credit(oid: int, admin: str = Depends(require_admin)):
    return {"order": await resolve(oid, True, admin)}


@router.post("/api/admin/orders/{oid}/reject")
async def admin_reject(oid: int, admin: str = Depends(require_admin)):
    return {"order": await resolve(oid, False, admin)}
