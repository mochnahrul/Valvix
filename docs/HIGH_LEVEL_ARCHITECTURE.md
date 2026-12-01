# Valvix — High-Level Architecture

## 1. System Purpose & Vision
**Valvix** is a Steam companion web application that turns raw Steam Web API and Storefront telemetry into:
1. **Financial & Time Valuation** — Understand total library value and cost-per-hour efficiency in any supported global currency (`USD`, `IDR`, `EUR`, `GBP`, `SGD`, `JPY`).
2. **Backlog Decisioning** — Categorize unplayed and partially played titles into actionable buckets.
3. **Multiplayer Squad Coordination** — Compute exact game intersections across multiple Steam friends.
4. **AI Telemetry Storytelling** — Generate shareable gamer archetypes, roasts, and achievement walkthroughs via Google Gemini.

---

## 2. System Architecture Diagram

```mermaid
flowchart LR
    User["Player Browser<br/>(React 18 + Vite)"] -->|"HTTP / JSON"| API["FastAPI Backend<br/>(Cloud Run - Stateless)"]
    User -->|"OpenID 2.0 Redirect"| SteamAuth["Steam Community<br/>OpenID"]
    SteamAuth -->|"Callback + SteamID64"| API

    subgraph Backend["Stateless Backend Services"]
        API --> SteamSvc["steam_service.py<br/>(Sync & Overview)"]
        API --> AchSvc["achievement_service.py<br/>(Trophy Progress)"]
        API --> GeminiSvc["gemini_service.py<br/>(Persona & Guides)"]
        SteamSvc --> Crawler["crawler.py<br/>(Storefront Metadata)"]
    end

    SteamSvc -->|"GetPlayerSummaries<br/>GetOwnedGames<br/>GetFriendList"| SteamWebAPI["Steam Web API"]
    AchSvc -->|"GetSchemaForGame<br/>GetPlayerAchievements<br/>GetGlobalPercentages"| SteamWebAPI
    Crawler -->|"appdetails"| SteamStore["Steam Storefront API"]
    GeminiSvc -->|"generate_content<br/>gemini-2.5-flash"| Gemini["Google Gemini API"]

    Backend --> Cache[("In-Memory TTL Cache<br/>(catalog / library / persona / guide)")]
```

---

## 3. Core Data Flows

### A. Profile & Library Sync (`POST /api/sync/{identifier}`)
1. Resolves a `SteamID64`, full Steam profile URL, or custom vanity name to a 17-digit `SteamID64`.
2. Fetches profile summary and owned games concurrently from Steam Web API.
3. Fetches achievement unlock counts for played games concurrently (`Semaphore(10)`).
4. Checks `catalog_cache` in memory and crawls missing Storefront metadata concurrently (`STORE_SEMAPHORE = 4`), including `package_groups` fallback and `isFree` tracking.
5. Computes `LibraryOverview` KPIs and stores the `SyncResponse` in `library_cache` (10m TTL).

### B. Co-op Squad Intersection (`POST /api/coop/intersect`)
1. Resolves all selected squad `steamIds` concurrently.
2. Loads each member's library from `library_cache` or syncs missing members concurrently via `asyncio.gather`.
3. Computes the set intersection (`set.intersection`) of owned `app_id`s.
4. Filters to multiplayer/co-op titles and applies optional mode tags (`online_coop`, `local_coop`, `controller`, `pve`).

### C. AI Persona & Roast (`POST /api/users/{steam_id64}/persona`)
1. Loads the user's library from `library_cache` (or syncs on miss) and formats monetary values in the user's selected display currency (`USD`, `IDR`, etc.).
2. Computes a deterministic SHA-256 `telemetry_hash` including `steamId64`, `tone`, `currency`, and library stats.
3. Returns cached `AIPersonaData` from `persona_cache` on hash hit; on miss (or `forceRefresh`), calls `gemini-2.5-flash` in a background thread (`asyncio.to_thread`) using a lean `AIPersonaLLMOutput` schema.
4. Caches in RAM only when live AI generation succeeds (preventing temporary API outages from poisoning the cache).

### D. Multi-Currency Valuation Strategy
- **Canonical Storefront Pricing**: Storefront prices are fetched in base IDR (`price_initial_idr`, `price_final_idr`) with `isFree` preserved.
- **Display Layer**: `CurrencyContext` on the frontend defaults to `USD` (`$`) for global accessibility and converts values on the fly to `USD`, `IDR`, `EUR`, `GBP`, `SGD`, or `JPY`.
- **AI Alignment**: The active `currency` code is passed to `/api/users/{steam_id64}/persona` so AI-generated roasts and summaries reference the same currency shown on screen.

---

## 4. Performance & Resilience Design
- **Zero-Database Statelessness**: No database provisioning, migrations, or persistent disk costs — ideal for GCP Cloud Run scale-to-zero.
- **Two-Tier Caching**:
  - **Backend RAM (`TTLCache`)**: `catalog_cache` (7d), `library_cache` (10m), `persona_cache` (24h), `guide_cache` (7d) while container instances are warm.
  - **Frontend**: 2-minute `memoryCache` (`api.ts`) + `localStorage` persistence for instant tab switching and cold-start resilience.
- **Concurrent External Fetches**: Steam achievement endpoints, Storefront crawls, and squad member syncs all execute concurrently via `asyncio.gather`.
- **Graceful Degradation**: Missing `STEAM_API_KEY` or `GEMINI_API_KEY` triggers deterministic local fallbacks so the app remains functional in offline/demo environments.
