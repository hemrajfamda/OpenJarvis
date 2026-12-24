#!/usr/bin/env python3
"""Lightweight zero-dependency web server for JARVIS // OS v5.0.

Serves jarvis-web/index.html over HTTP, securely proxies Gemini/Groq/OpenRouter
requests when server env vars are set, and exposes rich live multi-channel
AutoTube analytics via /api/autotube.
"""

from __future__ import annotations

import hmac
import json
import mimetypes
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent
INDEX_FILE = BASE_DIR / "index.html"
MAX_BODY_BYTES = 64 * 1024  # 64 KB
ALLOWED_GEMINI_MODELS = {
    "gemini-2.5-flash",
    "gemini-2.0-flash",
    "gemini-1.5-flash",
}
DEFAULT_AUTOTUBE_URL = (
    "https://raw.githubusercontent.com/hemrajfamda/autotube-multiplatform/main/queue.json"
)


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
    return not t or t in ("untitled", "untitled video", "​title:", "title:")


def _load_live_autotube() -> dict[str, Any]:
    url = os.environ.get("AUTOTUBE_QUEUE_URL", DEFAULT_AUTOTUBE_URL).strip()
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "JarvisOS-v5/2.0"},
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=8) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    videos = data.get("videos", []) if isinstance(data, dict) else data
    by_ch: dict[str, list[dict[str, Any]]] = defaultdict(list)
    daily_uploads: Counter[str] = Counter()

    all_videos_compact: list[dict[str, Any]] = []
    for v in videos:
        if not isinstance(v, dict):
            continue
        ch = _normalize_channel_key(v)
        by_ch[ch].append(v)
        status = str(v.get("status") or "unknown")
        if status == "uploaded":
            date_key = str(v.get("uploaded_at") or v.get("updated_at") or v.get("created_at") or "")[:10]
            if len(date_key) == 10:
                daily_uploads[date_key] += 1
        all_videos_compact.append(
            {
                "job_id": v.get("job_id") or f"ID-{v.get('id')}",
                "channel": ch,
                "title": (v.get("title") or "Untitled Video").strip(),
                "status": status,
                "needs_metadata": bool(status == "ready" and _is_untitled(str(v.get("title") or ""))),
                "scheduled_at": v.get("scheduled_at") or "",
                "uploaded_at": str(v.get("uploaded_at") or v.get("updated_at") or "")[:19],
                "youtube_url": v.get("youtube_url") or "",
                "instagram_status": v.get("instagram_status") or "none",
                "facebook_status": v.get("facebook_status") or "none",
                "error": (v.get("error") or v.get("instagram_error") or v.get("facebook_error") or "")[:160],
            }
        )

    channels: dict[str, dict[str, Any]] = {}
    for ch, items in sorted(by_ch.items()):
        st = Counter(str(i.get("status") or "unknown") for i in items)
        fb = Counter(str(i.get("facebook_status") or "none") for i in items)
        ig = Counter(str(i.get("instagram_status") or "none") for i in items)
        sched = sum(1 for i in items if i.get("scheduled_at") and i.get("status") != "uploaded")
        needs_meta = sum(1 for i in items if i.get("status") == "ready" and _is_untitled(str(i.get("title") or "")))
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
        }

    uploaded_list = [v for v in all_videos_compact if v["status"] == "uploaded"]
    scheduled_list = [v for v in all_videos_compact if v["scheduled_at"] and v["status"] != "uploaded"]
    failed_list = [v for v in all_videos_compact if v["status"] == "failed" or v["instagram_status"] == "failed" or v["facebook_status"] == "failed"]

    return {
        "ok": True,
        "repo": "hemrajfamda/autotube-multiplatform",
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


def _call_gemini(prompt: str, model: str, system_context: str) -> str:
    api_key = _get_api_key()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is not configured on the server.")

    default_model = _get_default_model()
    selected_model = model if (model in ALLOWED_GEMINI_MODELS or model == default_model) else default_model
    safe_model = urllib.parse.quote(selected_model, safe="-.")
    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/{safe_model}:generateContent"
        f"?key={urllib.parse.quote(api_key, safe='')}"
    )

    full_text = f"{system_context}\n\nUser Command: {prompt}" if system_context else prompt
    payload = {
        "contents": [{"role": "user", "parts": [{"text": full_text}]}],
        "generationConfig": {"temperature": 0.7, "maxOutputTokens": 700},
    }
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace").replace(api_key, "[REDACTED]")
        raise RuntimeError(f"Gemini API HTTP {exc.code}: {err_body[:180]}") from None
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Gemini network error: {exc.reason}") from None

    candidates = data.get("candidates") or []
    if not candidates:
        return "No response received from Gemini."
    parts = (candidates[0].get("content") or {}).get("parts") or []
    text = "".join(str(p.get("text", "")) for p in parts if isinstance(p, dict)).strip()
    return text or "No text response received from Gemini."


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


class JarvisHandler(BaseHTTPRequestHandler):
    server_version = "JarvisOS/6.0"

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

    def do_GET(self) -> None:
        parsed_path = urllib.parse.urlparse(self.path).path

        if parsed_path == "/api/health":
            self._send_json(
                200,
                {
                    "ok": True,
                    "version": "6.0",
                    "gemini_configured": bool(_get_api_key()),
                    "telegram_configured": bool(os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()),
                    "pin_required": bool(_get_access_pin()),
                    "model": _get_default_model(),
                },
            )
            return

        if parsed_path == "/api/config":
            self._send_json(
                200,
                {
                    "serverGemini": bool(_get_api_key()),
                    "serverTelegram": bool(os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()),
                    "pinRequired": bool(_get_access_pin()),
                    "model": _get_default_model(),
                },
            )
            return

        if parsed_path == "/api/autotube":
            try:
                summary = _load_live_autotube()
                self._send_json(200, summary)
            except Exception as exc:
                self._send_json(502, {"ok": False, "error": f"AutoTube fetch failed: {exc}"})
            return

        if parsed_path in ("/", "/index.html", "/jarvis-os.html"):
            self._serve_file(INDEX_FILE)
            return

        candidate = (BASE_DIR / parsed_path.lstrip("/")).resolve()
        if candidate.is_file() and candidate.is_relative_to(BASE_DIR) and candidate.suffix != ".py":
            self._serve_file(candidate)
            return

        self._serve_file(INDEX_FILE)

    def do_POST(self) -> None:
        parsed_path = urllib.parse.urlparse(self.path).path
        if parsed_path == "/api/telegram/send":
            if not _is_pin_valid(self.headers.get("X-Jarvis-Pin", "")):
                self._send_json(401, {"error": "Invalid or missing Access PIN."})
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

        if parsed_path != "/api/chat":
            self._send_json(404, {"error": "Unknown API endpoint"})
            return

        if not _get_api_key():
            self._send_json(503, {"error": "Server GEMINI_API_KEY is not configured yet."})
            return

        if not _is_pin_valid(self.headers.get("X-Jarvis-Pin", "")):
            self._send_json(401, {"error": "Invalid or missing Access PIN."})
            return

        payload = self._read_json()
        if payload is None:
            return

        prompt = str(payload.get("prompt", "")).strip()
        if not prompt:
            self._send_json(400, {"error": "Prompt is required."})
            return

        model = str(payload.get("model", _get_default_model())).strip()
        system_context = str(payload.get("systemContext", "")).strip()[:5000]

        try:
            reply = _call_gemini(prompt, model, system_context)
        except Exception as exc:
            self._send_json(502, {"error": str(exc)})
            return

        used_model = model if (model in ALLOWED_GEMINI_MODELS or model == _get_default_model()) else _get_default_model()
        self._send_json(200, {"reply": reply, "model": used_model})


def main() -> None:
    port = int(os.environ.get("PORT", "10000"))
    host = os.environ.get("HOST", "0.0.0.0")
    server = ThreadingHTTPServer((host, port), JarvisHandler)
    print(
        f"JARVIS // OS v5.2 listening on http://{host}:{port} "
        f"(serverGemini={bool(_get_api_key())}, pinRequired={bool(_get_access_pin())})",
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
