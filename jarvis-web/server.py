#!/usr/bin/env python3
"""Lightweight zero-dependency web server for JARVIS // OS v5.0.

Serves jarvis-web/index.html over HTTP and securely proxies Gemini AI requests
using the server-side GEMINI_API_KEY environment variable (never exposed to
the browser), so every device opening the Render link can chat immediately.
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
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent
INDEX_FILE = BASE_DIR / "index.html"
MAX_BODY_BYTES = 64 * 1024  # 64 KB
ALLOWED_MODELS = {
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


def _load_live_autotube() -> dict[str, Any]:
    url = os.environ.get("AUTOTUBE_QUEUE_URL", DEFAULT_AUTOTUBE_URL).strip()
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "JarvisOS-v5/1.0"},
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=6) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    videos = data.get("videos", []) if isinstance(data, dict) else data
    uploaded = [v for v in videos if isinstance(v, dict) and v.get("status") == "uploaded"]
    ready = [v for v in videos if isinstance(v, dict) and v.get("status") == "ready"]
    failed = [v for v in videos if isinstance(v, dict) and v.get("status") == "failed"]
    scheduled = [v for v in videos if isinstance(v, dict) and v.get("scheduled_at")]

    return {
        "ok": True,
        "repo": "hemrajfamda/autotube-multiplatform",
        "counts": {
            "total": len(videos),
            "uploaded": len(uploaded),
            "ready": len(ready),
            "failed": len(failed),
            "scheduled": len(scheduled),
        },
        "uploaded": [
            {
                "job_id": v.get("job_id") or f"YT-{v.get('id')}",
                "title": v.get("title") or "Untitled Video",
                "url": v.get("youtube_url", ""),
            }
            for v in uploaded[-8:]
        ],
        "scheduled": [
            {
                "job_id": v.get("job_id") or f"AT-{v.get('id')}",
                "title": v.get("title") or "Untitled",
                "scheduled_at": v.get("scheduled_at", ""),
            }
            for v in scheduled
        ],
        "failed": [
            {
                "job_id": v.get("job_id") or f"ERR-{v.get('id')}",
                "title": v.get("title") or "Untitled Video",
                "error": (v.get("error") or "")[:140],
            }
            for v in failed
        ],
    }


def _call_gemini(prompt: str, model: str, system_context: str) -> str:
    api_key = _get_api_key()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is not configured on the server.")

    default_model = _get_default_model()
    selected_model = model if (model in ALLOWED_MODELS or model == default_model) else default_model
    safe_model = urllib.parse.quote(selected_model, safe="-.")
    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/{safe_model}:generateContent"
        f"?key={urllib.parse.quote(api_key, safe='')}"
    )

    full_text = f"{system_context}\n\nUser Command: {prompt}" if system_context else prompt
    payload = {
        "contents": [{"role": "user", "parts": [{"text": full_text}]}],
        "generationConfig": {"temperature": 0.7, "maxOutputTokens": 600},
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
        err_body = exc.read().decode("utf-8", errors="replace")
        # Never leak the API key in error text.
        err_body = err_body.replace(api_key, "[REDACTED]")
        raise RuntimeError(f"Gemini API HTTP {exc.code}: {err_body[:160]}") from None
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Gemini network error: {exc.reason}") from None

    candidates = data.get("candidates") or []
    if not candidates:
        return "No response received from Gemini."
    parts = (candidates[0].get("content") or {}).get("parts") or []
    text = "".join(str(p.get("text", "")) for p in parts if isinstance(p, dict)).strip()
    return text or "No text response received from Gemini."


class JarvisHandler(BaseHTTPRequestHandler):
    server_version = "JarvisOS/5.0"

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
        length_raw = self.headers.get("Content-Length", "0")
        try:
            length = int(length_raw)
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
        self.send_header("Cache-Control", "no-store")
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
                    "gemini_configured": bool(_get_api_key()),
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

        # Serve any safe static file inside jarvis-web/ without directory traversal.
        candidate = (BASE_DIR / parsed_path.lstrip("/")).resolve()
        if candidate.is_file() and candidate.is_relative_to(BASE_DIR) and candidate.suffix != ".py":
            self._serve_file(candidate)
            return

        # SPA fallback
        self._serve_file(INDEX_FILE)

    def do_POST(self) -> None:
        parsed_path = urllib.parse.urlparse(self.path).path
        if parsed_path != "/api/chat":
            self._send_json(404, {"error": "Unknown API endpoint"})
            return

        if not _get_api_key():
            self._send_json(
                503,
                {"error": "Server GEMINI_API_KEY is not configured yet."},
            )
            return

        pin_header = self.headers.get("X-Jarvis-Pin", "")
        if not _is_pin_valid(pin_header):
            self._send_json(
                401,
                {"error": "Invalid or missing Access PIN. Enter it in API KEYS tab."},
            )
            return

        payload = self._read_json()
        if payload is None:
            return

        prompt = str(payload.get("prompt", "")).strip()
        if not prompt:
            self._send_json(400, {"error": "Prompt is required."})
            return

        model = str(payload.get("model", _get_default_model())).strip()
        system_context = str(payload.get("systemContext", "")).strip()[:4000]

        try:
            reply = _call_gemini(prompt, model, system_context)
        except Exception as exc:
            self._send_json(502, {"error": str(exc)})
            return

        used_model = model if (model in ALLOWED_MODELS or model == _get_default_model()) else _get_default_model()
        self._send_json(200, {"reply": reply, "model": used_model})


def main() -> None:
    port = int(os.environ.get("PORT", "10000"))
    host = os.environ.get("HOST", "0.0.0.0")
    server = ThreadingHTTPServer((host, port), JarvisHandler)
    print(
        f"JARVIS // OS v5.0 listening on http://{host}:{port} "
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
