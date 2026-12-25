"""Bounded multi-step agentic workflow engine for JARVIS // OS.

Executes Gemini function-calling loops with:
- Automatic SQLite persistent context & preference injection
- Real-time SSE status, ui_action, and word-by-word token streaming callbacks
- Hard `max_steps` safety limit & robust per-step error handling
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

from memory import MemoryStore
from tools import TOOL_STATUS_LABELS, execute_tool, get_gemini_tool_declarations

ALLOWED_GEMINI_MODELS = {
    "gemini-2.5-flash",
    "gemini-2.0-flash",
    "gemini-1.5-flash",
}

EventCallback = Callable[[str, dict[str, Any]], None]


def get_max_steps() -> int:
    try:
        return max(1, min(12, int(os.environ.get("JARVIS_MAX_STEPS", "6"))))
    except ValueError:
        return 6


def _extract_parts(response_json: dict[str, Any]) -> list[dict[str, Any]]:
    candidates = response_json.get("candidates") or []
    if not candidates:
        return []
    content = candidates[0].get("content") or {}
    return [p for p in (content.get("parts") or []) if isinstance(p, dict)]


def _gemini_request(
    *,
    api_key: str,
    model: str,
    payload: dict[str, Any],
    timeout: int = 35,
) -> dict[str, Any]:
    safe_model = urllib.parse.quote(model, safe="-.")
    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/{safe_model}:generateContent"
        f"?key={urllib.parse.quote(api_key, safe='')}"
    )
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace").replace(api_key, "[REDACTED]")
        raise RuntimeError(f"Gemini API HTTP {exc.code}: {err_body[:200]}") from None
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Gemini network error: {exc.reason}") from None


def _stream_gemini_final_text(
    *,
    api_key: str,
    model: str,
    payload: dict[str, Any],
    on_token: Callable[[str], None],
    timeout: int = 45,
) -> tuple[str, list[dict[str, Any]]]:
    """Call Gemini `streamGenerateContent?alt=sse`.

    Emits text tokens live via `on_token` as soon as they arrive. If Gemini
    returns function calls instead of (or alongside) text, returns them so the
    agent loop can execute those tools and continue cleanly.
    """
    safe_model = urllib.parse.quote(model, safe="-.")
    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/{safe_model}:streamGenerateContent"
        f"?alt=sse&key={urllib.parse.quote(api_key, safe='')}"
    )
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json", "Accept": "text/event-stream"},
        method="POST",
    )

    text_chunks: list[str] = []
    function_calls: list[dict[str, Any]] = []

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            for raw_line in resp:
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line or not line.startswith("data:"):
                    continue
                data_str = line[5:].strip()
                if not data_str or data_str == "[DONE]":
                    continue
                try:
                    chunk = json.loads(data_str)
                except Exception:
                    continue
                for part in _extract_parts(chunk):
                    if part.get("functionCall"):
                        function_calls.append(part["functionCall"])
                    elif part.get("text"):
                        tok = str(part["text"])
                        text_chunks.append(tok)
                        on_token(tok)
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace").replace(api_key, "[REDACTED]")
        raise RuntimeError(f"Gemini stream HTTP {exc.code}: {err_body[:200]}") from None
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Gemini stream network error: {exc.reason}") from None

    return "".join(text_chunks), function_calls


def _emit_words(text: str, on_token: Callable[[str], None]) -> None:
    """Fallback chunked emitter for non-streaming text."""
    if not text:
        return
    step = 18
    for i in range(0, len(text), step):
        on_token(text[i : i + step])


def run_agent(
    *,
    prompt: str,
    session_id: str,
    memory: MemoryStore,
    api_key: str,
    model: str,
    system_context: str = "",
    autotube_loader: Callable[[], dict[str, Any]] | None = None,
    emit: EventCallback | None = None,
    max_steps: int | None = None,
    use_streaming: bool = True,
) -> dict[str, Any]:
    """Run the bounded multi-step agent loop and persist memory in SQLite."""

    def _emit(event: str, data: dict[str, Any]) -> None:
        if emit:
            emit(event, data)

    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is not configured on the server.")

    default_model = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash"
    selected_model = model if (model in ALLOWED_GEMINI_MODELS or model == default_model) else default_model
    step_limit = max_steps if max_steps is not None else get_max_steps()

    # Load persistent context BEFORE storing the current user turn so we avoid duplicating it.
    memory.ensure_session(session_id)
    prior_history = memory.build_gemini_history(session_id, limit=16)
    prefs_block = memory.format_preferences_block()

    system_instruction_text = "\n\n".join(
        chunk
        for chunk in (
            (
                "You are JARVIS // OS v7.0, a proactive, multi-step AI operating system assistant. "
                "You have persistent SQLite memory across restarts and access to backend tools: "
                "web_search (silent background search), get_autotube_status (live multi-channel YouTube queue), "
                "list_repo_files/read_repo_file/write_repo_file (safe repo helpers), "
                "save_user_preference (remember user preferences), and ui_action (e.g., show_popup to display rich summaries in a popup overlay). "
                "For complex tasks, plan step-by-step, invoke the needed tools sequentially, verify outputs, and give a crisp combined answer "
                "in the user's language (Hindi/Hinglish or English)."
            ),
            system_context.strip(),
            prefs_block,
        )
        if chunk
    )

    # Append current user prompt to persistent memory right away.
    memory.add_message(session_id, "user", prompt)

    contents: list[dict[str, Any]] = list(prior_history)
    contents.append({"role": "user", "parts": [{"text": prompt}]})

    tools = get_gemini_tool_declarations()
    tool_trace: list[dict[str, Any]] = []
    ui_actions: list[dict[str, Any]] = []
    final_text = ""

    _emit("meta", {"session_id": session_id, "model": selected_model, "history_turns": len(prior_history), "max_steps": step_limit})
    _emit("status", {"stage": "thinking", "message": "Thinking...", "step": 1, "max_steps": step_limit})

    for step in range(1, step_limit + 1):
        payload: dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": system_instruction_text}]},
            "contents": contents,
            "tools": tools,
            "generationConfig": {"temperature": 0.65, "maxOutputTokens": 900},
        }

        emitted_tokens: list[str] = []
        if use_streaming:
            try:
                step_text, fn_calls = _stream_gemini_final_text(
                    api_key=api_key,
                    model=selected_model,
                    payload=payload,
                    on_token=lambda tok: (emitted_tokens.append(tok), _emit("token", {"text": tok})),
                )
            except Exception as stream_exc:
                # Graceful fallback to non-streaming call if SSE stream fails mid-handshake.
                if emitted_tokens:
                    raise stream_exc
                resp = _gemini_request(api_key=api_key, model=selected_model, payload=payload)
                parts = _extract_parts(resp)
                fn_calls = [p["functionCall"] for p in parts if p.get("functionCall")]
                step_text = "".join(str(p.get("text", "")) for p in parts if p.get("text"))
                if not fn_calls and step_text:
                    _emit_words(step_text, lambda tok: _emit("token", {"text": tok}))
        else:
            resp = _gemini_request(api_key=api_key, model=selected_model, payload=payload)
            parts = _extract_parts(resp)
            fn_calls = [p["functionCall"] for p in parts if p.get("functionCall")]
            step_text = "".join(str(p.get("text", "")) for p in parts if p.get("text"))

        if not fn_calls:
            final_text = step_text.strip() or "No text response received from Gemini."
            if not emitted_tokens and use_streaming and not step_text:
                _emit("token", {"text": final_text})
            break

        # Record the model's tool-call turn before appending function responses.
        model_parts: list[dict[str, Any]] = []
        if step_text:
            model_parts.append({"text": step_text})
        for fc in fn_calls:
            model_parts.append({"functionCall": fc})
        contents.append({"role": "model", "parts": model_parts})

        # Execute each requested tool sequentially with live status events.
        response_parts: list[dict[str, Any]] = []
        for fc in fn_calls:
            tool_name = str(fc.get("name", ""))
            tool_args = fc.get("args") if isinstance(fc.get("args"), dict) else {}
            label = TOOL_STATUS_LABELS.get(tool_name, f"Running {tool_name}...")
            _emit(
                "status",
                {
                    "stage": "tool",
                    "tool": tool_name,
                    "message": f"Step {step}/{step_limit}: {label}",
                    "step": step,
                    "max_steps": step_limit,
                },
            )

            def _dispatch_ui(action_obj: dict[str, Any]) -> None:
                ui_actions.append(action_obj)
                _emit("ui_action", action_obj)

            result = execute_tool(
                tool_name,
                tool_args,
                memory=memory,
                autotube_loader=autotube_loader,
                emit_ui_action=_dispatch_ui,
            )
            tool_trace.append({"step": step, "tool": tool_name, "args": tool_args, "ok": bool(result.get("ok", True))})
            response_parts.append(
                {
                    "functionResponse": {
                        "name": tool_name,
                        "response": result,
                    }
                }
            )

        contents.append({"role": "user", "parts": response_parts})
        _emit("status", {"stage": "thinking", "message": f"Step {step}/{step_limit} complete — synthesizing...", "step": step, "max_steps": step_limit})
    else:
        final_text = (
            f"Reached safety limit ({step_limit} steps) while executing tools. "
            f"Completed actions: {', '.join(t['tool'] for t in tool_trace) or 'none'}."
        )
        if use_streaming:
            _emit_words(final_text, lambda tok: _emit("token", {"text": tok}))

    memory.add_message(
        session_id,
        "model",
        final_text,
        metadata={"model": selected_model, "tools": tool_trace, "ui_actions": ui_actions},
    )

    result_obj = {
        "reply": final_text,
        "model": selected_model,
        "session_id": session_id,
        "tools_used": tool_trace,
        "ui_actions": ui_actions,
    }
    _emit("done", {"session_id": session_id, "model": selected_model, "tools_used": tool_trace, "ui_actions": ui_actions})
    return result_obj
