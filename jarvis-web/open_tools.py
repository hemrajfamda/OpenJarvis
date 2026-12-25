"""Zero-API & open-source backend tools for JARVIS // OS.

All tools here require NO API key:
- Wikipedia Summary & Search (Hindi + English, Wikimedia open API)
- Live Weather for any city (Open-Meteo open-source API)
- Live Currency Converter (Frankfurter ECB open API)
- Live Tech / AI Top News (Hacker News Algolia open API)
- English Dictionary Lookup (Free Dictionary API)
- Safe AST-based Math Calculator (offline)
"""

from __future__ import annotations

import ast
import json
import math
import operator
import re
import urllib.parse
import urllib.request
from typing import Any

UA = {"User-Agent": "JarvisOS/7.5 (open-source personal assistant)"}

_WMO_CODES = {
    0: "Clear sky",
    1: "Mainly clear",
    2: "Partly cloudy",
    3: "Overcast",
    45: "Foggy",
    51: "Light drizzle",
    61: "Light rain",
    63: "Moderate rain",
    65: "Heavy rain",
    80: "Rain showers",
    95: "Thunderstorm",
}

_BINOPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARYOPS = {ast.UAdd: operator.pos, ast.USub: operator.neg}
_MATH_FUNCS = {
    "abs": abs,
    "round": round,
    "min": min,
    "max": max,
    "sqrt": math.sqrt,
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "log": math.log,
    "log10": math.log10,
    "ceil": math.ceil,
    "floor": math.floor,
    "pi": math.pi,
    "e": math.e,
}


def _get_json(url: str, timeout: int = 8) -> Any:
    req = urllib.request.Request(url, headers=UA, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def tool_wikipedia(query: str, lang: str | None = None) -> dict[str, Any]:
    clean_q = (query or "").strip()
    if not clean_q:
        return {"ok": False, "error": "Query cannot be empty."}
    selected_lang = lang or ("hi" if re.search(r"[\u0900-\u097F]", clean_q) else "en")
    host = f"https://{selected_lang}.wikipedia.org"

    try:
        # 1) Resolve best title via OpenSearch.
        os_url = f"{host}/w/api.php?" + urllib.parse.urlencode(
            {"action": "opensearch", "search": clean_q, "limit": 3, "namespace": 0, "format": "json"}
        )
        os_data = _get_json(os_url)
        titles = os_data[1] if isinstance(os_data, list) and len(os_data) > 1 else []
        title = titles[0] if titles else clean_q

        # 2) Fetch concise summary.
        sum_url = f"{host}/api/rest_v1/page/summary/{urllib.parse.quote(title.replace(' ', '_'), safe='')}"
        summary = _get_json(sum_url)
        return {
            "ok": True,
            "source": f"wikipedia ({selected_lang})",
            "title": str(summary.get("title") or title),
            "extract": str(summary.get("extract") or "")[:900],
            "url": str((summary.get("content_urls") or {}).get("desktop", {}).get("page") or ""),
            "related_titles": titles,
        }
    except Exception as exc:
        # If Hindi failed, retry English silently.
        if selected_lang == "hi":
            return tool_wikipedia(clean_q, lang="en")
        return {"ok": False, "source": "wikipedia", "error": f"Wikipedia lookup failed: {exc}"}


def tool_weather(city: str = "Jaipur") -> dict[str, Any]:
    clean_city = (city or "Jaipur").strip()
    try:
        geo_url = "https://geocoding-api.open-meteo.com/v1/search?" + urllib.parse.urlencode(
            {"name": clean_city, "count": 1, "language": "en", "format": "json"}
        )
        geo = _get_json(geo_url)
        results = geo.get("results") or []
        if not results:
            return {"ok": False, "error": f"City not found: {clean_city}"}
        place = results[0]
        lat, lon = place["latitude"], place["longitude"]
        wx_url = "https://api.open-meteo.com/v1/forecast?" + urllib.parse.urlencode(
            {
                "latitude": lat,
                "longitude": lon,
                "current": "temperature_2m,relative_humidity_2m,wind_speed_10m,weather_code",
            }
        )
        wx = _get_json(wx_url)
        cur = wx.get("current") or {}
        code = int(cur.get("weather_code", 0))
        return {
            "ok": True,
            "source": "open-meteo",
            "city": f"{place.get('name', clean_city)}, {place.get('country', '')}".strip(", "),
            "temperature_c": cur.get("temperature_2m"),
            "humidity_pct": cur.get("relative_humidity_2m"),
            "wind_kmh": cur.get("wind_speed_10m"),
            "condition": _WMO_CODES.get(code, f"Weather code {code}"),
        }
    except Exception as exc:
        return {"ok": False, "source": "open-meteo", "error": f"Weather fetch failed: {exc}"}


def tool_currency(amount: float = 1.0, from_curr: str = "USD", to_curr: str = "INR") -> dict[str, Any]:
    try:
        amt = float(amount)
        src = from_curr.strip().upper()
        dst = to_curr.strip().upper()
        url = "https://api.frankfurter.app/latest?" + urllib.parse.urlencode(
            {"amount": amt, "from": src, "to": dst}
        )
        data = _get_json(url)
        converted = (data.get("rates") or {}).get(dst)
        if converted is None:
            return {"ok": False, "error": f"Rate not found for {src}->{dst}"}
        return {
            "ok": True,
            "source": "frankfurter (ECB)",
            "amount": amt,
            "from": src,
            "to": dst,
            "converted": converted,
            "date": data.get("date"),
        }
    except Exception as exc:
        return {"ok": False, "source": "frankfurter", "error": f"Currency fetch failed: {exc}"}


def tool_tech_news(limit: int = 5) -> dict[str, Any]:
    lim = max(1, min(10, int(limit or 5)))
    try:
        url = f"https://hn.algolia.com/api/v1/search?tags=front_page&hitsPerPage={lim}"
        data = _get_json(url)
        items = [
            {
                "title": str(h.get("title") or ""),
                "url": str(h.get("url") or f"https://news.ycombinator.com/item?id={h.get('objectID')}"),
                "points": h.get("points", 0),
            }
            for h in (data.get("hits") or [])[:lim]
        ]
        return {"ok": True, "source": "hacker_news", "items": items}
    except Exception as exc:
        return {"ok": False, "source": "hacker_news", "error": f"News fetch failed: {exc}"}


def tool_dictionary(word: str) -> dict[str, Any]:
    clean = re.sub(r"[^a-zA-Z\-]", "", (word or "").strip())
    if not clean:
        return {"ok": False, "error": "Please provide an English word."}
    try:
        data = _get_json(f"https://api.dictionaryapi.dev/api/v2/entries/en/{urllib.parse.quote(clean)}")
        entry = data[0] if isinstance(data, list) and data else {}
        meanings = entry.get("meanings") or []
        defs = []
        for m in meanings[:2]:
            part = m.get("partOfSpeech", "")
            for d in (m.get("definitions") or [])[:2]:
                defs.append({"part": part, "definition": d.get("definition", ""), "example": d.get("example", "")})
        return {
            "ok": True,
            "source": "dictionaryapi.dev",
            "word": entry.get("word", clean),
            "phonetic": entry.get("phonetic", ""),
            "definitions": defs,
        }
    except Exception as exc:
        return {"ok": False, "source": "dictionaryapi.dev", "error": f"Definition not found for '{clean}': {exc}"}


def _safe_eval(node: ast.AST) -> Any:
    if isinstance(node, ast.Expression):
        return _safe_eval(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _BINOPS:
        return _BINOPS[type(node.op)](_safe_eval(node.left), _safe_eval(node.right))
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARYOPS:
        return _UNARYOPS[type(node.op)](_safe_eval(node.operand))
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _MATH_FUNCS:
        fn = _MATH_FUNCS[node.func.id]
        if callable(fn):
            return fn(*[_safe_eval(a) for a in node.args])
    if isinstance(node, ast.Name) and node.id in _MATH_FUNCS and isinstance(_MATH_FUNCS[node.id], (int, float)):
        return _MATH_FUNCS[node.id]
    raise ValueError("Unsupported math expression.")


def tool_calculate(expression: str) -> dict[str, Any]:
    expr = (expression or "").strip().replace("^", "**").replace("×", "*").replace("÷", "/")
    if not expr or len(expr) > 120:
        return {"ok": False, "error": "Invalid expression."}
    try:
        tree = ast.parse(expr, mode="eval")
        val = _safe_eval(tree)
        return {"ok": True, "source": "offline_calculator", "expression": expression, "result": round(val, 6) if isinstance(val, float) else val}
    except Exception as exc:
        return {"ok": False, "source": "offline_calculator", "error": f"Calculation error: {exc}"}
