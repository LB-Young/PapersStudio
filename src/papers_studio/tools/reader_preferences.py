"""Tools for maintaining user-owned preferences and filing requested papers."""

from __future__ import annotations

import re
from typing import Any

from papers_studio.config.manager import ConfigManager
from papers_studio.tools.base import Tool, ToolResult
from papers_studio.tools.builtin import DownloadPaperPDFTool


class UpdateReaderPreferencesTool(Tool):
    name = "update_reader_preferences"
    description = (
        "Save explicit long-term user preferences. Add or remove focus/excluded topics, or update the default "
        "paper download directory. Use notes for explicit standing reading preferences such as reply format. Omit untouched fields. Never infer preferences from paper content or one-off questions."
    )

    def __init__(self, config: ConfigManager) -> None:
        self.config = config

    def parameters_schema(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                **{
                    name: {"type": "array", "items": {"type": "string"}}
                    for name in ("add_focus", "remove_focus", "add_excluded", "remove_excluded", "add_notes", "remove_notes")
                },
                "download_directory": {
                    "type": "string",
                    "description": "Absolute path or ~/ path explicitly supplied in this user turn. Empty clears it.",
                },
            },
        }

    async def execute(
        self,
        *,
        add_focus: list[str] | None = None,
        remove_focus: list[str] | None = None,
        add_excluded: list[str] | None = None,
        remove_excluded: list[str] | None = None,
        add_notes: list[str] | None = None,
        remove_notes: list[str] | None = None,
        download_directory: str | None = None,
        instruction: str = "",
    ) -> ToolResult:
        if not any((add_focus, remove_focus, add_excluded, remove_excluded, add_notes, remove_notes)) and download_directory is None:
            return ToolResult(False, "No preference changes specified.")
        if download_directory is not None:
            directory = download_directory.strip()
            if directory and directory not in instruction:
                return ToolResult(False, "The download directory must appear in the current user's message.")
            if not directory and not re.search(r"清除|取消|重置|清空|忘记|clear|reset|forget", instruction, re.I):
                return ToolResult(False, "Clearing the directory requires an explicit request.")
        updated = self.config.update_reader_preferences(
            add_focus=add_focus or [],
            remove_focus=remove_focus or [],
            add_excluded=add_excluded or [],
            remove_excluded=remove_excluded or [],
            add_notes=add_notes or [],
            remove_notes=remove_notes or [],
            download_directory=download_directory,
        )
        result = updated.model_dump(exclude={"download_directory"} if download_directory is None else None)
        return ToolResult(True, "长期记忆已更新。", result)


class SavePaperToLibraryTool(Tool):
    name = "save_paper_to_library"
    description = (
        "Save the PDF and matching Markdown in remain_read without parsing. "
        "Use for an explicit request to download/save a paper."
    )

    def __init__(self, config: ConfigManager, download_tool: DownloadPaperPDFTool) -> None:
        self.config = config
        self.download_tool = download_tool

    def parameters_schema(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "paper_id": {"type": "string", "description": "The paper's arXiv ID."},
                "title": {"type": "string", "description": "Optional verified title if absent from the catalog."},
            },
            "required": ["paper_id"],
        }

    async def execute(self, paper_id: str, title: str = "") -> ToolResult:
        return await self.download_tool.execute(paper_id, title=title)
