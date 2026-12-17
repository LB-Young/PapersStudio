"""File operations scoped to the configured paper library."""

from __future__ import annotations

import asyncio
import filecmp
import hashlib
import json
import re
from pathlib import Path
from typing import Any

from papers_studio.config.manager import ConfigManager
from papers_studio.knowledge.downloader import copy_new_file
from papers_studio.tools.base import Tool, ToolResult
from papers_studio.tools.discussion_files import PaperDiscussionFilesTool

_FILE_TOOLS = {
    "list_reading_queue": ("List actual PDFs in remain_read and the status of their matching notes. Use next_offset to continue.", {"offset": "integer"}, []),
    "list_library_files": ("List one directory in the paper library. Omit path for the root. Use next_offset to continue.", {"path": "string", "offset": "integer"}, []),
    "read_library_markdown": ("Read an existing Markdown note. Use next_offset to continue.", {"path": "string", "offset": "integer"}, ["path"]),
    "create_markdown": ("Create a new Markdown file. Existing files are preserved.", {"path": "string", "content": "string"}, ["path"]),
    "write_markdown": ("Append to an existing Markdown file; prepend inserts before existing content. Set replace only if the user explicitly requests it.", {"path": "string", "content": "string", "replace": "boolean", "prepend": "boolean"}, ["path", "content"]),
    "create_folder": ("Create a folder in the paper library. The user must request folder creation.", {"path": "string"}, ["path"]),
    "move_files": ("Move named files into an existing folder. The current user must name the files or paper AND the destination. Handles PDF and Markdown pairs; never overwrites.", {"sources": "array", "destination": "string"}, ["sources", "destination"]),
}


def directory_entries(root: Path, folder: Path, *, include_hidden: bool) -> list[dict[str, str]]:
    entries = []
    for path in folder.iterdir():
        if not include_hidden and (path.name.startswith(".") or path.is_symlink()):
            continue
        kind = "link" if path.is_symlink() else "folder" if path.is_dir() else "file"
        entries.append({"path": path.relative_to(root).as_posix(), "name": path.name, "kind": kind})
    return sorted(entries, key=lambda entry: (entry["kind"] != "folder", entry["name"].casefold(), entry["name"]))


class LibraryFileTool(Tool):
    """Expose one primitive, without requiring a registered paper or discussion."""

    def __init__(self, name: str, config: ConfigManager, lock: asyncio.Lock) -> None:
        self.name = name
        self.description, self.properties, self.required = _FILE_TOOLS[name]
        self.description += " Paths are relative to the configured paper library root."
        self.config = config
        self.lock = lock

    def parameters_schema(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                key: {"type": kind, **({"items": {"type": "string"}} if kind == "array" else {})}
                for key, kind in self.properties.items()
            },
            "required": self.required,
        }

    async def execute(
        self, *, path: str = "", content: str = "", replace: bool = False, prepend: bool = False,
        sources: list[str] | None = None, destination: str = "", instruction: str = "", offset: int = 0,
    ) -> ToolResult:
        configured = self.config.config.reader_preferences.download_directory
        if not configured:
            return ToolResult(False, "请先设置论文下载目录。")
        pending = Path(configured).expanduser().resolve() / "remain_read"
        if pending.is_symlink() or pending.parent == pending.parent.parent:
            return ToolResult(False, "论文下载目录不能是文件系统根目录。")
        async with self.lock:
            return await asyncio.to_thread(
                self._execute, pending, path, content, replace, prepend, sources or [], destination, instruction, offset,
            )

    @staticmethod
    def _path(root: Path, raw: str, *, allow_hidden: bool = False) -> Path:
        relative = Path(raw)
        if relative.is_absolute() or not relative.parts or any(part == ".." or (not allow_hidden and part.startswith(".")) for part in relative.parts):
            raise ValueError("请使用论文库内的相对路径。")
        target = root
        for part in relative.parts:
            target /= part
            if target.is_symlink():
                raise ValueError("论文库工具不跟随符号链接。")
        return target

    @classmethod
    def discussion_note(cls, root: Path, relative_pdf: str, note_path: str, limit: int) -> dict[str, Any] | None:
        """Resolve a confirmed library PDF's note, including recently appended conclusions."""
        try:
            if root == root.parent:
                return None
            pdf = cls._path(root, relative_pdf)
            if not pdf.is_file() or pdf.suffix.lower() != ".pdf":
                return None
            if note_path:
                note = cls._path(root, Path(note_path).relative_to(root).as_posix())
            else:
                paths = [pdf.with_suffix(ext) for ext in (".md", ".markdown")]
                matches = [path for path in paths if path.is_file() and not path.is_symlink()]
                if len(matches) != 1:
                    return None
                note = matches[0]
            if note.suffix.lower() not in (".md", ".markdown") or not note.is_file():
                return None
            with note.open("r", encoding="utf-8-sig", errors="replace") as handle:
                body = handle.read(limit + 1)
                partial = len(body) > limit
                if partial:
                    # Stream through long notes, retaining only the first and last sections.
                    head = body[:limit // 3]
                    tail = body
                    while chunk := handle.read(16384):
                        tail = (tail + chunk)[-limit:]
                    body = head + "\n[…中间内容省略…]\n" + tail[-(limit - len(head)):]
            if not body.strip():
                return None
            if body.rstrip().endswith("<!-- papers-studio:pending -->"):
                lines = [line for line in body.splitlines() if line.strip()]
                if (lines[0].startswith("# ") and len(lines) <= 3
                        and all(line.startswith("- arXiv：") for line in lines[1:-1])):
                    return None
            return {"path": note.relative_to(root).as_posix(), "excerpt": body, "partial": partial}
        except (ValueError, OSError):
            return None

    def _execute(
        self, pending: Path, path: str, content: str, replace: bool, prepend: bool,
        sources: list[str], destination: str, instruction: str, offset: int,
    ) -> ToolResult:
        root = pending.parent
        if self.name == "move_files":
            return self._move(pending, sources, destination, instruction)

        if self.name in {"list_library_files", "read_library_markdown", "list_reading_queue"}:
            if type(offset) is not int or offset < 0:
                return ToolResult(False, "offset 必须是非负整数。")
            try:
                return self._read(root, path, offset)
            except (OSError, ValueError) as exc:
                return ToolResult(False, f"无法读取论文库：{exc}")

        target = self._path(root, path)
        if self.name == "create_folder":
            if not re.search(r"预置|预建|建好|新建|创建|建立|建.{0,5}(目录|文件夹|分类)|mkdir|create", instruction, re.I):
                return ToolResult(False, "请让用户明确要求创建文件夹。")
            if re.search(r"(不要|不用|别|不必|暂不).{0,6}(创建|新建|预置|建)|do not create", instruction, re.I):
                return ToolResult(False, "本轮没有授权创建文件夹。")
            target.mkdir(parents=True, exist_ok=True)
            return ToolResult(True, "文件夹已就绪。", {"path": str(target)})

        if target.suffix.lower() != ".md" or len(content) > 100000:
            return ToolResult(False, "请提供 .md 文件路径和不超过 100000 字符的正文。")
        if self.name == "create_markdown":
            if not target.parent.is_dir():
                return ToolResult(False, "父目录不存在，请先创建。")
            try:
                with target.open("x", encoding="utf-8") as file:
                    file.write(content)
            except FileExistsError:
                return ToolResult(False, "Markdown 已存在，保留原文件。")
        else:
            if not target.is_file():
                return ToolResult(False, "Markdown 不存在，请先创建。")
            if replace and prepend:
                return ToolResult(False, "请选择插到开头或覆盖全文其中一项。")
            if replace and not re.search(r"覆盖|替换全文|重写全文|overwrite|replace", instruction, re.I):
                return ToolResult(False, "覆盖全文需要用户明确要求。")
            if not replace:
                previous = target.read_text(encoding="utf-8")
                if previous:
                    if prepend:
                        content = f"{content.rstrip()}\n\n{previous}"
                    else:
                        content = f"{previous.rstrip()}\n\n{content}"
            PaperDiscussionFilesTool._write(target, content)
        return ToolResult(True, "Markdown 已保存。", {"path": str(target)})

    def _read(self, root: Path, path: str, offset: int) -> ToolResult:
        if self.name == "list_reading_queue":
            pending = root / "remain_read"
            entries = directory_entries(root, pending, include_hidden=False) if pending.is_dir() else []
            pdfs = [entry["path"] for entry in entries if entry["kind"] == "file" and Path(entry["path"]).suffix.lower() == ".pdf"]
            papers = []
            for relative in pdfs[offset:offset + 100]:
                pdf = root / relative
                note = next(
                    (candidate for suffix in (".md", ".markdown")
                     if (candidate := pdf.with_suffix(suffix)).is_file() and not candidate.is_symlink()),
                    None,
                )
                status = "待研读"
                if note:
                    with note.open(encoding="utf-8-sig", errors="replace") as handle:
                        pending_note = False
                        for line in handle:
                            if "<!-- discussion:" in line:
                                status = "已有讨论记录"
                                break
                            if pending_note and line.strip():
                                pending_note = False
                            if "<!-- papers-studio:pending -->" in line:
                                pending_note = True
                        else:
                            if not pending_note:
                                status = "已有笔记，研读状态未知"
                papers.append({
                    "title": pdf.stem, "path": relative, "status": status,
                    "note_path": note.relative_to(root).as_posix() if note else "",
                })
            return ToolResult(True, f"待研读目录共有 {len(pdfs)} 份 PDF。", {
                "papers": papers, "total": len(pdfs), "next_offset": offset + 100 if offset + 100 < len(pdfs) else None,
            })

        if self.name == "list_library_files":
            folder = self._path(root, path) if path else root
            entries = directory_entries(root, folder, include_hidden=False) if path or root.exists() else []
            end = offset + 100
            return ToolResult(True, "已列出论文库文件。", {
                "path": path, "entries": entries[offset:end], "next_offset": end if end < len(entries) else None,
            })

        target = self._path(root, path)
        if target.suffix.lower() not in {".md", ".markdown"} or not target.is_file():
            return ToolResult(False, "请选择论文库中的 Markdown 文件。")
        limit = 12000
        with target.open(encoding="utf-8-sig") as file:
            remaining = offset
            while remaining:
                skipped = file.read(min(remaining, limit))
                if not skipped:
                    break
                remaining -= len(skipped)
            content = file.read(limit + 1)
        return ToolResult(True, "已读取 Markdown。", {
            "path": path, "content": content[:limit],
            "next_offset": offset + limit if len(content) > limit else None,
        })

    def _move(self, pending: Path, sources: list[str], destination: str, instruction: str) -> ToolResult:
        if not 1 <= len(sources) <= 20 or not re.search(r"移动|移到|移回|搬|放回|归档|move|archive", instruction, re.I):
            return ToolResult(False, "请让用户明确指定要移动的文件和目标文件夹。")
        if re.search(r"不.{0,4}归档|别.{0,4}归档|不要.{0,5}移|先别.{0,5}移|do not move", instruction, re.I):
            return ToolResult(False, "本轮没有授权移动文件。")
        root = pending.parent
        folder = self._path(root, destination)
        folded = instruction.casefold()
        destination_named = folder.name.casefold() in folded or (
            folder == pending and bool(re.search(r"待研读|待阅读", instruction))
        )
        originals = [self._path(root, name) for name in sources]
        targets = [folder / path.name for path in originals]
        states = self._matching_states(pending, originals)
        named_paths = {
            source for source in originals if source.name.casefold() in folded or source.stem.casefold() in folded
        }
        for manifest, state, pair in states:
            title = state["title"]
            aliases = (manifest.stem, title, re.split(r"[:：]", title, maxsplit=1)[0])
            if any(
                len(alias) >= 3 and re.search(rf"(?<![a-z0-9]){re.escape(alias.casefold())}(?![a-z0-9])", folded)
                for alias in aliases
            ):
                named_paths.update(pair)
            if all(file.is_file() for file in pair) and not all(file in originals for file in pair):
                return ToolResult(False, "这篇论文的 PDF 和笔记需要一起移动。")
        if not destination_named or any(source not in named_paths for source in originals):
            return ToolResult(False, "本轮需明确点名待移动文件或论文，以及目标文件夹。")
        if not folder.is_dir() or len(set(targets)) != len(targets):
            return ToolResult(False, "目标文件夹不存在，或本次有同名文件。")

        for source, target in zip(originals, targets, strict=True):
            if not source.is_file():
                return ToolResult(False, f"找不到源文件：{source.name}")
            if target.exists() or target.is_symlink():
                return ToolResult(False, f"目标存在同名文件：{target.name}。所有源文件均保留。")
        created = []
        try:
            for source, target in zip(originals, targets, strict=True):
                if not copy_new_file(source, target):
                    raise FileExistsError(target)
                created.append(target)
                if not filecmp.cmp(source, target, shallow=False):
                    raise OSError(f"复制校验失败：{source.name}")
        except OSError:
            for target in created:
                target.unlink(missing_ok=True)
            raise

        for manifest, state, pair in states:
            if all(source in originals for source in pair):
                state["category"] = "" if folder in (pending, root) else folder.relative_to(root).as_posix()
                if folder == root:
                    state["pdf_relative"] = f"{state['stem']}.pdf"
                    state["note_relative"] = f"{state['stem']}.md"
                else:
                    state.pop("pdf_relative", None)
                    state.pop("note_relative", None)
                PaperDiscussionFilesTool._write(manifest, json.dumps(state, ensure_ascii=False))
        for source in originals:
            source.unlink()
        return ToolResult(True, "文件已移动。", {"paths": [str(target) for target in targets]})

    def _matching_states(self, pending: Path, sources: list[Path]) -> list[tuple[Path, dict[str, Any], tuple[Path, Path]]]:
        key = hashlib.sha256(str(pending).encode()).hexdigest()[:20]
        state_root = self.config.data_dir / "discussion_files" / key
        matches = []
        for manifest in state_root.glob("*.json"):
            state = json.loads(manifest.read_text(encoding="utf-8"))
            folder = pending.parent / state["category"] if state["category"] else pending
            stem = state["stem"]
            pair = (
                pending.parent / state["pdf_relative"] if state.get("pdf_relative") else folder / f"{stem}.pdf",
                pending.parent / state["note_relative"] if state.get("note_relative") else folder / f"{stem}.md",
            )
            if any(path in sources for path in pair):
                matches.append((manifest, state, pair))
        return matches
