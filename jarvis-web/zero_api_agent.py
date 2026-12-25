"""Zero-API smart intent router for JARVIS // OS.

Used automatically whenever `GEMINI_API_KEY` is not configured, so every core
workflow (SQLite memory, silent search, Wikipedia, Weather, Currency, Tech News,
Dictionary, Calculator, Repo File Helpers, AutoTube Status, and `show_popup`
UI actions) works cleanly over SSE streaming with zero API keys.
"""

from __future__ import annotations

import re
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
from tools import execute_tool, tool_web_search

EventCallback = Callable[[str, dict[str, Any]], None]


def _stream_chunks(text: str, on_token: Callable[[str], None]) -> None:
    step = 18
    for i in range(0, len(text), step):
        on_token(text[i : i + step])


def run_zero_api_agent(
    *,
    prompt: str,
    session_id: str,
    memory: MemoryStore,
    autotube_loader: Callable[[], dict[str, Any]] | None = None,
    emit: EventCallback | None = None,
    use_streaming: bool = True,
) -> dict[str, Any]:
    """Run smart zero-API tool routing with SQLite memory & SSE streaming."""

    def _emit(ev: str, data: dict[str, Any]) -> None:
        if emit:
            emit(ev, data)

    def _popup(title: str, data: str) -> None:
        payload = {"action": "show_popup", "title": title, "data": data}
        ui_actions.append(payload)
        _emit("ui_action", payload)

    text = (prompt or "").strip()
    low = text.lower()
    tool_trace: list[dict[str, Any]] = []
    ui_actions: list[dict[str, Any]] = []

    memory.ensure_session(session_id)
    prior_turns = memory.build_gemini_history(session_id, limit=12)
    memory.add_message(session_id, "user", text)

    _emit("meta", {"session_id": session_id, "model": "open-source-zero-api", "history_turns": len(prior_turns), "max_steps": 3})
    _emit("status", {"stage": "thinking", "message": "Zero-API Agent analyzing command...", "step": 1, "max_steps": 3})

    reply = ""

    # 1) Remember / Recall in SQLite persistent memory
    rem_match = re.match(r"(?:remember(?:\s+that)?|yaad\s+rakhna|याद\s+रखना)\s+(.+)", text, flags=re.I)
    if rem_match:
        fact = rem_match.group(1).strip()
        if "name is " in fact.lower():
            val = fact.split("is", 1)[1].strip()
            memory.set_preference("user_name", val)
            reply = f"✅ मैंने SQLite मेमोरी में सेव कर लिया: आपका नाम **{val}** है।"
        elif "mera naam " in fact.lower():
            val = re.sub(r"\s*hai$", "", fact.split("naam", 1)[1].strip(), flags=re.I)
            memory.set_preference("user_name", val)
            reply = f"✅ मैंने SQLite मेमोरी में सेव कर लिया: आपका नाम **{val}** है।"
        else:
            memory.set_preference("note", fact)
            reply = f"✅ मैंने इसे अपनी स्थायी SQLite मेमोरी में सेव कर लिया:\n\"{fact}\""
        tool_trace.append({"step": 1, "tool": "save_user_preference", "ok": True})

    elif re.search(r"what(?:'s| is) my name|mera naam kya|मेरा नाम क्या|what do you remember|preferences", low):
        prefs = memory.get_preferences()
        if prefs:
            lines = [f"• {k}: {v}" for k, v in prefs.items()]
            reply = "🧠 SQLite मेमोरी में मुझे ये चीज़ें याद हैं:\n" + "\n".join(lines)
        else:
            reply = "अभी SQLite मेमोरी में कोई खास जानकारी सेव नहीं है। बोलकर देखें: \"remember my name is Hemraj\""
        tool_trace.append({"step": 1, "tool": "read_memory", "ok": True})

    # 2) Popup command directly
    elif low.startswith("popup:"):
        body_part = text[6:].strip()
        title, _, content = body_part.partition("|")
        _popup(title.strip() or "JARVIS POPUP", (content or title).strip())
        reply = f"UI popup खोल दिया गया: {title.strip() or 'JARVIS POPUP'}"
        tool_trace.append({"step": 1, "tool": "ui_action", "ok": True})

    # 3) Calculator (math expressions)
    elif low.startswith(("calc ", "calculate ")) or re.fullmatch(r"[\d\s+\-*/().^×÷%]+", text):
        expr = re.sub(r"^(calc|calculate)\s+", "", text, flags=re.I)
        _emit("status", {"stage": "tool", "tool": "calculate", "message": "Step 1/2: Computing offline..."})
        res = tool_calculate(expr)
        tool_trace.append({"step": 1, "tool": "calculate", "ok": bool(res.get("ok"))})
        reply = f"🧮 {res['expression']} = **{res['result']}**" if res.get("ok") else f"गणना एरर: {res.get('error')}"

    # 4) Live Currency Converter (Frankfurter ECB open API)
    elif re.search(r"\b(\d+(?:\.\d+)?)\s*(usd|inr|eur|gbp|jpy|aed)\s*(?:to|in|=)\s*(usd|inr|eur|gbp|jpy|aed)\b", low) or "dollar rate" in low or "usd to inr" in low:
        m = re.search(r"\b(\d+(?:\.\d+)?)\s*(usd|inr|eur|gbp|jpy|aed)\s*(?:to|in|=)\s*(usd|inr|eur|gbp|jpy|aed)\b", low)
        amt, src, dst = (float(m.group(1)), m.group(2), m.group(3)) if m else (1.0, "USD", "INR")
        _emit("status", {"stage": "tool", "tool": "currency", "message": f"Step 1/2: Checking live {src.upper()}→{dst.upper()} rate..."})
        res = tool_currency(amt, src, dst)
        tool_trace.append({"step": 1, "tool": "currency", "ok": bool(res.get("ok"))})
        reply = (
            f"💱 लाइव रेट (ECB / Frankfurter — बिना API key):\n{res['amount']} {res['from']} = **{res['converted']} {res['to']}** ({res.get('date','')})"
            if res.get("ok")
            else f"रेट लोड नहीं हो सका: {res.get('error')}"
        )

    # 5) Live Weather (Open-Meteo open-source API)
    elif low.startswith(("weather", "mausam", "मौसम")):
        city = re.sub(r"^(weather|mausam|मौसम)\s*(in|of|at|ka|की)?\s*", "", text, flags=re.I).strip() or "Jaipur"
        _emit("status", {"stage": "tool", "tool": "weather", "message": f"Step 1/2: Fetching Open-Meteo weather for {city}..."})
        res = tool_weather(city)
        tool_trace.append({"step": 1, "tool": "weather", "ok": bool(res.get("ok"))})
        reply = (
            f"🌤 {res['city']} लाइव मौसम (Open-Meteo):\n• तापमान: **{res['temperature_c']}°C**\n• स्थिति: {res['condition']}\n• नमी: {res['humidity_pct']}% | हवा: {res['wind_kmh']} km/h"
            if res.get("ok")
            else f"मौसम जानकारी नहीं मिली: {res.get('error')}"
        )

    # 6) Live Tech / AI News (Hacker News Algolia open API)
    elif any(k in low for k in ("tech news", "ai news", "hacker news", "taza khabar", "ताजा खबर", "news")):
        _emit("status", {"stage": "tool", "tool": "tech_news", "message": "Step 1/2: Fetching live open tech headlines..."})
        res = tool_tech_news(5)
        tool_trace.append({"step": 1, "tool": "tech_news", "ok": bool(res.get("ok"))})
        if res.get("ok") and res.get("items"):
            lines = [f"{i+1}. {it['title']} ({it['points']} pts)\n   {it['url']}" for i, it in enumerate(res["items"])]
            body = "📰 लाइव टेक न्यूज़ (Hacker News Open API — बिना API key):\n" + "\n".join(lines)
            _popup("LIVE TECH NEWS (OPEN API)", body)
            reply = body
        else:
            reply = f"न्यूज़ लोड नहीं हो सकी: {res.get('error', 'empty')}"

    # 7) Dictionary Lookup (Free Dictionary API)
    elif low.startswith(("define ", "meaning of ", "meaning ")):
        word = re.sub(r"^(define|meaning of|meaning)\s+", "", text, flags=re.I).strip()
        _emit("status", {"stage": "tool", "tool": "dictionary", "message": f"Step 1/2: Looking up '{word}'..."})
        res = tool_dictionary(word)
        tool_trace.append({"step": 1, "tool": "dictionary", "ok": bool(res.get("ok"))})
        if res.get("ok"):
            defs = "\n".join(f"• ({d['part']}) {d['definition']}" for d in res["definitions"])
            reply = f"📖 **{res['word']}** {res.get('phonetic','')}\n{defs}"
        else:
            reply = f"अर्थ नहीं मिला: {res.get('error')}"

    # 8) Wikipedia Knowledge Lookup (Hindi + English)
    elif low.startswith(("wiki ", "wikipedia ", "who is ", "what is ", "explain ")) or "क्या है" in text or "कौन है" in text:
        q = re.sub(r"^(wiki|wikipedia|who is|what is|explain)\s+", "", text, flags=re.I)
        q = q.replace("क्या है", "").replace("कौन है", "").replace("?", "").strip()
        _emit("status", {"stage": "tool", "tool": "wikipedia", "message": f"Step 1/2: Querying Wikipedia for '{q}'..."})
        res = tool_wikipedia(q)
        tool_trace.append({"step": 1, "tool": "wikipedia", "ok": bool(res.get("ok"))})
        if res.get("ok") and res.get("extract"):
            reply = f"📚 **{res['title']}** ({res['source']}):\n{res['extract']}\n\nलिंक: {res.get('url','')}"
            _popup(f"Wikipedia: {res['title']}", reply)
        else:
            reply = f"Wikipedia से जानकारी नहीं मिली: {res.get('error', 'No summary')}"

    # 9) Silent Background Web Search (DuckDuckGo)
    elif low.startswith(("search ", "find ", "google ", "dhundho ")):
        q = re.sub(r"^(search|find|google|dhundho)\s+", "", text, flags=re.I).strip()
        _emit("status", {"stage": "tool", "tool": "web_search", "message": f"Step 1/2: Searching web silently for '{q}'..."})
        res = tool_web_search(q, 5)
        tool_trace.append({"step": 1, "tool": "web_search", "ok": bool(res.get("ok"))})
        if res.get("ok") and res.get("results"):
            lines = [f"{i+1}. {r['title']}\n   {r['snippet']}\n   {r['url']}" for i, r in enumerate(res["results"])]
            reply = f"🔎 साइलेंट वेब सर्च ({res['provider']}):\n" + "\n".join(lines)
            _popup(f"Search: {q}", reply)
        else:
            # Automatic fallback to Wikipedia if DuckDuckGo returns empty/blocked!
            wiki = tool_wikipedia(q)
            if wiki.get("ok") and wiki.get("extract"):
                reply = f"📚 Wikipedia रिजल्ट ({wiki['title']}):\n{wiki['extract']}\n{wiki.get('url','')}"
                _popup(f"Wikipedia: {wiki['title']}", reply)
            else:
                reply = f"सर्च में अभी कोई रिजल्ट नहीं मिला ({res.get('error', 'empty')})।"

    # 10) Repository file helpers
    elif low in ("files", "list files", "repo files"):
        res = execute_tool("list_repo_files", {}, memory=memory)
        tool_trace.append({"step": 1, "tool": "list_repo_files", "ok": bool(res.get("ok"))})
        entries = res.get("entries") or []
        reply = "📁 Repository Files:\n" + "\n".join(f"• [{e['type']}] {e['path']}" for e in entries[:25])

    elif low.startswith("read "):
        rel = text[5:].strip()
        res = execute_tool("read_repo_file", {"path": rel}, memory=memory)
        tool_trace.append({"step": 1, "tool": "read_repo_file", "ok": bool(res.get("ok"))})
        reply = f"📄 {res['path']}:\n{res['content'][:1600]}" if res.get("ok") else f"फाइल एरर: {res.get('error')}"

    # 11) Live AutoTube Status / Low-Stock Guardrail
    elif any(k in low for k in ("channel", "stock", "pending", "autotube", "flow", "queue", "schedule", "uploaded", "failed", "चैनल", "पेंडिंग", "शेड्यूल")):
        if "autotube-flow" in low or "channel 4" in low or "channel4" in low or ("flow" in low and "workflow" not in low):
            scope = "autotube-flow"
        elif "stock" in low or "pending" in low or "पेंडिंग" in low:
            scope = "low_stock"
        elif "schedule" in low:
            scope = "schedule"
        elif "fail" in low:
            scope = "failed"
        else:
            scope = "all"
        _emit("status", {"stage": "tool", "tool": "get_autotube_status", "message": f"Step 1/2: Reading AutoTube ({scope})..."})
        res = execute_tool("get_autotube_status", {"scope": scope}, memory=memory, autotube_loader=autotube_loader)
        tool_trace.append({"step": 1, "tool": "get_autotube_status", "ok": bool(res.get("ok"))})
        if res.get("ok"):
            if scope == "autotube-flow":
                ch = res.get("channel") or {}
                meta = res.get("meta") or {}
                slots = ", ".join(meta.get("upload_slots") or ["09:00", "15:00", "19:00"])
                reply = (
                    f"📺 AutoTube Flow (`hemrajfamda/autotube-flow`):\n"
                    f"• Total={ch.get('total',0)} | Uploaded={ch.get('uploaded',0)} | Pending/Queued={ch.get('ready',0)} | Failed={ch.get('failed',0)}\n"
                    f"• Daily Limit: {meta.get('daily_limit',3)} | Slots (IST): {slots}"
                )
            elif scope == "low_stock":
                lines = [f"• {k}: Left={v['ready']} | Titled={v['titled_ready']} | Status={v['status']}" for k, v in (res.get("channels") or {}).items()]
                reply = "🚨 Min 3-Video Stock Check:\n" + "\n".join(lines)
                _popup("MIN 3-VIDEO STOCK CHECK", reply)
            elif scope == "schedule":
                lines = [f"• [{v.get('scheduled_at')}] ({v.get('channel')}) {v.get('title')}" for v in (res.get("scheduled") or [])]
                reply = "📅 Upcoming IST Schedule:\n" + ("\n".join(lines) or "No scheduled videos.")
            else:
                cnt = res.get("counts") or {}
                reply = f"📊 AutoTube Live (Multi-Repo): Total={cnt.get('total',0)} | Uploaded={cnt.get('uploaded',0)} | Pending={cnt.get('ready',0)} | Scheduled={cnt.get('scheduled',0)} | Failed={cnt.get('failed',0)}"
        else:
            reply = f"AutoTube डेटा लोड नहीं हुआ: {res.get('error')}"

    # 12) Friendly Zero-API Help Response
    else:
        name = memory.get_preferences().get("user_name")
        greet = f"नमस्ते {name}!" if name else "नमस्ते!"
        reply = (
            f"{greet} मैं **Zero-API Open-Source Mode** में चालू हूँ (कोई API key ज़रूरी नहीं!).\n"
            "आप सीधे ये कमांड इस्तेमाल कर सकते हैं:\n"
            "• `wiki India` या `ISRO क्या है?` — Wikipedia (हिंदी/English)\n"
            "• `search AI news` — साइलेंट वेब सर्च + पॉपअप\n"
            "• `tech news` — लाइव Hacker News हेडलाइन्स\n"
            "• `weather Delhi` — Open-Meteo लाइव मौसम\n"
            "• `100 usd to inr` — लाइव ECB करेंसी रेट\n"
            "• `define resilient` — Free Dictionary\n"
            "• `calc 125 * 48` — ऑफ़लाइन कैलकुलेटर\n"
            "• `remember my name is Hemraj` — स्थायी SQLite मेमोरी\n"
            "• `channels` / `stock` / `schedule` / `files` / `popup: Title | Message`"
        )

    if use_streaming:
        _stream_chunks(reply, lambda tok: _emit("token", {"text": tok}))

    memory.add_message(
        session_id,
        "model",
        reply,
        metadata={"model": "open-source-zero-api", "tools": tool_trace, "ui_actions": ui_actions},
    )
    _emit("done", {"session_id": session_id, "model": "open-source-zero-api", "tools_used": tool_trace, "ui_actions": ui_actions})
    return {
        "reply": reply,
        "model": "open-source-zero-api",
        "session_id": session_id,
        "tools_used": tool_trace,
        "ui_actions": ui_actions,
    }
