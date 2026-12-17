"""Built-in tools for HF paper fetching, digest saving, PDF download/parsing, and Playwright search."""

from __future__ import annotations

import asyncio
import json
import re
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import quote

from papers_studio.config.manager import ConfigManager
from papers_studio.domain.models import DigestRecord, PaperRecord
from papers_studio.knowledge.downloader import PaperDownloader, copy_new_file, ensure_note, find_pending_pdf
from papers_studio.knowledge.paper_cache import index_legacy_parse, pdf_digest
from papers_studio.knowledge.paper_titles import clean_title, paper_filename, pdf_title
from papers_studio.knowledge.pdf_parser import PaddlePDFParser
from papers_studio.knowledge.web_search import PlaywrightWebSearcher
from papers_studio.pipeline.validator import validate_digest
from papers_studio.skills.registry import SkillRegistry
from papers_studio.sources.hf_daily import HuggingFaceDailySource, shanghai_today
from papers_studio.storage.store import StudioStore
from papers_studio.tools.base import Tool, ToolResult


class FetchHFDailyPapersTool(Tool):
    name = "fetch_hf_daily_papers"
    description = (
        "Fetch Hugging Face Daily Papers for a date (defaults to Asia/Shanghai today) sorted by upvotes. "
        "Also checks if a digest for that date was already saved so incremental supplements (补漏) can be detected."
    )

    def __init__(self, source: HuggingFaceDailySource, store: StudioStore) -> None:
        self.source = source
        self.store = store

    def parameters_schema(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "date": {
                    "type": "string",
                    "description": "Optional YYYY-MM-DD date in Asia/Shanghai. Leave empty for today.",
                }
            },
        }

    async def execute(self, date: str = "") -> ToolResult:
        target_date = date.strip() or shanghai_today()
        existing = self.store.get_digest(target_date)
        prev_ok = self.store.get_latest_digest(only_ok=True)
        res = await self.source.fetch_by_date(target_date)
        if not res.ok:
            return ToolResult(
                success=False,
                content=res.error_message,
                data={"date": target_date, "fetch_failed": True},
            )

        known_ids = set(existing.pushed_paper_ids) if (existing and existing.status == "ok") else set()
        new_ids = [p.paper_id for p in res.papers if p.paper_id not in known_ids]
        self.store.upsert_papers(res.papers, digest_date=target_date)

        return ToolResult(
            success=True,
            content=f"Fetched {len(res.papers)} papers for {target_date}.",
            data={
                "date": target_date,
                "total_fetched": len(res.papers),
                "proxy_note": res.proxy_note,
                "already_pushed_today": bool(existing and existing.status == "ok"),
                "new_paper_ids_for_supplement": new_ids,
                "latest_previous_digest": (
                    {"date": prev_ok.digest_date, "total_fetched": prev_ok.total_fetched} if prev_ok else None
                ),
                "papers": [
                    {
                        "paper_id": p.paper_id,
                        "title": p.title,
                        "upvotes": p.upvotes,
                        "hf_url": p.hf_url,
                        "abstract": p.abstract[:1600],
                    }
                    for p in res.papers
                ],
            },
        )


class SaveDailyDigestTool(Tool):
    name = "save_daily_digest"
    description = (
        "Validate and persist the final daily digest markdown (or empty/supplement status) for a date. "
        "Call this before sending the final daily digest so self-check (验收自检) runs automatically."
    )

    def __init__(self, store: StudioStore) -> None:
        self.store = store

    def parameters_schema(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "date": {"type": "string", "description": "YYYY-MM-DD date."},
                "digest_markdown": {"type": "string", "description": "The full Chinese digest markdown."},
                "selected_paper_ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Ordered list of selected paper_id strings.",
                },
                "status": {
                    "type": "string",
                    "enum": ["ok", "empty", "failed"],
                    "description": "Digest status.",
                },
                "is_supplement": {
                    "type": "boolean",
                    "description": "True if this is an incremental 补漏 update.",
                },
            },
            "required": ["date", "digest_markdown", "selected_paper_ids"],
        }

    async def execute(
        self,
        date: str,
        digest_markdown: str,
        selected_paper_ids: list[str],
        status: str = "ok",
        is_supplement: bool = False,
    ) -> ToolResult:
        fetched = self.store.list_papers(digest_date=date, limit=200)
        by_id = {p.paper_id: p for p in fetched}
        selected = [by_id[pid] for pid in selected_paper_ids if pid in by_id]

        if status == "ok" and not is_supplement and fetched:
            validation = validate_digest(
                digest_markdown,
                expected_date=date,
                fetched_papers=fetched,
                selected_papers=selected,
            )
            if not validation.ok:
                return ToolResult(
                    success=False,
                    content="验收自检未通过，请修正后再保存。",
                    data={"validation_errors": validation.errors},
                )

        existing = self.store.get_digest(date)
        if status == "failed" and existing and existing.status in {"ok", "empty"}:
            return ToolResult(False, "本次抓取失败，已保留之前成功保存的摘要。")
        pushed_ids = list(selected_paper_ids)
        if is_supplement and existing:
            pushed_ids = list(dict.fromkeys([*existing.pushed_paper_ids, *selected_paper_ids]))

        record = DigestRecord(
            digest_date=date,
            total_fetched=0 if status == "empty" else len(fetched),
            selected_count=len(pushed_ids),
            digest_markdown=digest_markdown,
            pushed_paper_ids=pushed_ids,
            status=status,  # type: ignore[arg-type]
        )
        self.store.save_digest(record)
        return ToolResult(success=True, content=f"Digest for {date} validated and saved.")


class DownloadPaperPDFTool(Tool):
    name = "download_paper_pdf"
    description = "Download or reuse a title-named PDF and matching Markdown in remain_read. No parsing. For download-only requests stop here."

    def __init__(self, config_manager: ConfigManager, store: StudioStore, downloader: PaperDownloader) -> None:
        self.config_manager = config_manager
        self.store = store
        self.downloader = downloader
        self._lock = asyncio.Lock()

    def parameters_schema(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "paper_id": {"type": "string", "description": "Paper ID (e.g. 2501.12345)."},
                "pdf_url": {"type": "string", "description": "Optional explicit PDF URL."},
                "title": {"type": "string", "description": "Verified paper title, if known."},
            },
            "required": ["paper_id"],
        }

    async def execute(
        self, paper_id: str, pdf_url: str = "", *, title: str = ""
    ) -> ToolResult:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", paper_id):
            return ToolResult(False, "Invalid paper ID.")
        configured = self.config_manager.config.reader_preferences.download_directory
        if not configured:
            return ToolResult(False, "请先在设置中配置论文库根目录。")
        pending = Path(configured).expanduser().resolve() / "remain_read"
        if pending.is_symlink() or pending.parent == pending.parent.parent:
            return ToolResult(False, "论文库或待研读目录无效。")
        async with self._lock:
            try:
                pending.mkdir(parents=True, exist_ok=True)
                return await self._download(paper_id, pdf_url, title, pending)
            except (OSError, ValueError) as exc:
                return ToolResult(False, f"保存论文失败：{exc}")

    async def _download(self, paper_id: str, pdf_url: str, title: str, pending: Path) -> ToolResult:
        paper = self.store.get_paper(paper_id)
        url = pdf_url.strip() or (paper.pdf_url if paper else "") or f"https://arxiv.org/pdf/{paper_id}.pdf"
        title = (clean_title(paper.title, paper_id) if paper else "") or clean_title(title, paper_id)
        if not title and any(p.suffix.lower() == ".pdf" for p in pending.iterdir()):
            title = await self.downloader.lookup_arxiv_title(paper_id)
        pdf = await asyncio.to_thread(find_pending_pdf, pending, title)
        existing = pdf is not None
        if pdf is None:
            # Read legacy cache files only. Never create a cache directory during download.
            legacy = self.config_manager.data_dir / "papers" / paper_id
            candidates = [legacy / f"{paper_id}.pdf"]
            if paper and paper.local_pdf_path:
                candidates.insert(0, Path(paper.local_pdf_path))
            source = next((p for p in candidates if p.parent == legacy and not legacy.is_symlink()
                           and not legacy.parent.is_symlink() and not p.is_symlink()
                           and p.suffix.lower() == ".pdf" and self.downloader._is_valid_pdf(p)), None)
            with tempfile.TemporaryDirectory(dir=pending, prefix=".download-") as staging:
                if source is None:
                    source = await self.downloader.download(url, Path(staging) / "paper.pdf")
                if not title:
                    title = await asyncio.to_thread(pdf_title, source, paper_id)
                if not title:
                    title = await self.downloader.lookup_arxiv_title(paper_id)
                stem = paper_filename(title)
                if not stem:
                    return ToolResult(False, "无法核实论文标题，请提供标题后再下载。")
                pdf = await asyncio.to_thread(find_pending_pdf, pending, title)
                existing = pdf is not None
                if pdf is None:
                    pdf = pending / f"{stem}.pdf"
                    note = pdf.with_suffix(".md")
                    if note.is_symlink() or (note.exists() and not note.is_file()):
                        return ToolResult(False, "同名笔记路径不可用，未覆盖。")
                    if not await asyncio.to_thread(copy_new_file, source, pdf):
                        return ToolResult(False, "同名 PDF 已存在，未覆盖。")
        note = pdf.with_suffix(".md")
        ensure_note(note, title, paper_id)
        if paper is None:
            paper = PaperRecord(paper_id=paper_id, title=title, hf_url=f"https://huggingface.co/papers/{paper_id}")
        paper.title, paper.local_pdf_path, paper.pdf_url = title, str(pdf), url
        self.store.upsert_papers([paper])
        return ToolResult(True, "待研读 PDF 和同名 Markdown 已就绪。", {
            "paper_id": paper_id, "title": title, "local_pdf_path": str(pdf), "pdf_path": str(pdf),
            "saved_path": str(pdf), "library_path": pdf.relative_to(pending.parent).as_posix(),
            "note_path": str(note), "already_exists": existing,
        })


class ParsePaperPDFTool(Tool):
    name = "parse_paper_pdf"
    description = "Parse a paper PDF into Markdown, document.json, page images, and figure/table assets. Reuse fresh results. Accept paper_id or a library_path."

    def __init__(self, config_manager: ConfigManager, store: StudioStore, parser: PaddlePDFParser) -> None:
        self.config_manager = config_manager
        self.store = store
        self.parser = parser
        self.lock = asyncio.Lock()

    def parameters_schema(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "paper_id": {"type": "string"},
                "library_path": {"type": "string", "description": "PDF path relative to the configured paper library."},
            },
            "required": [],
        }

    def _paths(self, paper_id: str, library_path: str) -> tuple[Path, Path, str, str]:
        if bool(paper_id) == bool(library_path):
            raise ValueError("请提供论文 ID 或论文库中的 PDF 路径。")
        if library_path:
            configured = self.config_manager.config.reader_preferences.download_directory
            if not configured:
                raise ValueError("请先设置论文库目录。")
            root = Path(configured).expanduser().resolve()
            if root == root.parent:
                raise ValueError("论文库目录无效。")
            relative = Path(library_path)
            if relative.is_absolute() or not relative.parts or any(part in {"..", "."} or part.startswith(".") for part in relative.parts):
                raise ValueError("请使用论文库内的相对路径。")
            pdf_path = root
            for part in relative.parts:
                pdf_path /= part
                if pdf_path.is_symlink():
                    raise ValueError("论文库工具不跟随符号链接。")
            if pdf_path.suffix.lower() != ".pdf" or not pdf_path.is_file():
                raise ValueError("论文库中找不到该 PDF。")
            digest = pdf_digest(pdf_path)
            papers = (self.config_manager.data_dir / "papers").resolve()
            cache_key = "library-" + digest
            if not (papers / cache_key).exists():
                cache_key = (self.store.legacy_parse_key(digest)
                             or index_legacy_parse(papers, pdf_path, self.store) or cache_key)
        else:
            paper = self.store.get_paper(paper_id)
            if not paper or not paper.local_pdf_path:
                raise ValueError("论文 PDF 尚未下载。请先调用 download_paper_pdf。")
            pdf_path = Path(paper.local_pdf_path)
            cache_root = (self.config_manager.data_dir / "papers").resolve()
            configured = self.config_manager.config.reader_preferences.download_directory
            if configured:
                library = Path(configured).expanduser().resolve()
                if pdf_path.is_relative_to(library):
                    return self._paths("", pdf_path.relative_to(library).as_posix())
            if not pdf_path.resolve().is_relative_to(cache_root) or not pdf_path.is_file():
                raise ValueError("已登记的 PDF 缓存不可用。")
            cache_key = paper_id
        root = (self.config_manager.data_dir / "papers").resolve()
        output = root / cache_key / "parsed"
        if not cache_key or Path(cache_key).name != cache_key or cache_key.startswith(".") or output.resolve() != output:
            raise ValueError("无效的论文缓存路径。")
        return pdf_path, output, cache_key, library_path

    @staticmethod
    def _valid_page(root, page):
        if not isinstance(page, dict) or not isinstance(page.get("text"), str) or page.get("text_source") not in ("paddleocr", "pymupdf"):
            return False
        if not all(isinstance(page.get(k), list) for k in ("layout_items", "table_data", "figures", "tables")):
            return False
        return all(isinstance(name, str) and (root / name).resolve().is_relative_to(root)
                   and (root / name).is_file()
                   for name in [page.get("page_image"), *page["figures"], *page["tables"]])

    async def execute(self, paper_id: str = "", library_path: str = "") -> ToolResult:
        async with self.lock:
            try:
                result = await asyncio.to_thread(self._parse, paper_id, library_path)
            except (OSError, ValueError) as exc:
                return ToolResult(False, f"PDF 解析失败：{exc}")
            if result.success and paper_id and not result.data["cached"]:
                paper = self.store.get_paper(paper_id)
                if paper:
                    paper.parsed_md_path = result.data["markdown_path"]
                    paper.parsed_ir_path = result.data["ir_path"]
                    paper.assets_dir = result.data["assets_dir"]
                    self.store.upsert_papers([paper])
            return result

    def _parse(self, paper_id: str, library_path: str) -> ToolResult:
        pdf_path, out_dir, cache_key, library_path = self._paths(paper_id, library_path)
        config = self.config_manager.config.parser.resolved_model_dirs()
        stat = pdf_path.stat()
        fingerprint = {
            "version": 3, "source": str(pdf_path),
            "size": stat.st_size,
            "mtime_ns": stat.st_mtime_ns,
            "parser_config": config.model_dump(mode="json"),
        }
        if library_path:
            fingerprint = {"version": 4, "sha256": pdf_digest(pdf_path),
                           "parser_config": fingerprint["parser_config"]}
        ir_path = out_dir / "document.json"
        md_path = out_dir / f"{pdf_path.stem}.md"
        document = None
        cached = False
        if ir_path.is_symlink() or md_path.is_symlink():
            return ToolResult(False, "解析缓存文件不能是符号链接。")
        if ir_path.is_file():
            try:
                document = json.loads(ir_path.read_text(encoding="utf-8"))
                if isinstance(document, dict) and isinstance(document.get("source"), str):
                    md_path = out_dir / f"{Path(document['source']).stem}.md"
                if library_path and isinstance(document, dict) and isinstance(document.get("fingerprint"), dict):
                    old = document["fingerprint"]
                    if (old.get("version") == 3 and old.get("parser_config") == fingerprint["parser_config"]
                            and self.store.legacy_parse_key(fingerprint["sha256"]) == cache_key):
                        document["fingerprint"] = fingerprint
                if (not md_path.is_file() or md_path.is_symlink() or not isinstance(document, dict) or document.get("fingerprint") != fingerprint
                        or not isinstance(document.get("pages"), list) or not document["pages"]
                        or not all(self._valid_page(out_dir, page) for page in document["pages"])):
                    document = None
                else:
                    cached = True
            except (OSError, ValueError):
                document = None
        if document is None:
            try:
                parser = self.parser if self.parser.config == config else PaddlePDFParser(config)
                parsed = parser.parse(pdf_path, out_dir)
                current = pdf_path.stat()
                if (current.st_mtime_ns, current.st_size, current.st_ino, current.st_ctime_ns) != (
                    stat.st_mtime_ns, stat.st_size, stat.st_ino, stat.st_ctime_ns
                ):
                    return ToolResult(False, "解析期间 PDF 已更改，请重试。")
            except Exception as exc:
                return ToolResult(False, f"PDF 解析失败：{exc}")
            document = json.loads(ir_path.read_text(encoding="utf-8"))
            document["fingerprint"] = fingerprint
            ir_path.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
            md_path = parsed.markdown_path
        pages = document["pages"]
        def urls(key):
            return [f"/api/v1/papers/{quote(cache_key, safe='')}/{quote(rel)}"
                    for page in pages for rel in page[key]]

        lines = md_path.read_text(encoding="utf-8").splitlines()
        return ToolResult(True, "PDF 解析完成，请核对 engine_used 和 warnings。", {
            "pdf_path": str(pdf_path), "assets_dir": str(out_dir / "assets"), "figure_urls": urls("figures"),
            "table_urls": urls("tables"), "total_lines": len(lines),
            "preview": "\n".join(lines[:140])[:3000],
            "paper_id": paper_id, "library_path": library_path,
            "markdown_path": str(md_path), "ir_path": str(ir_path),
            "page_count": len(pages), "engine_used": document.get("engine", "unknown"),
            "text_sources": {source: sum(page["text_source"] == source for page in pages)
                             for source in ("paddleocr", "pymupdf")},
            "figures": sum(len(page.get("figures", [])) for page in pages),
            "tables": sum(len(page.get("tables", [])) for page in pages),
            "cached": cached, "warnings": document.get("warnings", [])[:10],
        })


class ReadLocalFileTool(Tool):
    name = "read_local_file"
    description = "Read a parsed paper Markdown file by line offset and limit."

    def __init__(self, config_manager: ConfigManager) -> None:
        self.config_manager = config_manager

    def parameters_schema(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "file_path": {"type": "string", "description": "Absolute path to the file."},
                "offset": {"type": "integer", "description": "Zero-based start line.", "default": 0},
                "limit": {"type": "integer", "description": "Max lines to read.", "default": 200},
            },
            "required": ["file_path"],
        }

    async def execute(self, file_path: str, offset: int = 0, limit: int = 200) -> ToolResult:
        path = Path(file_path).expanduser().resolve()
        root = (self.config_manager.data_dir / "papers").resolve()
        if not path.is_relative_to(root) or path.suffix != ".md":
            return ToolResult(False, "Only parsed paper Markdown in the paper cache is available.")
        if not path.is_file():
            return ToolResult(success=False, content=f"File not found: {path}")
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        start = max(0, offset)
        selected = lines[start : start + max(1, min(limit, 400))]
        return ToolResult(
            success=True,
            content=f"[lines {start}:{start + len(selected)} of {len(lines)}]\n" + "\n".join(selected),
        )


class PlaywrightSearchTool(Tool):
    name = "playwright_web_search"
    description = "Search with DeepSeek Search API, with Playwright as fallback. Read search_attempts for each provider status."

    def __init__(self, searcher: PlaywrightWebSearcher) -> None:
        self.searcher = searcher

    def parameters_schema(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query string."},
                "max_results": {"type": "integer", "description": "Maximum number of results. Omit to use the user setting."},
            },
            "required": ["query"],
        }

    async def execute(self, query: str, max_results: int | None = None) -> ToolResult:
        hits, attempts = await self.searcher.search_with_details(query, max_results=max_results)
        statuses = ", ".join(f"{engine}: {status}" for engine, status in attempts.items())
        summary = f"找到 {len(hits)} 条结果。" if hits else "本次未取得可用结果。"
        return ToolResult(
            success=bool(hits) or "empty" in attempts.values(),
            content=f"{summary} {statuses}",
            data={"search_attempts": attempts, "results": [h.model_dump(exclude={"extracted_markdown"}) for h in hits]},
        )


class PlaywrightFetchPageTool(Tool):
    name = "playwright_fetch_page"
    description = "Fetch and extract readable text from one or more web URLs using Playwright Chromium."

    def __init__(self, searcher: PlaywrightWebSearcher) -> None:
        self.searcher = searcher

    def parameters_schema(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "urls": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "List of URLs to fetch.",
                }
            },
            "required": ["urls"],
        }

    async def execute(self, urls: list[str]) -> ToolResult:
        pages = await self.searcher.fetch_pages(urls[:4], max_chars=5000)
        return ToolResult(success=True, content=f"Fetched {len(pages)} pages.", data={"pages": pages})


class QueryPaperStoreTool(Tool):
    name = "query_paper_store"
    description = "Search stored papers by ID/title/keyword or list papers from a specific date."

    def __init__(self, store: StudioStore) -> None:
        self.store = store

    def parameters_schema(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Paper ID or title/abstract keyword."},
                "digest_date": {"type": "string", "description": "Optional YYYY-MM-DD date filter."},
                "limit": {"type": "integer", "default": 10},
            },
        }

    async def execute(self, query: str = "", digest_date: str = "", limit: int = 10) -> ToolResult:
        if query.strip():
            papers = self.store.find_papers(query.strip(), limit=limit)
        else:
            papers = self.store.list_papers(digest_date=digest_date.strip(), limit=limit)
        return ToolResult(
            success=True,
            content=f"Found {len(papers)} stored papers.",
            data={"papers": [p.model_dump() for p in papers]},
        )


class LoadSkillTool(Tool):
    name = "load_skill"
    description = "Load detailed instructions for a built-in skill (e.g. daily-hf-digest, deep-paper-discussion)."

    def __init__(self, skill_registry: SkillRegistry) -> None:
        self.skill_registry = skill_registry

    def parameters_schema(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Skill name."},
            },
            "required": ["name"],
        }

    async def execute(self, name: str) -> ToolResult:
        skill = self.skill_registry.get(name)
        if skill is None:
            return ToolResult(
                success=False,
                content=f"Unknown skill '{name}'. Available: {', '.join(self.skill_registry.list_names())}",
            )
        return ToolResult(success=True, content=skill.instructions)
