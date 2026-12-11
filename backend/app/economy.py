"""Вся экономика игры. Выполняется только на сервере, время — только серверное (UTC)."""
from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone
from decimal import ROUND_DOWN, Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from .catalog import CATALOG, Catalog
from .db import Balance, ClickerState, TreeSlot, InventoryItem, Player, PlayerCounter, PlayerTank, Transaction, UpgradeLog

SECONDS_PER_DAY = Decimal(86400)
Q = Decimal("0.00000001")


class EconomyError(Exception):
    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def utcnow() -> datetime:
    # naive UTC: одинаково хранится в SQLite и PostgreSQL
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ---------- игрок и блокировка ----------

def get_or_create_player(db: Session, player_id: str, now: datetime, cat: Catalog = CATALOG) -> Player:
    """Возвращает игрока, заблокировав его строку до конца транзакции.
    Блокировка исключает двойное начисление/списание при параллельных запросах."""
    player = db.execute(
        select(Player).where(Player.id == player_id).with_for_update()
    ).scalar_one_or_none()
    if player:
        return player

    player = Player(id=player_id, created_at=now)
    db.add(player)
    db.flush()  # сначала игрок, потом его счета и танки (внешние ключи в PostgreSQL)
    for cid in cat.currencies:
        db.add(Balance(player_id=player_id, currency=cid, amount=Decimal(0)))
    for tid in cat.starter.get("tanks", []):
        db.add(PlayerTank(player_id=player_id, tank_id=tid, level=1,
                          acquired_at=now, last_accrual_at=now, total_earned=Decimal(0),
                          accrual_remainder=Decimal(0)))
    db.flush()
    for cid, amount in cat.starter.get("currencies", {}).items():
        change_balance(db, player_id, cid, Decimal(amount), "grant", "starter", now)
    for iid, qty in cat.starter.get("items", {}).items():
        change_item(db, player_id, iid, int(qty), "grant", "starter", now)
    return player


# ---------- валюты и предметы ----------

def _balance_row(db: Session, player_id: str, currency: str) -> Balance:
    row = db.execute(select(Balance).where(
        Balance.player_id == player_id, Balance.currency == currency)).scalar_one_or_none()
    if row is None:  # валюту добавили в каталог позже — заводим счёт на лету
        row = Balance(player_id=player_id, currency=currency, amount=Decimal(0))
        db.add(row)
        db.flush()
    return row


def change_balance(db: Session, player_id: str, currency: str, delta: Decimal,
                   kind: str, ref: str | None, now: datetime, cat: Catalog = CATALOG) -> Decimal:
    if currency not in cat.currencies:
        raise EconomyError("unknown_currency", f"Неизвестная валюта: {currency}")
    row = _balance_row(db, player_id, currency)
    new_amount = Decimal(row.amount) + delta
    if new_amount < 0:
        need = format((-delta).normalize(), "f")
        raise EconomyError("insufficient_funds",
                           f"Недостаточно {cat.currencies[currency]['name']}: нужно {need}", 409)
    row.amount = new_amount
    db.add(Transaction(player_id=player_id, kind=kind, asset=currency,
                       delta=delta, ref=ref, created_at=now))
    if delta > 0:
        from .progression import on_balance_change   # опыт за получение монет — в той же транзакции
        on_balance_change(db, player_id, currency, delta, kind, now, cat)
    return new_amount


def change_item(db: Session, player_id: str, item_id: str, delta: int,
                kind: str, ref: str | None, now: datetime, cat: Catalog = CATALOG) -> int:
    if item_id not in cat.items:
        raise EconomyError("unknown_item", f"Неизвестный предмет: {item_id}")
    row = db.execute(select(InventoryItem).where(
        InventoryItem.player_id == player_id, InventoryItem.item_id == item_id)).scalar_one_or_none()
    if row is None:
        row = InventoryItem(player_id=player_id, item_id=item_id, quantity=0)
        db.add(row)
    if row.quantity + delta < 0:
        raise EconomyError("not_enough_items", "Недостаточно предметов на складе", 409)
    row.quantity += delta
    db.add(Transaction(player_id=player_id, kind=kind, asset=item_id,
                       delta=Decimal(delta), ref=ref, created_at=now))
    return row.quantity


# ---------- доход танков ----------

def income_per_day(pt: PlayerTank, cat: Catalog = CATALOG) -> Decimal:
    return cat.tanks[pt.tank_id].levels[pt.level].income_per_day


def accrue_tank(db: Session, pt: PlayerTank, now: datetime, cat: Catalog = CATALOG) -> Decimal:
    """Начисляет доход за время с last_accrual_at до now и сдвигает отметку.
    Каждый промежуток времени оплачивается ровно один раз."""
    if now <= pt.last_accrual_at:  # защита от скачков серверных часов назад
        return Decimal(0)
    micros = (now - pt.last_accrual_at) // timedelta(microseconds=1)
    exact = (income_per_day(pt, cat) * Decimal(micros) / (SECONDS_PER_DAY * 1_000_000)
             + Decimal(pt.accrual_remainder or 0))
    amount = exact.quantize(Q, rounding=ROUND_DOWN)
    pt.accrual_remainder = (exact - amount).quantize(Decimal("1E-18"), rounding=ROUND_DOWN)
    pt.last_accrual_at = now
    if amount > 0:
        pt.total_earned = Decimal(pt.total_earned or 0) + amount
        change_balance(db, pt.player_id, cat.tanks[pt.tank_id].income_currency,
                       amount, "accrual", f"tank:{pt.id}", now, cat)
    return amount


def accrue_all(db: Session, player_id: str, now: datetime, cat: Catalog = CATALOG) -> Decimal:
    total = Decimal(0)
    for pt in db.execute(select(PlayerTank).where(PlayerTank.player_id == player_id)).scalars():
        total += accrue_tank(db, pt, now, cat)
    return total


# ---------- улучшение ----------

def upgrade_tank(db: Session, player_id: str, player_tank_id: int, now: datetime,
                 cat: Catalog = CATALOG) -> PlayerTank:
    pt = db.get(PlayerTank, player_tank_id)
    if pt is None or pt.player_id != player_id:
        raise EconomyError("tank_not_found", "Танк не найден", 404)
    tdef = cat.tanks[pt.tank_id]
    if pt.level >= tdef.max_level:
        raise EconomyError("max_level", "Достигнут максимальный уровень", 409)

    # Доход до улучшения начисляется по старой ставке
    accrue_tank(db, pt, now, cat)

    nxt = tdef.levels[pt.level + 1]
    change_balance(db, player_id, nxt.cost_currency, -nxt.cost_amount,
                   "upgrade", f"tank:{pt.id}:{pt.level}->{nxt.level}", now, cat)
    db.add(UpgradeLog(player_id=player_id, player_tank_id=pt.id, tank_id=pt.tank_id,
                      from_level=pt.level, to_level=nxt.level,
                      cost_currency=nxt.cost_currency, cost_amount=nxt.cost_amount, created_at=now))
    pt.level = nxt.level
    return pt


# ---------- использование предметов ----------

def buy_item(db: Session, player_id: str, item_id: str, qty: int, now: datetime, cat: Catalog = CATALOG) -> dict:
    item = cat.items.get(item_id)
    if item is None:
        raise EconomyError("unknown_item", "Неизвестный предмет", 404)
    price = item.get("price")
    if not price:
        raise EconomyError("not_for_sale", "Этот предмет не продаётся", 409)
    if not 1 <= qty <= 100:
        raise EconomyError("bad_qty", "Можно купить от 1 до 100 штук за раз")
    total = Decimal(price["amount"]) * qty
    change_balance(db, player_id, price["currency"], -total, "buy", f"{item_id}x{qty}", now, cat)
    change_item(db, player_id, item_id, qty, "buy", f"{item_id}x{qty}", now, cat)
    return {"bought": item_id, "qty": qty, "cost_currency": price["currency"],
            "cost_amount": format(total.normalize(), "f")}


def use_item(db: Session, player_id: str, item_id: str, now: datetime, cat: Catalog = CATALOG) -> dict:
    item = cat.items.get(item_id)
    if item is None:
        raise EconomyError("unknown_item", "Неизвестный предмет", 404)
    use = item.get("use")
    if not use:
        # ТЗ: не придумывать награды и шансы без согласования с заказчиком
        raise EconomyError("use_not_configured",
                           "Механика использования этого предмета ещё не утверждена", 409)
    if use.get("type") == "craft":
        cost, result, rq = int(use["cost"]), use["result"], int(use.get("result_qty", 1))
        have = _item_qty(db, player_id, item_id)
        if have < cost:
            raise EconomyError("not_enough_items",
                               f"Нужно {cost} шт., на складе {have}", 409)
        ref = f"craft:{item_id}x{cost}->{result}x{rq}"
        change_item(db, player_id, item_id, -cost, "craft", ref, now, cat)
        change_item(db, player_id, result, rq, "craft", ref, now, cat)
        return {"crafted": result, "qty": rq, "spent": cost, "name": cat.items[result]["name"]}
    if use.get("type") == "open":
        return open_container(db, player_id, item_id, now, cat)
    if use.get("type") == "claim":
        raise EconomyError("use_claim", "Этот приз выдаётся через заявку в поддержку", 409)
    raise EconomyError("use_not_implemented", "Тип использования не поддерживается", 501)


def roll_drop(drops: list[dict], rng=secrets.randbelow) -> int:
    """Индекс выпавшей награды. Шансы в процентах (допускаются дроби до 0.01%)."""
    weights = [int(Decimal(str(d["chance"])) * 100) for d in drops]
    x = rng(sum(weights))
    for i, w in enumerate(weights):
        if x < w:
            return i
        x -= w
    return len(weights) - 1


def open_container(db: Session, player_id: str, item_id: str, now: datetime,
                   cat: Catalog = CATALOG, rng=secrets.randbelow) -> dict:
    drops = cat.items[item_id]["use"]["drops"]
    if _item_qty(db, player_id, item_id) < 1:
        raise EconomyError("not_enough_items", "Нет контейнера на складе", 409)
    if all("tank" in d for d in drops) and all(_has_tank(db, player_id, d["tank"]) for d in drops):
        raise EconomyError("tank_owned", "Этот танк уже стоит в вашем ангаре", 409)
    idx = roll_drop(drops, rng)
    d = drops[idx]
    ref = f"open:{item_id}#{idx}"
    change_item(db, player_id, item_id, -1, "open", ref, now, cat)
    if "tank" in d:
        tdef = cat.tanks[d["tank"]]
        db.add(PlayerTank(player_id=player_id, tank_id=d["tank"], level=1, acquired_at=now, last_accrual_at=now,
                          total_earned=Decimal(0), accrual_remainder=Decimal(0)))
        db.add(Transaction(player_id=player_id, kind="open", asset=d["tank"], delta=Decimal(1), ref=ref, created_at=now))
        db.flush()
        reward = {"kind": "tank", "id": d["tank"], "amount": "1", "name": tdef.name, "image": tdef.image}
    elif "item" in d:
        qty = int(d.get("qty", 1))
        change_item(db, player_id, d["item"], qty, "open", ref, now, cat)
        reward = {"kind": "item", "id": d["item"], "amount": str(qty), "name": cat.items[d["item"]]["name"],
                  "image": cat.items[d["item"]].get("image")}
    else:
        amount = Decimal(d["amount"]) if "amount" in d else Decimal(int(d["min"]) + rng(int(d["max"]) - int(d["min"]) + 1))
        change_balance(db, player_id, d["currency"], amount, "open", ref, now, cat)
        c = cat.currencies[d["currency"]]
        reward = {"kind": "currency", "id": d["currency"], "amount": format(amount.normalize(), "f"),
                  "name": c["name"], "image": c.get("image")}
    bonus = _advance_milestones(db, player_id, item_id, now, cat)
    return {"opened": item_id, "drop_index": idx, "reward": reward, "bonus": bonus,
            "left": _item_qty(db, player_id, item_id)}


def _counter(db: Session, player_id: str, key: str) -> PlayerCounter:
    c = db.execute(select(PlayerCounter).where(PlayerCounter.player_id == player_id,
                                               PlayerCounter.key == key)).scalar_one_or_none()
    if c is None:
        c = PlayerCounter(player_id=player_id, key=key, value=0, total=0)
        db.add(c)
        db.flush()
    return c


def _advance_milestones(db: Session, player_id: str, opened_item: str, now: datetime, cat: Catalog = CATALOG) -> list[dict]:
    """Шкалы: каждое открытие нужного контейнера +1; на `every` — автоматическая награда."""
    out = []
    for m in cat.milestones:
        if m["counts_opened"] != opened_item:
            continue
        c = _counter(db, player_id, m["id"])
        c.value += 1
        c.total += 1
        if c.value >= int(m["every"]):
            c.value -= int(m["every"])
            r = m["reward"]
            change_item(db, player_id, r["item"], int(r.get("qty", 1)), "milestone", f"milestone:{m['id']}", now, cat)
            out.append({"milestone": m["id"], "item": r["item"], "qty": int(r.get("qty", 1)),
                        "name": cat.items[r["item"]]["name"]})
    return out


def milestones_status(db: Session, player_id: str, cat: Catalog = CATALOG) -> list[dict]:
    res = []
    for m in cat.milestones:
        c = db.execute(select(PlayerCounter).where(PlayerCounter.player_id == player_id,
                                                   PlayerCounter.key == m["id"])).scalar_one_or_none()
        res.append({"id": m["id"], "value": c.value if c else 0, "every": int(m["every"]), "total": c.total if c else 0})
    return res


def _has_tank(db: Session, player_id: str, tank_id: str) -> bool:
    return db.execute(select(PlayerTank.id).where(PlayerTank.player_id == player_id,
                                                  PlayerTank.tank_id == tank_id)).first() is not None


def _item_qty(db: Session, player_id: str, item_id: str) -> int:
    row = db.execute(select(InventoryItem).where(
        InventoryItem.player_id == player_id, InventoryItem.item_id == item_id)).scalar_one_or_none()
    return row.quantity if row else 0


def exchange(db: Session, player_id: str, src: str, dst: str, amount: int, now: datetime,
             cat: Catalog = CATALOG) -> dict:
    rule = cat.exchange.get((src, dst))
    if rule is None:
        raise EconomyError("no_exchange", "Такой обмен недоступен", 404)
    give, get, mn = int(rule["give"]), int(rule["get"]), int(rule.get("min", rule["give"]))
    if amount < mn:
        raise EconomyError("bad_amount", f"Минимум {mn} {cat.currencies[src]['name']}")
    if amount % give:
        raise EconomyError("bad_amount", f"Сумма должна быть кратна {give}")
    received = Decimal(amount // give * get)
    ref = f"exchange:{src}->{dst}"
    change_balance(db, player_id, src, -Decimal(amount), "exchange", ref, now, cat)
    change_balance(db, player_id, dst, received, "exchange", ref, now, cat)
    return {"exchanged": src, "amount": str(amount), "to": dst, "received": format(received, "f")}



def clicker_taps(db: Session, player_id: str, taps: int, now: datetime, cat: Catalog = CATALOG) -> dict:
    """Нажатия по снежному шару. Сервер засчитывает не больше max_taps_per_sec в секунду."""
    cfg = cat.raw.get("clicker")
    if not cfg:
        raise EconomyError("no_clicker", "Кликер выключен", 404)
    rate = Decimal(str(cfg.get("max_taps_per_sec", 8)))
    cap = rate * Decimal(str(cfg.get("burst_seconds", 5)))
    st = db.get(ClickerState, player_id)
    if st is None:
        st = ClickerState(player_id=player_id, last_at=now, allowance=cap, total=0)
        db.add(st)
    elapsed = Decimal(max(0.0, (now - st.last_at).total_seconds()))
    allowance = min(cap, Decimal(st.allowance or 0) + elapsed * rate)
    taps = max(0, min(int(taps), 500))
    accepted = min(taps, int(allowance))
    st.allowance = allowance - accepted
    st.last_at = now
    st.total = (st.total or 0) + accepted
    gained = Decimal(cfg["per_tap"]) * accepted
    if gained > 0:
        change_balance(db, player_id, cfg["currency"], gained, "clicker", None, now, cat)
    return {"accepted": accepted, "sent": taps, "gained": format(gained.normalize(), "f") if gained else "0",
            "total_taps": st.total}


def use_many(db: Session, player_id: str, item_id: str, count: int, now: datetime, cat: Catalog = CATALOG) -> dict:
    """«Использовать все» для сертификатов и «Открыть ×5» для контейнеров — одной транзакцией."""
    item = cat.items.get(item_id)
    if item is None or not item.get("use"):
        raise EconomyError("use_not_configured", "Этот предмет нельзя использовать", 409)
    kind = item["use"]["type"]
    if kind == "craft":
        possible = _item_qty(db, player_id, item_id) // int(item["use"]["cost"])
        count = possible if count <= 0 else min(count, possible)
        if count < 1:
            raise EconomyError("not_enough_items", f"Нужно {item['use']['cost']} шт.", 409)
        res = [use_item(db, player_id, item_id, now, cat) for _ in range(count)]
        return {"crafted": item["use"]["result"], "qty": sum(r["qty"] for r in res), "spent": sum(r["spent"] for r in res),
                "name": cat.items[item["use"]["result"]]["name"], "times": count}
    if kind == "open":
        if any("tank" in d for d in item["use"]["drops"]):
            raise EconomyError("one_by_one", "Этот контейнер открывается по одному", 409)
        if not 1 <= count <= 10:
            raise EconomyError("bad_count", "Можно открыть от 1 до 10 за раз", 400)
        if _item_qty(db, player_id, item_id) < count:
            raise EconomyError("not_enough_items", f"Нужно {count} контейнеров на складе", 409)
        res = [open_container(db, player_id, item_id, now, cat) for _ in range(count)]
        return {"opened": item_id, "results": [{"drop_index": r["drop_index"], "reward": r["reward"]} for r in res],
                "bonus": [b for r in res for b in r["bonus"]], "left": _item_qty(db, player_id, item_id)}
    raise EconomyError("use_not_implemented", "Тип использования не поддерживается", 501)


def purchase_stats(db: Session, since: datetime | None, cat: Catalog = CATALOG) -> dict:
    """Что куплено за валюту (по журналу операций kind=buy)."""
    q = select(Transaction).where(Transaction.kind == "buy")
    if since is not None:
        q = q.where(Transaction.created_at >= since)
    items: dict[str, dict] = {}
    spent_by_ref: dict[tuple, Decimal] = {}
    for t in db.execute(q).scalars():
        if t.asset in cat.items:
            row = items.setdefault(t.asset, {"item_id": t.asset, "name": cat.items[t.asset]["name"],
                                             "category": cat.items[t.asset]["category"], "image": cat.items[t.asset].get("image"),
                                             "qty": 0, "purchases": 0, "buyers": set(), "spent": Decimal(0),
                                             "currency": (cat.items[t.asset].get("price") or {}).get("currency", "line")})  # снятые с продажи — продавались за Лайны
            row["qty"] += int(t.delta); row["purchases"] += 1; row["buyers"].add(t.player_id)
        else:
            key = (t.player_id, t.ref, t.created_at)
            spent_by_ref[key] = spent_by_ref.get(key, Decimal(0)) - Decimal(t.delta)
    for (pid, ref, _), amt in spent_by_ref.items():
        iid = (ref or "").rsplit("x", 1)[0]
        if iid in items:
            items[iid]["spent"] += amt
    out = []
    for r in sorted(items.values(), key=lambda r: (r["category"] != "containers", -r["qty"])):
        r["buyers"] = len(r["buyers"]); r["spent"] = format(r["spent"].normalize(), "f") if r["spent"] else "0"
        out.append(r)
    return {"items": out}



def spin_wheel(db: Session, player_id: str, now: datetime, cat: Catalog = CATALOG, rng=secrets.randbelow) -> dict:
    w = cat.wheel
    if not w:
        raise EconomyError("no_wheel", "Рулетка выключена", 404)
    cost = w["cost"]
    change_balance(db, player_id, cost["currency"], -Decimal(cost["amount"]), "wheel", f"wheel:{w['id']}", now, cat)
    idx = roll_drop(w["segments"], rng)
    seg = w["segments"][idx]
    change_item(db, player_id, seg["item"], int(seg.get("qty", 1)), "wheel", f"wheel:{w['id']}#{idx}", now, cat)
    return {"segment": idx, "item": seg["item"], "name": cat.items[seg["item"]]["name"], "qty": int(seg.get("qty", 1))}


def tree_state(db: Session, player_id: str) -> list:
    rows = {t.slot: t.item_id for t in db.execute(select(TreeSlot).where(TreeSlot.player_id == player_id)).scalars()}
    n = len((CATALOG.tree or {}).get("slots", []))
    return [rows.get(i) for i in range(n)]


def tree_place(db: Session, player_id: str, slot: int, item_id: str | None, now: datetime, cat: Catalog = CATALOG) -> dict:
    """Повесить игрушку (со склада на ёлку) или снять (item_id=None, обратно на склад). Замена — снять + повесить."""
    tree = cat.tree or {}
    if not 0 <= slot < len(tree.get("slots", [])):
        raise EconomyError("bad_slot", "Нет такого места на ёлке", 400)
    cur = db.execute(select(TreeSlot).where(TreeSlot.player_id == player_id, TreeSlot.slot == slot)).scalar_one_or_none()
    if item_id is not None:
        it = cat.items.get(item_id)
        if it is None or it["category"] != tree.get("category"):
            raise EconomyError("not_ornament", "Это не ёлочная игрушка", 400)
        change_item(db, player_id, item_id, -1, "tree", f"tree:{slot}", now, cat)   # нет на складе — ошибка
    if cur is not None:
        change_item(db, player_id, cur.item_id, 1, "tree", f"tree:{slot}", now, cat)
        db.delete(cur)
        db.flush()
    if item_id is not None:
        db.add(TreeSlot(player_id=player_id, slot=slot, item_id=item_id))
    return {"slot": slot, "item": item_id}
