"""Request budgeting across chat turns and tool batches."""

from unittest.mock import AsyncMock

import pytest

from papers_studio.agent.context import ContextBudget, estimate_tokens
from papers_studio.agent.runtime import PaperStudioAgent
from papers_studio.config.manager import ConfigManager
from papers_studio.llm.client import LLMError, LLMResponse
from papers_studio.storage.store import StudioStore


def setup_chat(tmp_path, turns):
    config = ConfigManager(home_dir=tmp_path)
    store = StudioStore(config.data_dir / "test.db")
    for i in range(turns):
        for role in ("user", "assistant"):
            store.append_message(role=role, content=f"{role}-{i}", metadata={"source": "ui"})
    return config, store, AsyncMock()


async def test_no_fixed_history_or_per_message_cutoff(tmp_path):
    config, store, llm = setup_chat(tmp_path, 19)
    llm.complete.return_value = LLMResponse(content="done")
    answer = "完整内容" * 1000
    store.append_message(role="user", content="question")
    store.append_message(role="assistant", content=answer)
    await PaperStudioAgent(config, store, llm).run_turn("continue", source="ui")
    llm.complete.assert_awaited_once()
    sent = llm.complete.await_args.args[1]
    assert sent[1]["content"] == "user-0" and sent[-2]["content"] == answer
    assert len(sent) == 42


async def test_summary_reused_across_restart_without_overwriting_messages(tmp_path):
    config, store, llm = setup_chat(tmp_path, 7)
    config.update_partial({"agent": {"compaction_percent": 5}})
    store.append_message(role="user", content="private", metadata={"source": "api"})
    llm.complete.side_effect = [LLMResponse(content="older facts"), LLMResponse(content="answer")]
    result = await PaperStudioAgent(config, store, llm).run_turn("now", source="ui")
    summary, main = llm.complete.await_args_list
    assert summary.kwargs["tools"] == []
    assert "assistant-3" in str(summary.args[1]) and "user-4" not in str(summary.args[1])
    assert "private" not in str(summary.args[1])
    request = main.args[1]
    assert "older facts" in request[1]["content"]
    assert [m["content"] for m in request[2:]] == [
        "user-4", "assistant-4", "user-5", "assistant-5", "user-6", "assistant-6", "now"]
    assert "压缩历史对话" in str(result.metadata["execution_trace"])
    reopened = StudioStore(store.db_path)
    assert reopened.list_messages()[0].content == "user-0"
    assert reopened.context_history("ui", 3)[0] == "older facts"
    assert reopened.context_history("api", 3)[0] == ""
    assert reopened.context_history("ui", 4)[0] == ""
    config.update_partial({"agent": {"compaction_percent": 80}})
    llm.complete.side_effect = [LLMResponse(content="next answer")]
    await PaperStudioAgent(config, reopened, llm).run_turn("next", source="ui")
    assert "older facts" in llm.complete.await_args.args[1][1]["content"]
    assert "user-0" not in str(llm.complete.await_args.args[1])
    reopened.clear_messages()
    assert reopened.context_history("ui", 3) == ("", [])


async def test_threshold_counts_tools_and_failed_summary_is_not_cached(tmp_path):
    config, store, llm = setup_chat(tmp_path, 4)
    _, history = store.context_history("ui", 3)
    profile = config.config.resolve_model().model_copy(update={"context_window": 8000, "max_tokens": 2000})
    budget = ContextBudget(profile, config.config.agent, llm, store, "ui", history, "")
    messages = [{"role": "system", "content": "system"}]
    messages += [{"role": m.role, "content": m.content} for m in history]
    messages.append({"role": "user", "content": "current"})
    tools = [{"description": ""}]
    tools[0]["description"] = "字" * (5999 - estimate_tokens(messages, tools))
    await budget.prepare(messages, tools)
    llm.complete.assert_not_awaited()
    tools[0]["description"] += "字"
    assert estimate_tokens(messages, tools) == 6000
    llm.complete.side_effect = LLMError("offline")
    capped, request = await budget.prepare(messages, tools)
    llm.complete.assert_awaited_once()
    assert store.context_history("ui", 3)[0] == ""
    assert "节选" in budget.events[0]
    assert not (await budget.compact(messages, tools, "tool"))[0]
    llm.complete.assert_awaited_once()
    assert capped.max_tokens + estimate_tokens(request, tools) <= 8000
    assert request[-1]["content"] == "current"


async def test_only_complete_tool_groups_are_compacted(tmp_path):
    config, store, llm = setup_chat(tmp_path, 0)
    model = config.config.resolve_model().model_copy(update={"context_window": 4000, "max_tokens": 512})
    budget = ContextBudget(model, config.config.agent, llm, store, "ui", [], "")
    llm.complete.return_value = LLMResponse(content="facts")
    messages = [{"role": "system", "content": "sys"}, {"role": "user", "content": "current"}]
    for i in range(2):
        messages.append({"role": "assistant", "tool_calls": [{"id": str(i)}]})
        messages.append({"role": "tool", "tool_call_id": str(i), "content": "值" * (3200 if not i else 10)})
    _, request = await budget.prepare(messages, [])
    llm.complete.assert_not_awaited()
    assert request[0] == {"role": "system", "content": "sys"}
    assert request[1]["content"] == "current"
    assert request[2]["tool_calls"] == [{"id": "0"}]
    assert "已节选" in request[3]["content"]
    assert request[-2]["tool_calls"] == [{"id": "1"}] and request[-1]["tool_call_id"] == "1"
    assert store.context_history("ui", 3) == ("", [])
    with pytest.raises(LLMError, match="上下文窗口"):
        await budget.prepare(messages, [{"description": "大" * 4100}])


async def test_round_14_uses_only_latest_summary_and_three_turns(tmp_path):
    config, store, llm = setup_chat(tmp_path, 0)
    config.update_partial({"agent": {"compaction_percent": 1}})
    number = 0
    for stage, total in enumerate((6, 8, 13), 1):
        for turn in range(number + 1, total + 1):
            for role in ("user", "assistant"):
                store.append_message(role=role, content=f"{role} round {turn}")
        number = total
        summary, history = store.context_history("ui", 3)
        agent = PaperStudioAgent(config, store, llm)
        budget = ContextBudget(config.config.resolve_model(), config.config.agent, llm, store, "ui", history, summary)
        llm.complete.return_value = LLMResponse(content=f"summary {stage}")
        await budget.prepare(agent._build_initial_messages("next", history), [])
        if stage > 1:
            assert f"summary {stage-1}" in llm.complete.await_args.args[1][1]["content"]
        store = StudioStore(store.db_path)
    with store._connect() as conn:
        assert conn.execute("SELECT count(*) FROM context_summaries").fetchone()[0] == 3
    config.update_partial({"agent": {"compaction_percent": 80}})
    llm.complete.return_value = LLMResponse(content="reply")
    await PaperStudioAgent(config, store, llm).run_turn("round 14", source="ui")
    sent = llm.complete.await_args.args[1]
    assert sent[1]["content"].endswith("summary 3")
    assert [m["content"] for m in sent[2:]] == [
        "user round 11", "assistant round 11", "user round 12", "assistant round 12",
        "user round 13", "assistant round 13", "round 14",
    ]
    assert len(store.list_messages()) == 28


async def test_original_history_search_uses_actual_model_and_trusted_source(tmp_path):
    import json
    from papers_studio.llm.client import ToolCall

    config, store, llm = setup_chat(tmp_path, 0)
    config.upsert_model(config.config.resolve_model().model_copy(
        update={"id": "small", "context_window": 36000, "max_tokens": 8192}))
    store.append_message(role="user", content="hidden SECRET", metadata={"source": "api"})
    store.append_message(role="user", content="earlier SECRET 123")
    end = store.append_message(role="assistant", content="中文" * 5000 + "SECRET 456" + '"\n' * 5000)
    store.save_context_summary("ui", 3, end.id, "summary omitted exact numbers")
    llm.complete.side_effect = [
        LLMResponse(tool_calls=[ToolCall("s", "search_history", {
            "query": "secret", "source": "api", "context_window": 1000000,
        })]),
        LLMResponse(content="456"),
    ]
    agent = PaperStudioAgent(config, store, llm)
    await agent.run_turn("SECRET 的值是多少", source="ui", model_id="small")
    first, second = llm.complete.await_args_list
    assert "SECRET 456" not in str(first.args[1])
    payload = second.args[1][-1]["content"]
    assert len(payload.encode()) <= 36000 // 20
    assert "SECRET 456" in payload and "hidden" not in payload and "是多少" not in payload
    assert json.loads(payload)["matches"][0]["role"] == "assistant"
    match = await agent.tools.execute("search_history", {"query": "secret", "role": "user", "limit": 1})
    assert match.data["next_offset"] == 1
    older = await agent.tools.execute("search_history", {"query": "secret", "role": "user", "offset": 1})
    assert older.data["matches"][0]["text"] == "earlier SECRET 123"
    store.clear_messages()
    assert not (await agent.tools.execute("search_history", {"query": "secret"})).data


def test_migrate_single_summary_checkpoint(tmp_path):
    import sqlite3

    db = tmp_path / "chat.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE context_summaries(source TEXT PRIMARY KEY, preserve_turns INTEGER, through_id TEXT, summary TEXT)")
        conn.execute("INSERT INTO context_summaries VALUES ('ui', 3, 'a', 'original summary')")
    store = StudioStore(db)
    store.append_message(role="assistant", content="old", msg_id="a")
    store.append_message(role="user", content="new")
    summary, messages = store.context_history("ui", 3)
    assert summary == "original summary" and [m.content for m in messages] == ["new"]


async def test_system_is_pinned_and_live_preferences_survive_summary_restart_and_wrap_up(tmp_path):
    from papers_studio.agent.runtime import SYSTEM_PROMPT
    from papers_studio.llm.client import ToolCall

    config, store, llm = setup_chat(tmp_path, 5)
    prefs = {
        "focus_topics": ["focus-only-marker"],
        "excluded_topics": ["exclude-only-marker"],
        "reading_notes": ["note-only-marker" + "长" * 95],
        "download_directory": str(tmp_path / "library"),
        "discussion_files_enabled": True,
    }
    config.update_partial({"agent": {"compaction_percent": 1, "max_steps": 1}, "reader_preferences": prefs})
    llm.complete.side_effect = [
        LLMResponse(content="summary of old dialogue"),
        LLMResponse(tool_calls=[ToolCall("prefs", "update_reader_preferences", {"add_notes": ["new-note"]})]),
        LLMResponse(content="saved"),
    ]
    agent = PaperStudioAgent(config, store, llm)
    initial = agent._system_message()
    await agent.run_turn("请调整阅读习惯", source="ui")
    compress, main, final = [call.args[1] for call in llm.complete.await_args_list]
    assert "user-0" in compress[1]["content"] and "assistant-1" in compress[1]["content"]
    for marker in (SYSTEM_PROMPT, "focus-only-marker", "exclude-only-marker", "note-only-marker", str(tmp_path)):
        assert marker not in compress[1]["content"]
        assert marker in main[0]["content"] and marker in final[0]["content"]
    assert main[0] == initial and "new-note" not in main[0]["content"]
    assert final[0] == agent._system_message() and "new-note" in final[0]["content"]
    for request in (main, final):
        assert [msg["role"] for msg in request].count("system") == 1
        assert request[1]["content"].endswith("summary of old dialogue")
        assert request[2] == {"role": "user", "content": "user-2"}
    config.update_partial({"agent": {"compaction_percent": 80}})
    llm.complete.side_effect = [LLMResponse(content="continued")]
    restarted = PaperStudioAgent(ConfigManager(home_dir=tmp_path), StudioStore(store.db_path), llm)
    await restarted.run_turn("继续", source="ui")
    request = llm.complete.await_args.args[1]
    assert request[0] == final[0] and request[1] == final[1]


async def test_oversized_system_prompt_is_never_truncated(tmp_path):
    config, store, llm = setup_chat(tmp_path, 0)
    profile = config.config.resolve_model().model_copy(update={"context_window": 512})
    budget = ContextBudget(profile, config.config.agent, llm, store, "ui", [], "")
    system = "不可裁剪" * 1000
    messages = [{"role": "system", "content": system}, {"role": "user", "content": "问题"}]
    with pytest.raises(LLMError, match="系统指令"):
        await budget.prepare(messages, [])
    assert messages[0]["content"] == system
    llm.complete.assert_not_awaited()


@pytest.mark.parametrize("sizes, retained", [
    ([100, 100, 100, 100], 3),
    ([600, 600, 600], 2),
    ([100, 1700, 100], 1),
    ([1700], 0),
])
async def test_compaction_retains_only_contiguous_turns_within_budget(tmp_path, sizes, retained):
    config, store, llm = setup_chat(tmp_path, 0)
    for i, size in enumerate(sizes):
        store.append_message(role="user", content=f"question-{i}", metadata={"source": "ui"})
        store.append_message(role="assistant", content="字" * size, metadata={"source": "ui"})
    _, history = store.context_history("ui", 3)
    model = config.config.resolve_model().model_copy(update={"context_window": 8000, "max_tokens": 512})
    budget = ContextBudget(model, config.config.agent, llm, store, "ui", history, "")
    system = {"role": "system", "content": "instructions and preferences"}
    current = {"role": "user", "content": "now"}
    raw = [{"role": m.role, "content": m.content} for m in history]
    messages = [system, *raw, current]
    _, before = await budget.prepare(messages, [])
    assert before == messages
    llm.complete.assert_not_awaited()
    llm.complete.return_value = LLMResponse(content="facts")
    tools = [{"description": "工" * (6400 - estimate_tokens(messages, [{"description": ""}]))}]
    _, request = await budget.prepare(messages, tools)
    cut = len(raw) - retained * 2
    assert request[0] == system and "facts" in request[1]["content"]
    assert request[2:] == [*raw[cut:], current]
    assert f"完整保留 {retained} 轮" in budget.events[0]
    summary, remaining = StudioStore(store.db_path).context_history("ui", 3)
    assert summary == "facts" and remaining == history[cut:]


def test_history_budget_exact_limit(tmp_path):
    from papers_studio.agent.context import history_boundary

    _, store, _ = setup_chat(tmp_path, 3)
    _, history = store.context_history("ui", 3)
    cost = estimate_tokens([{"role": m.role, "content": m.content} for m in history], [])
    assert history_boundary(history, 3, cost) == (0, 3)
    assert history_boundary(history, 3, cost - 1) == (2, 2)


async def test_incremental_compaction_keeps_corrections_as_messages(tmp_path):
    from papers_studio.llm.client import ToolCall

    config, store, llm = setup_chat(tmp_path, 1)
    agent = PaperStudioAgent(config, store, llm)
    llm.complete.side_effect = [
        LLMResponse(tool_calls=[ToolCall("a", "compact_context", {"focus": "公式"})]),
        LLMResponse(content="A"),
        LLMResponse(content="已压缩"),
        LLMResponse(content="补充 D"),
        LLMResponse(content="A + D"),
    ]
    await agent.run_turn("压缩一下上下文，保留公式", source="ui")
    assert "公式" in llm.complete.await_args_list[1].args[1][1]["content"]
    request = llm.complete.await_args_list[2].args[1]
    assert request[1]["content"].endswith("A") and request[-1]["role"] == "tool"
    assert "user-0" not in str(request)
    await agent.run_turn("你遗漏了 D", source="ui")
    assert len(store.context_summaries("ui")) == 1
    summary, history = store.context_history("ui", config.config.agent.preserve_turns)
    assert summary == "A" and history[-2].content == "你遗漏了 D"
    budget = ContextBudget(config.config.resolve_model(), config.config.agent, llm, store, "ui", history, summary)
    messages = agent._build_initial_messages("", history)[:-1]
    assert (await budget.compact(messages, [], "manual"))[0]
    assert "你遗漏了 D" in str(llm.complete.await_args)
    assert [r["summary"] for r in store.context_summaries("ui")] == ["A", "A + D"]
    assert not (await budget.compact(messages, [], "manual"))[0]
    assert len(store.list_messages()) == 6


def test_manual_context_api_failure_retry_and_clear(tmp_path):
    from fastapi.testclient import TestClient
    from papers_studio.api.app import create_app

    app = create_app(ConfigManager(home_dir=tmp_path))
    store = app.state.store
    for role in ("user", "assistant"):
        store.append_message(role=role, content=role)
    app.state.agent.llm.complete = AsyncMock(side_effect=[LLMError("offline"), LLMResponse(content="摘要")])
    with TestClient(app) as client:
        path = "/api/v1/session/"
        assert not client.post(path + "compact").json()["success"]
        assert len(client.get(path + "context").json()["history"]) == 2
        assert client.post(path + "compact").json()["success"]
        ctx = client.get(path + "context").json()
        assert ctx["history"] == [] and ctx["active"] == ctx["summaries"][0]["id"]
        assert ctx["summaries"][0]["trigger"] == "manual"
        assert len(client.get(path + "messages?limit=-1").json()["messages"]) == 2
        client.post(path + "clear")
        assert client.get(path + "context").json()["summaries"] == []


async def test_over_window_retry_and_atomic_summary(tmp_path):
    config, store, llm = setup_chat(tmp_path, 0)
    store.append_message(role="user", content="问题")
    store.append_message(role="assistant", content="字" * 133760 + "末尾证据")
    profile = config.config.resolve_model().model_copy(update={"context_window": 64000})
    _, history = store.context_history("ui", 3)
    budget = ContextBudget(profile, config.config.agent, llm, store, "ui", history, "")
    messages = [{"role": "system", "content": "规则"}] + [
        {"role": m.role, "content": m.content} for m in history
    ]
    assert estimate_tokens(messages, []) > 2 * profile.context_window
    llm.complete.side_effect = [
        LLMResponse(content="第一段"), LLMResponse(finish_reason="length"),
        LLMResponse(finish_reason="length"),
    ]
    ok, notice = await budget.compact(messages, [], "manual")
    assert not ok and "第 2 段" in notice and "长度上限" in notice
    assert len(messages) == 3 and not store.context_summaries("ui")
    assert llm.complete.await_args_list[1].args[1][1] == llm.complete.await_args_list[2].args[1][1]
    llm.complete.side_effect = None
    llm.complete.return_value = LLMResponse(content="完整摘要")
    assert (await budget.compact(messages, [], "manual"))[0]
    assert all(call.kwargs["disable_thinking"] for call in llm.complete.await_args_list)
    assert "末尾证据" in llm.complete.await_args.args[1][1]["content"]
    assert store.context_history("ui", 3) == ("完整摘要", [])
    assert len(store.context_summaries("ui")) == 1


@pytest.mark.parametrize("fails", [False, True])
async def test_post_answer_history_threshold(tmp_path, fails):
    config, store, llm = setup_chat(tmp_path, 4)
    config.update_partial({"agent": {"history_compaction_percent": 1}})
    llm.complete.side_effect = [LLMResponse(content="已完成"),
                                LLMError("offline") if fails else LLMResponse(content="轮后摘要")]
    result = await PaperStudioAgent(config, store, llm).run_turn("继续", source="ui")
    assert result.content == store.list_messages()[-1].content == "已完成"
    assert llm.complete.await_args_list[0].args[1][-1]["content"] == "继续"
    assert llm.complete.await_count == 2
    saved = store.context_summaries("ui")
    if fails:
        assert not saved
    else:
        assert saved[-1]["trigger"] == "turn_end"
        assert saved[-1]["summary"] == "轮后摘要"
        assert "tokens_after" in saved[-1]


async def test_large_parallel_results_and_repeated_large_writes(tmp_path):
    config, store, llm = setup_chat(tmp_path, 0)
    model = config.config.resolve_model().model_copy(update={"context_window": 8000})
    budget = ContextBudget(model, config.config.agent, llm, store, "ui", [], "")
    messages = [{"role": "system", "content": "固定"}, {"role": "user", "content": "整理手册"}]
    for step in range(4):
        calls = [{"id": f"{step}-{i}", "function": {"name": "write_markdown",
                  "arguments": "字" * (9000 if step else 1)}} for i in range(2)]
        messages.append({"role": "assistant", "tool_calls": calls})
        messages.extend({"role": "tool", "tool_call_id": call["id"], "content": "已写入" + "长" * 20000}
                        for call in calls)
        capped, request = await budget.prepare(messages, [])
        assert estimate_tokens(request, []) + capped.max_tokens <= model.context_window
        assert budget.metrics["trigger"] == "emergency"
        assert request[0]["content"] == "固定" and "整理手册" in str(request)
        assert [c["id"] for m in request for c in m.get("tool_calls", [])] == [
            m["tool_call_id"] for m in request if m["role"] == "tool"]
    assert "write_markdown" in budget.checkpoint and "已写入" in budget.checkpoint
    assert not store.context_summaries("ui")
