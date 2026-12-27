"""User-visible execution events, with sanitized model exchanges."""

from __future__ import annotations

import json
import re
from typing import Any

from papers_studio.llm.client import LLMResponse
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

_SECRET = re.compile(r"api[_-]?key|password|authorization|secret|access[_-]?token|cookie|base64", re.I)


def visible_data(value: Any) -> Any:
    """Keep structured inputs intact except credentials and embedded binary data."""
    if isinstance(value, dict):
        return {k: "已隐藏" if _SECRET.search(k) else visible_data(v) for k, v in value.items()}
    if isinstance(value, list):
        return [visible_data(v) for v in value]
    if isinstance(value, str):
        # Tool messages and function arguments often contain JSON encoded as a string.
        if value.lstrip().startswith(("{", "[")):
            try:
                parsed = json.loads(value)
                safe = visible_data(parsed)
                if safe != parsed:
                    return json.dumps(safe, ensure_ascii=False)
            except (ValueError, RecursionError):
                pass
        return re.sub(r"(?i)(?:Bearer +[\w.~-]+|sk-[\w-]{16,}|data:[^,\s]+;base64,[\w+/=]+)", "已隐藏", value)
    return value


def model_output(response: LLMResponse) -> dict[str, Any]:
    msg = response.raw_message
    thinking = msg.get("reasoning_content") or msg.get("reasoning") or msg.get("thinking")
    if not thinking and isinstance(response.response_body.get("content"), list):
        thinking = "\n".join(b.get("thinking", "") for b in response.response_body["content"]
                             if b.get("type") == "thinking")
    return {
        "reasoning_content": visible_data(thinking or ""),
        "content": visible_data(response.content),
        "finish_reason": response.finish_reason,
        "calls": [{"id": call.id, "name": call.name, "arguments": visible_data(call.arguments)}
                  for call in response.tool_calls],
    }


def model_exchange(response: LLMResponse, messages=None, tools=None) -> dict[str, Any]:
    body = response.request_body or {"messages": messages or [], "tools": tools or []}
    return {
        "input": visible_data(body),
        "output": model_output(response),
        "response": visible_data(response.response_body or response.raw_message),
        **({"attempts": visible_data(response.retry_attempts)} if response.retry_attempts else {}),
    }


def result_excerpt(payload: str) -> dict[str, Any]:
    try:
        data = json.loads(payload)
    except (ValueError, RecursionError):
        data = None
    if isinstance(data, (dict, list)):
        cleaned = visible_data(data)
        if cleaned != data:
            payload = json.dumps(cleaned, ensure_ascii=False)
    payload = visible_data(payload)
    return {"content": payload[:500], "truncated": len(payload) > 500}
