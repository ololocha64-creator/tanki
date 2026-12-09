"""Счётчик донатов для админки: гривны (заказы Лайнов + ручные записи) и Telegram Stars."""
from __future__ import annotations

from collections import defaultdict

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .auth import require_admin
from .db import LineOrder, ManualDonation, Player, SessionLocal, StarPayment
from .economy import utcnow

router = APIRouter()


def iso(dt):
    return dt.isoformat() + "Z" if dt else None


def totals(db: Session, player_ids: list[str] | None = None) -> dict[str, dict]:
    """{player_id: {"uah": .., "stars": .., "count": ..}} — только реальные (зачисленные) платежи."""
    out: dict[str, dict] = defaultdict(lambda: {"uah": 0, "stars": 0, "count": 0})

    def scope(q, col):
        return q.where(col.in_(player_ids)) if player_ids is not None else q

    for pid, s, n in db.execute(scope(select(LineOrder.player_id, func.sum(LineOrder.uah), func.count())
                                      .where(LineOrder.status == "done"), LineOrder.player_id)
                                .group_by(LineOrder.player_id)):
        out[pid]["uah"] += int(s or 0); out[pid]["count"] += n
    for pid, s, n in db.execute(scope(select(ManualDonation.player_id, func.sum(ManualDonation.uah), func.count()),
                                      ManualDonation.player_id).group_by(ManualDonation.player_id)):
        out[pid]["uah"] += int(s or 0); out[pid]["count"] += n
    for pid, s, n in db.execute(scope(select(StarPayment.player_id, func.sum(StarPayment.amount), func.count()),
                                      StarPayment.player_id).group_by(StarPayment.player_id)):
        out[pid]["stars"] += int(s or 0); out[pid]["count"] += n
    return out


def history(db: Session, player_id: str) -> list[dict]:
    rows = []
    for o in db.execute(select(LineOrder).where(LineOrder.player_id == player_id, LineOrder.status == "done")).scalars():
        rows.append({"kind": "order", "uah": o.uah, "stars": 0, "note": f"Заказ №{o.id}: Лайны", "at": iso(o.resolved_at or o.created_at)})
    for d in db.execute(select(ManualDonation).where(ManualDonation.player_id == player_id)).scalars():
        rows.append({"kind": "manual", "id": d.id, "uah": d.uah, "stars": 0, "note": d.note or "Вручную", "at": iso(d.created_at)})
    for sp in db.execute(select(StarPayment).where(StarPayment.player_id == player_id)).scalars():
        rows.append({"kind": "stars", "uah": 0, "stars": sp.amount, "note": "PRYDE+ за Stars", "at": iso(sp.created_at)})
    return sorted(rows, key=lambda r: r["at"] or "", reverse=True)


@router.get("/api/admin/donations")
def summary(admin: str = Depends(require_admin)):
    with SessionLocal() as db:
        t = totals(db)
        players = {p.id: p for p in db.execute(select(Player).where(Player.id.in_(list(t)))).scalars()} if t else {}
        top = sorted(t.items(), key=lambda kv: (-kv[1]["uah"], -kv[1]["stars"]))[:20]
        return {
            "uah": sum(v["uah"] for v in t.values()), "stars": sum(v["stars"] for v in t.values()), "donors": len(t),
            "top": [{"id": pid, "nickname": (players.get(pid).nickname if players.get(pid) else None),
                     "tg_username": (players.get(pid).tg_username if players.get(pid) else None), **v} for pid, v in top],
        }


class DonationIn(BaseModel):
    uah: int = Field(gt=0, le=1_000_000)
    note: str | None = Field(default=None, max_length=200)


@router.post("/api/admin/players/{player_id}/donations")
def add_manual(player_id: str, body: DonationIn, admin: str = Depends(require_admin)):
    with SessionLocal() as db, db.begin():
        if db.get(Player, player_id) is None:
            raise HTTPException(404, "Игрок не найден")
        db.add(ManualDonation(player_id=player_id, uah=body.uah, note=(body.note or "").strip() or None,
                              created_by=admin, created_at=utcnow()))
    from .main import admin_player
    return admin_player(player_id, admin)


@router.post("/api/admin/donations/{donation_id}/delete")
def delete_manual(donation_id: int, admin: str = Depends(require_admin)):
    with SessionLocal() as db, db.begin():
        d = db.get(ManualDonation, donation_id)
        if d is None:
            raise HTTPException(404, "Запись не найдена")
        pid = d.player_id
        db.delete(d)
    from .main import admin_player
    return admin_player(pid, admin)
