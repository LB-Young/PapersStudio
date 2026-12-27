"""Exercise the DeepSeek wire protocol through a complete Agent turn."""

import json
from unittest.mock import AsyncMock

import httpx
import pytest

from papers_studio.agent.runtime import PaperStudioAgent
from papers_studio.config.manager import ConfigManager
from papers_studio.llm.client import LLMClient, LLMError
from papers_studio.storage.store import StudioStore
from papers_studio.tools.base import ToolResult


ERROR = "The reasoning_content in thinking mode must be passed back to the API. (request_id: test)"


def response(message):
    return httpx.Response(200, json={"choices": [{"message": message}]})


def call(index):
    return {
        "role": "assistant", "content": None, "reasoning_content": f"opaque-marker-{index}",
        "tool_calls": [{"id": f"call-{index}", "type": "function", "function": {
            "name": "read_paper_evidence", "arguments": json.dumps({"paper_id": "sample", "page": index}),
        }}],
    }


@pytest.mark.parametrize("reject", [False, True])
async def test_continue_after_tool_compaction(tmp_path, reject):
    config = ConfigManager(home_dir=tmp_path)
    config.upsert_model(config.config.resolve_model().model_copy(update={"api_key": "test-key"}))
    config.update_partial({"agent": {"compaction_percent": 10}})
    store = StudioStore(config.data_dir / "test.db")
    store.append_message(role="user", content="研读论文", metadata={"source": "ui"})
    store.append_message(role="assistant", content=ERROR, kind="error",
                         metadata={"source": "ui", "reading_checkpoint": [{"next_start_page": 19}]})
    requests = []

    def handle(request):
        body = json.loads(request.content)
        requests.append(body)
        messages = body["messages"]
        if messages[-1].get("content") == "新问题":
            assert "opaque-marker" not in str(body)
            assert "thinking" not in body
            return response({"role": "assistant", "content": "下一轮正常"})
        assert "next_start_page" in messages[0]["content"]
        calls = [m for m in messages if m.get("tool_calls")]
        count = len(calls)
        if reject and count >= 7 and "thinking" not in body:
            assert len(requests) == 8
            return httpx.Response(400, json={"error": {"message": ERROR}})
        if reject and count >= 7:
            assert body["thinking"] == {"type": "disabled"}
            assert all("reasoning_content" not in m for m in calls)
        else:
            assert calls == [call(i) for i in range(1, count + 1)]
        if count >= 2:
            assert "已节选" in next(m["content"] for m in messages if m["role"] == "tool")
        assert [m["tool_call_id"] for m in messages if m["role"] == "tool"] == [
            f"call-{i}" for i in range(1, count + 1)]
        if count == 8:
            return response({"role": "assistant", "content": "研读完成"})
        next_call = call(count + 1)
        if body.get("thinking"):
            next_call.pop("reasoning_content")
        return response(next_call)

    agent = PaperStudioAgent(config, store, LLMClient(transport=httpx.MockTransport(handle)))
    read = agent.tools.get("read_paper_evidence")
    read.execute = AsyncMock(return_value=ToolResult(True, "ok", {"text": "测试数据" * 1800}))
    result = await agent.run_turn("继续研读", source="ui")
    assert result.content == "研读完成"
    assert read.execute.await_count == 8 and len(requests) == 9 + int(reject)
    assert ("非思考模式" in str(result.metadata["execution_trace"])) == reject
    models = [s for s in store.list_messages()[-1].metadata["execution_trace"] if s["kind"] == "model"]
    assert models[0]["output"]["reasoning_content"] == "opaque-marker-1"
    sent = [body for m in models for body in [*(a["input"] for a in m.get("attempts", [])), m["input"]]]
    assert sent == requests
    assert (await agent.run_turn("新问题", source="ui")).content == "下一轮正常"


@pytest.mark.parametrize("error,expected", [(ERROR, 2), ("invalid model", 1)])
async def test_deepseek_retries_at_most_once_and_only_for_missing_reasoning(tmp_path, error, expected):
    count = 0

    def handle(request):
        nonlocal count
        count += 1
        return httpx.Response(400, json={"error": {"message": error}})

    profile = ConfigManager(home_dir=tmp_path).config.resolve_model().model_copy(update={"api_key": "test-key"})
    client = LLMClient(transport=httpx.MockTransport(handle))
    with pytest.raises(LLMError):
        await client.complete(profile, [{"role": "user", "content": "test"}])
    assert count == expected


async def test_initial_context_and_failed_request_are_visible(tmp_path):
    config = ConfigManager(home_dir=tmp_path)
    config.upsert_model(config.config.resolve_model().model_copy(update={"api_key": "test-key"}))
    store = StudioStore(config.data_dir / "test.db")
    old = store.append_message(role="assistant", content="已压缩消息")
    store.save_context_summary("ui", config.config.agent.preserve_turns, old.id, "已有摘要")
    recent = store.append_message(role="user", content="上次的问题")
    sent = []

    def handle(request):
        sent.append(json.loads(request.content))
        return httpx.Response(429, json={"error": {"message": "限流"}})

    agent = PaperStudioAgent(config, store, LLMClient(transport=httpx.MockTransport(handle)))
    events = [item async for item in agent.stream_turn("继续")]
    trace = events[-1]["data"]["metadata"]["execution_trace"]
    assert trace[0]["history_summary"] == "已有摘要"
    assert trace[0]["messages"] == [{"role": "user", "id": recent.id, "content": recent.content}]
    assert trace[1]["input"] == sent[0]
    assert trace[1]["response"]["status"] == 429
    assert "test-key" not in str(trace)
