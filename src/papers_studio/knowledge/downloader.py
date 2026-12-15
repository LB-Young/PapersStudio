"""Paper PDF downloader with %PDF validation and atomic cache writes."""

from __future__ import annotations

import filecmp
import os
import shutil
import unicodedata
import tempfile
from pathlib import Path
from typing import Any

import httpx

from papers_studio.config.schema import NetworkConfig
from papers_studio.knowledge.paper_titles import ARXIV_ID, ArxivTitle, clean_title, paper_filename


class PaperDownloadError(RuntimeError):
    """Raised when downloading or validating a paper PDF fails."""


class PaperDownloader:
    """Download paper PDFs with proxy support and %PDF header verification."""

    def __init__(self, network_config: NetworkConfig, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.network_config = network_config
        self._transport = transport

    def _effective_proxy(self) -> str | None:
        env_proxy = os.environ.get("HF_PROXY") or os.environ.get("https_proxy") or os.environ.get("http_proxy")
        proxy = (env_proxy or self.network_config.proxy_url or "").strip()
        return proxy or None

    async def download(self, url: str, dest_path: Path, *, overwrite: bool = False) -> Path:
        dest_path = Path(dest_path)
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        if dest_path.exists() and not overwrite and self._is_valid_pdf(dest_path):
            return dest_path

        kwargs: dict[str, Any] = {
            "timeout": max(self.network_config.request_timeout, 120.0),
            "follow_redirects": True,
            "headers": {"User-Agent": "Mozilla/5.0 PapersStudio/0.1"},
        }
        proxy = self._effective_proxy()
        if self._transport is not None:
            kwargs["transport"] = self._transport
        elif proxy:
            kwargs["proxy"] = proxy

        file = tempfile.NamedTemporaryFile(dir=dest_path.parent, suffix=".part", delete=False)
        part_path = Path(file.name)
        try:
            with file:
                async with httpx.AsyncClient(**kwargs) as client:
                    async with client.stream("GET", url) as resp:
                        resp.raise_for_status()
                        async for chunk in resp.aiter_bytes(chunk_size=65536):
                            file.write(chunk)
            if not self._is_valid_pdf(part_path):
                raise PaperDownloadError(f"Downloaded file from {url} is not a valid PDF.")
            part_path.replace(dest_path)
        except httpx.HTTPError as exc:
            raise PaperDownloadError(f"Failed to download PDF from {url}: {exc}") from exc
        finally:
            part_path.unlink(missing_ok=True)
        return dest_path

    async def lookup_arxiv_title(self, paper_id: str) -> str:
        if not ARXIV_ID.fullmatch(paper_id):
            return ""
        options: dict[str, Any] = {"timeout": min(12, self.network_config.request_timeout), "follow_redirects": True}
        if self._transport is not None:
            options["transport"] = self._transport
        elif proxy := self._effective_proxy():
            options["proxy"] = proxy
        try:
            async with httpx.AsyncClient(**options) as client:
                response = await client.get(f"https://arxiv.org/abs/{paper_id}")
                response.raise_for_status()
        except httpx.HTTPError:
            return ""
        parser = ArxivTitle()
        parser.feed(response.text)
        return clean_title(parser.title, paper_id)

    @staticmethod
    def _is_valid_pdf(path: Path) -> bool:
        try:
            with path.open("rb") as f:
                return f.read(5) == b"%PDF-"
        except OSError:
            return False


def find_pending_pdf(folder: Path, title: str) -> Path | None:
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

def copy_new_file(source: Path, target: Path) -> bool:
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


def ensure_note(path: Path, title: str, paper_id: str) -> None:
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError("同名笔记路径不可用，未覆盖。")
    if path.exists():
        return
    header = f"# {title}\n\n"
    if ARXIV_ID.fullmatch(paper_id):
        header += f"- arXiv：[{paper_id}](https://arxiv.org/abs/{paper_id})\n"
    with path.open("x", encoding="utf-8") as note:
        note.write(header + "\n<!-- papers-studio:pending -->\n")
