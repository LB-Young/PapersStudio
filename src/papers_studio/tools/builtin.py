"""Built-in tools for HF paper fetching, digest saving, PDF download/parsing, and Playwright search."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any

from papers_studio.config.manager import ConfigManager
from papers_studio.domain.models import DigestRecord, PaperRecord
from papers_studio.knowledge.downloader import PaperDownloader
from papers_studio.knowledge.paper_cache import retire_previous_name, title_path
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
    description = "Download a paper PDF by paper_id (e.g. 2501.12345) or explicit pdf_url and validate %PDF header."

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
            },
            "required": ["paper_id"],
        }

    async def execute(
        self, paper_id: str, pdf_url: str = "", *, title: str = "", require_title: bool = False
    ) -> ToolResult:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", paper_id):
            return ToolResult(False, "Invalid paper ID.")
        async with self._lock:
            return await self._download(paper_id, pdf_url, title, require_title)

    async def _download(self, paper_id: str, pdf_url: str, title: str, require_title: bool) -> ToolResult:
        paper = self.store.get_paper(paper_id)
        url = pdf_url.strip() or (paper.pdf_url if paper else "") or f"https://arxiv.org/pdf/{paper_id}.pdf"
        dest = self.config_manager.data_dir / "papers" / paper_id / f"{paper_id}.pdf"
        if dest.parent.is_symlink() or dest.parent.parent.is_symlink() or dest.is_symlink():
            return ToolResult(False, "论文缓存路径不可用。")
        verified_title = clean_title(paper.title, paper_id) if paper else ""
        stored = Path(paper.local_pdf_path) if paper and paper.local_pdf_path else None
        if (
            stored and stored.parent.resolve() == dest.parent.resolve()
            and stored.suffix.lower() == ".pdf" and not stored.is_symlink()
            and self.downloader._is_valid_pdf(stored)
        ):
            dest = stored
        elif not dest.exists() and (stem := paper_filename(verified_title)):
            candidate = dest.with_name(f"{stem}.pdf")
            if not candidate.is_symlink() and (not candidate.exists() or self.downloader._is_valid_pdf(candidate)):
                dest = candidate
        path = await self.downloader.download(url, dest)
        if not verified_title:
            verified_title = await asyncio.to_thread(pdf_title, path, paper_id)
        if not verified_title:
            verified_title = clean_title(title, paper_id)
        if not verified_title and require_title:
            verified_title = await self.downloader.lookup_arxiv_title(paper_id)
        source = path
        if path.name == f"{paper_id}.pdf":
            path = await asyncio.to_thread(title_path, path, verified_title)
        if paper is None:
            paper = PaperRecord(
                paper_id=paper_id,
                title=verified_title or paper_id,
                hf_url=f"https://huggingface.co/papers/{paper_id}",
                pdf_url=url,
                local_pdf_path=str(path),
            )
        else:
            if verified_title:
                paper.title = verified_title
            paper.local_pdf_path = str(path)
            paper.pdf_url = url
        self.store.upsert_papers([paper])
        await asyncio.to_thread(retire_previous_name, source, path)
        if require_title and not verified_title:
            return ToolResult(False, "PDF 已在缓存，但尚未核实论文标题。请提供标题后再存入论文库。")
        return ToolResult(
            success=True,
            content="PDF 已下载到内部缓存。",
            data={"paper_id": paper_id, "title": verified_title, "local_pdf_path": str(path)},
        )


class ParsePaperPDFTool(Tool):
    name = "parse_paper_pdf"
    description = (
        "Parse a downloaded paper PDF using PaddleOCR + PyMuPDF into structured Markdown, "
        "document.json IR, and cropped figures/tables."
    )

    def __init__(self, config_manager: ConfigManager, store: StudioStore, parser: PaddlePDFParser) -> None:
        self.config_manager = config_manager
        self.store = store
        self.parser = parser

    def parameters_schema(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "paper_id": {"type": "string", "description": "Paper ID whose PDF should be parsed."},
            },
            "required": ["paper_id"],
        }

    async def execute(self, paper_id: str) -> ToolResult:
        paper = self.store.get_paper(paper_id)
        pdf_path = (
            Path(paper.local_pdf_path)
            if (paper and paper.local_pdf_path)
            else self.config_manager.data_dir / "papers" / paper_id / f"{paper_id}.pdf"
        )
        if not pdf_path.is_file():
            return ToolResult(
                success=False,
                content=f"PDF not found for {paper_id}. Call download_paper_pdf first.",
            )

        out_dir = self.config_manager.data_dir / "papers" / paper_id / "parsed"
        parsed = await asyncio.to_thread(self.parser.parse, pdf_path, out_dir)
        if paper is not None:
            paper.parsed_md_path = str(parsed.markdown_path)
            paper.parsed_ir_path = str(parsed.ir_path)
            paper.assets_dir = str(parsed.assets_dir)
            self.store.upsert_papers([paper])

        lines = parsed.markdown_text.splitlines()
        assets_root = parsed.assets_dir
        figure_urls = [
            f"/api/v1/papers/{paper_id}/assets/{p.relative_to(assets_root).as_posix()}"
            for p in parsed.figure_paths
        ]
        table_urls = [
            f"/api/v1/papers/{paper_id}/assets/{p.relative_to(assets_root).as_posix()}"
            for p in parsed.table_paths
        ]
        return ToolResult(
            success=True,
            content=(
                f"Parsed {parsed.page_count} pages using {parsed.engine_used}. "
                f"Extracted {len(figure_urls)} figures and {len(table_urls)} tables."
            ),
            data={
                "paper_id": paper_id,
                "markdown_path": str(parsed.markdown_path),
                "ir_path": str(parsed.ir_path),
                "assets_dir": str(parsed.assets_dir),
                "figure_urls": figure_urls,
                "table_urls": table_urls,
                "total_lines": len(lines),
                "preview": "\n".join(lines[:140]),
            },
        )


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
                "max_results": {"type": "integer", "description": "Maximum number of results.", "default": 5},
            },
            "required": ["query"],
        }

    async def execute(self, query: str, max_results: int = 5) -> ToolResult:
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
