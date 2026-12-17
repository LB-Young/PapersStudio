"""Track meaningful tool progress and suppress repeated work within one turn."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from papers_studio.tools.base import ToolResult

_READ_ONLY = frozenset({
    "load_skill", "search_history", "query_paper_store", "read_local_file", "read_paper_evidence",
    "playwright_web_search", "playwright_fetch_page", "list_reading_queue", "list_library_files", "read_library_markdown",
})


def is_read_only(name: str, arguments: dict[str, Any]) -> bool:
    if name == "paper_discussion_files":
        return arguments.get("action") == "list_categories"
    if name == "read_paper_evidence" and arguments.get("include_image"):
        return False
    return name in _READ_ONLY


@dataclass(slots=True)
class Attempt:
    result: ToolResult
    call_id: str
    count: int
    revision: int


class ToolProgress:
    def __init__(self) -> None:
        self.revision = 0
        self.attempts: dict[tuple[str, str, int], Attempt] = {}
        self.trace: list[dict[str, str | bool]] = []
        self.last_status: dict[str, str] = {}

    def key(self, name: str, arguments: dict[str, Any]) -> tuple[str, str, int]:
        revision = self.revision if is_read_only(name, arguments) else -1
        return name, json.dumps(arguments, sort_keys=True, ensure_ascii=False), revision

    def replay(self, key: tuple[str, str, int]) -> ToolResult | None:
        previous = self.attempts.get(key)
        if not previous:
            return None
        if not previous.result.success:
            if previous.result.data.get("retry_on_progress") and previous.revision != self.revision:
                return None
            if (key[2] >= 0 or key[0] == "fetch_hf_daily_papers") and previous.count < 2:
                return None
        return ToolResult(
            previous.result.success,
            "相同工具和参数已执行。请参考原结果，调整方法或继续回答。",
            {"repeated": True, "original_tool_call_id": previous.call_id},
        )

    def remember(
        self, key: tuple[str, str, int], name: str, call_id: str, result: ToolResult, *, executed: bool
    ) -> None:
        previous = self.attempts.get(key)
        self.attempts[key] = Attempt(result, call_id, previous.count + 1 if previous else 1, self.revision)
        self.trace.append({"name": name, "success": result.success, "executed": executed})
        self.last_status[name] = result.content
        if executed and result.success and key[2] < 0:
            self.revision += 1

    def partial_reply(self) -> str:
        if not self.last_status:
            return "本轮没有取得可用的工具结果，未能完成请求。"
        bullets = [
            f"- `{name}`：{status[:180]}"
            for name, status in list(self.last_status.items())[-6:]
        ]
        return "本轮未能完成全部请求。已取得以下工具结果：\n\n" + "\n".join(bullets)
