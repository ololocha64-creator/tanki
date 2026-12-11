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


def test_currencies_start_at_zero(db):
    for c in ["line", "pride", "premium", "gold", "fan"]:
        assert bal(db, c) == 0


def test_daily_income_all_tanks(db):
    # 4 × 0.2 = 0.8 Лайна в сутки
    eco.accrue_all(db, PID, T0 + timedelta(days=1))
    assert bal(db) == Decimal("0.8")


def test_no_double_accrual(db):
    t = T0 + timedelta(days=2)
    eco.accrue_all(db, PID, t)
    eco.accrue_all(db, PID, t)            # повторный вход в тот же момент
    eco.accrue_all(db, PID, t - timedelta(hours=5))  # часы «ушли назад»
    assert bal(db) == Decimal("1.6")


def test_split_accrual_equals_single(db):
    # 100 суток почасовых входов: остаток переносится, потеря не накапливается
    for h in range(1, 24 * 100 + 1):
        eco.accrue_all(db, PID, T0 + timedelta(hours=h))
    assert Decimal("80") - bal(db) < Decimal("0.0000001")  # < 1e-8 на танк, не растёт со временем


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
    eco.upgrade_tank(db, PID, pt.id, T0 + timedelta(days=1))   # +0.8 по старым ставкам, −20
    eco.accrue_all(db, PID, T0 + timedelta(days=2))            # 0.6 + 0.22
    assert bal(db) == Decimal("0.8") + Decimal("0.82")


def test_all_tanks_upgrade_like_jikis(db):
    j = CATALOG.tanks["tank_4"].levels
    for tid in ("tank_1", "tank_2", "tank_3"):
        assert CATALOG.tanks[tid].levels == j
    eco.change_balance(db, PID, "line", Decimal(20), "grant", "test", T0)
    pt = db.execute(select(PlayerTank).where(PlayerTank.tank_id == "tank_1")).scalar_one()
    eco.upgrade_tank(db, PID, pt.id, T0)
    assert pt.level == 2 and eco.income_per_day(pt) == Decimal("0.22")


def test_kroha_and_exchange(db):
    k = CATALOG.items["container_kroha"]
    assert k["price"] == {"currency": "line", "amount": "3"}
    assert [(d.get("amount") or d.get("item"), d["chance"]) for d in k["use"]["drops"]] == [("5", 70), ("10", 29), ("cert_pride", 1)]
    eco.change_balance(db, PID, "line", Decimal(6), "grant", "test", T0)
    eco.buy_item(db, PID, "container_kroha", 2, T0)
    assert bal(db) == 0 and eco._item_qty(db, PID, "container_kroha") == 2
    r = eco.open_container(db, PID, "container_kroha", T0, rng=lambda k: 0)
    assert r["reward"]["amount"] == "5" and bal(db, "pride") == 5
    eco.change_balance(db, PID, "pride", Decimal(250), "grant", "test", T0)
    for bad in (50, 105):
        with pytest.raises(eco.EconomyError):
            eco.exchange(db, PID, "pride", "gold", bad, T0)       # меньше 100 / не кратно 10
    r = eco.exchange(db, PID, "pride", "gold", 250, T0)
    assert r["received"] == "25" and bal(db, "pride") == 5 and bal(db, "gold") == 25
    with pytest.raises(eco.EconomyError) as e:
        eco.exchange(db, PID, "pride", "gold", 100, T0)
    assert e.value.code == "insufficient_funds"
    with pytest.raises(eco.EconomyError):
        eco.exchange(db, PID, "gold", "pride", 100, T0)           # обратного обмена нет


def test_certificate_use_not_invented(db):
    eco.change_item(db, PID, "cert_tier_8", 1, "grant", "test", T0)
    with pytest.raises(eco.EconomyError) as e:
        eco.use_item(db, PID, "cert_tier_8", T0)
    assert e.value.code == "use_not_configured"


def test_drop_tables_match_spec():
    def table(cid):
        out = {}
        for d in CATALOG.items[cid]["use"]["drops"]:
            key = d.get("item") or (d["currency"], d.get("amount") or (d["min"], d["max"]))
            out[key] = d["chance"]
        return out
    assert table("container_pride") == {("pride", "200"): 50, "cert_jikis": 15, "cert_opxuge9l": 15, ("premium", (20, 30)): 20}
    assert next(d for d in CATALOG.items["container_pride"]["use"]["drops"] if d.get("item") == "cert_jikis")["qty"] == 1
    assert table("container_jikis") == {("pride", "500"): 40, ("pride", "1000"): 36, "cert_pass": 7, "cert_hawk": 10, "cert_box": 7}
    assert table("container_opxuge9l") == {("pride", "300"): 40, ("pride", "2000"): 20, "cert_hawk": 10, ("premium", "125"): 20,
        "cert_tier_8": 5.3, "cert_tier_9": 4, "cert_tier_10": 0.7}
    assert table("container_hawk") == {("pride", "1000"): 95, "cert_hangar": 5}
    rules = {c: (CATALOG.items[c]["use"]["cost"], CATALOG.items[c]["use"]["result"])
             for c in ("cert_pride", "cert_jikis", "cert_opxuge9l", "cert_hawk")}
    assert rules == {"cert_pride": (5, "container_pride"), "cert_jikis": (5, "container_jikis"),
                     "cert_opxuge9l": (5, "container_opxuge9l"), "cert_hawk": (5, "container_hawk")}


def test_roll_distribution():
    import random
    r = random.Random(1)
    drops = CATALOG.items["container_opxuge9l"]["use"]["drops"]
    n = 200_000
    counts = [0] * len(drops)
    for _ in range(n):
        counts[eco.roll_drop(drops, lambda k: r.randrange(k))] += 1
    for d, c in zip(drops, counts):
        assert abs(c / n * 100 - d["chance"]) < 0.4, (d, c / n * 100)


def test_open_container(db):
    with pytest.raises(eco.EconomyError):
        eco.use_item(db, PID, "container_hawk", T0)          # нет контейнера
    eco.change_item(db, PID, "cert_hawk", 4, "grant", "test", T0)
    with pytest.raises(eco.EconomyError):
        eco.use_item(db, PID, "cert_hawk", T0)               # 4 мало
    eco.change_item(db, PID, "cert_hawk", 1, "grant", "test", T0)
    eco.use_item(db, PID, "cert_hawk", T0)                   # 5 сертификатов -> контейнер
    assert eco._item_qty(db, PID, "container_hawk") == 1
    r = eco.open_container(db, PID, "container_hawk", T0, rng=lambda k: 0)   # первый слот: 1000 прайд
    assert r["reward"] == {"kind": "currency", "id": "pride", "amount": "1000", "name": "ПРАЙД", "image": "assets/cur_pride.webp"}
    assert bal(db, "pride") == 1000 and eco._item_qty(db, PID, "container_hawk") == 0
    # диапазон 5–10 премиума
    eco.change_item(db, PID, "container_pride", 1, "grant", "test", T0)
    seq = iter([9999, 3])          # 9999 из 10000 -> последний слот (премиум), затем 20+3=23
    r = eco.open_container(db, PID, "container_pride", T0, rng=lambda k: next(seq))
    assert r["reward"]["id"] == "premium" and r["reward"]["amount"] == "23" and bal(db, "premium") == 23


def test_buy_pride_certificates_and_craft_container(db):
    assert "price" not in CATALOG.items["cert_pride"]               # сертификат снят с продажи
    assert CATALOG.items["container_pride"]["price"] == {"currency": "line", "amount": "40"}
    eco.change_balance(db, PID, "line", Decimal(45), "grant", "test", T0)
    with pytest.raises(eco.EconomyError) as e:
        eco.buy_item(db, PID, "cert_pride", 1, T0)
    assert e.value.code == "not_for_sale"
    eco.buy_item(db, PID, "container_pride", 1, T0)
    assert bal(db) == Decimal(5) and eco._item_qty(db, PID, "container_pride") == 1
    with pytest.raises(eco.EconomyError) as e:
        eco.buy_item(db, PID, "container_pride", 1, T0)            # 40 > 5
    assert e.value.code == "insufficient_funds"
    eco.change_item(db, PID, "cert_pride", 4, "grant", "test", T0)  # старые сертификаты по-прежнему собираются
    with pytest.raises(eco.EconomyError) as e:
        eco.use_item(db, PID, "cert_pride", T0)                # нужно 5, есть 4
    assert e.value.code == "not_enough_items"
    eco.change_item(db, PID, "cert_pride", 1, "grant", "test", T0)
    r = eco.use_item(db, PID, "cert_pride", T0)
    assert r["crafted"] == "container_pride"
    assert eco._item_qty(db, PID, "cert_pride") == 0 and eco._item_qty(db, PID, "container_pride") == 2
    with pytest.raises(eco.EconomyError) as e:
        eco.buy_item(db, PID, "cert_hawk", 1, T0)               # не продаётся
    assert e.value.code == "not_for_sale"


def test_all_certificates_in_catalog():
    ids = {i["id"] for i in CATALOG.raw["items"] if i["category"] == "certificates"}
    assert ids == {"cert_hangar", "cert_box", "cert_opxuge9l", "cert_pride", "cert_hawk", "cert_jikis", "cert_pass", "cert_rain",
                   *{f"cert_tier_{n}" for n in range(5, 11)}}


def test_api_smoke(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from app import main, db as dbmod
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    monkeypatch.setattr(dbmod, "engine", engine)
    SL = sessionmaker(bind=engine, expire_on_commit=False)
    from app import streams
    monkeypatch.setattr(main, "SessionLocal", SL)
    monkeypatch.setattr(streams, "SessionLocal", SL)
    from app import claims
    monkeypatch.setattr(claims, "SessionLocal", SL)
    monkeypatch.setattr(main, "init_db", lambda: Base.metadata.create_all(engine))
    from app import auth
    monkeypatch.setattr(auth, "ADMIN_TOKEN", "secret")
    monkeypatch.setattr(auth, "ADMIN_IDS", {"dev:boss"})
    with TestClient(main.app) as c:
        assert c.get("/api/state").status_code == 401
        h = {"X-Player-Id": "u1"}
        st = c.get("/api/state", headers=h).json()
        assert set(st["balances"]) == {"line", "pride", "premium", "gold", "fan"}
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
        assert c.get("/api/leaderboard", headers=h).json()["currency"] == "fan"
        top = c.get("/api/leaderboard", headers=h, params={"currency": "line"}).json()
        assert top["top"][0]["nickname"] == "Новый" and top["top"][0]["me"] is True   # у u1 больше всех Лайнов
        assert "id" not in top["top"][0]                                              # id игроков не раскрываются
        assert top["me"]["rank"] == 1 and top["total"] >= 2

        # --- шансы и редкость видны игроку ---
        cat = c.get("/api/catalog").json()
        drops = next(i for i in cat["items"] if i["id"] == "container_opxuge9l")["use"]["drops"]
        assert all(d["chance"] and d["rarity"] for d in drops) and sum(d["chance"] for d in drops) == 100
        assert drops[-1]["rarity"] == "gold"            # 0.7% -> золото

        # --- стримы ---
        sl = c.get("/api/streams", headers=h).json()["streams"]
        assert sl[0]["url"].startswith("https://www.tiktok.com/@jikis_blitz007") and sl[0]["live"] is False
        assert c.get("/api/admin/streams", headers=h).status_code == 403
        r = c.post("/api/admin/streams/jikis/live", headers=boss, json={"notify": False})
        assert r.status_code == 200 and r.json()["streams"][0]["live"] is True
        assert c.get("/api/streams", headers=h).json()["streams"][0]["live"] is True
        assert c.post("/api/admin/streams/jikis/live", headers=boss, json={"notify": True}).status_code == 400  # нет BOT_TOKEN
        c.post("/api/admin/streams/jikis/end", headers=boss)
        assert c.get("/api/streams", headers=h).json()["streams"][0]["live"] is False

        # --- админ выдаёт контейнер ---
        r = c.post("/api/admin/grant", headers=boss, json={"player_id": "dev:u1", "asset": "container_jikis", "amount": "2"})
        assert r.json()["inventory"]["container_jikis"] == 2

        # --- заявка на «Пас» ---
        assert c.post("/api/claims", headers=h, json={"item_id": "cert_pass"}).status_code == 409   # нет пасса
        c.post("/api/admin/grant", headers=boss, json={"player_id": "dev:u1", "asset": "cert_pass", "amount": "2"})
        r = c.post("/api/claims", headers=h, json={"item_id": "cert_pass", "note": "JIKIS_fan"})
        assert r.status_code == 200 and r.json()["claim"]["status"] == "pending"
        cid1 = r.json()["claim"]["id"]
        cid2 = c.post("/api/claims", headers=h, json={"item_id": "cert_pass"}).json()["claim"]["id"]
        assert c.get("/api/state", headers=h).json()["inventory"]["cert_pass"] == 0
        assert c.post("/api/claims", headers=h, json={"item_id": "cert_hawk"}).status_code == 400
        assert c.get("/api/admin/claims", headers=h).status_code == 403
        lst = c.get("/api/admin/claims", headers=boss).json()
        assert lst["pending"] == 2 and lst["claims"][1]["player_note"] == "JIKIS_fan" and lst["claims"][0]["player"]["nickname"] == "Новый"
        assert c.post(f"/api/admin/claims/{cid1}/done", headers=boss, json={"note": "выдан"}).json()["claim"]["status"] == "done"
        assert c.post(f"/api/admin/claims/{cid1}/done", headers=boss, json={}).status_code == 409    # повторно нельзя
        c.post(f"/api/admin/claims/{cid2}/reject", headers=boss, json={})
        assert c.get("/api/state", headers=h).json()["inventory"]["cert_pass"] == 1                  # вернули
        mine = c.get("/api/claims", headers=h).json()["claims"]
        assert [x["status"] for x in mine] == ["rejected", "done"]


def test_broadcast_sending(monkeypatch):
    import asyncio, httpx, json as _json
    from app import streams, bot
    from app.db import BotSubscriber, Broadcast
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    SL = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(streams, "SessionLocal", SL)
    monkeypatch.setattr(streams, "SEND_DELAY", 0)
    monkeypatch.setattr(bot, "BOT_TOKEN", "1:x")
    monkeypatch.setattr(bot, "PUBLIC_URL", "https://game.example")
    calls = []
    state = {"limited": False}

    def handler(req):
        body = _json.loads(req.content)
        calls.append(body)
        if body["chat_id"] == 2:
            return httpx.Response(200, json={"ok": False, "error_code": 403, "description": "blocked"})
        if body["chat_id"] == 3 and not state["limited"]:
            state["limited"] = True
            return httpx.Response(200, json={"ok": False, "error_code": 429, "parameters": {"retry_after": 0}})
        return httpx.Response(200, json={"ok": True})

    real = httpx.AsyncClient
    monkeypatch.setattr(streams.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    with SL() as db, db.begin():
        db.add(Broadcast(id=1, stream_id="jikis", text="hi", created_by="t", created_at=T0, status="sending", total=3))
    asyncio.run(streams._send_all(1, [1, 2, 3], "🔴 стрим", CATALOG.streams["jikis"]))
    with SL() as db:
        b = db.get(Broadcast, 1)
        assert (b.status, b.sent, b.failed) == ("done", 2, 1)
        assert db.get(BotSubscriber, 2).active is False                  # заблокировавший бота помечен
    kb = calls[0]["reply_markup"]["inline_keyboard"]
    assert kb[0][0]["url"].startswith("https://www.tiktok.com/") and kb[1][0]["web_app"]["url"] == "https://game.example"


def test_support_relay(monkeypatch):
    import asyncio
    from app import support, bot
    from app.db import Player
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    SL = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(support, "SessionLocal", SL)
    monkeypatch.setattr(support, "ADMIN_IDS", {"tg:1"})
    with SL() as db, db.begin():
        db.add(Player(id="tg:500", created_at=T0, nickname="Вася"))
    sent, counter = [], iter(range(100, 1000))

    async def fake_tg(method, payload):
        sent.append((method, payload))
        return {"ok": True, "result": {"message_id": next(counter)}}
    monkeypatch.setattr(bot, "tg", fake_tg)

    # игрок пишет в бота
    asyncio.run(support.from_player({"chat": {"id": 500}, "from": {"username": "vasya"}, "message_id": 7, "text": "не пришёл пас"}))
    assert sent[0][0] == "sendMessage" and sent[0][1]["chat_id"] == 1 and "Вася (@vasya)" in sent[0][1]["text"]
    assert sent[1] == ("copyMessage", {"chat_id": 1, "from_chat_id": 500, "message_id": 7})
    assert sent[2][1]["chat_id"] == 500 and "передано" in sent[2][1]["text"]
    copied_id = 101
    sent.clear()
    # админ отвечает реплаем на скопированное сообщение
    asyncio.run(support.from_admin({"chat": {"id": 1}, "message_id": 55, "text": "Уже начислил!",
                                    "reply_to_message": {"message_id": copied_id}}))
    assert sent[0] == ("sendMessage", {"chat_id": 500, "text": "💬 Поддержка:\n\nУже начислил!"})
    assert "Доставлено" in sent[1][1]["text"]
    sent.clear()
    # ответ без reply — подсказка админу
    asyncio.run(support.from_admin({"chat": {"id": 1}, "message_id": 56, "text": "привет"}))
    assert sent[0][1]["chat_id"] == 1 and "Reply" in sent[0][1]["text"]


def test_rain_items_and_pass_rewards():
    assert CATALOG.items["cert_rain"]["use"] == {"type": "craft", "cost": 5, "result": "container_rain",
                                                 "result_qty": 1, "label": "АКТИВИРОВАТЬ"}
    ps = CATALOG.passes["pryde_plus_s1"]
    assert ps["name"] == "PRYDE+" and ps["price_stars"] == 250
    got = [(r.get("item") or r["currency"], r.get("qty") or r.get("amount")) for r in ps["rewards"]]
    assert got == [("line", "10"), ("cert_rain", 1), ("container_kroha", 1), ("pride", "1000"),
                   ("cert_rain", 1), ("premium", "100"), ("container_pride", 1), ("cert_rain", 3)]


def test_pass_flow(db):
    from app import passes
    with pytest.raises(eco.EconomyError):
        passes.claim(db, PID, "pryde_plus_s1", T0)                    # не куплен
    passes.activate(db, PID, "pryde_plus_s1", T0, "admin:test")
    with pytest.raises(eco.EconomyError):
        passes.activate(db, PID, "pryde_plus_s1", T0, "admin:test")    # дважды нельзя
    r = passes.claim(db, PID, "pryde_plus_s1", T0)                     # день 1 — сразу
    assert r["name"] == "ЛАЙН" and bal(db) == 10
    with pytest.raises(eco.EconomyError) as e:
        passes.claim(db, PID, "pryde_plus_s1", T0 + timedelta(hours=23))
    assert e.value.code == "pass_locked"
    passes.claim(db, PID, "pryde_plus_s1", T0 + timedelta(hours=24))  # день 2
    assert eco._item_qty(db, PID, "cert_rain") == 1
    # пропустил неделю — можно забрать всё накопленное по одной
    for _ in range(6):
        passes.claim(db, PID, "pryde_plus_s1", T0 + timedelta(days=10))
    assert eco._item_qty(db, PID, "cert_rain") == 5 and bal(db, "pride") == 1000 and bal(db, "premium") == 100
    assert eco._item_qty(db, PID, "container_kroha") == 1 and eco._item_qty(db, PID, "container_pride") == 1
    with pytest.raises(eco.EconomyError) as e:
        passes.claim(db, PID, "pryde_plus_s1", T0 + timedelta(days=30))
    assert e.value.code == "pass_done"
    eco.use_item(db, PID, "cert_rain", T0)                             # 5 Rain -> контейнер
    assert eco._item_qty(db, PID, "container_rain") == 1


def test_rain_tank_from_container(db):
    from app import main
    assert not eco._has_tank(db, PID, "tank_rain")
    st = main.build_state(db, PID, T0)
    assert [t["tank_id"] for t in st["locked_tanks"]] == ["tank_rain"] and len(st["tanks"]) == 4
    eco.change_item(db, PID, "cert_rain", 5, "grant", "test", T0)
    eco.use_item(db, PID, "cert_rain", T0)                        # 5 Rain -> контейнер
    r = eco.use_item(db, PID, "container_rain", T0)               # открыть -> танк 100%
    assert r["reward"]["kind"] == "tank" and r["reward"]["name"] == "BYMERIST"
    st = main.build_state(db, PID, T0)
    assert st["locked_tanks"] == [] and any(t["tank_id"] == "tank_rain" and t["level"] == 1 for t in st["tanks"])
    eco.accrue_all(db, PID, T0 + timedelta(days=1))
    assert bal(db) == Decimal("1.0")                               # 5 танков × 0.2
    eco.change_item(db, PID, "container_rain", 1, "grant", "test", T0)
    with pytest.raises(eco.EconomyError) as e:
        eco.use_item(db, PID, "container_rain", T0)               # второй такой танк не выдаётся
    assert e.value.code == "tank_owned" and eco._item_qty(db, PID, "container_rain") == 1


def test_stars_payment(monkeypatch):
    from app import passes
    from app.db import PlayerPass, StarPayment
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    SL = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(passes, "SessionLocal", SL)
    pay = passes.make_payload("pryde_plus_s1", "tg:42")
    q = {"id": "q1", "from": {"id": 42}, "currency": "XTR", "total_amount": 250, "invoice_payload": pay}
    assert passes.check_pre_checkout(q) is None
    assert passes.check_pre_checkout({**q, "from": {"id": 43}}) is not None      # чужой аккаунт
    assert passes.check_pre_checkout({**q, "total_amount": 1}) is not None       # подмена цены
    msg = {"chat": {"id": 42}, "successful_payment": {"invoice_payload": pay, "total_amount": 250,
                                                       "telegram_payment_charge_id": "ch_1"}}
    assert passes.record_payment(msg) == ("granted", "pryde_plus_s1")
    assert passes.record_payment(msg)[0] == "duplicate"                           # повторная доставка
    with SL() as db:
        assert len(db.execute(select(StarPayment)).scalars().all()) == 1
        assert db.execute(select(PlayerPass)).scalar_one().source == "stars"
    assert passes.check_pre_checkout({**q, "id": "q2"}) == "Пропуск уже активирован"


def test_stars_reconcile_missed_payment(monkeypatch):
    """Оплата есть в Telegram, но successful_payment до игры не дошёл — сверка довыдаёт пас один раз."""
    import asyncio
    from app import passes, bot, support
    from app.db import PlayerPass, StarPayment
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    SL = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(passes, "SessionLocal", SL)
    monkeypatch.setattr(support, "ADMIN_IDS", {"tg:1"})
    sent = []
    txs = [
        {"id": "ch_lost", "amount": 250, "date": 1765459620,
         "source": {"type": "user", "user": {"id": 77, "username": "leha"}, "invoice_payload": passes.make_payload("pryde_plus_s1", "tg:77")}},
        {"id": "ch_ref", "amount": 250, "date": 1765459000,
         "source": {"type": "user", "user": {"id": 78}, "invoice_payload": passes.make_payload("pryde_plus_s1", "tg:78")}},
        {"id": "ch_ref", "amount": 250, "date": 1765459100, "receiver": {"type": "user", "user": {"id": 78}}},
    ]

    async def fake(method, params):
        sent.append((method, params))
        if method == "getStarTransactions":
            return {"ok": True, "result": {"transactions": txs if params["offset"] == 0 else []}}
        return {"ok": True}
    monkeypatch.setattr(bot, "tg", fake)
    rows = asyncio.run(passes.reconcile())
    st = {r["id"]: r["status"] for r in rows}
    assert st == {"ch_lost": "granted_now", "ch_ref": "refunded"}
    assert any(m == "sendMessage" and p["chat_id"] == 1 for m, p in sent)          # админ уведомлён
    rows = asyncio.run(passes.reconcile(77))                                        # повторная сверка
    assert [r["status"] for r in rows] == ["ok"]
    with SL() as db:
        assert [p.player_id for p in db.execute(select(PlayerPass)).scalars()] == ["tg:77"]
        assert len(db.execute(select(StarPayment)).scalars().all()) == 1


def test_line_shop(monkeypatch):
    import asyncio
    from app import shop, bot
    from app.db import LineOrder
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    SL = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(shop, "SessionLocal", SL)
    monkeypatch.setattr(shop, "ADMIN_IDS", {"tg:1"})
    monkeypatch.setattr(shop, "PAYMENT_JAR_URL", "https://send.monobank.ua/jar/test")
    monkeypatch.setattr(bot, "BOT_TOKEN", "1:x")
    sent = []

    async def fake_tg(method, payload):
        sent.append((method, payload)); return {"ok": True, "result": {"message_id": 1}}
    monkeypatch.setattr(bot, "tg", fake_tg)
    run = asyncio.run
    assert run(shop.handle_text(42, {}, "/buy"))
    assert [b[0]["callback_data"] for b in sent[0][1]["reply_markup"]["inline_keyboard"]][:4] == ["buy:50", "buy:100", "buy:250", "buy:500"]
    assert "50 грн → 100 ЛАЙН" in sent[0][1]["reply_markup"]["inline_keyboard"][0][0]["text"]
    # своя сумма
    run(shop.handle_callback({"id": "c1", "from": {"id": 42}, "message": {"chat": {"id": 42}}, "data": "buy:custom"}))
    assert run(shop.handle_text(42, {"username": "vasya"}, "300"))
    with SL() as db:
        o = db.execute(select(LineOrder)).scalar_one()
        assert (o.uah, Decimal(o.amount), o.status, o.player_id) == (300, Decimal(600), "created", "tg:42")
    order_msg = [p for m, p in sent if m == "sendMessage" and "Заказ №1" in p.get("text", "")][0]
    assert order_msg["reply_markup"]["inline_keyboard"][0][0]["url"] == "https://send.monobank.ua/jar/test"
    sent.clear()
    # чужой игрок не может отметить оплату
    run(shop.handle_callback({"id": "c2", "from": {"id": 43}, "message": {"chat": {"id": 43}}, "data": "paid:1"}))
    assert sent[-1][1].get("text") == "Заказ не найден"
    run(shop.handle_callback({"id": "c3", "from": {"id": 42}, "message": {"chat": {"id": 42}}, "data": "paid:1"}))
    admin_msg = next(p for m, p in sent if m == "sendMessage" and p["chat_id"] == 1)
    assert admin_msg["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == "credit:1"
    # не-админ не может зачислить
    run(shop.handle_callback({"id": "c4", "from": {"id": 42}, "message": {"chat": {"id": 42}}, "data": "credit:1"}))
    with SL() as db:
        assert db.get(LineOrder, 1).status == "paid"
    run(shop.handle_callback({"id": "c5", "from": {"id": 1}, "message": {"chat": {"id": 1}}, "data": "credit:1"}))
    with SL() as db:
        assert db.get(LineOrder, 1).status == "done"
        from app.db import Balance
        b = db.execute(select(Balance).where(Balance.player_id == "tg:42", Balance.currency == "line")).scalar_one()
        assert Decimal(b.amount) == 600
    assert any(p.get("chat_id") == 42 and "Зачислено 600" in p.get("text", "") for m, p in sent if m == "sendMessage")
    # повторно зачислить нельзя
    sent.clear()
    run(shop.handle_callback({"id": "c6", "from": {"id": 1}, "message": {"chat": {"id": 1}}, "data": "credit:1"}))
    assert "уже" in sent[-1][1].get("text", "")
    # слишком маленькая сумма
    sent.clear(); run(shop.create_order(42, {}, 5)); assert "от 10" in sent[0][1]["text"]


def test_admin_tanks_pass_and_take(monkeypatch):
    from fastapi.testclient import TestClient
    from app import main, db as dbmod, auth, streams, claims
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    SL = sessionmaker(bind=engine, expire_on_commit=False)
    for m in (main, streams, claims):
        monkeypatch.setattr(m, "SessionLocal", SL)
    monkeypatch.setattr(main, "init_db", lambda: Base.metadata.create_all(engine))
    monkeypatch.setattr(auth, "ADMIN_IDS", {"dev:boss"})
    boss, h = {"X-Player-Id": "boss"}, {"X-Player-Id": "p1"}
    with TestClient(main.app) as c:
        c.get("/api/state", headers=boss); c.get("/api/state", headers=h)
        g = lambda asset, amount: c.post("/api/admin/grant", headers=boss, json={"player_id": "dev:p1", "asset": asset, "amount": amount})
        assert g("pride", "500").json()["balances"]["pride"] == "500"
        assert g("pride", "-200").json()["balances"]["pride"] == "300"          # списание
        assert g("pride", "-301").status_code == 409                            # больше, чем есть
        assert g("container_kroha", "3").json()["inventory"]["container_kroha"] == 3
        assert g("container_kroha", "-3").json()["inventory"]["container_kroha"] == 0
        assert g("line", "0").status_code == 400
        # танки
        r = c.post("/api/admin/players/dev:p1/tank/give", headers=boss, json={"tank_id": "tank_rain"})
        assert any(t["tank_id"] == "tank_rain" for t in r.json()["tanks"]) and r.json()["locked_tanks"] == []
        assert c.post("/api/admin/players/dev:p1/tank/give", headers=boss, json={"tank_id": "tank_rain"}).status_code == 409
        r = c.post("/api/admin/players/dev:p1/tank/take", headers=boss, json={"tank_id": "tank_1"})
        assert not any(t["tank_id"] == "tank_1" for t in r.json()["tanks"])
        assert c.post("/api/admin/players/dev:p1/tank/take", headers=h, json={"tank_id": "tank_2"}).status_code == 403
        # пропуск
        c.post("/api/admin/players/dev:p1/pass", headers=boss, json={"pass_id": "pryde_plus_s1"})
        r = c.post("/api/admin/players/dev:p1/pass/revoke", headers=boss, json={"pass_id": "pryde_plus_s1"})
        assert r.json()["passes"][0]["owned"] is False


def test_donation_counter(monkeypatch):
    from fastapi.testclient import TestClient
    from app import main, auth, streams, claims, donations
    from app.db import LineOrder, StarPayment
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    SL = sessionmaker(bind=engine, expire_on_commit=False)
    for m in (main, streams, claims, donations):
        monkeypatch.setattr(m, "SessionLocal", SL)
    monkeypatch.setattr(main, "init_db", lambda: Base.metadata.create_all(engine))
    monkeypatch.setattr(auth, "ADMIN_IDS", {"dev:boss"})
    boss = {"X-Player-Id": "boss"}
    with TestClient(main.app) as c:
        for u in ("boss", "a", "b"):
            c.get("/api/state", headers={"X-Player-Id": u})
        with SL() as db, db.begin():
            db.add(LineOrder(player_id="dev:a", uah=100, amount=Decimal(200), status="done", created_at=T0, resolved_at=T0))
            db.add(LineOrder(player_id="dev:a", uah=500, amount=Decimal(1000), status="paid", created_at=T0))   # не зачислен — не считается
            db.add(StarPayment(charge_id="x1", player_id="dev:b", payload="p", amount=250, created_at=T0))
        r = c.post("/api/admin/players/dev:b/donations", headers=boss, json={"uah": 300, "note": "донат на стриме"})
        assert r.json()["donated"] == {"uah": 300, "stars": 250, "count": 2}
        assert {h["kind"] for h in r.json()["donations"]} == {"manual", "stars"}
        s = c.get("/api/admin/donations", headers=boss).json()
        assert (s["uah"], s["stars"], s["donors"]) == (400, 250, 2) and s["top"][0]["id"] == "dev:b"
        lst = c.get("/api/admin/players", headers=boss, params={"sort": "donate"}).json()["players"]
        assert [p["id"] for p in lst][:2] == ["dev:b", "dev:a"] and lst[1]["donated"]["uah"] == 100
        mid = next(h["id"] for h in r.json()["donations"] if h["kind"] == "manual")
        r = c.post(f"/api/admin/donations/{mid}/delete", headers=boss)
        assert r.json()["donated"]["uah"] == 0
        assert c.get("/api/admin/donations", headers={"X-Player-Id": "a"}).status_code == 403


def test_santa_milestone(db):
    s = CATALOG.items["container_santa"]
    assert "price" not in s
    assert [(d.get("item") or d.get("amount"), d["chance"]) for d in s["use"]["drops"]] == \
        [("container_mega", 5), ("cert_box", 5), ("12750", 5), ("100", 85)]
    eco.change_item(db, PID, "container_pride", 25, "grant", "test", T0)
    bonuses = []
    for _ in range(25):
        r = eco.open_container(db, PID, "container_pride", T0, rng=lambda k: 0)
        bonuses += r["bonus"]
    assert len(bonuses) == 2 and bonuses[0]["item"] == "container_santa"
    assert eco._item_qty(db, PID, "container_santa") == 2
    st = eco.milestones_status(db, PID)
    assert st == [{"id": "santa", "value": 1, "every": 12, "total": 25}]
    r = eco.open_container(db, PID, "container_santa", T0, rng=lambda k: 9999)   # последний слот: 100 прайд
    assert r["reward"]["amount"] == "100" and r["bonus"] == []
    with pytest.raises(eco.EconomyError):
        eco.buy_item(db, PID, "container_santa", 1, T0)                         # не продаётся


def test_withdraw_currency(monkeypatch):
    from fastapi.testclient import TestClient
    from app import main, auth, streams, claims, donations
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    SL = sessionmaker(bind=engine, expire_on_commit=False)
    for m in (main, streams, claims, donations):
        monkeypatch.setattr(m, "SessionLocal", SL)
    monkeypatch.setattr(main, "init_db", lambda: Base.metadata.create_all(engine))
    monkeypatch.setattr(auth, "ADMIN_IDS", {"dev:boss"})
    boss, h = {"X-Player-Id": "boss"}, {"X-Player-Id": "p1"}
    prem = next(c for c in CATALOG.raw["currencies"] if c["id"] == "premium")
    assert prem["withdraw"]["min"] == 10080 and "1 минута" in prem["info"]
    assert next(c for c in CATALOG.raw["currencies"] if c["id"] == "gold")["withdraw"]["min"] == 1250
    with TestClient(main.app) as c:
        c.get("/api/state", headers=boss); c.get("/api/state", headers=h)
        c.post("/api/admin/grant", headers=boss, json={"player_id": "dev:p1", "asset": "premium", "amount": "12000"})
        w = lambda cur, amt, note="Blitz_nick": c.post("/api/withdraw", headers=h, json={"currency": cur, "amount": amt, "note": note})
        assert w("premium", 10079).status_code == 400                 # меньше минимума
        assert w("premium", 10080, "").status_code == 400             # без аккаунта
        assert w("line", 100).status_code == 400                      # лайны не выводятся
        assert w("gold", 1250).status_code == 409                     # нет голды
        r = w("premium", 10080)
        assert r.status_code == 200 and r.json()["claim"]["item_name"] == "Вывод 10080 ПРЕМИУМ"
        assert c.get("/api/state", headers=h).json()["balances"]["premium"] == "1920"
        cid = r.json()["claim"]["id"]
        lst = c.get("/api/admin/claims", headers=boss).json()
        assert lst["claims"][0]["amount"] == "10080" and lst["claims"][0]["player_note"] == "Blitz_nick"
        c.post(f"/api/admin/claims/{cid}/reject", headers=boss, json={})
        assert c.get("/api/state", headers=h).json()["balances"]["premium"] == "12000"   # вернули


def test_fan_container_and_coin():
    assert any(c["id"] == "fan" and c["name"] == "ФАНАТ" for c in CATALOG.raw["currencies"])
    d = CATALOG.items["container_fan"]["use"]["drops"]
    got = [(x["currency"], x.get("amount") or (x["min"], x["max"]), x["chance"]) for x in d]
    assert got == [("pride", "2000", 4), ("pride", "100", 6), ("pride", "500", 15), ("pride", "250", 30), ("fan", (1, 10), 45)]


def test_clicker_rate_limit(db):
    r = eco.clicker_taps(db, PID, 10, T0)                       # копилка на старте: 8×5 = 40
    assert r["accepted"] == 10 and bal(db, "fan") == Decimal("1.0")
    r = eco.clicker_taps(db, PID, 100, T0)                      # осталось 30
    assert r["accepted"] == 30 and bal(db, "fan") == Decimal("4.0")
    r = eco.clicker_taps(db, PID, 100, T0 + timedelta(seconds=1))   # за секунду +8
    assert r["accepted"] == 8
    r = eco.clicker_taps(db, PID, 3, T0 + timedelta(seconds=60))    # копилка не больше 40
    assert r["accepted"] == 3 and r["total_taps"] == 51


def test_use_many(db):
    eco.change_item(db, PID, "cert_jikis", 17, "grant", "test", T0)
    r = eco.use_many(db, PID, "cert_jikis", 0, T0)               # «использовать все»: 17 // 5 = 3
    assert r["times"] == 3 and eco._item_qty(db, PID, "container_jikis") == 3 and eco._item_qty(db, PID, "cert_jikis") == 2
    with pytest.raises(eco.EconomyError):
        eco.use_many(db, PID, "container_jikis", 5, T0)          # всего 3
    eco.change_item(db, PID, "container_kroha", 6, "grant", "test", T0)
    r = eco.use_many(db, PID, "container_kroha", 5, T0)
    assert len(r["results"]) == 5 and r["left"] == 1
    eco.change_item(db, PID, "container_pride", 12, "grant", "test", T0)
    eco.use_many(db, PID, "container_pride", 10, T0)
    eco.use_many(db, PID, "container_pride", 2, T0)
    assert eco._item_qty(db, PID, "container_santa") == 1        # шкала считает и массовые открытия
    eco.change_item(db, PID, "container_rain", 5, "grant", "test", T0)
    with pytest.raises(eco.EconomyError):
        eco.use_many(db, PID, "container_rain", 5, T0)           # с танком — только по одному


def test_purchase_stats(db):
    eco.change_balance(db, PID, "line", Decimal(100), "grant", "test", T0)
    eco.buy_item(db, PID, "container_kroha", 3, T0)
    eco.buy_item(db, PID, "container_kroha", 2, T0)
    eco.buy_item(db, PID, "container_pride", 1, T0)
    st = eco.purchase_stats(db, None)["items"]
    k = next(r for r in st if r["item_id"] == "container_kroha")
    assert (k["qty"], k["purchases"], k["buyers"], k["spent"], k["currency"]) == (5, 2, 1, "15", "line")
    assert st[0]["category"] == "containers"
    assert next(r for r in st if r["item_id"] == "container_pride")["spent"] == "40"


def test_wheel_and_tree(db):
    w = CATALOG.wheel
    assert w["cost"] == {"currency": "fan", "amount": "10"} and len(w["segments"]) == 10
    assert all(x["chance"] == 10 for x in w["segments"])
    assert {x["item"] for x in w["segments"]} == {i for i, it in CATALOG.items.items() if it["category"] == "yalynka"}
    assert sum(1 for i in CATALOG.items.values() if i["category"] == "yalynka") == 10
    assert len(CATALOG.tree["slots"]) == 10
    with pytest.raises(eco.EconomyError) as e:
        eco.spin_wheel(db, PID, T0)                                   # нет ФАНАТА
    assert e.value.code == "insufficient_funds"
    eco.change_balance(db, PID, "fan", Decimal(25), "grant", "test", T0)
    r = eco.spin_wheel(db, PID, T0, rng=lambda k: 0)
    assert r["item"] == "orn_opxuge9l" and bal(db, "fan") == 15
    eco.spin_wheel(db, PID, T0, rng=lambda k: 9999)                   # последний сегмент
    assert eco._item_qty(db, PID, "orn_stahim0105") == 1
    # повесить, заменить, снять
    eco.tree_place(db, PID, 9, "orn_opxuge9l", T0)
    assert eco._item_qty(db, PID, "orn_opxuge9l") == 0 and eco.tree_state(db, PID)[9] == "orn_opxuge9l"
    with pytest.raises(eco.EconomyError):
        eco.tree_place(db, PID, 0, "orn_opxuge9l", T0)                # второго такого нет
    eco.tree_place(db, PID, 9, "orn_stahim0105", T0)                  # замена — старый вернулся на склад
    assert eco._item_qty(db, PID, "orn_opxuge9l") == 1 and eco.tree_state(db, PID)[9] == "orn_stahim0105"
    eco.tree_place(db, PID, 9, None, T0)                              # снять
    assert eco._item_qty(db, PID, "orn_stahim0105") == 1 and eco.tree_state(db, PID)[9] is None
    with pytest.raises(eco.EconomyError):
        eco.tree_place(db, PID, 0, "cert_pride", T0)                  # не игрушка
    with pytest.raises(eco.EconomyError):
        eco.tree_place(db, PID, 10, "orn_stahim0105", T0)             # нет такого слота


def test_announcements(monkeypatch):
    from fastapi.testclient import TestClient
    from app import main, auth, streams, claims, donations, announcements, bot
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    SL = sessionmaker(bind=engine, expire_on_commit=False)
    for m in (main, streams, claims, donations, announcements):
        monkeypatch.setattr(m, "SessionLocal", SL)
    monkeypatch.setattr(main, "init_db", lambda: Base.metadata.create_all(engine))
    monkeypatch.setattr(auth, "ADMIN_IDS", {"dev:boss"})
    boss, h = {"X-Player-Id": "boss"}, {"X-Player-Id": "p1"}
    with TestClient(main.app) as c:
        c.get("/api/state", headers=boss)
        assert c.post("/api/admin/announcements", headers=h, json={"text": "x"}).status_code == 403
        assert c.post("/api/admin/announcements", headers=boss, json={"text": "Ёлка!", "notify": True}).status_code == 400  # нет бота
        r = c.post("/api/admin/announcements", headers=boss, json={"text": "🎄 В игре появилась Ялинка!", "notify": False})
        aid = r.json()["announcements"][0]["id"]
        news = c.get("/api/state", headers=h).json()["news"]
        assert news[0]["text"] == "🎄 В игре появилась Ялинка!"
        c.post(f"/api/admin/announcements/{aid}/hide", headers=boss)
        assert c.get("/api/state", headers=h).json()["news"] == []
        # с ботом: создаётся рассылка
        monkeypatch.setattr(bot, "BOT_TOKEN", "1:x")
        sent = []

        async def fake_send(bid, ids, text, stream=None):
            sent.append((bid, ids, text))
        monkeypatch.setattr(streams, "_send_all", fake_send)
        r = c.post("/api/admin/announcements", headers=boss, json={"text": "Новый контейнер!", "in_game": False, "notify": True})
        a = r.json()["announcements"][0]
        assert a["broadcast"]["status"] == "sending" and a["in_game"] is False
        assert sent and sent[0][2] == "📢 Новый контейнер!"


def test_xp_levels_math():
    from app import progression as pg
    assert pg.level_info(Decimal(0))["level"] == 0
    li = pg.level_info(Decimal("999.99"))
    assert li["level"] == 0 and li["xp_for_next"] == 1000
    li = pg.level_info(Decimal("2500"))
    assert li["level"] == 2 and li["xp_in_level"] == 500
    assert pg.xp_for_currency("line", Decimal(1), "grant") == 10
    assert pg.xp_for_currency("fan", Decimal("0.1"), "clicker") == Decimal("0.01")
    assert pg.xp_for_currency("pride", Decimal(100), "open") == 0
    assert pg.xp_for_currency("line", Decimal(5), "claim_refund") == 0


def test_xp_from_coins(db):
    from app.db import Player
    p = db.get(Player, PID)
    start = Decimal(p.xp or 0)
    eco.change_balance(db, PID, "fan", Decimal(10), "clicker", None, T0)        # 10 фанат = 1 XP
    eco.change_balance(db, PID, "line", Decimal(5), "grant", None, T0)          # 5 лайн = 50 XP
    eco.change_balance(db, PID, "line", Decimal(-5), "buy", None, T0)           # трата не отнимает опыт
    db.flush()
    assert Decimal(db.get(Player, PID).xp) - start == 51
    eco.change_balance(db, PID, "line", Decimal(100), "grant", None, T0)        # +1000 XP -> уровень 1
    assert db.get(Player, PID).level == 1


def test_level_rewards(db, monkeypatch):
    from app import progression as pg
    from app.db import Player
    monkeypatch.setitem(CATALOG.progression, "level_rewards", {"1": [{"currency": "pride", "amount": 7}]})
    before = bal(db, "pride")
    eco.change_balance(db, PID, "line", Decimal(100), "grant", None, T0)
    eco.change_balance(db, PID, "line", Decimal(1), "grant", None, T0)          # повторно награда не выдаётся
    assert bal(db, "pride") - before == 7 and db.get(Player, PID).level == 1


def test_profile_avatar_referrals_rating(monkeypatch):
    from fastapi.testclient import TestClient
    from app import main, streams, claims, donations, announcements, progression, bot
    from app.db import BotSubscriber
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    SL = sessionmaker(bind=engine, expire_on_commit=False)
    for m in (main, streams, claims, donations, announcements, progression):
        monkeypatch.setattr(m, "SessionLocal", SL)
    monkeypatch.setattr(main, "init_db", lambda: Base.metadata.create_all(engine))
    monkeypatch.setattr(bot, "BOT_USERNAME", "prydeblitz_bot")
    progression._rating_cache.clear()
    h = {"X-Player-Id": "p1"}
    with TestClient(main.app) as c:
        st = c.get("/api/state", headers=h).json()["profile"]
        assert st["avatar"] == "av_king" and st["level"] == 0 and st["xp_for_next"] == "1000"
        st = c.post("/api/profile/avatar", headers=h, json={"avatar": "av_cool"}).json()["profile"]
        assert st["avatar"] == "av_cool"
        assert c.post("/api/profile/avatar", headers=h, json={"avatar": "nope"}).status_code == 400
        with SL() as db, db.begin():
            for tid in ("tg:100", "tg:200"):
                eco.get_or_create_player(db, tid, T0)
        now = eco.utcnow()
        assert progression.ref_link("tg:100") == "https://t.me/prydeblitz_bot?start=100"
        assert progression.register_referral(100, "100", None, "Я", now) is None          # сам себя
        assert progression.register_referral(200, "100", None, "B", now) is None          # уже играет
        assert progression.register_referral(999, "555", None, "X", now) is None          # нет такого пригласившего
        r = progression.register_referral(301, "100", "u301", "Петя", now)
        assert r == {"referrer_chat": 100, "total": 1, "name": "Петя"}
        assert progression.register_referral(301, "100", None, None, now) is None         # повторный /start
        assert progression.register_referral(301, "200", None, None, now) is None         # уже засчитан другому
        with SL() as db, db.begin():                                                       # старый пользователь бота
            db.add(BotSubscriber(chat_id=302, started_at=now - timedelta(days=3), active=True))
        assert progression.register_referral(302, "200", None, None, now) is None
        progression.register_referral(303, "200", None, "C", now + timedelta(seconds=1))
        progression.register_referral(304, "200", None, "D", now + timedelta(seconds=2))
        progression.register_referral(305, "100", None, "E", now + timedelta(seconds=3))   # 2:2, но 200 раньше? нет — 200 набрал 2 в +2с, 100 в +3с
        d = progression.rating(SL(), "tg:100")
        assert [(r["rank"], r["invited"]) for r in d["top"]] == [(1, 2), (2, 2)]
        assert d["top"][0]["me"] is False and d["top"][1]["me"] is True
        with SL() as db:
            from app.db import Player
            assert db.get(Player, "tg:301").referred_by == "tg:100"
        txt = progression.rating_text(10)
        assert "🥇 1." in txt and "2 приглашённых" in txt


def test_bonus_codes(monkeypatch):
    from fastapi.testclient import TestClient
    from app import main, auth, streams, claims, donations, announcements, progression, bonus
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    SL = sessionmaker(bind=engine, expire_on_commit=False)
    for m in (main, streams, claims, donations, announcements, progression, bonus):
        monkeypatch.setattr(m, "SessionLocal", SL)
    monkeypatch.setattr(main, "init_db", lambda: Base.metadata.create_all(engine))
    monkeypatch.setattr(auth, "ADMIN_IDS", {"dev:boss"})
    bonus._fails.clear()
    boss = {"X-Player-Id": "boss"}
    P = lambda u: {"X-Player-Id": u}
    with TestClient(main.app) as c:
        for u in ("p1", "p2", "p3"):
            c.get("/api/state", headers=P(u))
        assert c.post("/api/admin/bonus", headers=P("p1"), json={"code": "X1X", "max_activations": 1, "rewards": [{"xp": 5}]}).status_code == 403
        rw = [{"currency": "gold", "amount": "100"}, {"item": "container_pride", "qty": 2}, {"xp": 250}]
        r = c.post("/api/admin/bonus", headers=boss, json={"code": "PRYDE2026", "max_activations": 2, "rewards": rw})
        code = r.json()["codes"][0]
        assert (code["max"], code["used"], code["left"], code["status"]) == (2, 0, 2, "active")
        assert c.post("/api/admin/bonus", headers=boss, json={"code": "pryde2026", "max_activations": 1, "rewards": rw}).status_code == 409
        assert c.post("/api/admin/bonus", headers=boss, json={"code": "EMPTY", "max_activations": 1, "rewards": []}).status_code == 400
        # игрок: регистр не важен
        st = c.post("/api/bonus/activate", headers=P("p1"), json={"code": " pryde2026 "}).json()
        assert st["result"]["bonus"]["message"].startswith("Поздравляем!")
        assert st["balances"]["gold"] == "100" and st["inventory"]["container_pride"] == 2 and st["profile"]["xp"].startswith("250")   # + копейки от дохода танков
        r = c.post("/api/bonus/activate", headers=P("p1"), json={"code": "PRYDE2026"})
        assert r.status_code == 409 and r.json()["message"] == "Вы уже активировали этот бонус-код"
        assert c.get("/api/state", headers=P("p1")).json()["balances"]["gold"] == "100"   # повторно не начислено
        assert c.post("/api/bonus/activate", headers=P("p2"), json={"code": "PRYDE2026"}).status_code == 200
        r = c.post("/api/bonus/activate", headers=P("p3"), json={"code": "PRYDE2026"})
        assert r.json()["message"] == "Срок действия бонус-кода истёк или все активации использованы"
        r = c.post("/api/bonus/activate", headers=P("p3"), json={"code": "NOPE"})
        assert r.status_code == 404 and r.json()["message"] == "Такого бонус-кода не существует"
        # админ: отключить, добавить активаций, изменить награду
        cid = code["id"]
        c.put(f"/api/admin/bonus/{cid}", headers=boss, json={"active": False, "remaining": 5})
        r = c.post("/api/bonus/activate", headers=P("p3"), json={"code": "PRYDE2026"})
        assert r.json()["message"] == "Данный бонус-код временно отключён"
        d = c.put(f"/api/admin/bonus/{cid}", headers=boss, json={"active": True, "rewards": [{"currency": "line", "amount": "1"}]}).json()
        assert (d["codes"][0]["max"], d["codes"][0]["left"], d["codes"][0]["status"]) == (7, 5, "active")
        st = c.post("/api/bonus/activate", headers=P("p3"), json={"code": "PRYDE2026"}).json()
        assert st["balances"]["line"].startswith("1") and st["profile"]["xp"].startswith("10")   # 1 Лайн = 10 XP
        h = c.get(f"/api/admin/bonus/history?code_id={cid}", headers=boss).json()
        assert h["total"] == 3 and h["history"][0]["player_id"] == "dev:p3"
        c.delete(f"/api/admin/bonus/{cid}", headers=boss)
        assert c.get("/api/admin/bonus", headers=boss).json()["codes"] == []
        assert c.get("/api/admin/bonus/history", headers=boss).json()["total"] == 3   # история осталась
        # подбор кодов ограничен
        for _ in range(8):
            c.post("/api/bonus/activate", headers=P("p2"), json={"code": "GUESS"})
        assert c.post("/api/bonus/activate", headers=P("p2"), json={"code": "GUESS"}).status_code == 429


def test_bonus_last_activation_race():
    """Две одновременные активации последнего кода в PostgreSQL проверяются отдельно; здесь —
    что атомарный UPDATE не даёт превысить лимит даже если проверки уже пройдены."""
    from app import bonus
    from app.db import BonusCode
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine)()
    for pid in ("dev:a", "dev:b"):
        eco.get_or_create_player(s, pid, T0)
    s.add(BonusCode(code="ONE", code_key="ONE", rewards='[{"xp": "1"}]', max_activations=1, used=0,
                    active=True, created_by="t", created_at=T0))
    s.commit()
    bonus.activate(s, "dev:a", "one", T0)
    s.execute(__import__("sqlalchemy").text("UPDATE bonus_codes SET used = 1"))
    with pytest.raises(eco.EconomyError) as e:
        bonus.activate(s, "dev:b", "ONE", T0)
    assert e.value.message == bonus.MSG["exhausted"]
