"""Backend tools & Gemini function declarations for JARVIS // OS.

Includes:
- `web_search`: silent background search (Google CSE -> SerpAPI -> DuckDuckGo fallback)
- `ui_action`: structured JSON commands (`show_popup`, `switch_tab`, etc.) sent over SSE
- `list_repo_files`, `read_repo_file`, `write_repo_file`: sandboxed repository file helpers
- `get_autotube_status`: live multi-channel AutoTube queue analytics
- `save_user_preference`: persistent SQLite preference memory tool
"""

from __future__ import annotations

import html
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

from memory import MemoryStore
from open_tools import (
    tool_calculate,
    tool_currency,
    tool_dictionary,
    tool_tech_news,
    tool_weather,
    tool_wikipedia,
)

# Default workspace root for file helper tools (can be overridden via JARVIS_REPO_ROOT).
DEFAULT_REPO_ROOT = Path(__file__).resolve().parents[1]
BLOCKED_PATH_PARTS = {".git", ".env", "__pycache__", "node_modules"}
BLOCKED_SUFFIXES = {".db", ".sqlite", ".sqlite3", ".pem", ".key", ".p12"}
MAX_FILE_READ_CHARS = 12_000
MAX_FILE_WRITE_CHARS = 64_000


def _resolve_repo_root() -> Path:
    env_root = os.environ.get("JARVIS_REPO_ROOT", "").strip()
    if env_root:
        return Path(env_root).expanduser().resolve()
    return DEFAULT_REPO_ROOT.resolve()


def _safe_repo_path(rel_path: str) -> Path:
    raw = (rel_path or "").strip().lstrip("/").replace("\\", "/")
    if not raw:
        raise ValueError("File path cannot be empty.")
    root = _resolve_repo_root()
    target = (root / raw).resolve()
    if not target.is_relative_to(root):
        raise ValueError("Access denied: path escapes repository root.")
    rel_parts = set(target.relative_to(root).parts)
    if rel_parts & BLOCKED_PATH_PARTS or target.name.startswith(".env"):
        raise ValueError(f"Access denied: restricted path '{raw}'.")
    if target.suffix.lower() in BLOCKED_SUFFIXES:
        raise ValueError(f"Access denied: restricted file type '{target.suffix}'.")
    return target


# ---------------------------------------------------------------------------
# Silent Background Web Search (Google CSE -> SerpAPI -> DuckDuckGo fallback)
# ---------------------------------------------------------------------------

def _search_google_cse(query: str, max_results: int) -> list[dict[str, str]] | None:
    api_key = os.environ.get("GOOGLE_CSE_KEY", "").strip()
    cx = os.environ.get("GOOGLE_CSE_CX", "").strip()
    if not api_key or not cx:
        return None
    params = urllib.parse.urlencode({"key": api_key, "cx": cx, "q": query, "num": min(10, max_results)})
    url = f"https://www.googleapis.com/customsearch/v1?{params}"
    req = urllib.request.Request(url, headers={"User-Agent": "JarvisOS/7.0"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    items = data.get("items") or []
    return [
        {
            "title": str(it.get("title", "")),
            "url": str(it.get("link", "")),
            "snippet": str(it.get("snippet", "")),
        }
        for it in items[:max_results]
    ]


def _search_serpapi(query: str, max_results: int) -> list[dict[str, str]] | None:
    api_key = os.environ.get("SERPAPI_KEY", "").strip()
    if not api_key:
        return None
    params = urllib.parse.urlencode({"engine": "google", "q": query, "api_key": api_key, "num": max_results})
    url = f"https://serpapi.com/search.json?{params}"
    req = urllib.request.Request(url, headers={"User-Agent": "JarvisOS/7.0"})
    with urllib.request.urlopen(req, timeout=12) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    items = data.get("organic_results") or []
    return [
        {
            "title": str(it.get("title", "")),
            "url": str(it.get("link", "")),
            "snippet": str(it.get("snippet", "")),
        }
        for it in items[:max_results]
    ]


def _strip_html(raw: str) -> str:
    text = re.sub(r"<[^>]+>", "", raw or "")
    return html.unescape(re.sub(r"\s+", " ", text)).strip()


def _search_duckduckgo(query: str, max_results: int) -> list[dict[str, str]]:
    results: list[dict[str, str]] = []

    # 1) DuckDuckGo HTML endpoint for fresh organic snippets (zero API key needed).
    try:
        form = urllib.parse.urlencode({"q": query}).encode("utf-8")
        req = urllib.request.Request(
            "https://html.duckduckgo.com/html/",
            data=form,
            headers={
                "User-Agent": "Mozilla/5.0 (compatible; JarvisOS/7.0)",
                "Content-Type": "application/x-www-form-urlencoded",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            page = resp.read().decode("utf-8", errors="replace")

        links = re.findall(
            r'<a[^>]*class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>',
            page,
            flags=re.S,
        )
        snippets = re.findall(
            r'<a[^>]*class="result__snippet"[^>]*>(.*?)</a>|<div[^>]*class="result__snippet"[^>]*>(.*?)</div>',
            page,
            flags=re.S,
        )
        for idx, (href, title_raw) in enumerate(links[:max_results]):
            snip_raw = ""
            if idx < len(snippets):
                snip_raw = snippets[idx][0] or snippets[idx][1]
            # Unwrap DDG redirect parameter if present.
            if "uddg=" in href:
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)
                href = qs.get("uddg", [href])[0]
            results.append(
                {
                    "title": _strip_html(title_raw),
                    "url": html.unescape(href),
                    "snippet": _strip_html(snip_raw),
                }
            )
    except Exception:
        pass

    # 2) Fallback to Instant Answer JSON API if HTML returned nothing.
    if not results:
        params = urllib.parse.urlencode({"q": query, "format": "json", "no_html": "1", "skip_disambig": "1"})
        req = urllib.request.Request(
            f"https://api.duckduckgo.com/?{params}",
            headers={"User-Agent": "JarvisOS/7.0"},
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if data.get("AbstractText"):
            results.append(
                {
                    "title": str(data.get("Heading") or query),
                    "url": str(data.get("AbstractURL") or ""),
                    "snippet": str(data.get("AbstractText")),
                }
            )
        for topic in (data.get("RelatedTopics") or [])[:max_results]:
            if isinstance(topic, dict) and topic.get("Text"):
                results.append(
                    {
                        "title": str(topic["Text"])[:80],
                        "url": str(topic.get("FirstURL") or ""),
                        "snippet": str(topic["Text"]),
                    }
                )
    return results[:max_results]


def tool_web_search(query: str, max_results: int = 5) -> dict[str, Any]:
    clean_q = (query or "").strip()
    if not clean_q:
        return {"ok": False, "error": "Search query cannot be empty."}
    lim = max(1, min(8, int(max_results or 5)))

    for provider_name, fn in (
        ("google_cse", _search_google_cse),
        ("serpapi", _search_serpapi),
    ):
        try:
            items = fn(clean_q, lim)
            if items:
                return {"ok": True, "provider": provider_name, "query": clean_q, "results": items}
        except Exception:
            continue

    try:
        items = _search_duckduckgo(clean_q, lim)
        return {
            "ok": True,
            "provider": "duckduckgo",
            "query": clean_q,
            "results": items,
            "note": "No results found." if not items else "",
        }
    except Exception as exc:
        return {"ok": False, "provider": "duckduckgo", "query": clean_q, "error": f"Search failed: {exc}"}


# ---------------------------------------------------------------------------
# Sandboxed Repository File Tools
# ---------------------------------------------------------------------------

def tool_list_repo_files(subdir: str = "") -> dict[str, Any]:
    root = _resolve_repo_root()
    base = root if not subdir.strip() else _safe_repo_path(subdir)
    if not base.exists() or not base.is_dir():
        return {"ok": False, "error": f"Directory not found: {subdir or '.'}"}
    entries: list[dict[str, Any]] = []
    for item in sorted(base.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
        if item.name in BLOCKED_PATH_PARTS or item.name.startswith(".env"):
            continue
        if item.suffix.lower() in BLOCKED_SUFFIXES:
            continue
        rel = str(item.relative_to(root))
        entries.append(
            {
                "path": rel,
                "type": "dir" if item.is_dir() else "file",
                "size": item.stat().st_size if item.is_file() else None,
            }
        )
        if len(entries) >= 80:
            break
    return {"ok": True, "subdir": subdir or ".", "entries": entries}


def tool_read_repo_file(path: str, max_chars: int = MAX_FILE_READ_CHARS) -> dict[str, Any]:
    try:
        target = _safe_repo_path(path)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    if not target.is_file():
        return {"ok": False, "error": f"File not found: {path}"}
    limit = max(200, min(MAX_FILE_READ_CHARS, int(max_chars or MAX_FILE_READ_CHARS)))
    raw = target.read_text(encoding="utf-8", errors="replace")
    truncated = len(raw) > limit
    return {
        "ok": True,
        "path": str(target.relative_to(_resolve_repo_root())),
        "content": raw[:limit],
        "truncated": truncated,
        "total_chars": len(raw),
    }


def tool_write_repo_file(path: str, content: str, append: bool = False) -> dict[str, Any]:
    if os.environ.get("JARVIS_ALLOW_FILE_WRITE", "1").strip() == "0":
        return {"ok": False, "error": "File writes are disabled by JARVIS_ALLOW_FILE_WRITE=0."}
    try:
        target = _safe_repo_path(path)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    text = str(content or "")
    if len(text) > MAX_FILE_WRITE_CHARS:
        return {"ok": False, "error": f"Content too large (max {MAX_FILE_WRITE_CHARS} chars)."}
    target.parent.mkdir(parents=True, exist_ok=True)
    mode = "a" if append else "w"
    with target.open(mode, encoding="utf-8") as fh:
        fh.write(text)
    return {
        "ok": True,
        "path": str(target.relative_to(_resolve_repo_root())),
        "bytes_written": len(text.encode("utf-8")),
        "mode": "append" if append else "overwrite",
    }


# ---------------------------------------------------------------------------
# Gemini Function Declarations & Executor
# ---------------------------------------------------------------------------

def get_gemini_tool_declarations() -> list[dict[str, Any]]:
    """Return Gemini REST `tools` payload with all registered declarations."""
    return [
        {
            "functionDeclarations": [
                {
                    "name": "web_search",
                    "description": (
                        "Perform a silent background web search and return titles, URLs, and snippets. "
                        "Use this whenever the user asks for recent info, news, prices, facts, or web research."
                    ),
                    "parameters": {
                        "type": "OBJECT",
                        "properties": {
                            "query": {"type": "STRING", "description": "Concise search query."},
                            "max_results": {"type": "INTEGER", "description": "Max results (1-8, default 5)."},
                        },
                        "required": ["query"],
                    },
                },
                {
                    "name": "ui_action",
                    "description": (
                        "Send a structured UI command to the user's web frontend. "
                        "Use action='show_popup' to display structured reports, search summaries, or alerts in a popup overlay."
                    ),
                    "parameters": {
                        "type": "OBJECT",
                        "properties": {
                            "action": {
                                "type": "STRING",
                                "description": "One of: show_popup, switch_tab, open_video_preview, start_timer, download_report",
                            },
                            "title": {"type": "STRING", "description": "Popup title or label."},
                            "data": {"type": "STRING", "description": "Popup body text, tab name, video job_id, or timer seconds."},
                        },
                        "required": ["action", "title", "data"],
                    },
                },
                {
                    "name": "get_autotube_status",
                    "description": (
                        "Fetch live multi-channel AutoTube video queue analytics (channel1, channel2, channel3, autotube-flow), "
                        "including uploaded, pending, untitled metadata, scheduled IST slots, and low-stock alerts."
                    ),
                    "parameters": {
                        "type": "OBJECT",
                        "properties": {
                            "scope": {
                                "type": "STRING",
                                "description": "One of: all, channel1, channel2, channel3, autotube-flow, low_stock, schedule, failed",
                            },
                        },
                        "required": ["scope"],
                    },
                },
                {
                    "name": "list_repo_files",
                    "description": "List files and folders inside the repository (safe read-only helper).",
                    "parameters": {
                        "type": "OBJECT",
                        "properties": {
                            "subdir": {"type": "STRING", "description": "Relative subdirectory (empty for repo root)."},
                        },
                    },
                },
                {
                    "name": "read_repo_file",
                    "description": "Read a text file inside the repository safely (no secrets or .db files).",
                    "parameters": {
                        "type": "OBJECT",
                        "properties": {
                            "path": {"type": "STRING", "description": "Relative file path inside repo."},
                        },
                        "required": ["path"],
                    },
                },
                {
                    "name": "write_repo_file",
                    "description": "Create, overwrite, or append a text file inside the repository safely.",
                    "parameters": {
                        "type": "OBJECT",
                        "properties": {
                            "path": {"type": "STRING", "description": "Relative file path inside repo."},
                            "content": {"type": "STRING", "description": "Text content to write."},
                            "append": {"type": "BOOLEAN", "description": "Append instead of overwrite (default false)."},
                        },
                        "required": ["path", "content"],
                    },
                },
                {
                    "name": "save_user_preference",
                    "description": (
                        "Persist a user preference in SQLite memory (e.g. preferred_language, user_name, "
                        "default_channel, tone, daily_target) so Jarvis remembers it in future sessions."
                    ),
                    "parameters": {
                        "type": "OBJECT",
                        "properties": {
                            "key": {"type": "STRING", "description": "Preference key."},
                            "value": {"type": "STRING", "description": "Preference value."},
                        },
                        "required": ["key", "value"],
                    },
                },
                {
                    "name": "wikipedia",
                    "description": "Look up factual summaries from Wikipedia (Hindi or English, zero API key).",
                    "parameters": {
                        "type": "OBJECT",
                        "properties": {"query": {"type": "STRING", "description": "Topic to summarize."}},
                        "required": ["query"],
                    },
                },
                {
                    "name": "weather",
                    "description": "Fetch live weather for any city via Open-Meteo (zero API key).",
                    "parameters": {
                        "type": "OBJECT",
                        "properties": {"city": {"type": "STRING", "description": "City name (e.g. Jaipur, Delhi)."}},
                        "required": ["city"],
                    },
                },
                {
                    "name": "currency",
                    "description": "Convert currency live via Frankfurter ECB open API (zero API key).",
                    "parameters": {
                        "type": "OBJECT",
                        "properties": {
                            "amount": {"type": "NUMBER", "description": "Amount to convert."},
                            "from_curr": {"type": "STRING", "description": "Source code (e.g. USD)."},
                            "to_curr": {"type": "STRING", "description": "Target code (e.g. INR)."},
                        },
                        "required": ["amount", "from_curr", "to_curr"],
                    },
                },
                {
                    "name": "tech_news",
                    "description": "Fetch live top tech and AI headlines via Hacker News open API (zero API key).",
                    "parameters": {
                        "type": "OBJECT",
                        "properties": {"limit": {"type": "INTEGER", "description": "Number of headlines (1-10)."}},
                    },
                },
                {
                    "name": "dictionary",
                    "description": "Look up English word definitions via Free Dictionary API (zero API key).",
                    "parameters": {
                        "type": "OBJECT",
                        "properties": {"word": {"type": "STRING", "description": "English word."}},
                        "required": ["word"],
                    },
                },
                {
                    "name": "calculate",
                    "description": "Evaluate math expressions safely offline.",
                    "parameters": {
                        "type": "OBJECT",
                        "properties": {"expression": {"type": "STRING", "description": "Math expression."}},
                        "required": ["expression"],
                    },
                },
            ]
        }
    ]


TOOL_STATUS_LABELS = {
    "web_search": "Searching the web silently...",
    "ui_action": "Updating Jarvis UI overlay...",
    "get_autotube_status": "Checking live AutoTube channels...",
    "list_repo_files": "Inspecting repository files...",
    "read_repo_file": "Reading repository file...",
    "write_repo_file": "Writing repository file...",
    "save_user_preference": "Saving preference to SQLite memory...",
    "wikipedia": "Querying Wikipedia open API...",
    "weather": "Fetching live Open-Meteo weather...",
    "currency": "Checking live ECB exchange rate...",
    "tech_news": "Fetching live Hacker News headlines...",
    "dictionary": "Looking up dictionary definition...",
    "calculate": "Calculating offline...",
}


def execute_tool(
    name: str,
    args: dict[str, Any],
    *,
    memory: MemoryStore,
    autotube_loader: Callable[[], dict[str, Any]] | None = None,
    emit_ui_action: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Execute a registered backend tool safely and return JSON-serializable output."""
    try:
        if name == "web_search":
            return tool_web_search(str(args.get("query", "")), int(args.get("max_results", 5) or 5))

        if name == "wikipedia":
            return tool_wikipedia(str(args.get("query", "")))

        if name == "weather":
            return tool_weather(str(args.get("city", "Jaipur")))

        if name == "currency":
            return tool_currency(
                float(args.get("amount", 1) or 1),
                str(args.get("from_curr", "USD")),
                str(args.get("to_curr", "INR")),
            )

        if name == "tech_news":
            return tool_tech_news(int(args.get("limit", 5) or 5))

        if name == "dictionary":
            return tool_dictionary(str(args.get("word", "")))

        if name == "calculate":
            return tool_calculate(str(args.get("expression", "")))

        if name == "ui_action":
            action_payload = {
                "action": str(args.get("action", "show_popup")).strip(),
                "title": str(args.get("title", "Jarvis Notification")).strip(),
                "data": str(args.get("data", "")),
            }
            if emit_ui_action:
                emit_ui_action(action_payload)
            return {"ok": True, "dispatched": action_payload}

        if name == "get_autotube_status":
            if not autotube_loader:
                return {"ok": False, "error": "AutoTube loader not available."}
            summary = autotube_loader()
            scope = str(args.get("scope", "all")).strip().lower()
            if scope == "channel4":
                scope = "autotube-flow"
            if scope in ("channel1", "channel2", "channel3", "autotube-flow"):
                return {
                    "ok": True,
                    "scope": scope,
                    "channel": summary.get("channels", {}).get(scope, {}),
                    "meta": (summary.get("channel_meta") or {}).get(scope, {}),
                }
            if scope == "low_stock":
                alerts = {}
                for ch in ("channel1", "channel2", "channel3", "autotube-flow"):
                    c = summary.get("channels", {}).get(ch, {})
                    ready = int(c.get("ready", 0))
                    titled_ready = max(0, ready - int(c.get("needs_metadata", 0)))
                    alerts[ch] = {
                        "ready": ready,
                        "titled_ready": titled_ready,
                        "scheduled": int(c.get("scheduled", 0)),
                        "status": "critical" if ready < 3 else ("needs_titles" if titled_ready < 3 else "ok"),
                    }
                return {"ok": True, "scope": "low_stock", "min_required": 3, "channels": alerts}
            if scope == "schedule":
                return {"ok": True, "scope": "schedule", "scheduled": summary.get("scheduled", [])}
            if scope == "failed":
                return {"ok": True, "scope": "failed", "failed": summary.get("failed", [])}
            return {
                "ok": True,
                "scope": "all",
                "repos": summary.get("repos", []),
                "channel_meta": summary.get("channel_meta", {}),
                "counts": summary.get("counts", {}),
                "channels": summary.get("channels", {}),
                "daily_uploads": summary.get("daily_uploads", {}),
            }

        if name == "list_repo_files":
            return tool_list_repo_files(str(args.get("subdir", "")))

        if name == "read_repo_file":
            return tool_read_repo_file(str(args.get("path", "")))

        if name == "write_repo_file":
            return tool_write_repo_file(
                str(args.get("path", "")),
                str(args.get("content", "")),
                bool(args.get("append", False)),
            )

        if name == "save_user_preference":
            memory.set_preference(str(args.get("key", "")), str(args.get("value", "")))
            return {"ok": True, "saved": {str(args.get("key", "")): str(args.get("value", ""))}}

        return {"ok": False, "error": f"Unknown tool: {name}"}
    except Exception as exc:
        return {"ok": False, "error": f"Tool '{name}' failed: {exc}"}
