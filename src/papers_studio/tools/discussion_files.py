"""Scoped PDF, Markdown and archive operations for a paper discussion."""

from __future__ import annotations

import asyncio
import filecmp
import hashlib
import json
import re
import tempfile
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from papers_studio.config.manager import ConfigManager
from papers_studio.knowledge.downloader import PaperDownloader
from papers_studio.knowledge.paper_titles import clean_title, paper_filename
from papers_studio.tools.base import Tool, ToolResult
from papers_studio.tools.builtin import DownloadPaperPDFTool
from papers_studio.tools.reader_preferences import SavePaperToLibraryTool


class PaperDiscussionFilesTool(Tool):
    name = "paper_discussion_files"
    description = (
        "Maintain one paper's files in the configured discussion library. "
        "Use prepare at the start of a paper discussion to save a title-named PDF and see existing categories. "
        "Use note after a substantive turn to append Markdown with the question, evidence and conclusions. "
        "Use archive when the user finishes the discussion to move the PDF and notes together into a category. "
        "Use list_categories to inspect subject folders or create_categories to pre-create empty folders without a paper."
    )

    def __init__(self, config: ConfigManager, download_tool: DownloadPaperPDFTool) -> None:
        self.config = config
        self.download = download_tool
        self.lock = asyncio.Lock()

    def parameters_schema(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["prepare", "note", "archive", "list_categories", "create_categories"]},
                "paper_id": {"type": "string", "description": "Required for prepare, note and archive by ID."},
                "library_path": {"type": "string", "description": "For archive only, use an exact PDF path from remain_read instead of paper_id."},
                "title": {"type": "string", "description": "Verified paper title. Needed if the cache only knows its ID."},
                "markdown": {"type": "string", "description": "Markdown to append for this turn. Required for note."},
                "category": {"type": "string", "description": "One subject folder name. Required for archive."},
                "categories": {
                    "type": "array", "items": {"type": "string"}, "maxItems": 30,
                    "description": "Subject folder names to pre-create. Required for create_categories.",
                },
            },
            "required": ["action"],
        }

    async def execute(
        self,
        action: Literal["prepare", "note", "archive", "list_categories", "create_categories"],
        paper_id: str = "",
        title: str = "",
        markdown: str = "",
        category: str = "",
        categories: list[str] | None = None,
        *,
        library_path: str = "",
        archive_allowed: bool = False,
        category_creation_allowed: bool = False,
    ) -> ToolResult:
        prefs = self.config.config.reader_preferences
        if not prefs.discussion_files_enabled or not prefs.download_directory:
            return ToolResult(False, "请先在长期记忆中启用论文讨论归档，并设置待研读目录。")
        pending = Path(prefs.download_directory).expanduser().resolve() / "remain_read"
        if pending.is_symlink() or pending.parent == pending.parent.parent:
            return ToolResult(False, "论文库或待研读目录无效。")
        library = pending.parent
        if action == "list_categories":
            return ToolResult(True, "已读取论文分类。", {"available_categories": self._categories(library, pending)})
        if action == "create_categories":
            if not category_creation_allowed:
                return ToolResult(False, "只有用户明确要求创建分类目录时，才能预置分类。")
            async with self.lock:
                return await asyncio.to_thread(self._create_categories, library, pending, categories or [])

        if action not in {"prepare", "note", "archive"}:
            return ToolResult(False, "Unknown discussion action.")
        if action == "archive" and not archive_allowed:
            return ToolResult(False, "还没有确认要归档的论文或目标分类，请根据用户的要求核对。")
        if action == "note" and not 0 < len(markdown.strip()) <= 30000:
            return ToolResult(False, "请提供本轮 Markdown 笔记（不超过 30000 字符）。")
        category = category.strip()
        if action == "archive" and (
            not category or category.startswith(".") or self._safe_name(category) != category
        ):
            return ToolResult(False, "请使用一个领域目录名，不能提供路径。")

        if category.casefold() == pending.name.casefold():
            return ToolResult(False, "归档分类必须与待研读目录不同。")

        key = hashlib.sha256(str(pending).encode()).hexdigest()[:20]
        state_path = self.config.data_dir / "discussion_files" / key / f"{paper_id}.json"
        if library_path:
            relative = Path(library_path)
            if paper_id or action != "archive" or relative.parts != (pending.name, relative.name) or (
                relative.suffix.lower() != ".pdf" or relative.name.startswith(".")
            ):
                return ToolResult(False, "按路径归档时请提供 remain_read 下的一个 PDF 相对路径。")
            async with self.lock:
                return await asyncio.to_thread(self._archive_local, pending, relative.name, category, state_path.parent)
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", paper_id):
            return ToolResult(False, "请使用已核实的论文 ID，或按论文库相对路径归档。")

        async with self.lock:
            source = None
            if not state_path.is_file() and action != "archive":
                paper = self.download.store.get_paper(paper_id)
                title = (clean_title(paper.title, paper_id) if paper else "") or clean_title(title, paper_id)
                if not title and pending.is_dir() and any(
                    path.suffix.casefold() == ".pdf" for path in pending.iterdir()
                ):
                    title = await self.download.downloader.lookup_arxiv_title(paper_id)
                try:
                    source = await asyncio.to_thread(self._find_pending_pdf, pending, title)
                except ValueError as exc:
                    return ToolResult(False, str(exc))
                if source is None:
                    cached = await self.download.execute(paper_id, title=title, require_title=True)
                    if not cached.success:
                        return cached
                    title = cached.data["title"]
                    try:
                        source = await asyncio.to_thread(self._find_pending_pdf, pending, title)
                    except ValueError as exc:
                        return ToolResult(False, str(exc))
                    source = source or Path(cached.data["local_pdf_path"])
            result = await asyncio.to_thread(
                self._apply, action, paper_id, title, markdown.strip(), category, pending, library, state_path, source,
            )
            if result.success:
                self.download.store.fill_missing_paper_title(paper_id, result.data["title"])
            return result

    def _archive_local(self, pending: Path, name: str, category: str, states: Path) -> ToolResult:
        pdf = pending / name
        if pdf.is_symlink() or not pdf.is_file():
            return ToolResult(False, "待研读目录里找不到该 PDF。")
        root = pending.parent
        for manifest in states.glob("*.json"):
            if manifest.is_symlink():
                continue
            state = json.loads(manifest.read_text(encoding="utf-8"))
            if not state["category"] and (
                state.get("pdf_relative") or f"{pending.name}/{state['stem']}.pdf"
            ) == pdf.relative_to(root).as_posix():
                return self._apply("archive", manifest.stem, "", "", category, pending, root, manifest, None)

        notes = [pdf.with_suffix(suffix) for suffix in (".md", ".markdown")]
        notes = [note for note in notes if not note.is_symlink() and note.is_file()]
        if len(notes) != 1:
            return ToolResult(False, "归档前需要一份与 PDF 同名的 Markdown 笔记。请先建立笔记或核对重复笔记。")
        folder = root / category
        if folder.is_symlink() or (folder.exists() and not folder.is_dir()):
            return ToolResult(False, "分类目录不可用。")
        originals = (pdf, notes[0])
        targets = tuple(folder / original.name for original in originals)
        for original, target in zip(originals, targets, strict=True):
            if target.is_symlink() or (target.exists() and not (
                target.is_file() and filecmp.cmp(original, target, shallow=False)
            )):
                return ToolResult(False, "归档目录有不同内容的同名文件，原件已保留。")
        for original, target in zip(originals, targets, strict=True):
            SavePaperToLibraryTool._copy_new_file(original, target)
            if target.is_symlink() or not filecmp.cmp(original, target, shallow=False):
                return ToolResult(False, "归档副本校验失败，原件已保留。")
        for original in originals:
            original.unlink()
        return ToolResult(True, "论文已归档。", {
            "title": pdf.stem, "pdf_path": str(targets[0]), "note_path": str(targets[1]), "category": category,
        })

    @staticmethod
    def _categories(library: Path, pending: Path) -> list[str]:
        if not library.is_dir():
            return []
        return sorted(
            path.name for path in library.iterdir()
            if path != pending and path.is_dir() and not path.name.startswith(".") and not path.is_symlink()
        )

    def _create_categories(self, library: Path, pending: Path, names: list[str]) -> ToolResult:
        if not 1 <= len(names) <= 30:
            return ToolResult(False, "请提供 1–30 个领域目录名。")
        targets = {}
        for raw in names:
            name = raw.strip()
            if (not name or name.startswith(".") or self._safe_name(name) != name
                    or name.casefold() == pending.name.casefold()):
                return ToolResult(False, "分类必须是单个领域目录名，且不能是待研读目录。")
            targets.setdefault(name.casefold(), library / name)
        existing = {name.casefold(): library / name for name in self._categories(library, pending)}
        paths = [existing.get(key, target) for key, target in targets.items()]
        for path in paths:
            if path.is_symlink() or (path.exists() and not path.is_dir()):
                return ToolResult(False, f"分类 {path.name} 与现有文件冲突。")
        created = []
        for path in paths:
            try:
                path.mkdir(parents=True)
            except FileExistsError:
                if path.is_symlink() or not path.is_dir():
                    raise
            else:
                created.append(path.name)
        return ToolResult(True, "分类目录已就绪。", {
            "created_categories": created,
            "available_categories": self._categories(library, pending),
        })

    @staticmethod
    def _safe_name(name: str) -> str:
        return paper_filename(name)

    @staticmethod
    def _write(path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        file = tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False)
        staged = Path(file.name)
        try:
            with file:
                file.write(text)
            staged.replace(path)
        finally:
            staged.unlink(missing_ok=True)

    @staticmethod
    def _pairs(folder: Path, stem: str) -> tuple[Path, Path]:
        files = (folder / f"{stem}.pdf", folder / f"{stem}.md")
        if any(path.is_symlink() for path in files):
            raise ValueError("论文库文件不能是符号链接。")
        return files

    @staticmethod
    def _find_pending_pdf(folder: Path, title: str) -> Path | None:
        def title_key(value: str) -> str:
            return "".join(char for char in unicodedata.normalize("NFKC", value).casefold() if char.isalnum())

        keys = {title_key(title), title_key(paper_filename(title))} - {""}
        if not keys or not folder.is_dir():
            return None
        candidates = [
            path for path in sorted(folder.iterdir())
            if path.suffix.casefold() == ".pdf" and not path.name.startswith(".")
            and not path.is_symlink() and path.is_file() and title_key(path.stem) in keys
            and PaperDownloader._is_valid_pdf(path)
        ]
        if not candidates:
            return None
        original = next((path for path in candidates if path.stem == title), candidates[0])
        if any(path != original and not filecmp.cmp(original, path, shallow=False) for path in candidates):
            raise ValueError("待研读目录有多份标题相同但内容不同的 PDF，请选择具体文件。")
        return original

    def _apply(
        self, action: str, paper_id: str, title: str, markdown: str, category: str,
        pending: Path, library: Path, state_path: Path, source: Path | None,
    ) -> ToolResult:
        if state_path.is_file():
            state = json.loads(state_path.read_text(encoding="utf-8"))
        elif source is not None and source.parent == pending:
            state = {
                "title": title, "stem": source.stem, "category": "",
                "pdf_relative": source.relative_to(library).as_posix(),
            }
            self._write(state_path, json.dumps(state, ensure_ascii=False))
        elif source is not None:
            stem = self._safe_name(title)
            if not stem:
                return ToolResult(False, "论文标题无法用作文件名。")
            base = stem
            for attempt in range(100):
                pdf, note = self._pairs(pending, stem)
                if not (pdf.exists() or note.exists()) or (pdf.is_file() and filecmp.cmp(source, pdf, shallow=False)):
                    break
                stem = f"{base} ({attempt + 2})"
            else:
                return ToolResult(False, "待研读目录有太多同名文件，未覆盖任何文件。")
            if not SavePaperToLibraryTool._copy_new_file(source, pdf) and not filecmp.cmp(source, pdf, shallow=False):
                return ToolResult(False, "待研读目录有同名 PDF，已保留原文件。")
            state = {"title": title, "stem": stem, "category": ""}
            self._write(state_path, json.dumps(state, ensure_ascii=False))
        else:
            return ToolResult(False, "请先保存论文 PDF 和笔记，再归档。")

        if state["category"]:
            folder = library / state["category"]
            if folder.is_symlink() or (not folder.is_dir() and not (state.get("pdf_relative") or state.get("note_relative"))):
                return ToolResult(False, "原归档目录不可用。")
        else:
            folder = pending
        pdf, note = self._pairs(folder, state["stem"])
        pdf = library / state["pdf_relative"] if state.get("pdf_relative") else pdf
        note = library / state["note_relative"] if state.get("note_relative") else note
        if any(path.is_symlink() or not path.resolve().is_relative_to(library) for path in (pdf, note)):
            return ToolResult(False, "登记的论文路径超出论文库。")
        if not pdf.is_file():
            try:
                candidate = self._find_pending_pdf(folder, state["title"])
            except ValueError as exc:
                return ToolResult(False, str(exc))
            if candidate:
                pdf = candidate
                state["pdf_relative"] = pdf.relative_to(library).as_posix()
                self._write(state_path, json.dumps(state, ensure_ascii=False))
            if not pdf.is_file():
                return ToolResult(False, "已登记的论文 PDF 不在原位置，未修改笔记或归档文件。")

        if action == "note":
            history = note.read_text(encoding="utf-8") if note.is_file() else (
                f"# {state['title']}\n\n- arXiv：[{paper_id}](https://arxiv.org/abs/{paper_id})\n"
            )
            marker = f"<!-- discussion:{hashlib.sha256(markdown.encode()).hexdigest()} -->"
            if marker not in history:
                timestamp = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M %z")
                self._write(note, f"{history.rstrip()}\n\n## 讨论记录 · {timestamp}\n\n{markdown}\n\n{marker}\n")
        elif action == "archive":
            if state["category"] and state["category"] != category:
                return ToolResult(False, f"这篇论文已归档到 {state['category']}。")
            destination = library / category
            if destination.is_symlink() or (destination.exists() and not destination.is_dir()):
                return ToolResult(False, "分类目录不可用。")
            if not note.is_file():
                return ToolResult(False, "缺少 Markdown 笔记，请先记录讨论内容。")
            if not state["category"]:
                archive_stem = self._safe_name(state["stem"])
                targets = self._pairs(destination, archive_stem)
                for original, target in zip((pdf, note), targets, strict=True):
                    if target.exists() and not (target.is_file() and filecmp.cmp(original, target, shallow=False)):
                        return ToolResult(False, "归档目录里有不同内容的同名文件，原件已保留。")
                for original, target in zip((pdf, note), targets, strict=True):
                    SavePaperToLibraryTool._copy_new_file(original, target)
                    if not filecmp.cmp(original, target, shallow=False):
                        return ToolResult(False, "归档副本校验失败，原件已保留。")
                source_files = (pdf, note)
                state["category"] = category
                state["stem"] = archive_stem
                state.pop("pdf_relative", None)
                state.pop("note_relative", None)
                self._write(state_path, json.dumps(state, ensure_ascii=False))
                pdf, note = targets
            else:
                source_files = self._pairs(pending, state["stem"])
            for original, target in zip(source_files, (pdf, note), strict=True):
                if original == target:
                    continue
                if original.is_file() and filecmp.cmp(original, target, shallow=False):
                    original.unlink()
                elif original.exists():
                    return ToolResult(False, "归档位置已有两份文件，但待研读原件发生改动，已保留原件。")

        return ToolResult(True, "论文文件已处理。", {
            "paper_id": paper_id, "title": state["title"], "pdf_path": str(pdf),
            "library_path": pdf.relative_to(library).as_posix(),
            "note_path": str(note) if note.is_file() else "",
            "category": state["category"], "available_categories": self._categories(library, pending),
        })
