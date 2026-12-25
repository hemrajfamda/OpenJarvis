"""Unit tests for JARVIS // OS v7.0 backend upgrades.

Tests:
1. Persistent SQLite memory (history survives store restart, preferences CRUD, role ordering)
2. Backend tools (safe repo read/write, path-traversal blocking, .env/.db blocking, ui_action, silent web search)
3. Bounded multi-step agent loop (tool execution -> ui_action -> final reply + max_steps safety limit)
4. SSE event formatting
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

JARVIS_WEB_DIR = Path(__file__).resolve().parents[1] / "jarvis-web"
if str(JARVIS_WEB_DIR) not in sys.path:
    sys.path.insert(0, str(JARVIS_WEB_DIR))

import agent  # noqa: E402
import memory  # noqa: E402
import tools  # noqa: E402


class TestMemoryStore(unittest.TestCase):
    def test_persistence_across_restarts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test_jarvis.db"
            m1 = memory.MemoryStore(db_path)
            m1.add_message("sess-1", "user", "Mera naam Hemraj hai")
            m1.add_message("sess-1", "model", "Namaste Hemraj!")
            m1.set_preference("language", "Hinglish")
            del m1

            # Simulate restart by instantiating a brand-new MemoryStore on the same SQLite file.
            m2 = memory.MemoryStore(db_path)
            msgs = m2.get_messages("sess-1")
            self.assertEqual(len(msgs), 2)
            self.assertEqual(msgs[0]["content"], "Mera naam Hemraj hai")
            self.assertEqual(msgs[1]["role"], "model")
            self.assertEqual(m2.get_preferences().get("language"), "Hinglish")

            hist = m2.build_gemini_history("sess-1")
            self.assertEqual(hist[0]["role"], "user")
            self.assertEqual(hist[1]["role"], "model")

            sessions = m2.list_sessions()
            self.assertEqual(sessions[0]["session_id"], "sess-1")
            self.assertEqual(sessions[0]["message_count"], 2)

            deleted = m2.clear_session("sess-1")
            self.assertEqual(deleted, 2)
            self.assertEqual(m2.get_messages("sess-1"), [])


class TestTools(unittest.TestCase):
    def test_repo_file_tools_and_security(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"JARVIS_REPO_ROOT": tmp}):
                w = tools.tool_write_repo_file("notes/todo.txt", "step 1\n")
                self.assertTrue(w["ok"])
                a = tools.tool_write_repo_file("notes/todo.txt", "step 2\n", append=True)
                self.assertTrue(a["ok"])
                r = tools.tool_read_repo_file("notes/todo.txt")
                self.assertTrue(r["ok"])
                self.assertIn("step 1", r["content"])
                self.assertIn("step 2", r["content"])

                # Path traversal and secret files must be rejected.
                esc = tools.tool_read_repo_file("../../etc/passwd")
                self.assertFalse(esc["ok"])
                env_block = tools.tool_write_repo_file(".env", "SECRET=1")
                self.assertFalse(env_block["ok"])
                db_block = tools.tool_read_repo_file("data/jarvis_memory.db")
                self.assertFalse(db_block["ok"])

    def test_ui_action_and_autotube_low_stock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = memory.MemoryStore(Path(tmp) / "m.db")
            captured: list[dict] = []
            fake_loader = lambda: {
                "counts": {"total": 10},
                "channels": {
                    "channel1": {"ready": 5, "needs_metadata": 5, "scheduled": 0},
                    "channel2": {"ready": 2, "needs_metadata": 2, "scheduled": 0},
                    "channel3": {"ready": 6, "needs_metadata": 1, "scheduled": 5},
                },
            }
            ui_res = tools.execute_tool(
                "ui_action",
                {"action": "show_popup", "title": "Alert", "data": "Check channel 2"},
                memory=store,
                emit_ui_action=captured.append,
            )
            self.assertTrue(ui_res["ok"])
            self.assertEqual(captured[0]["action"], "show_popup")

            st_res = tools.execute_tool(
                "get_autotube_status",
                {"scope": "low_stock"},
                memory=store,
                autotube_loader=fake_loader,
            )
            self.assertTrue(st_res["ok"])
            self.assertEqual(st_res["channels"]["channel1"]["status"], "needs_titles")
            self.assertEqual(st_res["channels"]["channel2"]["status"], "critical")
            self.assertEqual(st_res["channels"]["channel3"]["status"], "ok")


class TestAgentLoop(unittest.TestCase):
    def test_multi_step_tool_loop_and_ui_popup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = memory.MemoryStore(Path(tmp) / "agent.db")
            events: list[tuple[str, dict]] = []

            # Step 1: Gemini asks for web_search + ui_action
            step1 = {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {"functionCall": {"name": "web_search", "args": {"query": "OpenJarvis"}}},
                                {
                                    "functionCall": {
                                        "name": "ui_action",
                                        "args": {"action": "show_popup", "title": "Search Done", "data": "Summary"},
                                    }
                                },
                            ]
                        }
                    }
                ]
            }
            # Step 2: Gemini returns final text
            step2 = {
                "candidates": [
                    {"content": {"parts": [{"text": "Yeh rahi aapki jaankari!"}]}}
                ]
            }

            with (
                mock.patch.object(agent, "_gemini_request", side_effect=[step1, step2]),
                mock.patch.object(
                    tools,
                    "tool_web_search",
                    return_value={"ok": True, "provider": "mock", "results": [{"title": "T", "url": "https://x", "snippet": "S"}]},
                ),
            ):
                res = agent.run_agent(
                    prompt="OpenJarvis ke baare mein search karo aur popup me dikhao",
                    session_id="test-loop",
                    memory=store,
                    api_key="fake-key",
                    model="gemini-2.5-flash",
                    emit=lambda ev, data: events.append((ev, data)),
                    use_streaming=False,
                )

            self.assertEqual(res["reply"], "Yeh rahi aapki jaankari!")
            self.assertEqual([t["tool"] for t in res["tools_used"]], ["web_search", "ui_action"])
            self.assertEqual(res["ui_actions"][0]["action"], "show_popup")
            self.assertTrue(any(ev == "ui_action" for ev, _ in events))
            self.assertTrue(any(ev == "done" for ev, _ in events))
            # Verify persistence in SQLite
            saved = store.get_messages("test-loop")
            self.assertEqual(len(saved), 2)

    def test_max_steps_safety_limit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = memory.MemoryStore(Path(tmp) / "loop.db")
            endless_call = {
                "candidates": [
                    {"content": {"parts": [{"functionCall": {"name": "list_repo_files", "args": {}}}]}}
                ]
            }
            with mock.patch.object(agent, "_gemini_request", return_value=endless_call):
                res = agent.run_agent(
                    prompt="loop forever",
                    session_id="limit-test",
                    memory=store,
                    api_key="fake-key",
                    model="gemini-2.5-flash",
                    max_steps=3,
                    use_streaming=False,
                )
            self.assertEqual(len(res["tools_used"]), 3)
            self.assertIn("safety limit (3 steps)", res["reply"])


if __name__ == "__main__":
    unittest.main()
