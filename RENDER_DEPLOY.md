# Deploy JARVIS // OS v7.0 on Render

## Core Architecture (`jarvis-web/`)

- **`memory.py`** — Thread-safe SQLite persistent context memory (`sessions`, `messages`, `preferences` tables, WAL mode).
- **`tools.py`** — Gemini function declarations & safe tools:
  - `web_search` — silent background search (`Google CSE` → `SerpAPI` → `DuckDuckGo` fallback; opens zero browser tabs)
  - `ui_action` — emits structured JSON UI events (e.g. `{"action": "show_popup", "title": "...", "data": "..."}`) over SSE
  - `list_repo_files` / `read_repo_file` / `write_repo_file` — sandboxed inside `JARVIS_REPO_ROOT` with path-traversal and `.env`/`.db` protection
  - `get_autotube_status` — live multi-channel YouTube queue metrics & Min 3-Video alerts
  - `save_user_preference` — stores persistent user preferences in SQLite
- **`agent.py`** — Bounded multi-step agent loop (`JARVIS_MAX_STEPS`, default `6`) with live status events, sequential tool execution, error isolation, and real-time SSE streaming.
- **`server.py`** — Serves the Liquid Glass UI + `POST /api/chat/stream` (SSE), `POST /api/chat`, `GET/DELETE /api/memory`, `GET /api/sessions`, `GET/POST/DELETE /api/preferences`, `POST /api/search`, `POST /api/telegram/send`, `GET /api/autotube`, `GET /api/health`, `GET /api/config`.
- **`requirements.txt`** — Minimal requirements (`certifi>=2024.7.4`; core runs on Python 3.11+ stdlib).

## Environment Variables (Render Dashboard)

| Variable | Required | Purpose |
|---|---|---|
| `GEMINI_API_KEY` | Yes (for server AI) | Google Gemini API key |
| `GEMINI_MODEL` | No (`gemini-2.5-flash`) | Default Gemini model |
| `JARVIS_MAX_STEPS` | No (`6`) | Max tool-calling iterations per turn |
| `JARVIS_DB_PATH` | No (`jarvis-web/data/jarvis_memory.db`) | SQLite database file path |
| `SERPAPI_KEY` | No | Optional SerpAPI key for web search |
| `GOOGLE_CSE_KEY` / `GOOGLE_CSE_CX` | No | Optional Google Custom Search API keys |
| `JARVIS_ACCESS_PIN` | No | Optional PIN protecting `/api/chat*`, `/api/memory`, `/api/telegram/send` |
| `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` | No | Optional server-side Telegram broadcaster |
| `JARVIS_ALLOW_FILE_WRITE` | No (`1`) | Set `0` to make repo file tools read-only |

## Render Deployment Notes

1. **Important:** To run SQLite memory, function calling, and SSE streaming, deploy as a **Render Python Web Service** (NOT a Static Site!).
   - Build Command: `pip install -r jarvis-web/requirements.txt`
   - Start Command: `python3 jarvis-web/server.py`
   - Health Check Path: `/api/health`
2. **SQLite Persistence Across Redeploys:**
   - Render's free Web Service filesystem is ephemeral (memory persists across process restarts while the container is up, and resets on fresh deploys).
   - For permanent cross-deploy SQLite storage, attach a **Render Disk** mounted at `/var/data` (available on Starter plan+) and set `JARVIS_DB_PATH=/var/data/jarvis_memory.db`.
3. **SSE Streaming Compatibility:**
   - `/api/chat/stream` sets `Content-Type: text/event-stream`, `Cache-Control: no-cache, no-transform`, and `X-Accel-Buffering: no` so tokens stream smoothly without proxy buffering.
4. **Voice Input/Output:**
   - Kept optional via browser Web Speech API (Mic & TTS speaker toggles in the command bar).
