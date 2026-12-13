"""Tools for maintaining user-owned preferences and filing requested papers."""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any

from papers_studio.config.manager import ConfigManager
from papers_studio.knowledge.paper_titles import paper_filename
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
        "Save one paper PDF in the user's remembered download directory under its verified title. "
        "Use for an explicit request to download/save a paper. Reading and ranking use the cache instead."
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
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", paper_id):
            return ToolResult(False, "Invalid paper ID.")
        configured = self.config.config.reader_preferences.download_directory
        if not configured:
            return ToolResult(False, "尚未设置论文下载目录。请让用户提供目录，或在设置的「长期记忆」中保存。")

        cached = await self.download_tool.execute(paper_id, title=title, require_title=True)
        if not cached.success:
            return cached
        source = Path(cached.data["local_pdf_path"])
        folder = Path(configured).expanduser().resolve()
        stem = paper_filename(cached.data["title"])
        if not stem:
            return ToolResult(False, "论文标题无法用作文件名。")
        target = folder / f"{stem}.pdf"
        created = await asyncio.to_thread(self._copy_new_file, source, target)
        return ToolResult(
            True,
            "论文已保存。" if created else "该文件已存在，保留了原文件。",
            {"paper_id": paper_id, "title": cached.data["title"], "saved_path": str(target), "already_exists": not created},
        )

    @staticmethod
    def _copy_new_file(source: Path, target: Path) -> bool:
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists() or target.is_symlink():
            return False
        file = tempfile.NamedTemporaryFile(dir=target.parent, delete=False)
        staged = Path(file.name)
        try:
            with file, source.open("rb") as contents:
                shutil.copyfileobj(contents, file)
            try:
                os.link(staged, target)
            except FileExistsError:
                return False
        finally:
            staged.unlink(missing_ok=True)
        return True
