import os
from sqlalchemy import Column, String, Integer, Boolean, DateTime, Text, Float
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine, async_sessionmaker
from sqlalchemy.orm import DeclarativeBase
from datetime import datetime, timezone

# On Railway: set DATABASE_URL=sqlite+aiosqlite:////data/cs2_reporter.db
# (4 slashes = absolute path to the /data volume mount)
DATABASE_URL = os.getenv("DATABASE_URL", "sqlite+aiosqlite:///./cs2_reporter.db")

engine = create_async_engine(DATABASE_URL, echo=False)
AsyncSessionLocal = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


class ReportedPlayer(Base):
    __tablename__ = "reported_players"

    id = Column(Integer, primary_key=True, index=True)
    steam_id = Column(String(20), unique=True, index=True, nullable=False)
    persona_name = Column(String(255), nullable=True)
    avatar_url = Column(Text, nullable=True)
    profile_url = Column(Text, nullable=True)
    account_created = Column(Integer, nullable=True)  # Unix timestamp

    # VAC/Ban info
    vac_banned = Column(Boolean, default=False)
    number_of_vac_bans = Column(Integer, default=0)
    days_since_last_ban = Column(Integer, nullable=True)
    game_ban_count = Column(Integer, default=0)
    community_banned = Column(Boolean, default=False)

    # CS2 specific
    cs2_hours = Column(Float, nullable=True)

    # Reporter tracking
    report_reason = Column(String(255), nullable=True)
    report_notes = Column(Text, nullable=True)
    reported_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))
    status = Column(String(50), default="pending")  # pending, vac_banned, clean, watching

    # Watchlist
    on_watchlist = Column(Boolean, default=False)
    watchlist_added_at = Column(DateTime, nullable=True)
    last_checked = Column(DateTime, nullable=True)


class WatchlistEntry(Base):
    __tablename__ = "watchlist"

    id = Column(Integer, primary_key=True, index=True)
    steam_id = Column(String(20), unique=True, index=True, nullable=False)
    persona_name = Column(String(255), nullable=True)
    avatar_url = Column(Text, nullable=True)
    profile_url = Column(Text, nullable=True)
    notes = Column(Text, nullable=True)
    added_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))
    last_checked = Column(DateTime, nullable=True)
    vac_banned = Column(Boolean, default=False)
    number_of_vac_bans = Column(Integer, default=0)
    days_since_last_ban = Column(Integer, nullable=True)
    ban_detected_at = Column(DateTime, nullable=True)


class AppSettings(Base):
    __tablename__ = "settings"

    id = Column(Integer, primary_key=True)
    steam_api_key = Column(String(255), nullable=True)
    auto_refresh_interval = Column(Integer, default=60)  # minutes
    auto_check_watchlist = Column(Boolean, default=True)
    notify_on_ban = Column(Boolean, default=True)


async def init_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    # Insert default settings if not exists
    async with AsyncSessionLocal() as session:
        from sqlalchemy import select
        result = await session.execute(select(AppSettings))
        if not result.scalar_one_or_none():
            session.add(AppSettings())
            await session.commit()


async def get_db():
    async with AsyncSessionLocal() as session:
        yield session
