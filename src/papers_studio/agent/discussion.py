"""Paper-grounded deep discussion agent using Paddle PDF parsing + Playwright web search."""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from papers_studio.config.manager import ConfigManager
from papers_studio.domain.models import ChatMessage, PaperRecord, WebSearchHit
from papers_studio.knowledge.downloader import PaperDownloader
from papers_studio.knowledge.pdf_parser import PaddlePDFParser
from papers_studio.knowledge.web_search import PlaywrightWebSearcher
from papers_studio.llm.client import LLMClient
from papers_studio.storage.store import StudioStore
from papers_studio.tools.builtin import DownloadPaperPDFTool

ARXIV_URL_OR_ID_RE = re.compile(r"(?:huggingface\.co/papers/|arxiv\.org/(?:abs|pdf)/)?(\d{4}\.\d{4,5}(?:v\d+)?)")

DISCUSSION_SYSTEM_PROMPT = """你是一个专业的 AI 论文深度研读与讨论助手（PapersStudio）。
你的任务是基于当前论文全文（由 PaddleOCR + PyMuPDF 解析）、相关网页博客/论文搜索结果，以及历史对话，与用户进行深入、严谨、有洞察力的中文讨论。

讨论原则：
1. 忠实于论文原文与搜索到的外部资料，明确区分「论文实验事实」「外部博客观点」与「你的推论」。
2. 深入剖析方法动机、核心架构/算法公式、实验对比、消融结论与局限性。
3. 结合搜索到的相关博客或后续工作，做纵向演进与横向对比。
4. 引用外部资料时附上真实 URL。"""


class DiscussionAgent:
    """Orchestrates unified-session paper discussions and FutureWork turns."""

    def __init__(
        self,
        config_manager: ConfigManager,
        store: StudioStore,
        llm: LLMClient,
        downloader: PaperDownloader,
        pdf_parser: PaddlePDFParser,
        web_searcher: PlaywrightWebSearcher,
    ) -> None:
        self.config_manager = config_manager
        self.store = store
        self.llm = llm
        self.download_pdf = DownloadPaperPDFTool(config_manager, store, downloader)
        self.pdf_parser = pdf_parser
        self.web_searcher = web_searcher

    def _resolve_target_paper(self, user_message: str) -> PaperRecord | None:
        m = ARXIV_URL_OR_ID_RE.search(user_message)
        if m:
            pid = m.group(1)
            existing = self.store.get_paper(pid)
            if existing:
                return existing
            return PaperRecord(
                paper_id=pid,
                title=pid,
                hf_url=f"https://huggingface.co/papers/{pid}",
                pdf_url=f"https://arxiv.org/pdf/{pid}.pdf",
            )

        # Match against recently fetched papers by title keywords
        recent = self.store.list_papers(limit=40)
        msg_lower = user_message.lower()
        for p in recent:
            if p.title and len(p.title) >= 6 and p.title.lower() in msg_lower:
                return p
        return None

    async def _prepare_paper_context(
        self,
        paper: PaperRecord,
        *,
        emit_status: Any = None,
    ) -> tuple[PaperRecord, str]:
        papers_root = self.config_manager.data_dir / "papers" / paper.paper_id
        papers_root.mkdir(parents=True, exist_ok=True)

        paper_text = ""
        if paper.parsed_md_path and Path(paper.parsed_md_path).is_file():
            paper_text = Path(paper.parsed_md_path).read_text(encoding="utf-8", errors="replace")
        elif paper.pdf_url:
            pdf_dest = None
            if emit_status:
                await emit_status(f"正在准备论文 PDF：{paper.title} ...")
            try:
                downloaded = await self.download_pdf.execute(paper.paper_id, paper.pdf_url, title=paper.title)
                if downloaded.success:
                    pdf_dest = Path(downloaded.data["local_pdf_path"])
                    paper.local_pdf_path = str(pdf_dest)
                    paper.title = downloaded.data["title"] or paper.title
                elif emit_status:
                    await emit_status(downloaded.content)
            except Exception as exc:
                if emit_status:
                    await emit_status(f"PDF 下载失败，将基于摘要继续：{exc}")

            if pdf_dest and pdf_dest.exists():
                if emit_status:
                    await emit_status(f"正在使用 PaddleOCR + PyMuPDF 解析论文：{paper.paper_id} ...")
                try:
                    parsed = await asyncio.to_thread(self.pdf_parser.parse, pdf_dest, papers_root / "parsed")
                    paper.local_pdf_path = str(pdf_dest)
                    paper.parsed_md_path = str(parsed.markdown_path)
                    paper.parsed_ir_path = str(parsed.ir_path)
                    paper.assets_dir = str(parsed.assets_dir)
                    paper_text = parsed.markdown_text
                except Exception as exc:
                    if emit_status:
                        await emit_status(f"PDF 解析失败，将基于摘要继续：{exc}")

        self.store.upsert_papers([paper])
        return paper, paper_text

    async def _search_related_context(
        self,
        query: str,
        *,
        emit_status: Any = None,
    ) -> list[WebSearchHit]:
        if emit_status:
            await emit_status(f"正在通过 Playwright 搜索相关博客与论文：{query[:60]} ...")
        try:
            hits = await self.web_searcher.search(query)
            top_urls = [h.url for h in hits[:2]]
            if top_urls:
                pages = await self.web_searcher.fetch_pages(top_urls, max_chars=3500)
                for h in hits:
                    if h.url in pages:
                        h.extracted_markdown = pages[h.url]
            return hits
        except Exception as exc:
            if emit_status:
                await emit_status(f"网页搜索跳过（{exc}）")
            return []

    def _build_llm_messages(
        self,
        user_message: str,
        history: list[ChatMessage],
        paper: PaperRecord | None,
        paper_text: str,
        web_hits: list[WebSearchHit],
    ) -> list[dict[str, str]]:
        messages: list[dict[str, str]] = [{"role": "system", "content": DISCUSSION_SYSTEM_PROMPT}]

        # Include bounded recent conversation history from the unified session
        for m in history[-12:]:
            if m.role in {"user", "assistant"}:
                content = m.content if len(m.content) <= 3000 else m.content[:3000] + "\n...[已截断]"
                messages.append({"role": m.role, "content": content})

        context_blocks: list[str] = []
        if paper is not None:
            context_blocks.append(
                f"## 当前讨论论文\n- ID: {paper.paper_id}\n- 标题: {paper.title}\n- 链接: {paper.hf_url}\n- 摘要: {paper.abstract}"
            )
            if paper_text:
                max_paper_chars = 24000
                trimmed = paper_text[:max_paper_chars]
                if len(paper_text) > max_paper_chars:
                    trimmed += "\n...[论文后半部分已截断]"
                context_blocks.append(f"## 论文解析正文\n{trimmed}")

        if web_hits:
            hit_lines = ["## Playwright 搜索到的相关博客与论文"]
            for idx, h in enumerate(web_hits, 1):
                hit_lines.append(f"### {idx}. {h.title}\nURL: {h.url}\n摘要: {h.snippet}")
                if h.extracted_markdown:
                    hit_lines.append(f"正文摘录:\n{h.extracted_markdown[:2500]}")
            context_blocks.append("\n\n".join(hit_lines))

        final_user_content = user_message
        if context_blocks:
            final_user_content = "\n\n---\n\n".join(context_blocks) + f"\n\n---\n\n## 用户问题\n{user_message}"

        messages.append({"role": "user", "content": final_user_content})
        return messages

    async def stream_chat(
        self,
        user_message: str,
        *,
        use_web_search: bool = True,
        model_id: str | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Handle a user message in the unified chat session and yield SSE event dicts."""
        history = self.store.list_messages(limit=30)
        user_msg = self.store.append_message(role="user", content=user_message, kind="chat")
        yield {"event": "user_message", "data": user_msg.model_dump()}

        status_queue: asyncio.Queue[str] = asyncio.Queue()

        async def emit_status(text: str) -> None:
            await status_queue.put(text)

        paper = self._resolve_target_paper(user_message)
        paper_text = ""
        web_hits: list[WebSearchHit] = []

        if paper is not None:
            yield {"event": "status", "data": {"message": f"识别到论文 {paper.paper_id}，准备上下文..."}}
            paper, paper_text = await self._prepare_paper_context(paper, emit_status=emit_status)
            while not status_queue.empty():
                yield {"event": "status", "data": {"message": status_queue.get_nowait()}}

        need_search = use_web_search and (
            paper is not None
            or any(k in user_message.lower() for k in ("搜索", "博客", "相关论文", "对比", "search", "blog"))
        )
        if need_search:
            search_query = f"{paper.title if paper and paper.title != paper.paper_id else user_message} blog OR paper"
            web_hits = await self._search_related_context(search_query, emit_status=emit_status)
            while not status_queue.empty():
                yield {"event": "status", "data": {"message": status_queue.get_nowait()}}

        cfg = self.config_manager.config
        profile = cfg.resolve_model(model_id)
        yield {"event": "status", "data": {"message": f"正在使用 {profile.label} 生成回复..."}}

        llm_messages = self._build_llm_messages(user_message, history, paper, paper_text, web_hits)
        chunks: list[str] = []
        try:
            async for delta in self.llm.stream(profile, llm_messages):
                chunks.append(delta)
                yield {"event": "delta", "data": {"text": delta}}
        except Exception as exc:
            err_text = f"⚠️ 模型调用失败（{profile.id}）：{exc}"
            self.store.append_message(role="assistant", content=err_text, kind="error")
            yield {"event": "error", "data": {"message": err_text}}
            return

        full_reply = "".join(chunks).strip()
        assistant_msg = self.store.append_message(
            role="assistant",
            content=full_reply,
            kind="chat",
            metadata={
                "model": profile.id,
                "paper_id": paper.paper_id if paper else "",
                "search_urls": [h.url for h in web_hits],
            },
        )
        yield {"event": "done", "data": assistant_msg.model_dump()}

    async def handle_futurework_turn(self, message: str, history: list[dict[str, Any]] | None = None) -> str:
        """Handle a synchronous FutureWork agent-v1 request and return final text."""
        cfg = self.config_manager.config
        profile = cfg.resolve_model()
        paper = self._resolve_target_paper(message)
        paper_text = ""
        web_hits: list[WebSearchHit] = []

        if paper is not None:
            paper, paper_text = await self._prepare_paper_context(paper)
            web_hits = await self._search_related_context(f"{paper.title} blog OR paper")

        session_history = self.store.list_messages(limit=12)
        self.store.append_message(role="user", content=message, kind="chat", metadata={"source": "futurework"})
        llm_messages = self._build_llm_messages(message, session_history, paper, paper_text, web_hits)
        reply = await self.llm.complete(profile, llm_messages)
        self.store.append_message(
            role="assistant",
            content=reply,
            kind="chat",
            metadata={"source": "futurework", "model": profile.id},
        )
        return reply
