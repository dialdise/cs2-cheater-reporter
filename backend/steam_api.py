from __future__ import annotations

import asyncio
import httpx
import re
from typing import Optional, List
from datetime import datetime, timezone

STEAM_API_BASE = "https://api.steampowered.com"
CS2_APP_ID = 730  # Counter-Strike 2


def parse_steam_id(input_str: str) -> Optional[str]:
    """
    Parse various Steam identifier formats into SteamID64.
    Accepts:
    - SteamID64 (e.g. 76561198000000000)
    - Steam profile URL (e.g. https://steamcommunity.com/profiles/76561198000000000)
    - Steam vanity URL (e.g. https://steamcommunity.com/id/username or just username)
    """
    input_str = input_str.strip()

    # Direct SteamID64 (17-digit number)
    if re.fullmatch(r"\d{17}", input_str):
        return input_str

    # Profile URL with SteamID64
    m = re.search(r"steamcommunity\.com/profiles/(\d{17})", input_str)
    if m:
        return m.group(1)

    # Vanity URL
    m = re.search(r"steamcommunity\.com/id/([^/?\s]+)", input_str)
    if m:
        return None  # Return None, caller must resolve via API

    return None  # Must be resolved as vanity


def extract_vanity(input_str: str) -> Optional[str]:
    """Extract vanity URL name from input."""
    input_str = input_str.strip()

    m = re.search(r"steamcommunity\.com/id/([^/?\s]+)", input_str)
    if m:
        return m.group(1)

    # If it's not a URL and not a 17-digit number, treat as vanity
    if not re.fullmatch(r"\d{17}", input_str) and "steamcommunity.com" not in input_str:
        if re.fullmatch(r"[a-zA-Z0-9_\-]{2,32}", input_str):
            return input_str

    return None


class SteamAPI:
    def __init__(self, api_key: str):
        self.api_key = api_key
        self.client = httpx.AsyncClient(timeout=15.0)

    async def resolve_vanity_url(self, vanity: str) -> Optional[str]:
        """Resolve a Steam vanity URL to SteamID64."""
        try:
            resp = await self.client.get(
                f"{STEAM_API_BASE}/ISteamUser/ResolveVanityURL/v1/",
                params={"key": self.api_key, "vanityurl": vanity}
            )
            data = resp.json()
            if data.get("response", {}).get("success") == 1:
                return data["response"]["steamid"]
        except Exception:
            pass
        return None

    async def resolve_input(self, input_str: str) -> Optional[str]:
        """Resolve any input format to SteamID64."""
        steam_id = parse_steam_id(input_str)
        if steam_id:
            return steam_id

        vanity = extract_vanity(input_str)
        if vanity:
            return await self.resolve_vanity_url(vanity)

        return None

    async def get_player_summaries(self, steam_ids: List[str]) -> dict:
        """Get player profiles for up to 100 SteamID64s."""
        if not steam_ids:
            return {}
        try:
            resp = await self.client.get(
                f"{STEAM_API_BASE}/ISteamUser/GetPlayerSummaries/v2/",
                params={"key": self.api_key, "steamids": ",".join(steam_ids)}
            )
            players = resp.json().get("response", {}).get("players", [])
            return {p["steamid"]: p for p in players}
        except Exception:
            return {}

    async def get_player_bans(self, steam_ids: List[str]) -> dict:
        """Get ban status for up to 100 SteamID64s."""
        if not steam_ids:
            return {}
        try:
            resp = await self.client.get(
                f"{STEAM_API_BASE}/ISteamUser/GetPlayerBans/v1/",
                params={"key": self.api_key, "steamids": ",".join(steam_ids)}
            )
            players = resp.json().get("players", [])
            return {p["SteamId"]: p for p in players}
        except Exception:
            return {}

    async def get_cs2_hours(self, steam_id: str) -> Optional[float]:
        """Get CS2 (AppID 730) playtime in hours for a player."""
        try:
            resp = await self.client.get(
                f"{STEAM_API_BASE}/IPlayerService/GetOwnedGames/v1/",
                params={
                    "key": self.api_key,
                    "steamid": steam_id,
                    "include_played_free_games": 1,
                    "appids_filter[0]": CS2_APP_ID
                }
            )
            games = resp.json().get("response", {}).get("games", [])
            for game in games:
                if game.get("appid") == CS2_APP_ID:
                    return round(game.get("playtime_forever", 0) / 60, 1)
        except Exception:
            pass
        return None

    async def get_full_player_info(self, steam_id: str) -> Optional[dict]:
        """Get complete player info: profile + bans + CS2 hours."""
        summaries, bans, cs2_hours = await asyncio.gather(
            self.get_player_summaries([steam_id]),
            self.get_player_bans([steam_id]),
            self.get_cs2_hours(steam_id)
        )

        profile = summaries.get(steam_id)
        ban_info = bans.get(steam_id)

        if not profile:
            return None

        account_age_days = None
        if profile.get("timecreated"):
            created = datetime.fromtimestamp(profile["timecreated"], tz=timezone.utc)
            account_age_days = (datetime.now(timezone.utc) - created).days

        return {
            "steam_id": steam_id,
            "persona_name": profile.get("personaname", "Unknown"),
            "avatar_url": profile.get("avatarfull", ""),
            "profile_url": profile.get("profileurl", f"https://steamcommunity.com/profiles/{steam_id}"),
            "report_url": f"https://steamcommunity.com/profiles/{steam_id}/report/",
            "real_name": profile.get("realname"),
            "country_code": profile.get("loccountrycode"),
            "account_created": profile.get("timecreated"),
            "account_age_days": account_age_days,
            "profile_state": profile.get("communityvisibilitystate", 1),  # 3 = public
            # Ban info
            "vac_banned": ban_info.get("VACBanned", False) if ban_info else False,
            "number_of_vac_bans": ban_info.get("NumberOfVACBans", 0) if ban_info else 0,
            "days_since_last_ban": ban_info.get("DaysSinceLastBan") if ban_info else None,
            "game_ban_count": ban_info.get("NumberOfGameBans", 0) if ban_info else 0,
            "community_banned": ban_info.get("CommunityBanned", False) if ban_info else False,
            "economy_ban": ban_info.get("EconomyBan", "none") if ban_info else "none",
            # CS2
            "cs2_hours": cs2_hours,
        }

    async def get_bulk_player_info(self, steam_ids: List[str]) -> List[dict]:
        """Bulk fetch info for multiple players (batches of 100)."""
        import asyncio
        results = []
        batch_size = 100

        for i in range(0, len(steam_ids), batch_size):
            batch = steam_ids[i:i + batch_size]
            summaries, bans = await asyncio.gather(
                self.get_player_summaries(batch),
                self.get_player_bans(batch)
            )

            for sid in batch:
                profile = summaries.get(sid)
                ban_info = bans.get(sid)

                if not profile:
                    results.append({"steam_id": sid, "error": "Profile not found"})
                    continue

                account_age_days = None
                if profile.get("timecreated"):
                    created = datetime.fromtimestamp(profile["timecreated"], tz=timezone.utc)
                    account_age_days = (datetime.now(timezone.utc) - created).days

                results.append({
                    "steam_id": sid,
                    "persona_name": profile.get("personaname", "Unknown"),
                    "avatar_url": profile.get("avatarfull", ""),
                    "profile_url": profile.get("profileurl", f"https://steamcommunity.com/profiles/{sid}"),
                    "report_url": f"https://steamcommunity.com/profiles/{sid}/report/",
                    "account_created": profile.get("timecreated"),
                    "account_age_days": account_age_days,
                    "profile_state": profile.get("communityvisibilitystate", 1),
                    "vac_banned": ban_info.get("VACBanned", False) if ban_info else False,
                    "number_of_vac_bans": ban_info.get("NumberOfVACBans", 0) if ban_info else 0,
                    "days_since_last_ban": ban_info.get("DaysSinceLastBan") if ban_info else None,
                    "game_ban_count": ban_info.get("NumberOfGameBans", 0) if ban_info else 0,
                    "community_banned": ban_info.get("CommunityBanned", False) if ban_info else False,
                    "economy_ban": ban_info.get("EconomyBan", "none") if ban_info else "none",
                })

        return results

    async def close(self):
        await self.client.aclose()
