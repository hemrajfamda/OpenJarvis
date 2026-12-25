#!/usr/bin/env python3
"""JARVIS // OS v7.0 backend server.

Provides:
- Static serving for `jarvis-web/index.html` and assets
- Persistent SQLite context memory (`memory.py`)
- Gemini function calling & backend tools (`tools.py`)
- Real-time SSE streaming (`POST /api/chat/stream`)
- Bounded multi-step agentic workflow loop (`agent.py`)
- Optional Telegram bot proxy (`POST /api/telegram/send`) and live AutoTube analytics
"""

from __future__ import annotations

import hmac
import json
import mimetypes
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

# Ensure sibling modules (`memory.py`, `tools.py`, `agent.py`) are importable regardless of CWD.
BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from agent import get_max_steps, run_agent
from memory import MemoryStore
from tools import tool_web_search
from zero_api_agent import run_zero_api_agent

INDEX_FILE = BASE_DIR / "index.html"
MAX_BODY_BYTES = 64 * 1024  # 64 KB
DEFAULT_AUTOTUBE_URL = (
    "https://raw.githubusercontent.com/hemrajfamda/autotube-multiplatform/main/queue.json"
)
DEFAULT_AUTOTUBE_FLOW_URL = (
    "https://raw.githubusercontent.com/hemrajfamda/autotube-flow/main/data/video-queue.json"
)
DEFAULT_ANALYTICS_URL = (
    "https://raw.githubusercontent.com/hemrajfamda/autotube-multiplatform/main/analytics.json"
)

_YT_ID_RE = re.compile(r"(?:v=|youtu\.be/|shorts/|embed/)([A-Za-z0-9_-]{11})")


def _extract_yt_id(url: str) -> str:
    m = _YT_ID_RE.search(url or "")
    return m.group(1) if m else ""

# Single shared thread-safe SQLite memory store across requests.
MEMORY = MemoryStore()


def _get_api_key() -> str:
    return os.environ.get("GEMINI_API_KEY", "").strip()


def _get_default_model() -> str:
    configured = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash").strip()
    return configured or "gemini-2.5-flash"


def _get_access_pin() -> str:
    return os.environ.get("JARVIS_ACCESS_PIN", "").strip()


def _is_pin_valid(provided: str) -> bool:
    expected = _get_access_pin()
    if not expected:
        return True
    return hmac.compare_digest(provided.strip(), expected)


def _normalize_channel_key(video: dict[str, Any]) -> str:
    ch = str(video.get("channel_id") or "").strip()
    if ch:
        return ch
    chat_id = str(video.get("chat_id") or "").strip()
    if chat_id:
        return f"legacy-{chat_id}"
    return "default"


def _is_untitled(title: str) -> bool:
    t = (title or "").strip().lower()
    return not t or t in ("untitled", "untitled video", "video", "\u200btitle:", "title:")


def _fetch_json_url(url: str) -> Any:
    req = urllib.request.Request(url, headers={"User-Agent": "JarvisOS/9.0"}, method="GET")
    with urllib.request.urlopen(req, timeout=8) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _load_live_autotube() -> dict[str, Any]:
    url = os.environ.get("AUTOTUBE_QUEUE_URL", DEFAULT_AUTOTUBE_URL).strip()
    flow_url = os.environ.get("AUTOTUBE_FLOW_QUEUE_URL", DEFAULT_AUTOTUBE_FLOW_URL).strip()
    analytics_url = os.environ.get("AUTOTUBE_ANALYTICS_URL", DEFAULT_ANALYTICS_URL).strip()

    data: Any = {"videos": []}
    flow_data: Any = {"videos": [], "daily_limit": 3, "upload_slots": ["09:00", "15:00", "19:00"], "timezone": "Asia/Kolkata"}
    analytics_data: dict[str, Any] = {"channels": {}, "videos": {}, "totals": {}}
    errors: list[str] = []

    try:
        data = _fetch_json_url(url)
    except Exception as exc:
        errors.append(f"multiplatform: {exc}")

    try:
        fetched_flow = _fetch_json_url(flow_url)
        if isinstance(fetched_flow, dict):
            flow_data = fetched_flow
        elif isinstance(fetched_flow, list):
            flow_data["videos"] = fetched_flow
    except Exception as exc:
        errors.append(f"autotube-flow: {exc}")

    try:
        fetched_an = _fetch_json_url(analytics_url)
        if isinstance(fetched_an, dict):
            analytics_data = fetched_an
    except Exception as exc:
        errors.append(f"analytics: {exc}")

    videos = data.get("videos", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
    flow_videos = flow_data.get("videos", []) if isinstance(flow_data, dict) else []

    by_ch: dict[str, list[dict[str, Any]]] = defaultdict(list)
    daily_uploads: Counter[str] = Counter()
    all_videos_compact: list[dict[str, Any]] = []

    def _ingest_video(v: dict[str, Any], ch: str, source_repo: str) -> None:
        raw_status = str(v.get("status") or "unknown").lower()
        status = "ready" if raw_status in ("queued", "pending", "ready") else raw_status
        title_raw = str(v.get("title") or v.get("file_name") or "Untitled Video").strip()
        row = dict(v)
        row["status"] = status
        row["title"] = title_raw
        by_ch[ch].append(row)
        if status == "uploaded":
            date_key = str(v.get("uploaded_at") or v.get("updated_at") or v.get("received_at") or v.get("created_at") or "")[:10]
            if len(date_key) == 10:
                daily_uploads[date_key] += 1
        yt_url = v.get("youtube_url") or ""
        yt_vid = _extract_yt_id(yt_url)
        vstat = (analytics_data.get("videos") or {}).get(yt_vid) or {}
        all_videos_compact.append(
            {
                "job_id": v.get("job_id") or f"ID-{v.get('id')}",
                "channel": ch,
                "source_repo": source_repo,
                "title": title_raw,
                "status": status,
                "needs_metadata": bool(status == "ready" and _is_untitled(title_raw)),
                "scheduled_at": v.get("scheduled_at") or "",
                "uploaded_at": str(v.get("uploaded_at") or v.get("updated_at") or v.get("received_at") or "")[:19],
                "youtube_url": yt_url,
                "video_id": yt_vid,
                "views": int(vstat.get("views") or 0),
                "likes": int(vstat.get("likes") or 0),
                "comments": int(vstat.get("comments") or 0),
                "thumbnail": vstat.get("thumbnail") or (f"https://i.ytimg.com/vi/{yt_vid}/mqdefault.jpg" if yt_vid else ""),
                "instagram_status": v.get("instagram_status") or "none",
                "facebook_status": v.get("facebook_status") or "none",
                "error": (v.get("error") or v.get("instagram_error") or v.get("facebook_error") or "")[:160],
            }
        )

    for v in videos:
        if isinstance(v, dict):
            _ingest_video(v, _normalize_channel_key(v), "hemrajfamda/autotube-multiplatform")

    # Always register autotube-flow and merge cached history with live data/video-queue.json
    by_ch.setdefault("autotube-flow", [])
    seen_flow: set[str] = set()
    hist_path = BASE_DIR / "autotube_flow_history.json"
    hist_videos: list[dict[str, Any]] = []
    if hist_path.exists():
        try:
            loaded_h = json.loads(hist_path.read_text(encoding="utf-8"))
            if isinstance(loaded_h, list):
                hist_videos = loaded_h
        except Exception:
            pass
    for v in list(flow_videos) + hist_videos:
        if isinstance(v, dict):
            dk = str(v.get("youtube_url") or v.get("job_id") or "").strip()
            if dk and dk in seen_flow:
                continue
            if dk:
                seen_flow.add(dk)
            _ingest_video(v, "autotube-flow", "hemrajfamda/autotube-flow")

    channels: dict[str, dict[str, Any]] = {}
    an_channels = analytics_data.get("channels") or {}
    for ch, items in sorted(by_ch.items()):
        st = Counter(str(i.get("status") or "unknown") for i in items)
        fb = Counter(str(i.get("facebook_status") or "none") for i in items)
        ig = Counter(str(i.get("instagram_status") or "none") for i in items)
        sched = sum(1 for i in items if i.get("scheduled_at") and i.get("status") != "uploaded")
        needs_meta = sum(1 for i in items if i.get("status") == "ready" and _is_untitled(str(i.get("title") or "")))
        an_ch = an_channels.get(ch) or {}
        channels[ch] = {
            "total": len(items),
            "uploaded": st.get("uploaded", 0),
            "ready": st.get("ready", 0),
            "needs_metadata": needs_meta,
            "scheduled": sched,
            "failed": st.get("failed", 0),
            "ig_published": ig.get("published", 0) + ig.get("uploaded", 0),
            "ig_failed": ig.get("failed", 0),
            "ig_skipped": ig.get("skipped", 0),
            "fb_published": fb.get("published", 0) + fb.get("uploaded", 0),
            "fb_failed": fb.get("failed", 0),
            "yt_title": an_ch.get("title") or "",
            "yt_handle": an_ch.get("handle") or "",
            "yt_avatar": an_ch.get("avatar") or "",
            "subscriber_count": int(an_ch.get("subscriber_count") or 0),
            "view_count": int(an_ch.get("view_count") or 0),
            "video_count": int(an_ch.get("video_count") or 0),
        }

    uploaded_list = [v for v in all_videos_compact if v["status"] == "uploaded"]
    scheduled_list = [v for v in all_videos_compact if v["scheduled_at"] and v["status"] != "uploaded"]
    failed_list = [
        v for v in all_videos_compact
        if v["status"] == "failed" or v["instagram_status"] == "failed" or v["facebook_status"] == "failed"
    ]

    return {
        "ok": True,
        "repo": "hemrajfamda/autotube-multiplatform + hemrajfamda/autotube-flow",
        "repos": ["hemrajfamda/autotube-multiplatform", "hemrajfamda/autotube-flow"],
        "channel_meta": {
            "autotube-flow": {
                "repo": "hemrajfamda/autotube-flow",
                "daily_limit": int(flow_data.get("daily_limit") or 3),
                "upload_slots": flow_data.get("upload_slots") or ["09:00", "15:00", "19:00"],
                "timezone": flow_data.get("timezone") or "Asia/Kolkata",
            }
        },
        "analytics": analytics_data,
        "sync_errors": errors,
        "counts": {
            "total": len(all_videos_compact),
            "uploaded": len(uploaded_list),
            "ready": sum(1 for v in all_videos_compact if v["status"] == "ready"),
            "needs_metadata": sum(1 for v in all_videos_compact if v["needs_metadata"]),
            "failed": sum(1 for v in all_videos_compact if v["status"] == "failed"),
            "scheduled": len(scheduled_list),
        },
        "channels": channels,
        "daily_uploads": dict(sorted(daily_uploads.items())),
        "uploaded": uploaded_list[-12:],
        "scheduled": scheduled_list,
        "failed": failed_list,
        "videos": all_videos_compact,
    }


def _send_telegram(bot_token: str, chat_id: str, text: str) -> dict[str, Any]:
    url = f"https://api.telegram.org/bot{urllib.parse.quote(bot_token, safe=':')}/sendMessage"
    payload = json.dumps({"chat_id": chat_id, "text": text}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace").replace(bot_token, "[REDACTED]")
        raise RuntimeError(f"Telegram HTTP {exc.code}: {err_body[:160]}") from None


def _format_sse(event: str, data: dict[str, Any]) -> bytes:
    payload = json.dumps(data, ensure_ascii=False)
    return f"event: {event}\ndata: {payload}\n\n".encode("utf-8")


class JarvisHandler(BaseHTTPRequestHandler):
    server_version = "JarvisOS/7.0"

    def log_message(self, format: str, *args: Any) -> None:
        sys.stderr.write(f"[jarvis-web] {self.address_string()} - {format % args}\n")

    def _send_security_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")

    def _send_json(self, status: int, data: dict[str, Any]) -> None:
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self._send_security_headers()
        self.end_headers()
        self.wfile.write(raw)

    def _read_json(self) -> dict[str, Any] | None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._send_json(400, {"error": "Invalid Content-Length header."})
            return None
        if length <= 0 or length > MAX_BODY_BYTES:
            self._send_json(413, {"error": "Request body empty or too large (max 64KB)."})
            return None
        raw = self.rfile.read(length)
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except Exception:
            self._send_json(400, {"error": "Invalid JSON payload."})
            return None
        if not isinstance(parsed, dict):
            self._send_json(400, {"error": "JSON body must be an object."})
            return None
        return parsed

    def _serve_file(self, target: Path) -> None:
        if not target.is_file():
            self._send_json(404, {"error": "Not found"})
            return
        content = target.read_bytes()
        ctype, _ = mimetypes.guess_type(str(target))
        if target.suffix == ".html":
            ctype = "text/html; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", ctype or "application/octet-stream")
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store" if target.suffix == ".html" else "public, max-age=86400")
        self._send_security_headers()
        self.end_headers()
        self.wfile.write(content)

    def _check_pin(self) -> bool:
        if not _is_pin_valid(self.headers.get("X-Jarvis-Pin", "")):
            self._send_json(401, {"error": "Invalid or missing Access PIN."})
            return False
        return True

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/api/health":
            self._send_json(
                200,
                {
                    "ok": True,
                    "version": "7.5",
                    "zero_api_mode": not bool(_get_api_key()),
                    "gemini_configured": bool(_get_api_key()),
                    "telegram_configured": bool(os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()),
                    "pin_required": bool(_get_access_pin()),
                    "streaming": True,
                    "memory": "sqlite",
                    "max_steps": get_max_steps(),
                    "model": _get_default_model() if _get_api_key() else "open-source-zero-api",
                },
            )
            return

        if path == "/api/config":
            self._send_json(
                200,
                {
                    "version": "7.5",
                    "zeroApiMode": not bool(_get_api_key()),
                    "serverGemini": bool(_get_api_key()),
                    "serverTelegram": bool(os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()),
                    "pinRequired": bool(_get_access_pin()),
                    "streaming": True,
                    "memoryEnabled": True,
                    "maxSteps": get_max_steps(),
                    "model": _get_default_model() if _get_api_key() else "open-source-zero-api",
                    "openTools": [
                        "wikipedia",
                        "duckduckgo_search",
                        "open_meteo_weather",
                        "frankfurter_currency",
                        "hacker_news",
                        "free_dictionary",
                        "calculator",
                        "sqlite_memory",
                        "repo_files",
                        "autotube",
                    ],
                },
            )
            return

        if path == "/api/sessions":
            if not self._check_pin():
                return
            self._send_json(200, {"ok": True, "sessions": MEMORY.list_sessions()})
            return

        if path == "/api/memory":
            if not self._check_pin():
                return
            sid = (qs.get("session_id", ["default"])[0] or "default").strip()
            limit = int((qs.get("limit", ["30"])[0] or "30"))
            self._send_json(200, {"ok": True, "session_id": sid, "messages": MEMORY.get_messages(sid, limit=limit)})
            return

        if path == "/api/preferences":
            if not self._check_pin():
                return
            self._send_json(200, {"ok": True, "preferences": MEMORY.get_preferences()})
            return

        if path == "/api/autotube":
            try:
                self._send_json(200, _load_live_autotube())
            except Exception as exc:
                self._send_json(502, {"ok": False, "error": f"AutoTube fetch failed: {exc}"})
            return

        if path == "/api/analytics":
            try:
                merged = _load_live_autotube()
                self._send_json(200, {"ok": True, **(merged.get("analytics") or {})})
            except Exception as exc:
                self._send_json(502, {"ok": False, "error": f"Analytics fetch failed: {exc}"})
            return

        if path in ("/", "/index.html", "/jarvis-os.html"):
            self._serve_file(INDEX_FILE)
            return

        candidate = (BASE_DIR / path.lstrip("/")).resolve()
        if candidate.is_file() and candidate.is_relative_to(BASE_DIR) and candidate.suffix not in (".py", ".db", ".sqlite"):
            self._serve_file(candidate)
            return

        self._serve_file(INDEX_FILE)

    def do_DELETE(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(parsed.query)
        if not self._check_pin():
            return
        if parsed.path == "/api/memory":
            sid = (qs.get("session_id", ["default"])[0] or "default").strip()
            deleted = MEMORY.clear_session(sid)
            self._send_json(200, {"ok": True, "session_id": sid, "deleted_messages": deleted})
            return
        if parsed.path == "/api/preferences":
            key = (qs.get("key", [""])[0] or "").strip()
            removed = MEMORY.delete_preference(key)
            self._send_json(200, {"ok": True, "key": key, "removed": removed})
            return
        self._send_json(404, {"error": "Unknown API endpoint"})

    def do_POST(self) -> None:
        path = urllib.parse.urlparse(self.path).path

        if path == "/api/preferences":
            if not self._check_pin():
                return
            payload = self._read_json()
            if payload is None:
                return
            key = str(payload.get("key", "")).strip()
            value = str(payload.get("value", ""))
            if not key:
                self._send_json(400, {"error": "key is required."})
                return
            MEMORY.set_preference(key, value)
            self._send_json(200, {"ok": True, "preferences": MEMORY.get_preferences()})
            return

        if path == "/api/search":
            if not self._check_pin():
                return
            payload = self._read_json()
            if payload is None:
                return
            query = str(payload.get("query", "")).strip()
            res = tool_web_search(query, int(payload.get("max_results", 5) or 5))
            self._send_json(200 if res.get("ok") else 502, res)
            return

        if path == "/api/telegram/send":
            if not self._check_pin():
                return
            payload = self._read_json()
            if payload is None:
                return
            bot_token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
            chat_id = str(payload.get("chat_id") or os.environ.get("TELEGRAM_CHAT_ID", "")).strip()
            text = str(payload.get("text", "")).strip()
            if not bot_token:
                self._send_json(503, {"error": "Server TELEGRAM_BOT_TOKEN is not configured."})
                return
            if not chat_id or not text:
                self._send_json(400, {"error": "chat_id and text are required."})
                return
            try:
                result = _send_telegram(bot_token, chat_id, text[:4000])
                self._send_json(200, {"ok": bool(result.get("ok")), "result": result.get("result")})
            except Exception as exc:
                self._send_json(502, {"error": str(exc)})
            return

        if path == "/api/chat/stream":
            if not self._check_pin():
                return
            payload = self._read_json()
            if payload is None:
                return
            prompt = str(payload.get("prompt") or payload.get("message") or "").strip()
            if not prompt:
                self._send_json(400, {"error": "Prompt is required."})
                return
            session_id = str(payload.get("session_id") or "default").strip()[:100]
            model = str(payload.get("model", _get_default_model())).strip()
            system_context = str(payload.get("systemContext", "")).strip()[:5000]

            # Start real-time Server-Sent Events stream.
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache, no-transform")
            self.send_header("Connection", "close")
            self.send_header("X-Accel-Buffering", "no")
            self._send_security_headers()
            self.end_headers()

            def _emit(event: str, data: dict[str, Any]) -> None:
                self.wfile.write(_format_sse(event, data))
                self.wfile.flush()

            try:
                api_key = _get_api_key()
                if api_key:
                    run_agent(
                        prompt=prompt,
                        session_id=session_id,
                        memory=MEMORY,
                        api_key=api_key,
                        model=model,
                        system_context=system_context,
                        autotube_loader=_load_live_autotube,
                        emit=_emit,
                        use_streaming=True,
                    )
                else:
                    run_zero_api_agent(
                        prompt=prompt,
                        session_id=session_id,
                        memory=MEMORY,
                        autotube_loader=_load_live_autotube,
                        emit=_emit,
                        use_streaming=True,
                    )
            except (BrokenPipeError, ConnectionResetError):
                return
            except Exception as exc:
                try:
                    _emit("error", {"message": str(exc)})
                    _emit("done", {"error": True, "session_id": session_id})
                except Exception:
                    pass
            return

        if path == "/api/chat":
            if not self._check_pin():
                return
            payload = self._read_json()
            if payload is None:
                return
            prompt = str(payload.get("prompt") or payload.get("message") or "").strip()
            if not prompt:
                self._send_json(400, {"error": "Prompt is required."})
                return
            session_id = str(payload.get("session_id") or "default").strip()[:100]
            model = str(payload.get("model", _get_default_model())).strip()
            system_context = str(payload.get("systemContext", "")).strip()[:5000]
            try:
                api_key = _get_api_key()
                if api_key:
                    res = run_agent(
                        prompt=prompt,
                        session_id=session_id,
                        memory=MEMORY,
                        api_key=api_key,
                        model=model,
                        system_context=system_context,
                        autotube_loader=_load_live_autotube,
                        use_streaming=False,
                    )
                else:
                    res = run_zero_api_agent(
                        prompt=prompt,
                        session_id=session_id,
                        memory=MEMORY,
                        autotube_loader=_load_live_autotube,
                        use_streaming=False,
                    )
                self._send_json(200, res)
            except Exception as exc:
                self._send_json(502, {"error": str(exc)})
            return

        self._send_json(404, {"error": "Unknown API endpoint"})


def main() -> None:
    port = int(os.environ.get("PORT", "10000"))
    host = os.environ.get("HOST", "0.0.0.0")
    server = ThreadingHTTPServer((host, port), JarvisHandler)
    print(
        f"JARVIS // OS v7.0 listening on http://{host}:{port} "
        f"(serverGemini={bool(_get_api_key())}, db={MEMORY.db_path}, maxSteps={get_max_steps()})",
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
