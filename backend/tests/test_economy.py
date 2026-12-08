import os
from datetime import datetime, timedelta
from decimal import Decimal

import pytest

os.environ["DATABASE_URL"] = "sqlite:///:memory:"
os.environ["ADMIN_TOKEN"] = "secret"

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import economy as eco
from app.catalog import CATALOG
from app.db import Balance, Base, PlayerTank, UpgradeLog

T0 = datetime(2026, 1, 1, 0, 0, 0)
PID = "dev:test"


@pytest.fixture
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine)()
    eco.get_or_create_player(s, PID, T0)
    s.commit()
    yield s
    s.close()


def bal(db, cur="line"):
    return Decimal(db.execute(select(Balance).where(Balance.player_id == PID, Balance.currency == cur)).scalar_one().amount)


def tank4(db):
    return db.execute(select(PlayerTank).where(PlayerTank.tank_id == "tank_4")).scalar_one()


def test_four_currencies_start_at_zero(db):
    for c in ["line", "pride", "premium", "gold"]:
        assert bal(db, c) == 0


def test_daily_income_all_tanks(db):
    # 3 × 0.1 + 0.2 = 0.5 Лайна в сутки
    eco.accrue_all(db, PID, T0 + timedelta(days=1))
    assert bal(db) == Decimal("0.5")


def test_no_double_accrual(db):
    t = T0 + timedelta(days=2)
    eco.accrue_all(db, PID, t)
    eco.accrue_all(db, PID, t)            # повторный вход в тот же момент
    eco.accrue_all(db, PID, t - timedelta(hours=5))  # часы «ушли назад»
    assert bal(db) == Decimal("1.0")


def test_split_accrual_equals_single(db):
    # 100 суток почасовых входов: остаток переносится, потеря не накапливается
    for h in range(1, 24 * 100 + 1):
        eco.accrue_all(db, PID, T0 + timedelta(hours=h))
    assert Decimal("50") - bal(db) < Decimal("0.0000001")  # < 1e-8 на танк, не растёт со временем


def test_upgrade_table_matches_spec():
    expected = {2: (20, "0.22"), 3: (30, "0.23"), 4: (40, "0.24"), 5: (50, "0.25"), 6: (60, "0.26"),
                7: (70, "0.27"), 8: (80, "0.28"), 9: (90, "0.29"), 10: (100, "0.30")}
    t = CATALOG.tanks["tank_4"]
    assert t.max_level == 10
    assert t.levels[1].income_per_day == Decimal("0.2")
    for lvl, (cost, inc) in expected.items():
        assert t.levels[lvl].cost_amount == cost
        assert t.levels[lvl].cost_currency == "line"
        assert t.levels[lvl].income_per_day == Decimal(inc)
    for tid in ("tank_1", "tank_2", "tank_3"):
        assert CATALOG.tanks[tid].levels[1].income_per_day == Decimal("0.1")


def test_upgrade_insufficient_funds(db):
    with pytest.raises(eco.EconomyError) as e:
        eco.upgrade_tank(db, PID, tank4(db).id, T0)
    assert e.value.code == "insufficient_funds"
    assert tank4(db).level == 1


def test_full_upgrade_path(db):
    eco.change_balance(db, PID, "line", Decimal(540), "grant", "test", T0)  # 20+30+…+100 = 540
    pt = tank4(db)
    for _ in range(9):
        eco.upgrade_tank(db, PID, pt.id, T0)
    assert pt.level == 10
    assert bal(db) == 0
    assert eco.income_per_day(pt) == Decimal("0.30")
    assert len(db.execute(select(UpgradeLog)).scalars().all()) == 9
    with pytest.raises(eco.EconomyError) as e:
        eco.upgrade_tank(db, PID, pt.id, T0)
    assert e.value.code == "max_level"


def test_upgrade_accrues_old_rate_first(db):
    eco.change_balance(db, PID, "line", Decimal(20), "grant", "test", T0)
    pt = tank4(db)
    eco.upgrade_tank(db, PID, pt.id, T0 + timedelta(days=1))   # +0.5 по старым ставкам, −20
    eco.accrue_all(db, PID, T0 + timedelta(days=2))            # 0.3 + 0.22
    assert bal(db) == Decimal("0.5") + Decimal("0.52")


def test_basic_tanks_not_upgradable(db):
    pt = db.execute(select(PlayerTank).where(PlayerTank.tank_id == "tank_1")).scalar_one()
    with pytest.raises(eco.EconomyError) as e:
        eco.upgrade_tank(db, PID, pt.id, T0)
    assert e.value.code == "max_level"


def test_certificate_use_not_invented(db):
    eco.change_item(db, PID, "cert_hawk", 1, "grant", "test", T0)
    with pytest.raises(eco.EconomyError) as e:
        eco.use_item(db, PID, "cert_hawk", T0)
    assert e.value.code == "use_not_configured"


def test_buy_pride_certificates_and_craft_container(db):
    eco.change_balance(db, PID, "line", Decimal(55), "grant", "test", T0)
    eco.buy_item(db, PID, "cert_pride", 4, T0)                 # 4 × 10 = 40
    assert bal(db) == Decimal(15)
    with pytest.raises(eco.EconomyError) as e:
        eco.use_item(db, PID, "cert_pride", T0)                # нужно 5, есть 4
    assert e.value.code == "not_enough_items"
    with pytest.raises(eco.EconomyError) as e:
        eco.buy_item(db, PID, "cert_pride", 2, T0)             # 20 > 15
    assert e.value.code == "insufficient_funds"
    eco.buy_item(db, PID, "cert_pride", 1, T0)
    assert bal(db) == Decimal(5)
    r = eco.use_item(db, PID, "cert_pride", T0)
    assert r["crafted"] == "container_pride"
    assert eco._item_qty(db, PID, "cert_pride") == 0 and eco._item_qty(db, PID, "container_pride") == 1
    with pytest.raises(eco.EconomyError) as e:
        eco.buy_item(db, PID, "cert_hawk", 1, T0)               # не продаётся
    assert e.value.code == "not_for_sale"


def test_all_certificates_in_catalog():
    ids = {i["id"] for i in CATALOG.raw["items"] if i["category"] == "certificates"}
    assert ids == {"cert_hangar", "cert_box", "cert_opxuge9l", "cert_pride", "cert_hawk", "cert_jikis",
                   *{f"cert_tier_{n}" for n in range(5, 11)}}


def test_api_smoke(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from app import main, db as dbmod
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    monkeypatch.setattr(dbmod, "engine", engine)
    monkeypatch.setattr(main, "SessionLocal", sessionmaker(bind=engine, expire_on_commit=False))
    monkeypatch.setattr(main, "init_db", lambda: Base.metadata.create_all(engine))
    from app import auth
    monkeypatch.setattr(auth, "ADMIN_TOKEN", "secret")
    monkeypatch.setattr(auth, "ADMIN_IDS", {"dev:boss"})
    with TestClient(main.app) as c:
        assert c.get("/api/state").status_code == 401
        h = {"X-Player-Id": "u1"}
        st = c.get("/api/state", headers=h).json()
        assert set(st["balances"]) == {"line", "pride", "premium", "gold"}
        assert len(st["tanks"]) == 4
        t4 = next(t for t in st["tanks"] if t["tank_id"] == "tank_4")
        r = c.post(f"/api/tanks/{t4['id']}/upgrade", headers=h)
        assert r.status_code == 409 and r.json()["error"] == "insufficient_funds"
        r = c.post("/api/admin/grant", headers={"X-Admin-Token": "secret"},
                   json={"player_id": "dev:u1", "asset": "line", "amount": "25"})
        assert r.status_code == 200
        st = c.post(f"/api/tanks/{t4['id']}/upgrade", headers=h).json()
        t4 = next(t for t in st["tanks"] if t["tank_id"] == "tank_4")
        assert t4["level"] == 2 and t4["income_per_day"] == "0.22"
        assert Decimal(st["balances"]["line"]) < 5.01
        assert st["upgrades"][0]["to"] == 2

        # --- ники ---
        assert st["profile"]["needs_nickname"] is True
        r = c.post("/api/profile/nickname", headers=h, json={"nickname": "ab"})
        assert r.status_code == 400
        r = c.post("/api/profile/nickname", headers=h, json={"nickname": "  Танкист  01 "})
        assert r.status_code == 200 and r.json()["profile"]["nickname"] == "Танкист 01"
        assert r.json()["profile"]["is_admin"] is False
        r = c.post("/api/profile/nickname", headers={"X-Player-Id": "u2"}, json={"nickname": "танкист 01"})
        assert r.status_code == 409  # занят без учёта регистра

        # --- админка ---
        assert c.get("/api/admin/players", headers=h).status_code == 403          # обычный игрок
        boss = {"X-Player-Id": "boss"}
        assert c.get("/api/state", headers=boss).json()["profile"]["is_admin"] is True
        lst = c.get("/api/admin/players", headers=boss, params={"q": "танк"}).json()
        assert [p["id"] for p in lst["players"]] == ["dev:u1"]
        r = c.post("/api/admin/grant", headers=boss, json={"player_id": "dev:boss", "asset": "gold", "amount": "500"})
        assert r.json()["balances"]["gold"] == "500"                                # себе
        r = c.post("/api/admin/grant", headers=boss, json={"player_id": "dev:u1", "asset": "pride", "amount": "7"})
        assert r.status_code == 200
        r = c.post("/api/admin/grant", headers=boss, json={"player_id": "dev:u1", "asset": "pride", "amount": "-10"})
        assert r.status_code == 409                                                 # в минус нельзя
        r = c.post("/api/admin/grant", headers=boss, json={"player_id": "dev:nobody", "asset": "pride", "amount": "1"})
        assert r.status_code == 404
        d = c.get("/api/admin/players/dev:u1", headers=boss).json()
        assert d["balances"]["pride"] == "7" and d["nickname_history"][0]["new"] == "Танкист 01"
        d = c.post("/api/admin/players/dev:u1/nickname", headers=boss, json={"nickname": "Новый"}).json()
        assert d["player"]["nickname"] == "Новый" and d["nickname_history"][0]["by"] == "admin:dev:boss"

        # --- лидерборд ---
        from app import leaderboard as lb
        lb._cache.clear()
        top = c.get("/api/leaderboard", headers=h).json()
        assert top["top"][0]["nickname"] == "Новый" and top["top"][0]["me"] is True   # у u1 больше всех Лайнов
        assert "id" not in top["top"][0]                                              # id игроков не раскрываются
        assert top["me"]["rank"] == 1 and top["total"] >= 2
