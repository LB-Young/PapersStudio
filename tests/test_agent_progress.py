"""The agent advances or finishes even when the planner repeats tool calls."""

import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
from unittest.mock import AsyncMock

from papers_studio.agent.runtime import PaperStudioAgent
from papers_studio.config.manager import ConfigManager
from papers_studio.llm.client import LLMResponse, ToolCall
from papers_studio.scheduler.daily import DailyDigestScheduler
from papers_studio.storage.store import StudioStore
from papers_studio.tools.base import ToolResult


def setup_agent(tmp_path, responses, *, max_steps=100):
    config = ConfigManager(home_dir=tmp_path)
    config.update_partial({"parser": {"engine": "pymupdf"}})
    store = StudioStore(config.data_dir / "studio.db")
    llm = AsyncMock()
    llm.complete.side_effect = responses
    agent = PaperStudioAgent(config, store, llm, max_steps=max_steps)
    return config, store, llm, agent


async def test_repeated_tools_are_replayed_and_agent_finishes(tmp_path: Path):
    repeated = [
        LLMResponse(tool_calls=[ToolCall(str(n), "query_paper_store", {"query": "paper"})])
        for n in range(3)
    ]
    _, _, llm, agent = setup_agent(tmp_path, [*repeated, LLMResponse(content="按已有证据回答。")])
    tool = agent.tools.get("query_paper_store")
    tool.execute = AsyncMock(return_value=ToolResult(True, "Found paper"))
    result = await agent.run_turn("找一下这篇论文")
    assert result.content == "按已有证据回答。"
    assert result.metadata["stop_reason"] == "工具调用连续重复"
    assert tool.execute.await_count == 1
    final = llm.complete.await_args
    assert final.kwargs["tools"] == []
    assert any('"original_tool_call_id": "0"' in item["content"] for item in final.args[1] if item["role"] == "tool")


async def test_step_limit_wraps_up_without_executing_more_tools(tmp_path: Path):
    _, _, llm, agent = setup_agent(tmp_path, [
        LLMResponse(tool_calls=[ToolCall("1", "query_paper_store", {"query": "evidence"})]),
        LLMResponse(tool_calls=[ToolCall("2", "download_paper_pdf", {"paper_id": "2501.12345"})]),
    ], max_steps=1)
    tool = agent.tools.get("download_paper_pdf")
    tool.execute = AsyncMock()
    result = await agent.run_turn("查论文")
    assert result.metadata["stop_reason"] == "达到工具执行步数上限"
    assert "query_paper_store" in result.content
    assert llm.complete.await_args.kwargs["tools"] == []
    tool.execute.assert_not_awaited()


async def test_digest_requires_grounding_and_ignores_chat(tmp_path: Path):
    date = "2026-12-13"
    save = {"date": date, "digest_markdown": "今日无论文", "selected_paper_ids": [], "status": "empty"}
    _, store, llm, agent = setup_agent(tmp_path, [
        LLMResponse(tool_calls=[ToolCall("1", "save_daily_digest", save)]),
        LLMResponse(tool_calls=[ToolCall("2", "fetch_hf_daily_papers", {"date": date})]),
        LLMResponse(tool_calls=[ToolCall("3", "save_daily_digest", save)]),
        LLMResponse(content="今日无论文"),
    ])
    store.append_message(role="user", content="私人聊天内容", kind="chat")
    agent.tools.get("fetch_hf_daily_papers").execute = AsyncMock(return_value=ToolResult(
        True, "Fetched 0 papers", {"date": date, "total_fetched": 0},
    ))
    result = await agent.run_turn("今日摘要", kind="digest", record_user_message=False)
    assert store.get_digest(date).status == "empty"
    assert result.content == "今日无论文"
    assert "私人聊天内容" not in str(llm.complete.await_args_list[0].args[1])
    assert any("真实抓取结果" in item["content"] for item in llm.complete.await_args.args[1] if item["role"] == "tool")


async def test_scheduler_backs_off_when_digest_was_never_saved(tmp_path: Path):
    config, store, _, _ = setup_agent(tmp_path, [])
    config.update_partial({"schedule": {"daily_time": "00:00", "enabled": True}})
    run = AsyncMock()
    notify = AsyncMock()
    date = datetime.now(ZoneInfo(config.config.schedule.timezone)).date().isoformat()
    fetch = AsyncMock(return_value=ToolResult(True, "Fetched", {
        "date": date, "total_fetched": 1, "new_paper_ids_for_supplement": ["test"],
    }))
    fake = type("Agent", (), {"run_turn": run, "tools": type("Tools", (), {"execute": fetch})()})()
    scheduler = DailyDigestScheduler(config, store, fake, notify)
    await scheduler._check_and_run(is_startup=False)
    await scheduler._check_and_run(is_startup=False)
    assert run.await_count == 1
    notify.assert_not_awaited()
    await scheduler.run_digest(date, source="ui_button")
    assert run.await_count == 2
    fetch.assert_awaited_once()
    assert scheduler.status(date)["status"] == "failed"
    assert "fetch" not in scheduler.status(date)


async def test_agent_can_locate_and_read_notes_within_library(tmp_path: Path):
    config, _, _, agent = setup_agent(tmp_path, [])
    library = tmp_path / "papers"
    pending = library / "remain_read"
    pending.mkdir(parents=True)
    config.update_partial({"reader_preferences": {"download_directory": str(library)}})
    note = pending / "A Paper.md"
    note.write_text("论文" * 6000 + "结尾", encoding="utf-8")
    (pending / "outside.md").symlink_to(tmp_path / "outside.md")
    result = await agent.tools.execute("list_library_files", {})
    assert [entry["path"] for entry in result.data["entries"]] == ["remain_read"]
    result = await agent.tools.execute("list_library_files", {"path": "remain_read"})
    assert [entry["path"] for entry in result.data["entries"]] == ["remain_read/A Paper.md"]

    path = "remain_read/A Paper.md"
    first = await agent.tools.execute("read_library_markdown", {"path": path})
    end = await agent.tools.execute("read_library_markdown", {"path": path, "offset": first.data["next_offset"]})
    assert end.data["content"] == "结尾"
    assert end.data["next_offset"] is None
    for unsafe in ("../outside.md", "remain_read/outside.md"):
        assert not (await agent.tools.execute("read_library_markdown", {"path": unsafe})).success


async def test_execution_trace_streams_and_persists_bounded_results(tmp_path: Path):
    _, store, _, agent = setup_agent(tmp_path, [
        LLMResponse(tool_calls=[
            ToolCall("skill", "load_skill", {"name": "deep-paper-discussion"}),
            ToolCall("search", "query_paper_store", {"query": "测试"}),
        ]),
        LLMResponse(content="回答", raw_message={
            "role": "assistant", "content": "回答", "reasoning_content": "PRIVATE_REASONING",
        }),
    ])
    result_text = "结果😀" * 100
    search = agent.tools.get("query_paper_store")
    search.execute = AsyncMock(return_value=ToolResult(True, result_text, {"image_base64": "PRIVATE_IMAGE"}))

    events = []
    async for event in agent.stream_turn("查找论文"):
        events.append(event)
        if event["event"] == "trace":
            with store._connect() as conn:
                latest = conn.execute("SELECT data_json FROM process_logs ORDER BY id DESC LIMIT 1").fetchone()
            assert json.loads(latest[0]) == event["data"]
    trace = [event["data"] for event in events if event["event"] == "trace"]
    persisted = store.list_messages()[-1].metadata["execution_trace"]
    assert persisted == trace == events[-1]["data"]["metadata"]["execution_trace"]
    assert [entry["kind"] for entry in trace] == [
        "context", "model", "skill", "result", "tool", "result", "model",
    ]
    assert trace[2]["arguments"] == {"name": "deep-paper-discussion"}
    assert trace[3]["success"]
    assert trace[5]["preview"] == result_text[:199] + "…"
    assert all(len(entry["preview"]) <= 200 for entry in trace if entry["kind"] == "result")
    assert trace[1]["output"]["calls"][1]["arguments"] == {"query": "测试"}
    assert trace[4]["inputs"] == {"query": "测试"}
    assert trace[5]["result"]["content"].startswith('{"success": true')
    assert trace[-1]["output"]["content"] == "回答"
    assert trace[-1]["output"]["reasoning_content"] == "PRIVATE_REASONING"
    assert trace[1]["input"]["messages"][-1]["content"] == "查找论文"
    assert trace[-1]["input"]["messages"][-1]["role"] == "tool"
    assert "PRIVATE_IMAGE" not in str(trace)



async def test_queue_and_preview_can_read_local_papers_without_arxiv_id(tmp_path: Path):
    import fitz

    response = LLMResponse(tool_calls=[ToolCall("read", "read_paper_evidence", {
        "library_path": "remain_read/Local paper.pdf", "start_page": 1, "text_pages": 2,
    })])
    config, store, llm, agent = setup_agent(tmp_path, [
        response, LLMResponse(content="已经读到第 2 页。", finish_reason="length"),
        LLMResponse(content="从第三页继续。"),
    ])
    library = tmp_path / "paper-library"
    pending = library / "remain_read"
    pending.mkdir(parents=True)
    config.update_partial({"reader_preferences": {"download_directory": str(library)}})
    pdf_path = pending / "Local paper.pdf"
    with fitz.open() as pdf:
        for number in range(1, 4):
            pdf.new_page().insert_text((50, 50), f"Local evidence page {number}")
        pdf.save(pdf_path)
    (pending / "Local paper.md").write_text("<!-- discussion:recorded -->", encoding="utf-8")

    result = await agent.tools.execute("list_reading_queue", {})
    assert result.data["total"] == 1
    assert result.data["papers"][0]["status"] == "已有讨论记录"
    assert not store.get_paper("Local paper")
    assert not (await agent.tools.execute("read_paper_evidence", {"library_path": "../Local paper.pdf"})).success

    events = [event async for event in agent.stream_turn("读一下这篇", library_path="remain_read/Local paper.pdf")]
    assert "用户当前预览的 PDF" in llm.complete.await_args_list[0].args[1][0]["content"]
    saved = events[-1]["data"]
    assert "已经读到第 2 页" in saved["content"]
    assert saved["metadata"]["stop_reason"] == "达到模型输出上限"
    assert saved["metadata"]["reading_checkpoint"][0]["next_start_page"] == 3
    await agent.run_turn("接着读", source="ui")
    prompt = llm.complete.await_args.args[1][0]["content"]
    assert "上次中断的研读记录" in prompt and '"next_start_page": 3' in prompt


async def test_local_archive_uses_title_path_and_semantic_authorization(tmp_path: Path):
    archive = LLMResponse(tool_calls=[ToolCall("archive", "paper_discussion_files", {
        "action": "archive", "library_path": "remain_read/Local title.pdf", "category": "Agent-设计与评测",
    })])
    verdict = LLMResponse(tool_calls=[ToolCall("verdict", "report_archive_intent", {"authorized": True})])
    config, _, llm, agent = setup_agent(tmp_path, [archive, verdict, LLMResponse(content="已归档")])
    config.update_partial({"reader_preferences": {
        "download_directory": str(tmp_path), "discussion_files_enabled": True,
    }})
    pending = tmp_path / "remain_read"
    pending.mkdir()
    pdf = pending / "Local title.pdf"
    note = pending / "Local title.md"
    pdf.write_bytes(b"%PDF-fixture")
    note.write_text("原有笔记", encoding="utf-8")
    args = {"action": "archive", "library_path": "remain_read/Local title.pdf", "category": "Agent-设计与评测"}
    assert not (await agent.tools.execute("paper_discussion_files", args)).success
    assert pdf.exists() and note.exists()

    events = [event async for event in agent.stream_turn(
        "这篇归档到 Agent-设计与评测", library_path=args["library_path"],
    )]
    assert events[-1]["data"]["metadata"]["archive_completed"]
    assert '"current_library_path": "remain_read/Local title.pdf"' in llm.complete.await_args_list[1].args[1][-1]["content"]
    assert not pdf.exists() and not note.exists()
    assert (tmp_path / args["category"] / note.name).read_text() == "原有笔记"


def test_detailed_trace_retains_long_inputs_and_limits_output():
    from papers_studio.agent.execution_trace import result_excerpt, visible_data

    params = {"items": [{"query": "长" * 900, "api_key": "private"}]}
    safe = visible_data(params)
    assert safe["items"][0]["query"] == "长" * 900
    assert "private" not in str(safe)
    assert result_excerpt("文" * 501) == {"content": "文" * 500, "truncated": True}


async def test_malformed_arguments_are_not_executed_or_replayed(tmp_path):
    bad = "未完成参数" * 8000
    _, _, llm, agent = setup_agent(tmp_path, [
        LLMResponse(tool_calls=[ToolCall("broken", "write_markdown", {"_raw": bad})]),
        LLMResponse(content="已调整"),
    ])
    agent.tools.execute = AsyncMock()
    result = await agent.run_turn("写入")
    agent.tools.execute.assert_not_awaited()
    assert result.content == "已调整"
    assert bad not in str(llm.complete.await_args.args[1])
    assert "分段提交" in str(llm.complete.await_args.args[1])
    assert not result.metadata["tool_trace"][0]["executed"]
