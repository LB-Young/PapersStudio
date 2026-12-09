"""Tool registry for PapersStudio."""

from __future__ import annotations

from typing import Any

from papers_studio.tools.base import Tool, ToolResult


class ToolRegistry:
    """Manages registered tools and dispatches tool calls."""

    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool) -> None:
        self._tools[tool.name] = tool

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def list_names(self) -> list[str]:
        return list(self._tools.keys())

    def openai_schemas(self) -> list[dict[str, Any]]:
        return [t.to_openai_schema() for t in self._tools.values()]

    async def execute(self, name: str, arguments: dict[str, Any]) -> ToolResult:
        tool = self._tools.get(name)
        if tool is None:
            return ToolResult(success=False, content=f"Unknown tool: {name}")
        try:
            return await tool.execute(**arguments)
        except Exception as exc:
            return ToolResult(success=False, content=f"Tool '{name}' failed: {exc}")
