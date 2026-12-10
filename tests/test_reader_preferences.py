"""Long-term paper preferences through interactive, scheduled, and download flows."""

from pathlib import Path

from papers_studio.agent.runtime import PaperStudioAgent
from papers_studio.config.manager import ConfigManager
from papers_studio.llm.client import LLMResponse, ToolCall
from papers_studio.storage.store import StudioStore


class ScriptedModel:
    def __init__(self, *responses):
        self.responses = iter(responses)
        self.calls = []

    async def complete(self, profile, messages, *, tools):
        self.calls.append((list(messages), {tool["function"]["name"] for tool in tools}))
        return next(self.responses)


async def test_reader_memory_survives_restart_and_is_applied_to_daily_digest(tmp_path):
    config = ConfigManager(home_dir=tmp_path)
    store = StudioStore(config.data_dir / "studio.db")
    folder = str(tmp_path / "library")
    changes = {
        "add_focus": ["支持代码生成的 Agent", "VLM", "vlm"],
        "add_excluded": ["纯图像生成"],
        "add_notes": ["优先给出关键实验数字"],
        "download_directory": folder,
    }
    model = ScriptedModel(
        LLMResponse(tool_calls=[ToolCall("memory", "update_reader_preferences", changes)]),
        LLMResponse(content="已记住。"),
    )
    agent = PaperStudioAgent(config, store, model)
    await agent.run_turn(f"记住我的关注领域、阅读偏好，并把默认下载目录设置为 {folder}")
    assert "update_reader_preferences" in model.calls[0][1]
    assert "长期记忆已更新" in model.calls[1][0][-1]["content"]

    store.clear_messages()
    restarted = ConfigManager(home_dir=tmp_path)
    assert restarted.config.reader_preferences.focus_topics == ["支持代码生成的 Agent", "VLM"]
    assert restarted.config.reader_preferences.download_directory == folder
    revised = ScriptedModel(
        LLMResponse(tool_calls=[ToolCall(
            "revised", "update_reader_preferences", {"remove_focus": ["vlm"], "add_focus": ["长期记忆"]}
        )]),
        LLMResponse(content="已更新。"),
    )
    await PaperStudioAgent(restarted, store, revised).run_turn("我不再关注 VLM，请记住也关注长期记忆。")
    assert restarted.reload().reader_preferences.focus_topics == ["支持代码生成的 Agent", "长期记忆"]
    assert restarted.config.reader_preferences.download_directory == folder

    digest = ScriptedModel(LLMResponse(content="每日论文摘要"))
    await PaperStudioAgent(restarted, store, digest).run_turn(
        "执行今日推荐", kind="digest", record_user_message=False, source="schedule"
    )
    digest_messages, tools = digest.calls[0]
    assert "支持代码生成的 Agent" in digest_messages[0]["content"]
    assert "纯图像生成" in digest_messages[0]["content"]
    assert "优先给出关键实验数字" in digest_messages[0]["content"]
    assert folder not in digest_messages[0]["content"]
    assert not {"update_reader_preferences", "save_paper_to_library"} & tools


async def test_save_requested_paper_uses_remembered_directory_without_overwrite(tmp_path):
    config = ConfigManager(home_dir=tmp_path)
    store = StudioStore(config.data_dir / "studio.db")
    folder = tmp_path / "library"
    config.update_partial({"reader_preferences": {"download_directory": str(folder)}})
    paper_id = "2501.12345"
    cached = config.data_dir / "papers" / paper_id / f"{paper_id}.pdf"
    cached.parent.mkdir(parents=True)
    cached.write_bytes(b"%PDF-cache")
    model = ScriptedModel(
        LLMResponse(tool_calls=[ToolCall("download", "save_paper_to_library", {"paper_id": paper_id})]),
        LLMResponse(content="已保存。"),
        LLMResponse(tool_calls=[ToolCall("repeat", "save_paper_to_library", {"paper_id": paper_id})]),
        LLMResponse(content="保留已有文件。"),
    )
    agent = PaperStudioAgent(config, store, model)
    await agent.run_turn(f"下载 {paper_id} 到我的论文库")
    saved = folder / cached.name
    assert saved.read_bytes() == b"%PDF-cache"
    assert "save_paper_to_library" in model.calls[0][1]
    assert str(saved) in model.calls[1][0][-1]["content"]
    cached.write_bytes(b"%PDF-new")
    await agent.run_turn(f"再次保存 {paper_id}")
    assert saved.read_bytes() == b"%PDF-cache"
    assert '"already_exists": true' in model.calls[3][0][-1]["content"]


async def test_ordinary_questions_and_inferred_paths_do_not_change_memory(tmp_path: Path):
    config = ConfigManager(home_dir=tmp_path)
    store = StudioStore(config.data_dir / "studio.db")
    model = ScriptedModel(
        LLMResponse(tool_calls=[ToolCall("wrong", "update_reader_preferences", {"add_focus": ["VLM"]})]),
        LLMResponse(content="已解释原理。"),
        LLMResponse(tool_calls=[ToolCall("path", "update_reader_preferences", {"download_directory": "/tmp/guessed"})]),
        LLMResponse(content="请你提供完整目录。"),
    )
    agent = PaperStudioAgent(config, store, model)
    await agent.run_turn("解释一下 VLM 的原理")
    assert "update_reader_preferences" not in model.calls[0][1]
    assert "Tool unavailable" in model.calls[1][0][-1]["content"]
    await agent.run_turn("请记住以后把论文下载到我之前提到的目录")
    assert "must appear" in model.calls[3][0][-1]["content"]
    preferences = config.reload().reader_preferences
    assert not preferences.focus_topics and not preferences.download_directory
