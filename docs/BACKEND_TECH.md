# Valvix — Backend Technical Documentation

## 1. Tech Stack & Runtime
- **Framework**: FastAPI (`app/main.py`)
- **Architecture**: Stateless, zero-database REST API designed for **Google Cloud Run** (scale-to-zero)
- **Caching**: Bounded in-memory `TTLCache` (`app/core/cache.py`)
- **Validation**: Pydantic v2 (`CamelModel` base class for automatic `snake_case` ↔ `camelCase` JSON aliasing)
- **HTTP Client**: `httpx.AsyncClient`
- **AI SDK**: `google-genai` (`gemini-2.5-flash`)

---

## 2. Directory & Module Breakdown

```text
backend/
├── Dockerfile                  # Cloud Run container (python:3.12-slim + uvicorn on $PORT)
├── .dockerignore
├── .gcloudignore               # Excludes .venv, .env, and caches from Cloud Build uploads
├── requirements.txt            # Minimal dependencies (no SQLAlchemy/Alembic/DB drivers)
├── .env.example                # Environment template
├── test_api.py                 # End-to-end API verification script
└── app/
    ├── main.py                 # FastAPI app, CORS middleware, /health
    ├── core/
    │   ├── config.py           # Pydantic BaseSettings (.env loader)
    │   └── cache.py            # Bounded TTLCache (catalog, library, persona, guide)
    ├── schemas/
    │   ├── steam.py            # CamelModel, SteamGame (with isFree), UserProfile, GameAchievement, GameAchievementGuide
    │   ├── overview.py         # LibraryOverview, SyncResponse
    │   ├── squad.py            # SquadMember, SteamFriendItem, CoopIntersectionRequest/Response
    │   └── persona.py          # PersonaRequest, AIPersonaLLMOutput, AIPersonaData, TelemetrySnapshot
    ├── api/
    │   ├── auth.py             # Steam OpenID 2.0 login/callback & /api/auth/connect
    │   └── routes.py           # Core REST endpoints (/sync, /users/*, /coop/intersect, /games/*, /achievements/*)
    └── services/
        ├── steam_service.py    # Identifier resolution, Steam Web API client, concurrent sync, overview calculator
        ├── crawler.py          # Steam Storefront appdetails crawler with Semaphore(4), package_groups fallback, & 429 backoff
        ├── achievement_service.py # Concurrent 3-way achievement fetch (Schema + Player + Global Rarity)
        └── gemini_service.py   # Gemini 2.5 Flash persona & achievement guide generators + in-memory caching
```

---

## 3. Caching & Latency Optimizations

### A. Bounded In-Memory `TTLCache` (`core/cache.py`)
Because Cloud Run is stateless, `cache.py` provides a lightweight `TTLCache[K, V]` with automatic expiration and max-entry eviction:
- `catalog_cache`: `ttl = 7 days`, `max_entries = 5000` (Storefront metadata per `app_id`)
- `library_cache`: `ttl = 10 minutes`, `max_entries = 200` (`SyncResponse` per `steam_id64`)
- `persona_cache`: `ttl = 24 hours`, `max_entries = 500` (`AIPersonaData` per `(steam_id64, tone, telemetry_hash)`)
- `guide_cache`: `ttl = 7 days`, `max_entries = 2000` (`GameAchievementGuide` per `(app_id, achievement_api_name)`)

### B. Concurrent Sync Pipeline (`services/steam_service.py`)
`sync_user_library` runs external calls in parallel:
1. Resolves identifier (`SteamID64`, profile URL, or vanity name via `ISteamUser/ResolveVanityURL/v1`).
2. Fetches profile summary and owned games (`IPlayerService/GetOwnedGames/v1`) concurrently.
3. Fires achievement count requests (`Semaphore(10)`) and Storefront catalog crawls (`STORE_SEMAPHORE = 4`, skipping `catalog_cache` hits) concurrently via `asyncio.gather`.
4. Stores the `SyncResponse` in `library_cache`.

### C. Concurrent Achievement Fetching (`services/achievement_service.py`)
`fetch_game_achievements` fires `GetSchemaForGame/v2`, `GetPlayerAchievements/v1`, and `GetGlobalAchievementPercentagesForApp/v2` in parallel with `asyncio.gather(..., return_exceptions=True)`.

### D. Pricing & Overview Accuracy (`crawler.py` & `steam_service.py`)
- **Bundle/Package Fallback**: If `price_overview` is absent and `is_free` is `False`, `crawler.py` inspects `package_groups[].subs[].price_in_cents_with_discount`.
- **`isFree` Flag**: `SteamGame` exposes `isFree` so the frontend distinguishes genuinely free games (`Free`) from delisted/unpriced titles (`N/A`).
- **Cost-per-Hour Guard**: `calculate_overview` uses `max(1.0, exact_hours)` and requires `playtime_forever >= 60` for `top_value` so < 1h games never produce inflated cost-per-hour metrics.

---

## 4. AI Services (`services/gemini_service.py`)

### A. AI Persona & Roast (`get_or_generate_persona`)
- **Currency-Aware Prompting**: Converts monetary metrics into the requested `currency` (`USD`, `IDR`, `EUR`, `GBP`, `SGD`, `JPY`) via `_format_currency`.
- **Telemetry Hash**: `SHA-256(steam_id64:tone:currency:total_games:total_hours:unplayed_count:top_games)`.
- **Lean LLM Schema**: Requests `AIPersonaLLMOutput` (`archetypeTitle`, `playstyleSummary`, `strengths`, `comedyRoast`) from `gemini-2.5-flash` via `asyncio.to_thread(...)`.
- **Safe Caching**: Only writes to `persona_cache` when live AI generation succeeds (or when `GEMINI_API_KEY` is intentionally unset).

### B. Achievement Unlock Guides (`get_or_generate_achievement_guide`)
- Looks up `catalog_cache` for the game's title alongside `app_id`.
- Offloads `client.models.generate_content` to `asyncio.to_thread(...)` with `response_schema=GameAchievementGuide` and caches in `guide_cache`.

---

## 5. API Endpoints Summary

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/health` | Service health & stateless status |
| `GET` | `/api/auth/steam/login` | Redirect to Steam OpenID 2.0 |
| `GET` | `/api/auth/steam/callback` | Verify OpenID signature & sync user |
| `POST` | `/api/auth/connect` | Direct Steam identifier connect |
| `POST` | `/api/sync/{identifier}` | Full profile & library sync |
| `GET` | `/api/users/{steam_id64}/overview` | Aggregated `LibraryOverview` KPIs |
| `GET` | `/api/users/{steam_id64}/games` | User's enriched `List[SteamGame]` |
| `GET` | `/api/users/{steam_id64}/friends` | Public Steam friends list |
| `POST` | `/api/coop/intersect` | Shared multiplayer games across squad |
| `GET` | `/api/games/{app_id}/achievements/{steam_id64}` | Achievement list, rarity, & progress |
| `POST` | `/api/achievements/guide` | Cached or Gemini-generated unlock guide |
| `POST` | `/api/users/{steam_id64}/persona` | AI persona & roast (`tone`, `currency`, `forceRefresh`) |
