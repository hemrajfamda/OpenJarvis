"""AutoTube Multiplatform integration tool — reads queue.json for live status, schedules, uploaded links, and failed jobs."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.tools._stubs import BaseTool, ToolSpec


def _resolve_queue_path() -> Path:
    env_path = os.environ.get("AUTOTUBE_QUEUE_PATH")
    if env_path:
        return Path(env_path).expanduser()
    # Default sibling checkout: ../autotube-multiplatform/queue.json
    repo_root = Path(__file__).resolve().parents[3]
    return repo_root.parent / "autotube-multiplatform" / "queue.json"


def load_autotube_summary(queue_path: Path | None = None) -> dict[str, Any]:
    """Load summary counts and recent items from AutoTube queue.json."""
    path = queue_path or _resolve_queue_path()
    data = json.loads(path.read_text(encoding="utf-8"))
    videos = data.get("videos", []) if isinstance(data, dict) else data

    uploaded = [v for v in videos if isinstance(v, dict) and v.get("status") == "uploaded"]
    ready = [v for v in videos if isinstance(v, dict) and v.get("status") == "ready"]
    failed = [v for v in videos if isinstance(v, dict) and v.get("status") == "failed"]
    scheduled = [v for v in videos if isinstance(v, dict) and v.get("scheduled_at")]

    return {
        "queue_path": str(path),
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
            for v in uploaded[-10:]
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
                "error": (v.get("error") or "")[:160],
            }
            for v in failed
        ],
    }


@ToolRegistry.register("autotube")
class AutoTubeTool(BaseTool):
    """Query the user's AutoTube Multiplatform queue and publishing status."""

    tool_id = "autotube"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="autotube",
            description=(
                "Inspect the user's AutoTube Multiplatform automation queue. "
                "Supports actions: 'status', 'uploaded', 'schedule', and 'failed'."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["status", "uploaded", "schedule", "failed"],
                        "description": "Which AutoTube command to run.",
                    },
                },
                "required": ["action"],
            },
            category="automation",
        )

    def execute(self, **params: Any) -> ToolResult:
        action = str(params.get("action", "status")).lower().strip()
        try:
            summary = load_autotube_summary()
        except FileNotFoundError:
            return ToolResult(
                tool_name="autotube",
                content=(
                    f"AutoTube queue.json not found at {_resolve_queue_path()}. "
                    "Set AUTOTUBE_QUEUE_PATH to your queue.json path."
                ),
                success=False,
            )
        except Exception as exc:
            return ToolResult(
                tool_name="autotube",
                content=f"Failed to read AutoTube queue: {exc}",
                success=False,
            )

        if action == "status":
            payload = summary["counts"]
        elif action in ("uploaded", "schedule", "failed"):
            key = "scheduled" if action == "schedule" else action
            payload = summary[key]
        else:
            return ToolResult(
                tool_name="autotube",
                content=f"Unsupported action '{action}'. Use status, uploaded, schedule, or failed.",
                success=False,
            )

        return ToolResult(
            tool_name="autotube",
            content=json.dumps(payload, ensure_ascii=False, indent=2),
            success=True,
        )


__all__ = ["AutoTubeTool", "load_autotube_summary"]
