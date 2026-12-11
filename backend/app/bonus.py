"""Бонус-коды: админ создаёт код с наградой и числом активаций, игроки вводят его в личном кабинете.

Защита от злоупотреблений:
- один игрок — один раз на код (уникальный индекс code_id + player_id в БД);
- счётчик активаций увеличивается атомарно: UPDATE ... WHERE used < max_activations —
  за последнюю активацию из двух одновременных запросов награду получит только один;
- награда выдаётся в той же транзакции, что и запись активации: повторное нажатие / обновление
  страницы не начислит её второй раз;
- ограничение частоты неверных попыток (подбор кодов).
"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from .auth import Identity, current_identity, require_admin
from .catalog import CATALOG
from .db import BonusActivation, BonusCode, Player, SessionLocal
from .economy import EconomyError, utcnow

router = APIRouter()
CODE_RE = re.compile(r"^[0-9A-Za-zА-Яа-яЁёІіЇїЄєҐґ_\-]{3,32}$")
MAX_REWARDS = 10
MSG = {
    "ok": "Поздравляем! Бонус-код успешно активирован. Награда начислена!",
    "not_found": "Такого бонус-кода не существует",
    "exhausted": "Срок действия бонус-кода истёк или все активации использованы",
    "already": "Вы уже активировали этот бонус-код",
    "disabled": "Данный бонус-код временно отключён",
}
# подбор кодов: не больше 8 неверных попыток за 10 минут на игрока
_fails: dict[str, list[float]] = {}
FAIL_LIMIT, FAIL_WINDOW = 8, 600


def key_of(code: str) -> str:
    return "".join((code or "").split()).upper()


def validate_rewards(rewards: list[dict]) -> list[dict]:
    if not rewards:
        raise EconomyError("bad_rewards", "Добавьте хотя бы одну награду")
    if len(rewards) > MAX_REWARDS:
        raise EconomyError("bad_rewards", f"Не больше {MAX_REWARDS} наград в одном коде")
    out = []
    for r in rewards:
        try:
            if r.get("currency"):
                if r["currency"] not in CATALOG.currencies:
                    raise EconomyError("bad_rewards", "Неизвестная валюта")
                amt = Decimal(str(r.get("amount", "")).replace(",", "."))
                if amt <= 0 or amt > Decimal("1000000000"):
                    raise ValueError
                out.append({"currency": r["currency"], "amount": format(amt.normalize(), "f")})
            elif r.get("item"):
                if r["item"] not in CATALOG.items:
                    raise EconomyError("bad_rewards", "Неизвестный предмет")
                qty = int(r.get("qty", 1))
                if not 1 <= qty <= 100000:
                    raise ValueError
                out.append({"item": r["item"], "qty": qty})
            elif r.get("xp") is not None:
                xp = Decimal(str(r["xp"]).replace(",", "."))
                if xp <= 0 or xp > Decimal("100000000"):
                    raise ValueError
                out.append({"xp": format(xp.normalize(), "f")})
            else:
                raise ValueError
        except (ValueError, TypeError, InvalidOperation):
            raise EconomyError("bad_rewards", "Укажите количество для каждой награды (больше 0)")
    return out


def status_of(bc: BonusCode, now: datetime) -> str:
    if not bc.active:
        return "disabled"
    if bc.used >= bc.max_activations or (bc.expires_at and bc.expires_at <= now):
        return "exhausted"
    return "active"


# ---------------- игрок ----------------

def activate(db: Session, player_id: str, code: str, now: datetime) -> dict:
    """Вызывается внутри run(): строка игрока уже заблокирована (его запросы идут по одному)."""
    from . import progression
    from . import economy as eco
    key = key_of(code)
    fails = [t for t in _fails.get(player_id, []) if time.monotonic() - t < FAIL_WINDOW]
    _fails[player_id] = fails
    if len(fails) >= FAIL_LIMIT:
        raise EconomyError("too_many_attempts", "Слишком много неверных попыток. Попробуйте через 10 минут", 429)

    def fail(code_: str, status: int = 409):
        if code_ == "not_found":
            _fails[player_id].append(time.monotonic())
        raise EconomyError(f"bonus_{code_}", MSG[code_], status)

    if not key:
        raise EconomyError("bonus_empty", "Введите бонус-код")
    bc = db.execute(select(BonusCode).where(BonusCode.code_key == key)).scalar_one_or_none()
    if bc is None:
        fail("not_found", 404)
    if not bc.active:
        fail("disabled")
    if db.execute(select(BonusActivation.id).where(BonusActivation.code_id == bc.id,
                                                   BonusActivation.player_id == player_id)).first():
        fail("already")
    if bc.expires_at and bc.expires_at <= now:
        fail("exhausted")
    # атомарно занимаем одну активацию; если их не осталось (или код только что отключили) — 0 строк
    res = db.execute(update(BonusCode)
                     .where(BonusCode.id == bc.id, BonusCode.active.is_(True),
                            BonusCode.used < BonusCode.max_activations)
                     .values(used=BonusCode.used + 1)
                     .execution_options(synchronize_session=False))
    if res.rowcount != 1:
        fail("exhausted")
    rewards = json.loads(bc.rewards)
    db.add(BonusActivation(code_id=bc.id, code=bc.code, player_id=player_id,
                           rewards=bc.rewards, created_at=now))
    db.flush()   # уникальный индекс: второй раз тот же игрок не пройдёт даже при сбое блокировки
    ref = f"bonus:{bc.id}"
    for r in rewards:
        if "currency" in r:
            eco.change_balance(db, player_id, r["currency"], Decimal(r["amount"]), "bonus", ref, now)
        elif "item" in r:
            eco.change_item(db, player_id, r["item"], int(r["qty"]), "bonus", ref, now)
        elif "xp" in r:
            progression.add_xp_raw(db, player_id, Decimal(r["xp"]), now)
    return {"bonus": {"code": bc.code, "rewards": rewards, "message": MSG["ok"]}}


class ActivateIn(BaseModel):
    code: str


@router.post("/api/bonus/activate")
def api_activate(body: ActivateIn, ident: Identity = Depends(current_identity)):
    from .main import run
    return run(ident.id, lambda db, now: activate(db, ident.id, body.code, now), ident=ident)


# ---------------- админ ----------------

def code_dict(bc: BonusCode, now: datetime) -> dict:
    return {"id": bc.id, "code": bc.code, "rewards": json.loads(bc.rewards), "max": bc.max_activations,
            "used": bc.used, "left": max(0, bc.max_activations - bc.used), "active": bc.active,
            "status": status_of(bc, now), "expires_at": bc.expires_at.isoformat() + "Z" if bc.expires_at else None,
            "created_at": bc.created_at.isoformat() + "Z"}


def list_codes(db: Session) -> dict:
    now = utcnow()
    codes = db.execute(select(BonusCode).order_by(BonusCode.id.desc())).scalars()
    return {"codes": [code_dict(c, now) for c in codes]}


def _parse_expires(v: str | None) -> datetime | None:
    """Дата окончания: ISO-строка (клиент присылает UTC с Z). Хранится naive UTC."""
    if not v:
        return None
    try:
        d = datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        raise EconomyError("bad_date", "Неверная дата окончания")
    return d.astimezone(timezone.utc).replace(tzinfo=None) if d.tzinfo else d


def _check_code(db: Session, code: str, exclude_id: int | None = None) -> tuple[str, str]:
    code = "".join((code or "").split())
    if not CODE_RE.match(code):
        raise EconomyError("bad_code", "Код: 3–32 символа — буквы, цифры, _ и -")
    key = key_of(code)
    q = select(BonusCode.id).where(BonusCode.code_key == key)
    if exclude_id:
        q = q.where(BonusCode.id != exclude_id)
    if db.execute(q).first():
        raise EconomyError("code_taken", "Такой бонус-код уже есть", 409)
    return code, key


class CodeIn(BaseModel):
    code: str
    max_activations: int
    rewards: list[dict]
    expires_at: str | None = None


class CodeEdit(BaseModel):
    code: str | None = None
    rewards: list[dict] | None = None
    remaining: int | None = None        # сколько активаций ещё можно (используется: used + remaining)
    active: bool | None = None
    expires_at: str | None = None
    clear_expires: bool = False


def _admin_tx(fn):
    with SessionLocal() as db:
        with db.begin():
            fn(db)
        return list_codes(db)


@router.get("/api/admin/bonus")
def admin_list(admin: str = Depends(require_admin)):
    with SessionLocal() as db:
        return list_codes(db)


@router.post("/api/admin/bonus")
def admin_create(body: CodeIn, admin: str = Depends(require_admin)):
    def act(db):
        code, key = _check_code(db, body.code)
        if not 1 <= body.max_activations <= 1_000_000:
            raise EconomyError("bad_max", "Количество активаций: от 1")
        rewards = validate_rewards(body.rewards)
        db.add(BonusCode(code=code, code_key=key, rewards=json.dumps(rewards, ensure_ascii=False),
                         max_activations=body.max_activations, used=0, active=True,
                         expires_at=_parse_expires(body.expires_at), created_by=admin, created_at=utcnow()))
    return _admin_tx(act)


@router.put("/api/admin/bonus/{cid}")
def admin_edit(cid: int, body: CodeEdit, admin: str = Depends(require_admin)):
    def act(db):
        bc = db.execute(select(BonusCode).where(BonusCode.id == cid).with_for_update()).scalar_one_or_none()
        if bc is None:
            raise EconomyError("not_found", "Код не найден", 404)
        if body.code is not None and key_of(body.code) != bc.code_key:
            bc.code, bc.code_key = _check_code(db, body.code, cid)
        elif body.code is not None:
            bc.code = "".join(body.code.split())   # смена только регистра
        if body.rewards is not None:
            bc.rewards = json.dumps(validate_rewards(body.rewards), ensure_ascii=False)
        if body.remaining is not None:
            if not 0 <= body.remaining <= 1_000_000:
                raise EconomyError("bad_max", "Осталось активаций: от 0")
            bc.max_activations = bc.used + body.remaining   # строка заблокирована — used не изменится
        if body.active is not None:
            bc.active = body.active
        if body.clear_expires:
            bc.expires_at = None
        elif body.expires_at:
            bc.expires_at = _parse_expires(body.expires_at)
    return _admin_tx(act)


@router.delete("/api/admin/bonus/{cid}")
def admin_delete(cid: int, admin: str = Depends(require_admin)):
    # история активаций остаётся (в ней сохранён текст кода и награда)
    return _admin_tx(lambda db: db.execute(delete(BonusCode).where(BonusCode.id == cid)))


@router.get("/api/admin/bonus/history")
def admin_history(code_id: int | None = None, limit: int = 200, admin: str = Depends(require_admin)):
    with SessionLocal() as db:
        q = select(BonusActivation).order_by(BonusActivation.id.desc()).limit(min(max(limit, 1), 1000))
        if code_id:
            q = q.where(BonusActivation.code_id == code_id)
        acts = list(db.execute(q).scalars())
        ids = {a.player_id for a in acts}
        players = {p.id: p for p in db.execute(select(Player).where(Player.id.in_(ids))).scalars()} if ids else {}
        total = db.execute(select(func.count()).select_from(BonusActivation)
                           .where(*([BonusActivation.code_id == code_id] if code_id else []))).scalar_one()
        return {"total": total, "history": [{
            "code": a.code, "player_id": a.player_id,
            "nickname": (players.get(a.player_id).nickname if players.get(a.player_id) else None),
            "tg_username": (players.get(a.player_id).tg_username if players.get(a.player_id) else None),
            "rewards": json.loads(a.rewards), "at": a.created_at.isoformat() + "Z"} for a in acts]}
