# Deploy JARVIS // OS v5.0 Live on Render (Works From Any Device!)

This setup runs a tiny zero-dependency Python 3 server (`jarvis-web/server.py`) that:
- Serves your interactive **JARVIS // OS v5.0** UI at `/` over HTTPS (so Voice Mic works on phone & desktop)
- Keeps **`GEMINI_API_KEY`** safely on the **server side** (never exposed in public HTML/JS or browser source)
- Lets **every device** open the link and talk to Gemini immediately — zero API key typing in every browser!
- Fetches live AutoTube queue data from `hemrajfamda/autotube-multiplatform/queue.json` via `/api/autotube`

> **Security Note:** Never embed a GitHub Secret directly inside a public HTML/JS file — anyone using *View Source* or DevTools could steal it. Keeping it in **GitHub Secrets → Render Env Var** keeps it 100% private.

## Option A: Direct Deploy on Render (Fastest — ~2 Minutes)

1. Merge PR #1 (`feat/jarvis-os-v5-ui` → `main`):
   https://github.com/hemrajfamda/OpenJarvis/pull/1
2. Open Render Blueprint link:
   https://dashboard.render.com/blueprint/new?repo=https://github.com/hemrajfamda/OpenJarvis
3. When Render asks for environment variables:
   - **`GEMINI_API_KEY`** → paste your Google Gemini API key (required for live AI chat on all devices)
   - **`JARVIS_ACCESS_PIN`** → *(optional)* set a secret PIN if you share the link publicly, so only you can spend your Gemini quota
4. Click **`Apply`** / **`Deploy Blueprint`**.
   In ~20 seconds, your live URL (`https://jarvis-os-web.onrender.com`) opens and works from any phone or PC!

## Option B: Manage `GEMINI_API_KEY` in GitHub Secrets (Auto-Sync to Render)

1. In your repo (`hemrajfamda/OpenJarvis`), go to **Settings → Secrets and variables → Actions** and add:
   - `GEMINI_API_KEY` — your Google Gemini API key
   - `RENDER_API_KEY` — from Render Dashboard → Account Settings → API Keys
   - `RENDER_SERVICE_ID` — your Render service ID (from service URL `srv-...`)
   - `JARVIS_ACCESS_PIN` — *(optional)* PIN to protect `/api/chat`
2. Go to **Actions → Sync GitHub Secrets to Render (JARVIS OS) → Run workflow**.
   It securely updates Render's environment variables (without printing any secret) and triggers a redeploy.

## Local / Offline Preview

Opening `jarvis-web/index.html` directly (without `server.py`) automatically falls back to browser `localStorage` key mode in the **API KEYS** tab + local AutoTube commands (`/status`, `/schedule`, `/uploaded`, `/failed`).

> The original upstream OpenJarvis Docker API blueprint is preserved at `deploy/docker/render.server.yaml`.
