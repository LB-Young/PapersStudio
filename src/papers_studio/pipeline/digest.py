"""Daily Hugging Face paper filtering, Chinese digest generation, and incremental updates."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from papers_studio.config.manager import ConfigManager
from papers_studio.domain.models import DigestRecord, PaperRecord
from papers_studio.llm.client import LLMClient
from papers_studio.pipeline.validator import validate_digest
from papers_studio.sources.hf_daily import HuggingFaceDailySource, shanghai_today
from papers_studio.storage.store import StudioStore


@dataclass(slots=True)
class DigestRunResult:
    """Outcome of running the daily digest pipeline."""

    record: DigestRecord
    message_text: str
    is_supplement: bool = False
    validation_warnings: list[str] | None = None


def _extract_json_block(text: str) -> Any:
    cleaned = text.strip()
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", cleaned)
    if fence:
        cleaned = fence.group(1).strip()
    return json.loads(cleaned)


class DigestPipeline:
    """Orchestrates fetching, filtering, summarizing, validating, and persisting daily digests."""

    def __init__(
        self,
        config_manager: ConfigManager,
        store: StudioStore,
        source: HuggingFaceDailySource,
        llm: LLMClient,
    ) -> None:
        self.config_manager = config_manager
        self.store = store
        self.source = source
        self.llm = llm

    async def run(self, date_str: str | None = None, *, force: bool = False) -> DigestRunResult:
        cfg = self.config_manager.config
        target_date = date_str or shanghai_today()
        existing = self.store.get_digest(target_date)

        fetch_res = await self.source.fetch_by_date(target_date)
        if not fetch_res.ok:
            msg = f"⚠️ {fetch_res.error_message}\n\n（未获取到论文列表，不生成摘要。）"
            record = DigestRecord(
                digest_date=target_date,
                total_fetched=0,
                selected_count=0,
                digest_markdown=msg,
                status="failed",
                error_message=fetch_res.error_message,
            )
            if existing is None or existing.status != "ok":
                self.store.save_digest(record)
            return DigestRunResult(record=record, message_text=msg)

        papers = fetch_res.papers
        if not papers:
            prev = self.store.get_latest_digest(only_ok=True)
            prev_note = (
                f"最近一批有论文的日期为 {prev.digest_date}（共 {prev.total_fetched} 篇）。"
                if prev
                else "暂无历史批次对照。"
            )
            msg = f"📄 HF 每日论文 · {target_date}（共 0 篇）\n\n当日 Hugging Face Daily Papers 暂无论文（周末常见）。{prev_note}"
            record = DigestRecord(
                digest_date=target_date,
                total_fetched=0,
                selected_count=0,
                digest_markdown=msg,
                status="empty",
                proxy_note=fetch_res.proxy_note,
            )
            self.store.save_digest(record)
            return DigestRunResult(record=record, message_text=msg)

        # Incremental ("补漏") check when today's digest was already pushed.
        if existing is not None and existing.status == "ok" and not force:
            known_ids = {p.paper_id for p in self.store.list_papers(digest_date=target_date)}
            new_papers = [p for p in papers if p.paper_id not in known_ids]
            if not new_papers:
                self.store.upsert_papers(papers, digest_date=target_date)
                return DigestRunResult(
                    record=existing,
                    message_text=f"ℹ️ {target_date} 今日论文已推送过（共 {len(papers)} 篇），暂无新增补漏论文。",
                    is_supplement=True,
                )
            supplement_text = await self._render_supplement(target_date, new_papers)
            self.store.upsert_papers(new_papers, digest_date=target_date)
            updated_record = existing.model_copy(
                update={
                    "total_fetched": len(papers),
                    "pushed_paper_ids": existing.pushed_paper_ids + [p.paper_id for p in new_papers],
                }
            )
            self.store.save_digest(updated_record)
            return DigestRunResult(record=updated_record, message_text=supplement_text, is_supplement=True)

        # Full digest generation
        selection = await self._select_and_summarize(target_date, papers)
        selected_papers = selection["selected_papers"]
        digest_md = selection["markdown"]
        if fetch_res.proxy_note:
            digest_md = f"{fetch_res.proxy_note}\n\n{digest_md}"

        validation = validate_digest(
            digest_md,
            expected_date=target_date,
            fetched_papers=papers,
            selected_papers=selected_papers,
        )

        self.store.upsert_papers(papers, digest_date=target_date)
        record = DigestRecord(
            digest_date=target_date,
            total_fetched=len(papers),
            selected_count=len(selected_papers),
            digest_markdown=digest_md,
            pushed_paper_ids=[p.paper_id for p in selected_papers],
            status="ok",
            proxy_note=fetch_res.proxy_note,
        )
        self.store.save_digest(record)
        return DigestRunResult(
            record=record,
            message_text=digest_md,
            validation_warnings=validation.errors if not validation.ok else None,
        )

    async def _select_and_summarize(self, target_date: str, papers: list[PaperRecord]) -> dict[str, Any]:
        cfg = self.config_manager.config
        model_profile = cfg.resolve_model(cfg.digest_model or cfg.active_model)
        small_batch = len(papers) <= cfg.digest.small_batch_threshold

        papers_payload = [
            {
                "paper_id": p.paper_id,
                "title": p.title,
                "upvotes": p.upvotes,
                "abstract": p.abstract[:1800],
            }
            for p in papers
        ]

        system_prompt = (
            "你是一个每日论文情报助手。请严格按以下规则筛选并总结 Hugging Face 当日论文，返回纯 JSON：\n"
            f"1. 当天共 {len(papers)} 篇。{'必须全部入选。' if small_batch else f'请精选 {cfg.digest.target_min}~{cfg.digest.target_max} 篇高质量论文。'}\n"
            f"2. 优先方向：{'; '.join(cfg.digest.priority_topics)}。\n"
            f"3. 排除方向：{'; '.join(cfg.digest.excluded_topics)}。注意：若属于世界模型/交互式环境，即使形式是视频生成也必须入选。\n"
            "4. tier 为 'core'（重点论文，summary 写 3~5 句中文：问题、方法、关键结果与具体数字）或 'secondary'（较次要入选论文，summary 用 1 句中文说清做了什么）。\n"
            "5. 全文中文，输出严格 JSON 格式：\n"
            '{"items": [{"paper_id": "...", "tier": "core|secondary", "topic_tag": "...", "summary": "..."}], "trend": "一句当天整体趋势观察（真实共同方向或反差，不写套话）"}'
        )

        raw = await self.llm.complete(
            model_profile,
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": json.dumps(papers_payload, ensure_ascii=False)},
            ],
            temperature=0.2,
            max_tokens=model_profile.max_tokens,
        )
        parsed = _extract_json_block(raw)
        by_id = {p.paper_id: p for p in papers}
        items_by_id: dict[str, dict[str, Any]] = {}
        for item in parsed.get("items", []):
            pid = str(item.get("paper_id") or "").strip()
            if pid in by_id:
                items_by_id[pid] = item

        if small_batch:
            for p in papers:
                if p.paper_id not in items_by_id:
                    items_by_id[p.paper_id] = {
                        "paper_id": p.paper_id,
                        "tier": "secondary",
                        "topic_tag": "未分类",
                        "summary": p.abstract[:160] + ("..." if len(p.abstract) > 160 else ""),
                    }

        selected_papers: list[PaperRecord] = []
        for p in papers:  # already sorted by upvotes desc
            info = items_by_id.get(p.paper_id)
            if info is not None:
                p.selected = True
                p.priority_tier = "core" if info.get("tier") == "core" else "secondary"
                p.topic_tag = str(info.get("topic_tag") or "")
                p.reason = str(info.get("summary") or "")
                selected_papers.append(p)
            else:
                p.selected = False
                p.priority_tier = "excluded"

        if not selected_papers:
            md = (
                f"📄 HF 每日论文 · {target_date}（共 {len(papers)} 篇，入选 0 篇）\n\n"
                "当日抓取到论文，但经方向筛选后暂无符合优先方向的论文入选（非当日 0 篇）。"
            )
            return {"selected_papers": [], "markdown": md}

        lines = [f"📄 HF 每日论文 · {target_date}（共 {len(papers)} 篇，入选 {len(selected_papers)} 篇）", ""]
        for p in selected_papers:
            lines.append(f"**{p.title}**（👍{p.upvotes}）")
            lines.append(p.reason)
            lines.append(p.hf_url)
            lines.append("")

        trend = str(parsed.get("trend") or "").strip()
        if trend:
            lines.append(f"**今日趋势观察**：{trend}")

        return {"selected_papers": selected_papers, "markdown": "\n".join(lines).strip()}

    async def _render_supplement(self, target_date: str, new_papers: list[PaperRecord]) -> str:
        cfg = self.config_manager.config
        model_profile = cfg.resolve_model(cfg.digest_model or cfg.active_model)
        payload = [
            {"paper_id": p.paper_id, "title": p.title, "upvotes": p.upvotes, "abstract": p.abstract[:1000]}
            for p in new_papers
        ]
        prompt = (
            "以下是今天 Hugging Face Daily Papers 列表新补进的论文，请为每篇写一句简明中文介绍，"
            '返回 JSON: {"items": [{"paper_id": "...", "one_liner": "..."}]}'
        )
        raw = await self.llm.complete(
            model_profile,
            [
                {"role": "system", "content": prompt},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
            ],
            temperature=0.2,
            max_tokens=1500,
        )
        parsed = _extract_json_block(raw)
        one_liners = {str(x.get("paper_id")): str(x.get("one_liner") or "") for x in parsed.get("items", [])}

        lines = [f"📌 补漏 · {target_date}（新增 {len(new_papers)} 篇）", ""]
        for p in new_papers:
            desc = one_liners.get(p.paper_id) or (p.abstract[:120] + "...")
            lines.append(f"- **{p.title}**（👍{p.upvotes}）：{desc}")
            lines.append(f"  {p.hf_url}")
        return "\n".join(lines)
