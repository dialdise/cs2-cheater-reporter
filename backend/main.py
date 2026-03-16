import asyncio
import os
from fastapi import FastAPI, Depends, HTTPException, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, update, delete
from pydantic import BaseModel
from typing import Optional, List
from datetime import datetime, timezone

from database import init_db, get_db, ReportedPlayer, WatchlistEntry, AppSettings
from steam_api import SteamAPI


app = FastAPI(title="CS2 Cheater Reporter API", version="1.0.0")

_CORS_ORIGINS = [
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "https://dialdise.github.io",
]
# Allow injecting extra origin via env (e.g. custom domain)
_extra_origin = os.getenv("CORS_ORIGIN")
if _extra_origin:
    _CORS_ORIGINS.append(_extra_origin)

app.add_middleware(
    CORSMiddleware,
    allow_origins=_CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
async def startup():
    await init_db()


# ─── Helpers ────────────────────────────────────────────────────────────────

async def get_steam_api(db: AsyncSession) -> SteamAPI:
    result = await db.execute(select(AppSettings))
    settings = result.scalar_one_or_none()
    if not settings or not settings.steam_api_key:
        raise HTTPException(status_code=400, detail="Steam API key not configured. Go to Settings first.")
    return SteamAPI(settings.steam_api_key)


# ─── Schemas ─────────────────────────────────────────────────────────────────

class PlayerLookupRequest(BaseModel):
    input: str  # Steam ID, URL, or vanity


class ReportPlayerRequest(BaseModel):
    steam_id: str
    reason: Optional[str] = None
    notes: Optional[str] = None


class BulkCheckRequest(BaseModel):
    inputs: List[str]


class AddWatchlistRequest(BaseModel):
    steam_id: str
    notes: Optional[str] = None


class UpdateSettingsRequest(BaseModel):
    steam_api_key: Optional[str] = None
    auto_refresh_interval: Optional[int] = None
    auto_check_watchlist: Optional[bool] = None
    notify_on_ban: Optional[bool] = None


class UpdateReportRequest(BaseModel):
    reason: Optional[str] = None
    notes: Optional[str] = None
    status: Optional[str] = None


# ─── Settings ────────────────────────────────────────────────────────────────

@app.get("/api/settings")
async def get_settings(db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(AppSettings))
    settings = result.scalar_one_or_none()
    if not settings:
        return {}
    return {
        "steam_api_key": ("*" * 8 + settings.steam_api_key[-4:]) if settings.steam_api_key else None,
        "has_api_key": bool(settings.steam_api_key),
        "auto_refresh_interval": settings.auto_refresh_interval,
        "auto_check_watchlist": settings.auto_check_watchlist,
        "notify_on_ban": settings.notify_on_ban,
    }


@app.put("/api/settings")
async def update_settings(payload: UpdateSettingsRequest, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(AppSettings))
    settings = result.scalar_one_or_none()
    if not settings:
        settings = AppSettings()
        db.add(settings)

    if payload.steam_api_key is not None and payload.steam_api_key != "":
        if not payload.steam_api_key.startswith("*"):
            settings.steam_api_key = payload.steam_api_key
    if payload.auto_refresh_interval is not None:
        settings.auto_refresh_interval = payload.auto_refresh_interval
    if payload.auto_check_watchlist is not None:
        settings.auto_check_watchlist = payload.auto_check_watchlist
    if payload.notify_on_ban is not None:
        settings.notify_on_ban = payload.notify_on_ban

    await db.commit()
    return {"success": True, "message": "Settings saved."}


# ─── Dashboard ───────────────────────────────────────────────────────────────

@app.get("/api/dashboard")
async def get_dashboard(db: AsyncSession = Depends(get_db)):
    total = await db.scalar(select(func.count()).select_from(ReportedPlayer))
    vac_banned = await db.scalar(select(func.count()).select_from(ReportedPlayer).where(ReportedPlayer.vac_banned == True))
    watchlist_count = await db.scalar(select(func.count()).select_from(WatchlistEntry))
    pending = await db.scalar(select(func.count()).select_from(ReportedPlayer).where(ReportedPlayer.status == "pending"))

    # Recent bans (last 10 VAC banned)
    recent_bans_result = await db.execute(
        select(ReportedPlayer)
        .where(ReportedPlayer.vac_banned == True)
        .order_by(ReportedPlayer.reported_at.desc())
        .limit(5)
    )
    recent_bans = recent_bans_result.scalars().all()

    # Recent reports
    recent_reports_result = await db.execute(
        select(ReportedPlayer).order_by(ReportedPlayer.reported_at.desc()).limit(5)
    )
    recent_reports = recent_reports_result.scalars().all()

    vac_rate = round((vac_banned / total * 100), 1) if total > 0 else 0

    return {
        "total_reported": total,
        "vac_banned_count": vac_banned,
        "vac_ban_rate": vac_rate,
        "watchlist_count": watchlist_count,
        "pending_count": pending,
        "recent_bans": [_player_to_dict(p) for p in recent_bans],
        "recent_reports": [_player_to_dict(p) for p in recent_reports],
    }


# ─── Player Lookup ────────────────────────────────────────────────────────────

@app.post("/api/player/lookup")
async def lookup_player(payload: PlayerLookupRequest, db: AsyncSession = Depends(get_db)):
    steam = await get_steam_api(db)
    try:
        steam_id = await steam.resolve_input(payload.input)
        if not steam_id:
            raise HTTPException(status_code=404, detail="Could not resolve Steam ID from input.")

        info = await steam.get_full_player_info(steam_id)
        if not info:
            raise HTTPException(status_code=404, detail="Player not found.")

        # Check if already reported
        result = await db.execute(select(ReportedPlayer).where(ReportedPlayer.steam_id == steam_id))
        existing = result.scalar_one_or_none()
        info["already_reported"] = existing is not None
        info["report_status"] = existing.status if existing else None

        return info
    finally:
        await steam.close()


# ─── Reports ─────────────────────────────────────────────────────────────────

@app.get("/api/reports")
async def get_reports(
    status: Optional[str] = None,
    search: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
    db: AsyncSession = Depends(get_db)
):
    query = select(ReportedPlayer)
    if status:
        query = query.where(ReportedPlayer.status == status)
    if search:
        query = query.where(ReportedPlayer.persona_name.ilike(f"%{search}%"))
    query = query.order_by(ReportedPlayer.reported_at.desc()).limit(limit).offset(offset)

    result = await db.execute(query)
    players = result.scalars().all()

    count_q = select(func.count()).select_from(ReportedPlayer)
    if status:
        count_q = count_q.where(ReportedPlayer.status == status)
    total = await db.scalar(count_q)

    return {"players": [_player_to_dict(p) for p in players], "total": total}


@app.post("/api/reports")
async def add_report(payload: ReportPlayerRequest, db: AsyncSession = Depends(get_db)):
    result = await db.execute(
        select(ReportedPlayer).where(ReportedPlayer.steam_id == payload.steam_id)
    )
    existing = result.scalar_one_or_none()
    if existing:
        return {"success": True, "message": "Player already tracked.", "player": _player_to_dict(existing)}

    # Fetch player info
    steam = await get_steam_api(db)
    try:
        info = await steam.get_full_player_info(payload.steam_id)
    finally:
        await steam.close()

    if not info:
        raise HTTPException(status_code=404, detail="Could not fetch player info from Steam.")

    player = ReportedPlayer(
        steam_id=payload.steam_id,
        persona_name=info.get("persona_name"),
        avatar_url=info.get("avatar_url"),
        profile_url=info.get("profile_url"),
        account_created=info.get("account_created"),
        vac_banned=info.get("vac_banned", False),
        number_of_vac_bans=info.get("number_of_vac_bans", 0),
        days_since_last_ban=info.get("days_since_last_ban"),
        game_ban_count=info.get("game_ban_count", 0),
        community_banned=info.get("community_banned", False),
        cs2_hours=info.get("cs2_hours"),
        report_reason=payload.reason,
        report_notes=payload.notes,
        status="vac_banned" if info.get("vac_banned") else "pending",
    )
    db.add(player)
    await db.commit()
    await db.refresh(player)
    return {"success": True, "player": _player_to_dict(player)}


@app.put("/api/reports/{steam_id}")
async def update_report(steam_id: str, payload: UpdateReportRequest, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(ReportedPlayer).where(ReportedPlayer.steam_id == steam_id))
    player = result.scalar_one_or_none()
    if not player:
        raise HTTPException(status_code=404, detail="Player not found in reports.")

    if payload.reason is not None:
        player.report_reason = payload.reason
    if payload.notes is not None:
        player.report_notes = payload.notes
    if payload.status is not None:
        player.status = payload.status

    await db.commit()
    return {"success": True}


@app.delete("/api/reports/{steam_id}")
async def delete_report(steam_id: str, db: AsyncSession = Depends(get_db)):
    await db.execute(delete(ReportedPlayer).where(ReportedPlayer.steam_id == steam_id))
    await db.commit()
    return {"success": True}


@app.post("/api/reports/{steam_id}/refresh")
async def refresh_report(steam_id: str, db: AsyncSession = Depends(get_db)):
    """Re-fetch latest ban status from Steam API."""
    result = await db.execute(select(ReportedPlayer).where(ReportedPlayer.steam_id == steam_id))
    player = result.scalar_one_or_none()
    if not player:
        raise HTTPException(status_code=404, detail="Player not in reports.")

    steam = await get_steam_api(db)
    try:
        info = await steam.get_full_player_info(steam_id)
    finally:
        await steam.close()

    if info:
        player.vac_banned = info.get("vac_banned", False)
        player.number_of_vac_bans = info.get("number_of_vac_bans", 0)
        player.days_since_last_ban = info.get("days_since_last_ban")
        player.game_ban_count = info.get("game_ban_count", 0)
        player.community_banned = info.get("community_banned", False)
        player.cs2_hours = info.get("cs2_hours")
        player.last_checked = datetime.now(timezone.utc)
        if player.vac_banned and player.status == "pending":
            player.status = "vac_banned"
        await db.commit()

    return {"success": True, "player": _player_to_dict(player)}


# ─── Watchlist ────────────────────────────────────────────────────────────────

@app.get("/api/watchlist")
async def get_watchlist(db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(WatchlistEntry).order_by(WatchlistEntry.added_at.desc()))
    entries = result.scalars().all()
    return [_watchlist_to_dict(e) for e in entries]


@app.post("/api/watchlist")
async def add_to_watchlist(payload: AddWatchlistRequest, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(WatchlistEntry).where(WatchlistEntry.steam_id == payload.steam_id))
    if result.scalar_one_or_none():
        return {"success": True, "message": "Already on watchlist."}

    steam = await get_steam_api(db)
    try:
        info = await steam.get_full_player_info(payload.steam_id)
    finally:
        await steam.close()

    entry = WatchlistEntry(
        steam_id=payload.steam_id,
        persona_name=info.get("persona_name") if info else None,
        avatar_url=info.get("avatar_url") if info else None,
        profile_url=info.get("profile_url") if info else None,
        notes=payload.notes,
        vac_banned=info.get("vac_banned", False) if info else False,
        number_of_vac_bans=info.get("number_of_vac_bans", 0) if info else 0,
    )
    db.add(entry)
    await db.commit()
    return {"success": True}


@app.delete("/api/watchlist/{steam_id}")
async def remove_from_watchlist(steam_id: str, db: AsyncSession = Depends(get_db)):
    await db.execute(delete(WatchlistEntry).where(WatchlistEntry.steam_id == steam_id))
    await db.commit()
    return {"success": True}


@app.post("/api/watchlist/refresh-all")
async def refresh_watchlist(db: AsyncSession = Depends(get_db)):
    """Re-check all watchlist players for new VAC bans."""
    result = await db.execute(select(WatchlistEntry))
    entries = result.scalars().all()

    if not entries:
        return {"message": "Watchlist is empty.", "newly_banned": []}

    steam = await get_steam_api(db)
    try:
        steam_ids = [e.steam_id for e in entries]
        bans = await steam.get_player_bans(steam_ids)
        summaries = await steam.get_player_summaries(steam_ids)
    finally:
        await steam.close()

    newly_banned = []
    for entry in entries:
        ban_info = bans.get(entry.steam_id)
        profile = summaries.get(entry.steam_id)

        if ban_info:
            now_banned = ban_info.get("VACBanned", False)
            if now_banned and not entry.vac_banned:
                entry.ban_detected_at = datetime.now(timezone.utc)
                newly_banned.append(entry.steam_id)
            entry.vac_banned = now_banned
            entry.number_of_vac_bans = ban_info.get("NumberOfVACBans", 0)
            entry.days_since_last_ban = ban_info.get("DaysSinceLastBan")

        if profile:
            entry.persona_name = profile.get("personaname", entry.persona_name)
            entry.avatar_url = profile.get("avatarfull", entry.avatar_url)

        entry.last_checked = datetime.now(timezone.utc)

    await db.commit()
    return {"message": f"Refreshed {len(entries)} players.", "newly_banned": newly_banned}


# ─── Bulk Check ───────────────────────────────────────────────────────────────

@app.post("/api/bulk-check")
async def bulk_check(payload: BulkCheckRequest, db: AsyncSession = Depends(get_db)):
    if len(payload.inputs) > 100:
        raise HTTPException(status_code=400, detail="Maximum 100 players per bulk check.")

    steam = await get_steam_api(db)
    try:
        # Resolve all inputs to Steam IDs
        resolved_ids = []
        for inp in payload.inputs:
            sid = await steam.resolve_input(inp)
            if sid:
                resolved_ids.append(sid)

        if not resolved_ids:
            return {"players": [], "total": 0}

        results = await steam.get_bulk_player_info(resolved_ids)

        # Mark already reported players
        existing_result = await db.execute(
            select(ReportedPlayer.steam_id).where(ReportedPlayer.steam_id.in_(resolved_ids))
        )
        reported_ids = set(existing_result.scalars().all())

        for r in results:
            r["already_reported"] = r.get("steam_id") in reported_ids

        return {"players": results, "total": len(results)}
    finally:
        await steam.close()


# ─── Helpers ─────────────────────────────────────────────────────────────────

def _player_to_dict(p: ReportedPlayer) -> dict:
    return {
        "steam_id": p.steam_id,
        "persona_name": p.persona_name,
        "avatar_url": p.avatar_url,
        "profile_url": p.profile_url,
        "report_url": f"https://steamcommunity.com/profiles/{p.steam_id}/report/",
        "account_created": p.account_created,
        "vac_banned": p.vac_banned,
        "number_of_vac_bans": p.number_of_vac_bans,
        "days_since_last_ban": p.days_since_last_ban,
        "game_ban_count": p.game_ban_count,
        "community_banned": p.community_banned,
        "cs2_hours": p.cs2_hours,
        "report_reason": p.report_reason,
        "report_notes": p.report_notes,
        "reported_at": p.reported_at.isoformat() if p.reported_at else None,
        "status": p.status,
        "last_checked": p.last_checked.isoformat() if p.last_checked else None,
    }


def _watchlist_to_dict(e: WatchlistEntry) -> dict:
    return {
        "steam_id": e.steam_id,
        "persona_name": e.persona_name,
        "avatar_url": e.avatar_url,
        "profile_url": e.profile_url,
        "report_url": f"https://steamcommunity.com/profiles/{e.steam_id}/report/",
        "notes": e.notes,
        "added_at": e.added_at.isoformat() if e.added_at else None,
        "last_checked": e.last_checked.isoformat() if e.last_checked else None,
        "vac_banned": e.vac_banned,
        "number_of_vac_bans": e.number_of_vac_bans,
        "days_since_last_ban": e.days_since_last_ban,
        "ban_detected_at": e.ban_detected_at.isoformat() if e.ban_detected_at else None,
    }


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
