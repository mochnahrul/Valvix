import asyncio
import re
import logging
from datetime import datetime, timezone
from typing import Optional, List, Dict, Any
import httpx
from app.core.config import settings
from app.core.cache import catalog_cache, library_cache
from app.schemas.steam import SteamGame, UserProfile
from app.schemas.overview import LibraryOverview, SyncResponse
from app.services.crawler import get_or_crawl_game

logger = logging.getLogger(__name__)

STEAM_API_BASE = "https://api.steampowered.com"


def get_avatar_svg_uri(initials: str, bg_hex: str = "%2300E599") -> str:
    """Returns a crisp inline SVG data URI avatar fallback when Steam avatar URL is absent."""
    safe = (initials or "V")[:2].upper()
    return (
        f"data:image/svg+xml;utf8,"
        f"<svg xmlns='http://www.w3.org/2000/svg' width='128' height='128' viewBox='0 0 128 128'>"
        f"<rect width='128' height='128' rx='24' fill='%2312151D'/>"
        f"<rect x='3' y='3' width='122' height='122' rx='22' fill='none' stroke='{bg_hex}' stroke-width='3' stroke-opacity='0.5'/>"
        f"<text x='50%25' y='54%25' dominant-baseline='middle' text-anchor='middle' "
        f"fill='{bg_hex}' font-family='sans-serif' font-size='44' font-weight='800'>{safe}</text>"
        f"</svg>"
    )

async def resolve_steam_identifier(identifier: str, client: httpx.AsyncClient) -> str:
    """
    Resolves an input string (SteamID64, profile URL, or vanity URL) to a 17-digit SteamID64.
    """
    clean_id = identifier.strip().rstrip("/")

    # 1. Direct 17-digit SteamID64 regex
    if re.fullmatch(r"7656119\d{10}", clean_id):
        return clean_id

    # 2. Extract from URL patterns
    # Profile URL: https://steamcommunity.com/profiles/7656119...
    match_profile = re.search(r"steamcommunity\.com/profiles/(7656119\d{10})", clean_id)
    if match_profile:
        return match_profile.group(1)

    # Vanity URL: https://steamcommunity.com/id/vanity_name
    match_vanity = re.search(r"steamcommunity\.com/id/([^/?#]+)", clean_id)
    vanity_name = match_vanity.group(1) if match_vanity else clean_id

    # 3. Call Steam Web API ResolveVanityURL if API key is present
    if settings.STEAM_API_KEY:
        try:
            url = f"{STEAM_API_BASE}/ISteamUser/ResolveVanityURL/v1/"
            params = {
                "key": settings.STEAM_API_KEY,
                "vanityurl": vanity_name,
            }
            res = await client.get(url, params=params, timeout=10.0)
            if res.status_code == 200:
                data = res.json().get("response", {})
                if data.get("success") == 1 and "steamid" in data:
                    return str(data["steamid"])
        except Exception as exc:
            logger.error(f"Error calling ResolveVanityURL for {vanity_name}: {exc}")

    # Return clean_id directly if unresolvable rather than substituting another user
    return clean_id


async def fetch_player_summaries(steam_ids: List[str], client: httpx.AsyncClient) -> List[Dict[str, Any]]:
    """
    Fetches user profile summaries from Steam Web API ISteamUser/GetPlayerSummaries/v2.
    """
    if not steam_ids:
        return []

    if settings.STEAM_API_KEY:
        try:
            url = f"{STEAM_API_BASE}/ISteamUser/GetPlayerSummaries/v2/"
            params = {
                "key": settings.STEAM_API_KEY,
                "steamids": ",".join(steam_ids),
            }
            res = await client.get(url, params=params, timeout=10.0)
            if res.status_code == 200:
                return res.json().get("response", {}).get("players", [])
        except Exception as exc:
            logger.error(f"Error fetching player summaries: {exc}")

    # Fallback player summaries for offline / demo mode
    fallback_players = []
    for sid in steam_ids:
        if sid == "76561197960287930":
            fallback_players.append({
                "steamid": sid,
                "personaname": "Rabscuttle",
                "realname": "Gabe L. Newell",
                "profileurl": "https://steamcommunity.com/id/rabscuttle",
                "avatarfull": get_avatar_svg_uri("RN", "%2300E599"),
                "loccountrycode": "ID",
                "timecreated": 1063324800,  # Sept 2003
                "personastate": 1,
                "gameextrainfo": "Baldur's Gate 3",
            })
        elif sid == "76561198034561234":
            fallback_players.append({
                "steamid": sid,
                "personaname": "Kaelen",
                "realname": "Kaelen Vance",
                "profileurl": "https://steamcommunity.com/id/kaelen_prime",
                "avatarfull": get_avatar_svg_uri("KP", "%2338BDF8"),
                "loccountrycode": "ID",
                "timecreated": 1300000000,
                "personastate": 1,
            })
        elif sid == "76561198129847112":
            fallback_players.append({
                "steamid": sid,
                "personaname": "Valkyrie",
                "realname": "Nadia R.",
                "profileurl": "https://steamcommunity.com/id/valkyrie_99",
                "avatarfull": get_avatar_svg_uri("VR", "%23A855F7"),
                "loccountrycode": "ID",
                "timecreated": 1408000000,
                "personastate": 0,
            })
        else:
            fallback_players.append({
                "steamid": sid,
                "personaname": f"Player_{sid[-4:]}",
                "profileurl": f"https://steamcommunity.com/profiles/{sid}",
                "avatarfull": get_avatar_svg_uri("P", "%2338BDF8"),
                "loccountrycode": "ID",
                "timecreated": 1500000000,
                "personastate": 0,
            })
    return fallback_players


async def fetch_user_friends(steam_id64: str, client: httpx.AsyncClient) -> List[Dict[str, Any]]:
    """
    Fetches real Steam friends list for a user via ISteamUser/GetFriendList/v1
    and enriches each friend with their Steam profile summary (avatar, online status, current game).
    """
    if not settings.STEAM_API_KEY:
        return []

    try:
        url = f"{STEAM_API_BASE}/ISteamUser/GetFriendList/v1/"
        params = {
            "key": settings.STEAM_API_KEY,
            "steamid": steam_id64,
            "relationship": "friend",
        }
        res = await client.get(url, params=params, timeout=8.0)
        if res.status_code != 200:
            logger.info(f"Could not fetch friend list for {steam_id64}: status {res.status_code}")
            return []

        friends_raw = res.json().get("friendslist", {}).get("friends", [])
        if not friends_raw:
            return []

        # Limit to top 100 friends for snappy performance
        steam_ids = [f["steamid"] for f in friends_raw[:100]]

        # Steam GetPlayerSummaries accepts up to 100 steamids
        players = await fetch_player_summaries(steam_ids, client)

        formatted_friends = []
        for p in players:
            state = p.get("personastate", 0)
            in_game = p.get("gameextrainfo")
            status = "in-game" if in_game else ("online" if state > 0 else "offline")

            formatted_friends.append({
                "steamId64": p.get("steamid"),
                "personaName": p.get("personaname", f"Player_{str(p.get('steamid', ''))[-4:]}"),
                "realName": p.get("realname"),
                "avatarUrl": p.get("avatarfull") or get_avatar_svg_uri(p.get("personaname", "P")[:2].upper()),
                "profileUrl": p.get("profileurl") or f"https://steamcommunity.com/profiles/{p.get('steamid')}",
                "status": status,
                "currentlyPlaying": in_game,
            })

        # Priority sort: in-game first, then online, then offline
        status_priority = {"in-game": 0, "online": 1, "offline": 2}
        formatted_friends.sort(key=lambda f: (status_priority.get(f["status"], 3), f["personaName"].lower()))
        return formatted_friends

    except Exception as exc:
        logger.error(f"Error fetching friend list for {steam_id64}: {exc}")
        return []


async def fetch_owned_games(steam_id64: str, client: httpx.AsyncClient) -> List[Dict[str, Any]]:
    """
    Fetches owned games for a user via IPlayerService/GetOwnedGames/v1.
    """
    if settings.STEAM_API_KEY:
        try:
            url = f"{STEAM_API_BASE}/IPlayerService/GetOwnedGames/v1/"
            params = {
                "key": settings.STEAM_API_KEY,
                "steamid": steam_id64,
                "include_appinfo": 1,
                "include_played_free_games": 1,
            }
            res = await client.get(url, params=params, timeout=12.0)
            if res.status_code == 200:
                games = (res.json() or {}).get("response", {}).get("games") or []
                if games and len(games) > 0:
                    return games
                logger.info(f"Steam API returned 0 games for {steam_id64} (profile library may be private). Using showcase library.")
        except Exception as exc:
            logger.error(f"Error fetching owned games: {exc}")

    # Fallback games for offline / demo mode
    return [
        {"appid": 1086940, "name": "Baldur's Gate 3", "playtime_forever": 9960, "playtime_2weeks": 720, "rtime_last_played": 1732320000},
        {"appid": 1091500, "name": "Cyberpunk 2077", "playtime_forever": 12720, "playtime_2weeks": 120, "rtime_last_played": 1731500000},
        {"appid": 570, "name": "Dota 2", "playtime_forever": 74400, "playtime_2weeks": 180, "rtime_last_played": 1732000000},
        {"appid": 1245620, "name": "ELDEN RING", "playtime_forever": 18600, "playtime_2weeks": 300, "rtime_last_played": 1731800000},
        {"appid": 1426210, "name": "It Takes Two", "playtime_forever": 0, "playtime_2weeks": 0, "rtime_last_played": 0},
        {"appid": 892970, "name": "Valheim", "playtime_forever": 0, "playtime_2weeks": 0, "rtime_last_played": 0},
        {"appid": 553850, "name": "HELLDIVERS 2", "playtime_forever": 4680, "playtime_2weeks": 240, "rtime_last_played": 1732100000},
        {"appid": 292030, "name": "The Witcher 3: Wild Hunt", "playtime_forever": 14, "playtime_2weeks": 0, "rtime_last_played": 1700000000},
        {"appid": 550, "name": "Left 4 Dead 2", "playtime_forever": 2880, "playtime_2weeks": 0, "rtime_last_played": 1722524400},
        {"appid": 105600, "name": "Terraria", "playtime_forever": 9600, "playtime_2weeks": 0, "rtime_last_played": 1715515200},
        {"appid": 413150, "name": "Stardew Valley", "playtime_forever": 7500, "playtime_2weeks": 0, "rtime_last_played": 1721503800},
        {"appid": 582010, "name": "Monster Hunter: World", "playtime_forever": 11100, "playtime_2weeks": 0, "rtime_last_played": 1718121600},
        {"appid": 632360, "name": "Risk of Rain 2", "playtime_forever": 2700, "playtime_2weeks": 60, "rtime_last_played": 1731708600},
        {"appid": 1145360, "name": "Hades", "playtime_forever": 5100, "playtime_2weeks": 0, "rtime_last_played": 1712746800},
        {"appid": 367520, "name": "Hollow Knight", "playtime_forever": 150, "playtime_2weeks": 0, "rtime_last_played": 1693848000},
    ]


def calculate_overview(games: List[SteamGame]) -> LibraryOverview:
    """
    Aggregates library metrics: playtime, total value, cost-per-hour, spotlight, and highlights.
    """
    total_games = len(games)
    total_minutes = sum(g.playtime_forever for g in games)
    exact_hours = total_minutes / 60.0
    total_hours = round(exact_hours, 1)
    total_value_idr = sum((g.price_initial_idr or g.price_final_idr or 0) for g in games)

    avg_cost_per_hour = int(total_value_idr / max(1.0, exact_hours)) if total_minutes > 0 else 0

    unplayed_games = [g for g in games if g.playtime_forever == 0]
    unplayed_count = len(unplayed_games)
    unplayed_pct = round((unplayed_count / total_games * 100.0), 1) if total_games > 0 else 0.0

    # Highlights
    # Most played
    played_games = [g for g in games if g.playtime_forever > 0]
    most_played = max(played_games, key=lambda g: g.playtime_forever) if played_games else (games[0] if games else None)

    # Top value (at least 1h played with price > 0, lowest cost per hour)
    paid_played = [g for g in played_games if g.playtime_forever >= 60 and (g.price_initial_idr or g.price_final_idr or 0) > 0]
    if paid_played:
        top_value = min(paid_played, key=lambda g: (g.price_initial_idr or g.price_final_idr) / (g.playtime_forever / 60.0))
    else:
        top_value = most_played

    # Unplayed gem (most expensive unplayed or first unplayed)
    if unplayed_games:
        unplayed_gem = max(unplayed_games, key=lambda g: (g.price_initial_idr or g.price_final_idr or 0))
    else:
        unplayed_gem = None

    spotlight_app_id = 1086940 if any(g.app_id == 1086940 for g in games) else (most_played.app_id if most_played else None)

    return LibraryOverview(
        total_games=total_games,
        total_playtime_hours=total_hours,
        total_library_value_idr=total_value_idr,
        average_cost_per_hour_idr=avg_cost_per_hour,
        unplayed_count=unplayed_count,
        unplayed_percentage=unplayed_pct,
        spotlight_app_id=spotlight_app_id,
        top_value_game=top_value.model_dump(by_alias=True) if top_value else None,
        most_played_game=most_played.model_dump(by_alias=True) if most_played else None,
        unplayed_gem=unplayed_gem.model_dump(by_alias=True) if unplayed_gem else None,
    )


async def fetch_player_achievements_batch(
    steam_id64: str,
    app_ids: List[int],
    client: httpx.AsyncClient,
) -> Dict[int, tuple]:
    """
    Fetches (unlocked_count, total_count) for a batch of played app_ids using bounded concurrency.
    """
    if not settings.STEAM_API_KEY or not app_ids:
        return {}

    sem = asyncio.Semaphore(10)
    results: Dict[int, tuple] = {}

    async def fetch_single(app_id: int):
        async with sem:
            try:
                p_url = f"{STEAM_API_BASE}/ISteamUserStats/GetPlayerAchievements/v1/"
                p_params = {
                    "key": settings.STEAM_API_KEY,
                    "steamid": steam_id64,
                    "appid": app_id,
                    "l": "english",
                }
                r = await client.get(p_url, params=p_params, timeout=5.0)
                if r.status_code == 200:
                    data = r.json().get("playerstats", {})
                    achs = data.get("achievements", [])
                    if achs:
                        unlocked = sum(1 for a in achs if a.get("achieved") == 1)
                        results[app_id] = (unlocked, len(achs))
            except Exception:
                pass

    tasks = [fetch_single(aid) for aid in app_ids]
    await asyncio.gather(*tasks, return_exceptions=True)
    return results


async def sync_user_library(identifier: str, force_refresh: bool = True) -> SyncResponse:
    """
    Stateless Steam sync pipeline (zero database):
    1. Resolve identifier to SteamID64
    2. Optionally return warm library_cache hit if force_refresh=False
    3. Fetch player summary, owned games, and achievement counts
    4. Concurrently fetch/cache Storefront catalog metadata in catalog_cache
    5. Store SyncResponse in library_cache and return
    """
    async with httpx.AsyncClient() as client:
        steam_id64 = await resolve_steam_identifier(identifier, client)

        if not force_refresh:
            cached_sync = library_cache.get(steam_id64)
            if isinstance(cached_sync, SyncResponse):
                return SyncResponse(
                    profile=cached_sync.profile,
                    games=cached_sync.games,
                    overview=cached_sync.overview,
                    synced_at=cached_sync.synced_at,
                    is_cached=True,
                )

        # Fetch player summary & owned games concurrently
        summaries, owned_games_raw = await asyncio.gather(
            fetch_player_summaries([steam_id64], client),
            fetch_owned_games(steam_id64, client),
        )
        p_data = summaries[0] if summaries else {}

        persona_name = p_data.get("personaname", f"Player_{steam_id64[-4:]}")
        avatar_url = p_data.get("avatarfull") or get_avatar_svg_uri(persona_name[:2].upper())
        profile_url = p_data.get("profileurl") or f"https://steamcommunity.com/profiles/{steam_id64}"
        real_name = p_data.get("realname")
        country_code = p_data.get("loccountrycode") or ""
        currently_playing = p_data.get("gameextrainfo")

        state = p_data.get("personastate", 0)
        status = "in-game" if currently_playing else ("online" if state > 0 else "offline")

        timecreated = p_data.get("timecreated")
        if timecreated:
            dt = datetime.fromtimestamp(timecreated, tz=timezone.utc)
            member_since = dt.strftime("%B %Y")
        else:
            member_since = "Steam Member"

        now = datetime.now(timezone.utc)

        valid_raw_games = [g for g in owned_games_raw if g.get("appid")]
        played_app_ids = [
            g["appid"]
            for g in valid_raw_games
            if g.get("playtime_forever", 0) > 0
        ]

        # Fetch player achievements and missing catalog metadata concurrently
        ach_task = fetch_player_achievements_batch(steam_id64, played_app_ids, client)
        catalog_tasks = [
            get_or_crawl_game(g["appid"], g.get("name", ""), client)
            for g in valid_raw_games
        ]
        ach_stats_map, *catalog_results = await asyncio.gather(
            ach_task, *catalog_tasks, return_exceptions=True
        )
        if isinstance(ach_stats_map, Exception):
            logger.warning(f"Batch achievements failed: {ach_stats_map}")
            ach_stats_map = {}

        steam_games: List[SteamGame] = []
        for g_raw, cat_item in zip(valid_raw_games, catalog_results):
            if isinstance(cat_item, Exception) or not isinstance(cat_item, dict):
                continue

            app_id = g_raw["appid"]
            playtime_forever = g_raw.get("playtime_forever", 0)
            playtime_2weeks = g_raw.get("playtime_2weeks", 0)
            rtime = g_raw.get("rtime_last_played", 0)
            last_played_iso = datetime.fromtimestamp(rtime, tz=timezone.utc).isoformat() if rtime > 0 else None

            ach_unlocked, ach_total = ach_stats_map.get(app_id, (0, 0))
            if ach_total > 0:
                cat_item["achievements_total"] = ach_total
                catalog_cache.set(app_id, cat_item)

            steam_games.append(
                SteamGame(
                    app_id=cat_item["app_id"],
                    name=cat_item["name"],
                    header_image=cat_item["header_image"],
                    capsule_image=cat_item["capsule_image"],
                    poster_image=cat_item["poster_image"],
                    price_initial_idr=cat_item["price_initial_idr"],
                    price_final_idr=cat_item["price_final_idr"],
                    discount_percent=cat_item["discount_percent"],
                    is_free=cat_item.get("is_free", False),
                    playtime_forever=playtime_forever,
                    playtime_2weeks=playtime_2weeks,
                    genres=cat_item.get("genres") or ["Game"],
                    is_multiplayer=cat_item.get("is_multiplayer", False),
                    is_coop=cat_item.get("is_coop", False),
                    is_split_screen=cat_item.get("is_splitscreen", False),
                    has_controller_support=cat_item.get("has_controller_support", False),
                    achievements_total=ach_total if ach_total > 0 else cat_item.get("achievements_total", 0),
                    achievements_unlocked=ach_unlocked if ach_total > 0 else 0,
                    last_played=last_played_iso,
                )
            )

        overview = calculate_overview(steam_games)

        profile_schema = UserProfile(
            steam_id64=steam_id64,
            vanity_url=identifier if not identifier.isdigit() and "steamcommunity.com" not in identifier else "",
            persona_name=persona_name,
            real_name=real_name,
            avatar_url=avatar_url,
            profile_url=profile_url,
            status=status,
            currently_playing=currently_playing,
            member_since=member_since,
            country_code=country_code,
        )

        sync_response = SyncResponse(
            profile=profile_schema,
            games=steam_games,
            overview=overview,
            synced_at=now.isoformat(),
            is_cached=False,
        )
        library_cache.set(steam_id64, sync_response)
        return sync_response
