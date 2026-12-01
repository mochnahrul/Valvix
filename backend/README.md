# Valvix Backend Documentation

A stateless, high-performance asynchronous REST API powered by **FastAPI**, **HTTPX**, and **Pydantic v2**, designed for **Google Cloud Run** (scale-to-zero, zero database). Valvix analyzes Steam library telemetry, computes co-op multiplayer squad intersections, and synthesizes gamer archetypes and achievement guides using **Google Gemini AI**.

---

## Architecture Overview

```text
FastAPI App (app/main.py)
 ├── Auth & OpenID (app/api/auth.py)
 └── Core API Router (app/api/routes.py)
       ├── steam_service.py       ──► Steam Web API
       ├── crawler.py             ──► Steam Storefront API
       ├── achievement_service.py ──► Steam Achievements API
       └── gemini_service.py      ──► Google Gemini 2.5 Flash
             │
             ▼
       In-Memory TTLCache (app/core/cache.py)
```

---

## Directory Structure

```text
backend/
├── Dockerfile                   # Cloud Run container (uvicorn on $PORT)
├── .dockerignore
├── .gcloudignore                # Excludes .venv, .env, and caches from Cloud Build
├── requirements.txt             # Minimal Python dependencies (no DB drivers)
├── .env.example                 # Environment template
├── test_api.py                  # API verification script
└── app/
    ├── main.py                  # FastAPI initialization, CORS, /health
    ├── core/
    │   ├── config.py            # Pydantic v2 settings
    │   └── cache.py             # Bounded in-memory TTLCache
    ├── schemas/
    │   ├── overview.py          # LibraryKPIs & sync response models
    │   ├── persona.py           # AI persona & roast schemas
    │   ├── squad.py             # Squad members & co-op intersection schemas
    │   └── steam.py             # Steam game & achievement models
    ├── api/
    │   ├── auth.py              # Steam OpenID 2.0 & /api/auth/connect
    │   └── routes.py            # Core endpoints (/sync, /users/*, /coop/intersect, /games/*, /achievements/*)
    └── services/
        ├── achievement_service.py # Concurrent 3-way achievement fetcher
        ├── crawler.py             # Storefront crawler (price_overview + package_groups fallback)
        ├── gemini_service.py      # Google Gemini AI generator + in-memory cache
        └── steam_service.py       # Steam Web API client & overview calculator
```

---

## Setup & Execution

### 1. Environment Configuration
```powershell
cd backend
copy .env.example .env
```
Fill `backend/.env`:
```env
STEAM_API_KEY=your_steam_web_api_key_here
GEMINI_API_KEY=your_gemini_api_key_here
FRONTEND_URL=http://localhost:5173
ENVIRONMENT=development
```

### 2. Installation & Run Locally
```powershell
python -m venv .venv
.\.venv\Scripts\activate
pip install -r requirements.txt
uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```
Interactive Swagger docs: `http://127.0.0.1:8000/docs`

> For full Cloud Run deployment instructions and deep technical details, see [Deployment Guide](../docs/DEPLOYMENT.md) and [Backend Technical Guide](../docs/BACKEND_TECH.md).
