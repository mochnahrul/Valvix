import asyncio
from typing import List, Dict
from urllib.parse import unquote
import httpx
from fastapi import APIRouter, HTTPException

from app.core.cache import library_cache
from app.schemas.steam import (
    SteamGame,
    GameAchievement,
    GameAchievementGuide,
    AchievementGuideRequest,
)
from app.schemas.overview import LibraryOverview, SyncResponse
from app.schemas.squad import (
    SquadMember,
    SteamFriendItem,
    CoopIntersectionRequest,
    CoopIntersectionResponse,
)
from app.schemas.persona import AIPersonaData, PersonaRequest
from app.services.steam_service import (
    sync_user_library,
    calculate_overview,
    fetch_user_friends,
    resolve_steam_identifier,
)
from app.services.achievement_service import fetch_game_achievements
from app.services.gemini_service import (
    get_or_generate_achievement_guide,
    get_or_generate_persona,
)

router = APIRouter(prefix="/api", tags=["Valvix API"])


# ---------------------------------------------------------------------------
# 1. Profile & Library Sync
# ---------------------------------------------------------------------------

@router.post("/sync/{identifier:path}", response_model=SyncResponse)
async def sync_profile(identifier: str):
    """
    Syncs Steam profile, owned games, and store metadata for the given SteamID64, profile URL, or vanity name.
    """
    clean_identifier = unquote(identifier).strip()
    if not clean_identifier:
        raise HTTPException(status_code=400, detail="Steam identifier cannot be empty.")

    try:
        return await sync_user_library(clean_identifier, force_refresh=True)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to sync Steam library: {str(exc)}")


async def _load_user_sync(steam_id64: str) -> SyncResponse:
    """Loads a user's synced library from in-memory cache, or syncs from Steam on cache miss."""
    async with httpx.AsyncClient() as client:
        resolved_id = await resolve_steam_identifier(steam_id64, client)

    cached = library_cache.get(resolved_id)
    if isinstance(cached, SyncResponse):
        return cached

    return await sync_user_library(resolved_id, force_refresh=False)


@router.get("/users/{steam_id64}/overview", response_model=LibraryOverview)
async def get_user_overview(steam_id64: str):
    """
    Returns aggregated library overview KPIs and highlights for a user.
    """
    sync_res = await _load_user_sync(steam_id64)
    return calculate_overview(sync_res.games)


@router.get("/users/{steam_id64}/games", response_model=List[SteamGame])
async def get_user_games(steam_id64: str):
    """
    Returns full list of games owned by the user with catalog metadata and playtimes.
    """
    sync_res = await _load_user_sync(steam_id64)
    return sync_res.games


@router.get("/users/{steam_id64}/friends", response_model=List[SteamFriendItem])
async def get_user_friends(steam_id64: str):
    """
    Returns the real list of Steam friends for a user with their persona name, avatar,
    online/in-game status, and currently playing game.
    """
    async with httpx.AsyncClient() as client:
        resolved_id = await resolve_steam_identifier(steam_id64, client)
        friends = await fetch_user_friends(resolved_id, client)
    return friends


# ---------------------------------------------------------------------------
# 2. Co-op Squad Matcher (Dual Endpoint: /coop/intersect & /squad/intersect)
# ---------------------------------------------------------------------------

@router.post("/coop/intersect", response_model=CoopIntersectionResponse)
@router.post("/squad/intersect", response_model=CoopIntersectionResponse)
async def calculate_coop_intersection(payload: CoopIntersectionRequest):
    """
    Calculates the exact intersection of shared games owned by all provided squad members.
    Supports tag filtering (coop_only, local_coop, controller_support).
    """
    raw_ids = payload.steam_ids
    if not raw_ids:
        raise HTTPException(status_code=400, detail="Must provide at least one steamId.")

    # 1. Resolve all identifiers concurrently
    resolved_ids: List[str] = []
    async with httpx.AsyncClient() as client:
        resolved_batch = await asyncio.gather(
            *(resolve_steam_identifier(rid, client) for rid in raw_ids)
        )
        for sid in resolved_batch:
            if sid not in resolved_ids:
                resolved_ids.append(sid)

    # 2. Load/sync each member's library concurrently
    member_syncs: List[SyncResponse] = await asyncio.gather(
        *(sync_user_library(sid, force_refresh=False) for sid in resolved_ids)
    )

    members: List[SquadMember] = []
    member_game_sets: List[set] = []
    games_by_appid: Dict[int, SteamGame] = {}

    for sync_res in member_syncs:
        owned_ids = [g.app_id for g in sync_res.games]
        playtimes = {g.app_id: g.playtime_forever for g in sync_res.games}
        for g in sync_res.games:
            if g.app_id not in games_by_appid:
                games_by_appid[g.app_id] = g

        members.append(
            SquadMember(
                steam_id64=sync_res.profile.steam_id64,
                persona_name=sync_res.profile.persona_name,
                avatar_url=sync_res.profile.avatar_url,
                owned_app_ids=owned_ids,
                playtimes=playtimes,
            )
        )
        member_game_sets.append(set(owned_ids))

    # 3. Intersect owned AppIDs
    common_app_ids = set.intersection(*member_game_sets) if member_game_sets else set()
    if not common_app_ids:
        return CoopIntersectionResponse(members=members, intersected_games=[], total_shared_games=0)

    # 4. Filter by tag
    leader_games_map = {g.app_id: g for g in member_syncs[0].games} if member_syncs else {}
    tag = (payload.filter_tag or "all").lower()
    intersected_list: List[SteamGame] = []

    for aid in common_app_ids:
        cg = leader_games_map.get(aid) or games_by_appid.get(aid)
        if not cg:
            continue

        if not (cg.is_coop or cg.is_multiplayer):
            continue
        if tag in ["coop", "coop_only", "online_coop"] and not cg.is_coop:
            continue
        if tag in ["splitscreen", "local_coop", "split_screen"] and not cg.is_split_screen:
            continue
        if tag in ["controller", "controller_support"] and not cg.has_controller_support:
            continue
        if tag in ["pve"] and not (
            cg.is_coop
            or any(g.lower() in ["action", "shooter", "rpg", "survival", "adventure"] for g in (cg.genres or []))
        ):
            continue

        intersected_list.append(cg)

    return CoopIntersectionResponse(
        members=members,
        intersected_games=intersected_list,
        total_shared_games=len(intersected_list),
    )


# ---------------------------------------------------------------------------
# 3. Achievement Tracker & AI Guides
# ---------------------------------------------------------------------------

@router.get("/games/{app_id}/achievements/{steam_id64}", response_model=List[GameAchievement])
async def get_game_achievements(app_id: int, steam_id64: str):
    """
    Fetches full game achievement list with player unlock progress and global rarity percent.
    """
    async with httpx.AsyncClient() as client:
        resolved_id = await resolve_steam_identifier(steam_id64, client)
        achievements = await fetch_game_achievements(app_id, resolved_id, client)
    return achievements


@router.post("/achievements/guide", response_model=GameAchievementGuide)
async def get_achievement_guide(payload: AchievementGuideRequest):
    """
    Returns AI-generated unlock guide for an achievement (checks in-memory cache first).
    """
    return await get_or_generate_achievement_guide(
        app_id=payload.app_id,
        achievement_api_name=payload.achievement_api_name,
        name=payload.name,
        description=payload.description or "",
    )


# ---------------------------------------------------------------------------
# 4. AI Gaming Persona & Roast Generator
# ---------------------------------------------------------------------------

@router.post("/users/{steam_id64}/persona", response_model=AIPersonaData)
async def generate_user_persona(steam_id64: str, payload: PersonaRequest):
    """
    Generates or retrieves cached AI persona archetype and comedy roast tailored to requested tone.
    """
    async with httpx.AsyncClient() as client:
        resolved_id = await resolve_steam_identifier(steam_id64, client)

    return await get_or_generate_persona(
        steam_id64=resolved_id,
        tone=payload.tone,
        force_refresh=payload.force_refresh,
        currency=payload.currency,
    )
