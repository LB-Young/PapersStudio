"""User-visible execution events, without model reasoning or raw payloads."""

from __future__ import annotations

import json
from typing import Any

from papers_studio.tools.base import ToolResult

_VISIBLE_ARGUMENTS = frozenset({
    "action", "category", "date", "destination", "digest_date", "figure", "file_path",
    "include_image", "library_path", "limit", "max_results", "name",
    "offset", "page", "start_page", "panel", "paper_id", "path", "prepend", "table",
    "query", "replace", "status", "text_pages",
})
_RESULT_DETAILS = (
    "title", "paper_id", "date", "path", "pdf_path", "note_path", "category",
    "total_fetched", "next_offset", "content", "text", "markdown",
)


def preview(text: str, limit: int = 200) -> str:
    return text if len(text) <= limit else text[:limit - 1] + "…"


def tool_arguments(arguments: dict[str, Any]) -> dict[str, Any]:
    return {
        key: (
            preview(value) if isinstance(value, str) else value
        ) if key in _VISIBLE_ARGUMENTS and isinstance(value, (str, int, float, bool)) else "已省略"
        for key, value in arguments.items()
    }


def tool_result(result: ToolResult) -> str:
    details = {
        key: preview(value) if isinstance(value, str) else value
        for key in _RESULT_DETAILS
        if isinstance(value := result.data.get(key), (str, int, float, bool))
    }
    text = result.content
    visual_status = result.data.get("visual_status")
    if visual_status in ("ok", "failed", "unavailable"):
        label = {"ok": "成功", "failed": "失败", "unavailable": "不可用"}[visual_status]
        detail = result.data.get("visual_error") or result.data.get("visual_analysis")
        model = result.data.get("vision_model")
        name = f"（{preview(model, 60)}）" if isinstance(model, str) else ""
        text = f"视觉理解{name} · {label}\n{text}"
        if isinstance(detail, str):
            text = f"视觉理解{name} · {label}\n{preview(detail)}\n{result.content}"
    if details:
        text += "\n" + json.dumps(details, ensure_ascii=False)
    return preview(text)
