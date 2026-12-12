"""User-initiated file management inside the configured paper library."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import threading
from pathlib import Path
from typing import Literal

import fitz

from papers_studio.config.manager import ConfigManager
from papers_studio.tools.discussion_files import PaperDiscussionFilesTool
from papers_studio.tools.library_files import LibraryFileTool


_PDF_PREVIEW_LOCK = threading.Lock()


class DesktopLibrary:
    def __init__(self, config: ConfigManager) -> None:
        self.config = config

    def root(self) -> Path | None:
        configured = self.config.config.reader_preferences.download_directory
        if not configured:
            return None
        root = Path(configured).expanduser().resolve()
        if root == root.parent:
            raise ValueError("论文库不能设为文件系统根目录。")
        return root

    def entries(self, relative: str, all_folders: bool = False) -> dict:
        root = self.root()
        if root is None:
            return {"root": "", "entries": []}
        if all_folders:
            folders = []
            for base, children, _ in os.walk(root):
                children[:] = sorted(name for name in children if not (Path(base) / name).is_symlink())
                folders.extend((Path(base) / name).relative_to(root).as_posix() for name in children)
            return {"root": str(root), "folders": folders}
        folder = LibraryFileTool._path(root, relative, allow_hidden=True) if relative else root
        if not folder.exists() and not relative:
            return {"root": str(root), "entries": []}
        paths = []
        for path in folder.iterdir():
            kind = "link" if path.is_symlink() else "folder" if path.is_dir() else "file"
            paths.append({"path": path.relative_to(root).as_posix(), "name": path.name, "kind": kind})
        paths.sort(key=lambda entry: (entry["kind"] != "folder", entry["name"].casefold()))
        return {"root": str(root), "entries": paths}

    def _document_path(self, relative: str) -> Path:
        root = self.root()
        if root is None:
            raise ValueError("请先设置论文库根目录。")
        path = LibraryFileTool._path(root, relative, allow_hidden=True)
        if not path.is_file() or path.suffix.lower() not in {".pdf", ".md", ".markdown"}:
            raise ValueError("请选择论文库里的 PDF 或 Markdown 文件。")
        return path

    def document(self, relative: str) -> dict:
        path = self._document_path(relative)
        if path.suffix.lower() == ".pdf":
            with _PDF_PREVIEW_LOCK, fitz.open(path) as pdf:
                if pdf.needs_pass or not len(pdf):
                    raise ValueError("PDF 已加密或没有可预览的页面。")
                sizes = [[page.rect.width, page.rect.height] for page in pdf]
                return {"kind": "pdf", "pages": len(pdf), "page_sizes": sizes}
        data = path.read_bytes()
        return {"kind": "markdown", "content": data.decode("utf-8-sig"), "revision": hashlib.sha256(data).hexdigest()}

    def pdf_page(self, relative: str, number: int) -> bytes:
        path = self._document_path(relative)
        if path.suffix.lower() != ".pdf":
            raise ValueError("请选择一个 PDF。")
        with _PDF_PREVIEW_LOCK, fitz.open(path) as pdf:
            if pdf.needs_pass or not 1 <= number <= len(pdf):
                raise ValueError("当前页不可预览。")
            page = pdf[number - 1]
            scale = min(2.5, 1800 / max(page.rect.width, page.rect.height))
            return page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False).tobytes("png")

    def save_document(self, relative: str, content: str, revision: str) -> str:
        path = self._document_path(relative)
        if path.suffix.lower() == ".pdf":
            raise ValueError("这里仅能保存 Markdown。")
        if hashlib.sha256(path.read_bytes()).hexdigest() != revision:
            raise FileExistsError("文件已被修改。请复制未保存的内容，重新打开文件后再合并。")
        PaperDiscussionFilesTool._write(path, content)
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def change(
        self, action: Literal["file", "folder", "move", "trash"], path: str, destination: str
    ) -> None:
        root = self.root()
        if root is None:
            raise ValueError("请先在设置中选择论文库根目录。")
        target = LibraryFileTool._path(root, path, allow_hidden=True)
        if action == "folder":
            target.mkdir(parents=True)
        elif action == "file":
            if target.parent == root:
                root.mkdir(parents=True, exist_ok=True)
            target.touch(exist_ok=False)
        elif action == "trash":
            self._trash(target)
        elif action == "move":
            folder = LibraryFileTool._path(root, destination, allow_hidden=True) if destination else root
            new_path = folder / target.name
            if not folder.is_dir() or folder.is_relative_to(target):
                raise ValueError("目标必须是已有文件夹，且不能在所移动的文件夹内部。")
            if new_path == target:
                return
            if new_path.exists() or new_path.is_symlink():
                raise ValueError("目标已有同名项。")
            updates = self._track_move(root, target, new_path)
            target.rename(new_path)
            try:
                for manifest, _, state in updates:
                    PaperDiscussionFilesTool._write(manifest, json.dumps(state, ensure_ascii=False))
            except OSError:
                new_path.rename(target)
                for manifest, old, _ in updates:
                    PaperDiscussionFilesTool._write(manifest, old)
                raise

    def _track_move(self, root: Path, old_path: Path, new_path: Path) -> list[tuple[Path, str, dict]]:
        pending = root / "remain_read"
        key = hashlib.sha256(str(pending).encode()).hexdigest()[:20]
        states = self.config.data_dir / "discussion_files" / key
        updates = []
        for manifest in states.glob("*.json"):
            old = manifest.read_text(encoding="utf-8")
            state = json.loads(old)
            folder = root / state["category"] if state["category"] else pending
            paths = {}
            changed = False
            for kind, extension in (("pdf", "pdf"), ("note", "md")):
                field = f"{kind}_relative"
                position = root / state[field] if state.get(field) else folder / f"{state['stem']}.{extension}"
                if position.is_relative_to(old_path):
                    position = new_path / position.relative_to(old_path)
                    changed = True
                paths[field] = position
            if not changed:
                continue
            parent = paths["pdf_relative"].parent
            if parent == paths["note_relative"].parent:
                state["category"] = "" if parent in (pending, root) else parent.relative_to(root).as_posix()
            else:
                state["category"] = ""
            state.update({name: value.relative_to(root).as_posix() for name, value in paths.items()})
            updates.append((manifest, old, state))
        return updates

    @staticmethod
    def _trash(path: Path) -> None:
        if sys.platform == "darwin":
            from Foundation import NSFileManager, NSURL

            ok, _, error = NSFileManager.defaultManager().trashItemAtURL_resultingItemURL_error_(
                NSURL.fileURLWithPath_(str(path)), None, None
            )
            if not ok:
                raise OSError(str(error.localizedDescription()) if error else "无法移到废纸篓。")
        else:
            from send2trash import send2trash

            send2trash(str(path))
