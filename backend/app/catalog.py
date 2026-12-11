"""Загрузка и проверка каталога (валюты, предметы, танки)."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

CATALOG_PATH = Path(os.getenv("CATALOG_PATH", Path(__file__).with_name("catalog.json")))


@dataclass(frozen=True)
class TankLevel:
    level: int
    income_per_day: Decimal
    cost_currency: str | None = None
    cost_amount: Decimal | None = None  # цена перехода НА этот уровень


@dataclass(frozen=True)
class TankDef:
    id: str
    name: str
    image: str | None
    income_currency: str
    levels: dict[int, TankLevel]

    @property
    def max_level(self) -> int:
        return max(self.levels)


@dataclass
class Catalog:
    raw: dict
    currencies: dict[str, dict] = field(default_factory=dict)
    categories: dict[str, dict] = field(default_factory=dict)
    items: dict[str, dict] = field(default_factory=dict)
    tanks: dict[str, TankDef] = field(default_factory=dict)
    starter: dict = field(default_factory=dict)
    streams: dict[str, dict] = field(default_factory=dict)
    exchange: dict[tuple, dict] = field(default_factory=dict)

    def raw_tank(self, tank_id: str) -> dict:
        return next((t for t in self.raw.get("tanks", []) if t["id"] == tank_id), {})
    passes: dict[str, dict] = field(default_factory=dict)
    milestones: list[dict] = field(default_factory=list)
    wheel: dict | None = None
    tree: dict | None = None
    progression: dict = field(default_factory=dict)


def rarity(chance) -> str:
    c = Decimal(str(chance))
    if c <= 1: return "gold"
    if c <= 5: return "red"
    if c <= 10: return "pink"
    if c <= 20: return "purple"
    if c <= 30: return "blue"
    return "common"


def _public(raw: dict) -> dict:  # noqa: C901
    """Каталог для клиента: без служебных полей; у наград контейнеров — шанс и редкость (цвет)."""
    import copy
    pub = copy.deepcopy({k: v for k, v in raw.items() if not k.startswith("_") and k not in ("streams",)})
    for it in pub.get("items", []):
        use = it.get("use") or {}
        for d in use.get("drops", []):
            d["rarity"] = rarity(d["chance"])
    return pub


def load_catalog(path: Path = CATALOG_PATH) -> Catalog:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    cat = Catalog(raw=_public(raw))
    cat.currencies = {c["id"]: c for c in raw["currencies"]}
    cat.categories = {c["id"]: c for c in raw["item_categories"]}

    for it in raw["items"]:
        if it["category"] not in cat.categories:
            raise ValueError(f"Предмет {it['id']}: неизвестная категория {it['category']}")
        price = it.get("price")
        if price and (price["currency"] not in cat.currencies or Decimal(price["amount"]) <= 0):
            raise ValueError(f"Предмет {it['id']}: неверная цена")
        cat.items[it["id"]] = it
    for it in cat.items.values():
        use = it.get("use")
        if use and use.get("type") == "craft":
            if use.get("result") not in cat.items or int(use.get("cost", 0)) < 1 or int(use.get("result_qty", 1)) < 1:
                raise ValueError(f"Предмет {it['id']}: неверный рецепт крафта")
        if use and use.get("type") == "open":
            drops = use.get("drops") or []
            if not drops or sum(Decimal(str(d["chance"])) for d in drops) != 100:
                raise ValueError(f"Контейнер {it['id']}: сумма шансов должна быть 100%")
            for d in drops:
                if "tank" in d:
                    if d["tank"] not in {t["id"] for t in raw["tanks"]}:
                        raise ValueError(f"Контейнер {it['id']}: неизвестный танк {d['tank']}")
                elif "item" in d:
                    if d["item"] not in cat.items or int(d.get("qty", 1)) < 1:
                        raise ValueError(f"Контейнер {it['id']}: неверный предмет {d.get('item')}")
                elif d.get("currency") in cat.currencies:
                    if "amount" not in d and not (int(d["min"]) >= 1 and int(d["max"]) >= int(d["min"])):
                        raise ValueError(f"Контейнер {it['id']}: неверное количество валюты")
                else:
                    raise ValueError(f"Контейнер {it['id']}: неизвестная награда {d}")

    for t in raw["tanks"]:
        if t["income_currency"] not in cat.currencies:
            raise ValueError(f"Танк {t['id']}: неизвестная валюта дохода")
        levels: dict[int, TankLevel] = {}
        for lv in t["levels"]:
            cost = lv.get("upgrade_cost")
            if cost and cost["currency"] not in cat.currencies:
                raise ValueError(f"Танк {t['id']} ур.{lv['level']}: неизвестная валюта цены")
            levels[lv["level"]] = TankLevel(
                level=lv["level"],
                income_per_day=Decimal(lv["income_per_day"]),
                cost_currency=cost["currency"] if cost else None,
                cost_amount=Decimal(cost["amount"]) if cost else None,
            )
        if sorted(levels) != list(range(1, len(levels) + 1)):
            raise ValueError(f"Танк {t['id']}: уровни должны идти подряд с 1")
        for n in range(2, len(levels) + 1):
            if levels[n].cost_amount is None:
                raise ValueError(f"Танк {t['id']}: нет цены перехода на уровень {n}")
        cat.tanks[t["id"]] = TankDef(t["id"], t["name"], t.get("image"), t["income_currency"], levels)

    cat.streams = {st["id"]: st for st in raw.get("streams", [])}
    cat.exchange = {(e["from"], e["to"]): e for e in raw.get("exchange", [])}
    cat.passes = {ps["id"]: ps for ps in raw.get("passes", [])}
    cat.milestones = raw.get("milestones", [])
    cat.wheel = raw.get("wheel")
    if cat.wheel:
        if sum(Decimal(str(x["chance"])) for x in cat.wheel["segments"]) != 100:
            raise ValueError("Рулетка: сумма шансов должна быть 100%")
        for x in cat.wheel["segments"]:
            if x["item"] not in cat.items:
                raise ValueError(f"Рулетка: неизвестный предмет {x['item']}")
    cat.tree = raw.get("tree")
    cat.progression = pg = raw.get("progression") or {}
    if pg:
        for cur in pg.get("xp_sources", {}):
            if cur not in cat.currencies:
                raise ValueError(f"Опыт: неизвестная валюта {cur}")
        if not pg.get("levels") or any(int(x) < 1 for x in pg["levels"]) or int(pg.get("level_xp_after", 1)) < 1:
            raise ValueError("Опыт: неверные уровни")
        ids = {a["id"] for a in pg.get("avatars", [])}
        if pg.get("avatars") and pg.get("default_avatar") not in ids:
            raise ValueError("Аватары: default_avatar не найден")
        rw = [r for lst in pg.get("level_rewards", {}).values() for r in lst] + \
             [r for lst in pg.get("referral_rewards", {}).values() for r in lst]
        for r in rw:
            if ("item" in r and r["item"] not in cat.items) or ("currency" in r and r["currency"] not in cat.currencies):
                raise ValueError(f"Награда развития: неизвестно {r}")
    for m in cat.milestones:
        if m["counts_opened"] not in cat.items or m["reward"]["item"] not in cat.items or int(m["every"]) < 1:
            raise ValueError(f"Шкала {m['id']}: неверные настройки")
    for ps in cat.passes.values():
        if int(ps.get("price_stars", 0)) < 1 or not ps.get("rewards"):
            raise ValueError(f"Пропуск {ps['id']}: нет цены или наград")
        for r in ps["rewards"]:
            if ("item" in r and r["item"] not in cat.items) or ("currency" in r and r["currency"] not in cat.currencies):
                raise ValueError(f"Пропуск {ps['id']}: неизвестная награда {r}")
    for (f, t), e in cat.exchange.items():
        if f not in cat.currencies or t not in cat.currencies or int(e["give"]) < 1 or int(e["get"]) < 1:
            raise ValueError(f"Неверное правило обмена {f}->{t}")
    cat.starter = raw.get("starter", {})
    for tid in cat.starter.get("tanks", []):
        if tid not in cat.tanks:
            raise ValueError(f"starter: неизвестный танк {tid}")
    return cat


CATALOG = load_catalog()
