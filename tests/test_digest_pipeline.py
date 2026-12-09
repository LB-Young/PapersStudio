"""Tests for unified PaperStudioAgent tool-calling digest workflow and validator."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from papers_studio.agent.runtime import DAILY_DIGEST_PROMPT, PaperStudioAgent
from papers_studio.config.manager import ConfigManager
from papers_studio.domain.models import PaperRecord
from papers_studio.llm.client import LLMClient
from papers_studio.pipeline.validator import validate_digest
from papers_studio.sources.hf_daily import HuggingFaceDailySource
from papers_studio.storage.store import StudioStore


@pytest.mark.asyncio
async def test_unified_agent_runs_digest_via_skills_and_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    cfg_mgr = ConfigManager(home_dir=tmp_path)
    store = StudioStore(tmp_path / "studio.db")

    hf_items = [
        {
            "paper": {
                "id": "2501.10001",
                "title": "Reasoning LLM Report",
                "upvotes": 50,
                "authors": [{"name": "Alice"}],
                "summary": "Achieves 92.4% on MATH-500 with RL.",
            }
        }
    ]

    def hf_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=hf_items)

    step = {"n": 0}
    digest_md = (
        "📄 HF 每日论文 · 2026-12-09（共 1 篇，入选 1 篇）\n\n"
        "**Reasoning LLM Report**（👍50）\n"
        "针对推理能力不足问题，提出强化学习训练流程，在 MATH-500 达到 92.4%。\n"
        "https://huggingface.co/papers/2501.10001\n\n"
        "**今日趋势观察**：当天聚焦强化学习推理增强。"
    )

    def llm_handler(request: httpx.Request) -> httpx.Response:
        step["n"] += 1
        if step["n"] == 1:
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [
                                    {
                                        "id": "c1",
                                        "type": "function",
                                        "function": {
                                            "name": "load_skill",
                                            "arguments": json.dumps({"name": "daily-hf-digest"}),
                                        },
                                    }
                                ],
                            }
                        }
                    ]
                },
            )
        if step["n"] == 2:
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [
                                    {
                                        "id": "c2",
                                        "type": "function",
                                        "function": {
                                            "name": "fetch_hf_daily_papers",
                                            "arguments": json.dumps({"date": "2026-12-09"}),
                                        },
                                    }
                                ],
                            }
                        }
                    ]
                },
            )
        if step["n"] == 3:
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [
                                    {
                                        "id": "c3",
                                        "type": "function",
                                        "function": {
                                            "name": "save_daily_digest",
                                            "arguments": json.dumps(
                                                {
                                                    "date": "2026-12-09",
                                                    "digest_markdown": digest_md,
                                                    "selected_paper_ids": ["2501.10001"],
                                                    "status": "ok",
                                                }
                                            ),
                                        },
                                    }
                                ],
                            }
                        }
                    ]
                },
            )
        return httpx.Response(
            200,
            json={"choices": [{"message": {"role": "assistant", "content": digest_md}}]},
        )

    source = HuggingFaceDailySource(
        cfg_mgr.config.digest,
        cfg_mgr.config.network,
        transport=httpx.MockTransport(hf_handler),
    )
    llm = LLMClient(transport=httpx.MockTransport(llm_handler))
    agent = PaperStudioAgent(cfg_mgr, store, llm, source=source)

    msg = await agent.run_turn(
        f"{DAILY_DIGEST_PROMPT}（目标日期：2026-12-09）",
        kind="digest",
        record_user_message=False,
        source="schedule",
    )
    assert msg.kind == "digest"
    assert "📄 HF 每日论文 · 2026-12-09（共 1 篇，入选 1 篇）" in msg.content
    saved = store.get_digest("2026-12-09")
    assert saved is not None
    assert saved.pushed_paper_ids == ["2501.10001"]


def test_validator_catches_count_mismatch() -> None:
    p = PaperRecord(paper_id="2501.10001", title="Valid Paper", upvotes=10)
    res = validate_digest(
        "📄 HF 每日论文 · 2026-12-09（共 5 篇，入选 1 篇）\nhttps://huggingface.co/papers/bad",
        expected_date="2026-12-09",
        fetched_papers=[p],
        selected_papers=[p],
    )
    assert not res.ok
    assert len(res.errors) >= 2
