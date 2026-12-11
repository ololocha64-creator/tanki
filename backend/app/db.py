"""База данных: PostgreSQL в проде (DATABASE_URL), SQLite по умолчанию для разработки."""
from __future__ import annotations

import os
from datetime import datetime

from sqlalchemy import (
    BigInteger, Boolean, DateTime, ForeignKey, Integer, Numeric, String, Text, UniqueConstraint, create_engine,
    inspect, text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./game.db")
for _prefix in ("postgres://", "postgresql://"):  # Railway/Heroku-формат -> драйвер psycopg 3
    if DATABASE_URL.startswith(_prefix):
        DATABASE_URL = DATABASE_URL.replace(_prefix, "postgresql+psycopg://", 1)

engine = create_engine(
    DATABASE_URL,
    connect_args={"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {},
    pool_pre_ping=True,
)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)

AMOUNT = Numeric(24, 8)  # точные дроби: 0.1 Лайна в сутки не теряются на округлении float


class Base(DeclarativeBase):
    pass


class Player(Base):
    __tablename__ = "players"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime)
    nickname: Mapped[str | None] = mapped_column(String(32), nullable=True)
    nickname_key: Mapped[str | None] = mapped_column(String(32), nullable=True, unique=True)  # для уникальности без учёта регистра
    tg_username: Mapped[str | None] = mapped_column(String(64), nullable=True)
    first_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # развитие игрока (у старых записей колонки появятся с NULL — код считает NULL как 0/по умолчанию)
    xp = mapped_column(Numeric(24, 8), nullable=True)
    level: Mapped[int | None] = mapped_column(Integer, nullable=True)
    avatar: Mapped[str | None] = mapped_column(String(32), nullable=True)
    referred_by: Mapped[str | None] = mapped_column(String(64), nullable=True)


class NicknameLog(Base):
    """История ников: кто, когда и на что поменял."""
    __tablename__ = "nickname_log"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    player_id: Mapped[str] = mapped_column(ForeignKey("players.id"), index=True)
    old_nickname: Mapped[str | None] = mapped_column(String(32), nullable=True)
    new_nickname: Mapped[str] = mapped_column(String(32))
    changed_by: Mapped[str] = mapped_column(String(64))   # id игрока или админа
    created_at: Mapped[datetime] = mapped_column(DateTime)


class Balance(Base):
    __tablename__ = "balances"
    __table_args__ = (UniqueConstraint("player_id", "currency"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    player_id: Mapped[str] = mapped_column(ForeignKey("players.id"), index=True)
    currency: Mapped[str] = mapped_column(String(32))
    amount = mapped_column(AMOUNT, default=0)


class InventoryItem(Base):
    __tablename__ = "inventory"
    __table_args__ = (UniqueConstraint("player_id", "item_id"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    player_id: Mapped[str] = mapped_column(ForeignKey("players.id"), index=True)
    item_id: Mapped[str] = mapped_column(String(64))
    quantity: Mapped[int] = mapped_column(Integer, default=0)


class PlayerTank(Base):
    __tablename__ = "player_tanks"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    player_id: Mapped[str] = mapped_column(ForeignKey("players.id"), index=True)
    tank_id: Mapped[str] = mapped_column(String(64))
    level: Mapped[int] = mapped_column(Integer, default=1)
    acquired_at: Mapped[datetime] = mapped_column(DateTime)
    last_accrual_at: Mapped[datetime] = mapped_column(DateTime)
    total_earned = mapped_column(AMOUNT, default=0)
    # дробный остаток меньше 0.00000001, перенесённый на следующее начисление (ничего не теряется)
    accrual_remainder = mapped_column(Numeric(30, 18), default=0)


class UpgradeLog(Base):
    __tablename__ = "upgrade_log"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    player_id: Mapped[str] = mapped_column(ForeignKey("players.id"), index=True)
    player_tank_id: Mapped[int] = mapped_column(ForeignKey("player_tanks.id"))
    tank_id: Mapped[str] = mapped_column(String(64))
    from_level: Mapped[int] = mapped_column(Integer)
    to_level: Mapped[int] = mapped_column(Integer)
    cost_currency: Mapped[str] = mapped_column(String(32))
    cost_amount = mapped_column(AMOUNT)
    created_at: Mapped[datetime] = mapped_column(DateTime)


class Transaction(Base):
    """Журнал всех движений валют и предметов — для аудита и разбора спорных случаев."""
    __tablename__ = "transactions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    player_id: Mapped[str] = mapped_column(ForeignKey("players.id"), index=True)
    kind: Mapped[str] = mapped_column(String(32))       # accrual | upgrade | grant | use
    asset: Mapped[str] = mapped_column(String(64))      # id валюты или предмета
    delta = mapped_column(AMOUNT)
    ref: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime)


class BotSubscriber(Base):
    """Кто нажал /start у бота — им уходят уведомления о стримах."""
    __tablename__ = "bot_subscribers"
    chat_id = mapped_column(BigInteger, primary_key=True)
    username: Mapped[str | None] = mapped_column(String(64), nullable=True)
    first_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime)
    active: Mapped[bool] = mapped_column(Boolean, default=True)   # False — пользователь заблокировал бота


class StreamState(Base):
    __tablename__ = "stream_state"
    stream_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    live: Mapped[bool] = mapped_column(Boolean, default=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class Broadcast(Base):
    __tablename__ = "broadcasts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    stream_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    text = mapped_column(Text)
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime)
    status: Mapped[str] = mapped_column(String(16), default="sending")   # sending | done
    total: Mapped[int] = mapped_column(Integer, default=0)
    sent: Mapped[int] = mapped_column(Integer, default=0)
    failed: Mapped[int] = mapped_column(Integer, default=0)


class PrizeClaim(Base):
    """Заявка на приз, который выдаётся вручную через поддержку (например, «Пас»)."""
    __tablename__ = "prize_claims"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    player_id: Mapped[str] = mapped_column(ForeignKey("players.id"), index=True)
    item_id: Mapped[str] = mapped_column(String(64))                                 # id предмета или валюты (вывод)
    amount = mapped_column(AMOUNT, nullable=True)                                    # для вывода валюты — сколько
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)   # pending | done | rejected
    player_note: Mapped[str | None] = mapped_column(String(200), nullable=True)      # аккаунт, который указал игрок
    admin_note: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    resolved_by: Mapped[str | None] = mapped_column(String(64), nullable=True)


class SupportLink(Base):
    """Связь «сообщение у админа» -> «чат игрока», чтобы ответ админа (reply) ушёл нужному игроку."""
    __tablename__ = "support_links"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    admin_chat_id = mapped_column(BigInteger, index=True)
    admin_message_id: Mapped[int] = mapped_column(Integer, index=True)
    player_chat_id = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime)


class PlayerPass(Base):
    """Купленный (или выданный админом) пропуск и сколько наград из него уже забрано."""
    __tablename__ = "player_passes"
    __table_args__ = (UniqueConstraint("player_id", "pass_id"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    player_id: Mapped[str] = mapped_column(ForeignKey("players.id"), index=True)
    pass_id: Mapped[str] = mapped_column(String(64))
    purchased_at: Mapped[datetime] = mapped_column(DateTime)
    claimed: Mapped[int] = mapped_column(Integer, default=0)
    source: Mapped[str] = mapped_column(String(32))            # stars | admin:<id>
    charge_id: Mapped[str | None] = mapped_column(String(512), nullable=True)   # id платежа Telegram бывает длиннее 128


class StarPayment(Base):
    """Платёж Telegram Stars. charge_id уникален — повторная доставка обновления не выдаст товар дважды."""
    __tablename__ = "star_payments"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    charge_id: Mapped[str] = mapped_column(String(512), unique=True)
    player_id: Mapped[str] = mapped_column(String(64), index=True)
    payload: Mapped[str] = mapped_column(String(256))
    amount: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime)


class LineOrder(Base):
    """Заказ на покупку Лайнов за гривны. Деньги приходят на карту, админ подтверждает и зачисляет."""
    __tablename__ = "line_orders"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    player_id: Mapped[str] = mapped_column(String(64), index=True)
    uah: Mapped[int] = mapped_column(Integer)
    amount = mapped_column(AMOUNT)
    status: Mapped[str] = mapped_column(String(16), default="created", index=True)   # created | paid | done | rejected
    created_at: Mapped[datetime] = mapped_column(DateTime)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    resolved_by: Mapped[str | None] = mapped_column(String(64), nullable=True)


class ManualDonation(Base):
    """Донат, пришедший мимо игры (стрим, перевод) — админ записывает вручную."""
    __tablename__ = "manual_donations"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    player_id: Mapped[str] = mapped_column(ForeignKey("players.id"), index=True)
    uah: Mapped[int] = mapped_column(Integer)
    note: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime)


class PlayerCounter(Base):
    """Прогресс игрока по шкалам (например, сколько контейнеров «Прайд» открыто к следующей «САНТА»)."""
    __tablename__ = "player_counters"
    __table_args__ = (UniqueConstraint("player_id", "key"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    player_id: Mapped[str] = mapped_column(ForeignKey("players.id"), index=True)
    key: Mapped[str] = mapped_column(String(64))
    value: Mapped[int] = mapped_column(Integer, default=0)
    total: Mapped[int] = mapped_column(Integer, default=0)


class ClickerState(Base):
    """Снежный шар: «копилка» допустимых нажатий (token bucket) и общее число нажатий."""
    __tablename__ = "clicker_state"
    player_id: Mapped[str] = mapped_column(ForeignKey("players.id"), primary_key=True)
    last_at: Mapped[datetime] = mapped_column(DateTime)
    allowance = mapped_column(Numeric(12, 3), default=0)
    total: Mapped[int] = mapped_column(Integer, default=0)


class TreeSlot(Base):
    """Игрушка, повешенная на ёлку игрока (слот 0..9)."""
    __tablename__ = "tree_slots"
    __table_args__ = (UniqueConstraint("player_id", "slot"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    player_id: Mapped[str] = mapped_column(ForeignKey("players.id"), index=True)
    slot: Mapped[int] = mapped_column(Integer)
    item_id: Mapped[str] = mapped_column(String(64))


class Announcement(Base):
    """Объявление от админа: плашка в игре и/или рассылка в бота."""
    __tablename__ = "announcements"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    text = mapped_column(Text)
    in_game: Mapped[bool] = mapped_column(Boolean, default=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    broadcast_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime)


class Referral(Base):
    """Приглашение: один приглашённый засчитывается только один раз (unique invited_id)."""
    __tablename__ = "referrals"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    invited_id: Mapped[str] = mapped_column(String(64), unique=True)
    referrer_id: Mapped[str] = mapped_column(String(64), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime)


class BonusCode(Base):
    """Бонус-код от админа. used увеличивается атомарно (UPDATE ... WHERE used < max_activations)."""
    __tablename__ = "bonus_codes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(32))
    code_key: Mapped[str] = mapped_column(String(32), unique=True)   # в верхнем регистре — без учёта регистра
    rewards = mapped_column(Text)                                    # JSON-список наград
    max_activations: Mapped[int] = mapped_column(Integer)
    used: Mapped[int] = mapped_column(Integer, default=0)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime)


class BonusActivation(Base):
    """Активация кода игроком: один игрок — один раз на код (unique code_id + player_id)."""
    __tablename__ = "bonus_activations"
    __table_args__ = (UniqueConstraint("code_id", "player_id"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code_id: Mapped[int] = mapped_column(Integer, index=True)
    code: Mapped[str] = mapped_column(String(32))        # текст кода на момент активации (история сохраняется после удаления)
    player_id: Mapped[str] = mapped_column(String(64), index=True)
    rewards = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime)


def init_db() -> None:
    Base.metadata.create_all(engine)
    _add_missing_columns()


def _add_missing_columns() -> None:
    """Простая миграция: добавляет новые колонки в уже существующие таблицы (данные не трогает)."""
    insp = inspect(engine)
    with engine.begin() as conn:
        for table in Base.metadata.sorted_tables:
            if not insp.has_table(table.name):
                continue
            cols = {c["name"]: c for c in insp.get_columns(table.name)}
            existing = set(cols)
            for col in table.columns:
                if col.name in existing:
                    # расширение строковых колонок (Postgres хранит длину строго)
                    want = getattr(col.type, "length", None)
                    have = getattr(cols[col.name]["type"], "length", None)
                    if engine.dialect.name == "postgresql" and want and have and have < want:
                        conn.execute(text(f'ALTER TABLE {table.name} ALTER COLUMN {col.name} TYPE VARCHAR({want})'))
                        print(f"migration: {table.name}.{col.name} varchar({have}) -> varchar({want})", flush=True)
                    continue
                ddl = col.type.compile(dialect=engine.dialect)
                conn.execute(text(f'ALTER TABLE {table.name} ADD COLUMN {col.name} {ddl}'))
                print(f"migration: {table.name}.{col.name} added", flush=True)
        conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_players_nickname_key ON players (nickname_key)"))
