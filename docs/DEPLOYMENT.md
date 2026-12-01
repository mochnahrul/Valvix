# Valvix — Production Deployment Guide (Cloud Run + Vercel)

A complete guide to deploying **Valvix** on a **free / near-zero-cost** stateless stack:
- **Frontend**: **Vercel** (Free Hobby Plan)
- **Backend**: **Google Cloud Run** (Stateless, scale-to-zero, **zero database** — uses in-memory TTL caches)

Because Cloud Run scales to `0` instances when idle and has a generous free tier (2M requests/month, 180,000 vCPU-seconds/month), running Valvix without a VM or database keeps costs at **$0** for typical personal/portfolio traffic.

---

## Production Architecture

```text
Browser (HTTPS)
   │
   ├──► https://your-app.vercel.app         (Vercel CDN - React/Vite)
   │         │
   │         ▼  (VITE_API_BASE_URL)
   └──► https://valvix-backend-xxx.run.app/api  (GCP Cloud Run - Stateless FastAPI)
             │
             ├──► In-Memory TTL Caches (catalog, library, persona, guides)
             ├──► Steam Web API & Storefront API
             └──► Google Gemini 2.5 Flash API
```

---

## Part 1: Deploy Backend to GCP Cloud Run

### 1. Prerequisites
- Google Cloud project with **Cloud Run API** and **Cloud Build API** enabled.
- [Google Cloud CLI (`gcloud`)](https://cloud.google.com/sdk/docs/install) installed and authenticated (`gcloud auth login`), OR deploy directly via GitHub in the Cloud Run Console.

### 2. Option A — Deploy via `gcloud` CLI (Fastest)
From the `backend/` directory:

```bash
cd backend
gcloud run deploy valvix-backend \
  --source . \
  --region us-central1 \
  --allow-unauthenticated \
  --memory 512Mi \
  --cpu 1 \
  --min-instances 0 \
  --max-instances 3 \
  --set-env-vars "STEAM_API_KEY=your_steam_key,GEMINI_API_KEY=your_gemini_key,FRONTEND_URL=https://your-app.vercel.app,ENVIRONMENT=production"
```

Cloud Run automatically builds `backend/Dockerfile`, exposes HTTPS out of the box (no Nginx or Certbot needed!), and gives you a URL like:
`https://valvix-backend-xxxxxxxxxx-uc.a.run.app`

Verify health:
```bash
curl https://valvix-backend-xxxxxxxxxx-uc.a.run.app/health
```

### 3. Option B — Deploy via Google Cloud Console (UI)
1. Open **Cloud Run → Create Service**.
2. Choose **Continuously deploy from a repository (source or container)** → connect your GitHub repo **Valvix**.
3. Under **Build Configuration**:
   - **Branch**: `^main$`
   - **Build Type**: **Dockerfile**
   - **Source location**: `/backend/Dockerfile`
4. Under **Authentication**: select **Allow unauthenticated invocations**.
5. Under **Container(s), Volumes, Networking, Security → Variables & Secrets**, add:
   - `STEAM_API_KEY`
   - `GEMINI_API_KEY`
   - `FRONTEND_URL` (e.g. `https://your-app.vercel.app`)
   - `ENVIRONMENT` = `production`
6. Set **Minimum instances = `0`** (scale to zero when idle) and **Memory = `512 MiB`**.
7. Click **Create**.

---

## Part 2: Deploy Frontend to Vercel (Free)

1. Push the **Valvix** repository to GitHub.
2. Open [Vercel Dashboard](https://vercel.com/) → **Add New → Project** → import your **Valvix** GitHub repository.
3. Under **Project Settings**:
   - **Framework Preset**: `Vite`
   - **Root Directory**: `frontend`
   - **Build Command**: `npm run build`
   - **Output Directory**: `dist`
4. Add **Environment Variable** (Type: **Config**):
   - **Name**: `VITE_API_BASE_URL`
   - **Value**: `https://valvix-backend-xxxxxxxxxx-uc.a.run.app/api`
5. Click **Deploy**.

### Sync Backend CORS Origin
Once you know your Vercel URL (e.g. `https://valvix-hub.vercel.app`), update `FRONTEND_URL` on Cloud Run:
```bash
gcloud run services update valvix-backend \
  --region us-central1 \
  --update-env-vars "FRONTEND_URL=https://valvix-hub.vercel.app"
```
*(Remember: `FRONTEND_URL` must match the exact Vercel origin without extra paths).*

---

## Part 3: Notes on Stateless Behavior
- **Zero Database Maintenance**: No SQLite backups, migrations, or persistent disks needed.
- **In-Memory Caching**: While a Cloud Run instance is warm, `catalog_cache` (7d), `library_cache` (10m), `persona_cache` (24h), and `guide_cache` (7d) serve repeat requests directly from RAM.
- **Browser Persistence**: The frontend also persists the active profile and synced games in `localStorage` so returning users see their dashboard immediately even if Cloud Run cold-starts.
