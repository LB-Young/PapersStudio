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


def archive_intent(authorized: bool) -> LLMResponse:
    return LLMResponse(tool_calls=[ToolCall("intent", "report_archive_intent", {"authorized": authorized})])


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
    assert "update_reader_preferences" in tools
    assert "save_paper_to_library" not in tools


async def test_save_requested_paper_uses_remembered_directory_without_overwrite(tmp_path):
    from papers_studio.domain.models import PaperRecord

    config = ConfigManager(home_dir=tmp_path)
    store = StudioStore(config.data_dir / "studio.db")
    folder = tmp_path / "library"
    config.update_partial({"reader_preferences": {"download_directory": str(folder)}})
    paper_id = "2501.12345"
    cached = config.data_dir / "papers" / paper_id / f"{paper_id}.pdf"
    cached.parent.mkdir(parents=True)
    cached.write_bytes(b"%PDF-cache")
    store.upsert_papers([PaperRecord(paper_id=paper_id, title="Paper title")])
    model = ScriptedModel(
        LLMResponse(tool_calls=[ToolCall("download", "save_paper_to_library", {"paper_id": paper_id})]),
        LLMResponse(content="已保存。"),
        LLMResponse(tool_calls=[ToolCall("repeat", "save_paper_to_library", {"paper_id": paper_id})]),
        LLMResponse(content="保留已有文件。"),
    )
    agent = PaperStudioAgent(config, store, model)
    await agent.run_turn(f"下载 {paper_id} 到我的论文库")
    saved = folder / "remain_read/Paper title.pdf"
    assert saved.with_suffix(".md").is_file()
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
        LLMResponse(content="已解释原理。"),
        LLMResponse(tool_calls=[ToolCall("path", "update_reader_preferences", {"download_directory": "/tmp/guessed"})]),
        LLMResponse(content="请你提供完整目录。"),
    )
    agent = PaperStudioAgent(config, store, model)
    await agent.run_turn("解释一下 VLM 的原理")
    assert "update_reader_preferences" in model.calls[0][1]
    await agent.run_turn("请记住以后把论文下载到我之前提到的目录")
    assert "must appear" in model.calls[2][0][-1]["content"]
    preferences = config.reload().reader_preferences
    assert not preferences.focus_topics and not preferences.download_directory


async def test_discussion_title_notes_and_archive_lifecycle(tmp_path: Path):
    from papers_studio.domain.models import PaperRecord

    config = ConfigManager(home_dir=tmp_path)
    store = StudioStore(config.data_dir / "studio.db")
    pending = tmp_path / "papers_2026" / "remain_read"
    config.update_partial({"reader_preferences": {
        "download_directory": str(pending), "discussion_files_enabled": True,
    }})
    paper_id = "2612.05657"
    title = "HarnessTax: How Much Does the Harness Matter?"
    stored_title = "HarnessTax_ How Much Does the Harness Matter_"
    cache = config.data_dir / "papers" / paper_id / f"{paper_id}.pdf"
    cache.parent.mkdir(parents=True)
    cache.write_bytes(b"%PDF-test")
    store.upsert_papers([PaperRecord(paper_id=paper_id, title=title, local_pdf_path=str(cache))])
    model = ScriptedModel(
        LLMResponse(tool_calls=[
            ToolCall("pdf", "paper_discussion_files", {"action": "prepare", "paper_id": paper_id}),
            ToolCall("note", "paper_discussion_files", {
                "action": "note", "paper_id": paper_id, "markdown": "第 5 页支持第一条结论。",
            }),
            ToolCall("early", "paper_discussion_files", {"action": "archive", "paper_id": paper_id, "category": "编码 Agent"}),
        ]),
        archive_intent(False),
        LLMResponse(content="已保存 PDF 和笔记。"),
        LLMResponse(tool_calls=[
            ToolCall("note-retry", "paper_discussion_files", {
                "action": "note", "paper_id": paper_id, "markdown": "第 5 页支持第一条结论。",
            }),
            ToolCall("followup", "paper_discussion_files", {
                "action": "note", "paper_id": paper_id, "markdown": "补充讨论：成本倍率取自 Table 2。",
            }),
            ToolCall("archive", "paper_discussion_files", {"action": "archive", "paper_id": paper_id, "category": "编码 Agent"}),
        ]),
        archive_intent(True),
        LLMResponse(content="归档完成。"),
    )
    agent = PaperStudioAgent(config, store, model)
    await agent.run_turn("讨论 HarnessTax 的原图和第 5 页证据，暂不归档")
    migrated = cache.with_name(f"{stored_title}.pdf")
    assert not cache.exists()
    assert store.get_paper(paper_id).local_pdf_path == str(pending / migrated.name)
    assert (pending / f"{stored_title}.pdf").read_bytes() == migrated.read_bytes()
    notes = pending / f"{stored_title}.md"
    assert "第 5 页支持第一条结论" in notes.read_text()
    assert "还没有确认" in model.calls[2][0][-1]["content"]

    # The workflow survives a fresh Agent instance and a cleared conversation.
    store.clear_messages()
    agent = PaperStudioAgent(ConfigManager(home_dir=tmp_path), store, model)
    await agent.run_turn("这篇讨论结束，请把 HarnessTax 归档到编码 Agent")
    destination = pending.parent / "编码 Agent"
    assert (destination / f"{stored_title}.pdf").read_bytes() == migrated.read_bytes()
    archived_note = (destination / notes.name).read_text()
    assert archived_note.count("第 5 页支持第一条结论") == 1
    assert "补充讨论" in archived_note and title in archived_note
    assert not list(pending.iterdir())
    assert migrated.is_file()

    tool = agent.tools.get("paper_discussion_files")
    assert (await tool.execute("archive", paper_id, category="编码 Agent", archive_allowed=True)).success
    assert not (await tool.execute("archive", paper_id, category="../elsewhere", archive_allowed=True)).success


async def test_archive_collision_preserves_both_pending_files(tmp_path: Path):
    config = ConfigManager(home_dir=tmp_path)
    store = StudioStore(config.data_dir / "studio.db")
    pending = tmp_path / "papers" / "remain_read"
    config.update_partial({"reader_preferences": {
        "download_directory": str(pending), "discussion_files_enabled": True,
    }})
    cached = config.data_dir / "papers" / "2501.12345" / "2501.12345.pdf"
    cached.parent.mkdir(parents=True)
    cached.write_bytes(b"%PDF-test")
    agent = PaperStudioAgent(config, store, ScriptedModel())
    tool = agent.tools.get("paper_discussion_files")
    assert (await tool.execute("note", "2501.12345", title="Paper A", markdown="Discussion notes")).success
    destination = pending.parent / "Topic"
    destination.mkdir()
    (destination / "Paper A.md").write_text("An unrelated note")
    output = await tool.execute("archive", "2501.12345", category="Topic", archive_allowed=True)
    assert not output.success
    assert (pending / "Paper A.pdf").is_file()
    assert "Discussion notes" in (pending / "Paper A.md").read_text()
    assert (destination / "Paper A.md").read_text() == "An unrelated note"
    assert not (destination / "Paper A.pdf").exists()


async def test_create_and_list_empty_categories_without_a_paper(tmp_path: Path):
    config = ConfigManager(home_dir=tmp_path)
    store = StudioStore(config.data_dir / "studio.db")
    pending = tmp_path / "library" / "remain_read"
    pending.mkdir(parents=True)
    config.update_partial({"reader_preferences": {
        "download_directory": str(pending), "discussion_files_enabled": True,
    }})
    args = {"action": "create_categories", "categories": ["Agent-设计与评测", "效率与系统"]}
    model = ScriptedModel(
        LLMResponse(tool_calls=[ToolCall("blocked", "paper_discussion_files", args)]),
        LLMResponse(content="没有创建目录。"),
        LLMResponse(tool_calls=[ToolCall("create", "paper_discussion_files", args)]),
        LLMResponse(content="已创建。"),
    )
    agent = PaperStudioAgent(config, store, model)
    await agent.run_turn("列出我的分类")
    assert list(pending.parent.iterdir()) == [pending]
    await agent.run_turn("请预置论文分类目录 Agent-设计与评测、效率与系统。")
    tool = agent.tools.get("paper_discussion_files")
    categories = (await tool.execute("list_categories")).data["available_categories"]
    assert categories == ["Agent-设计与评测", "效率与系统"]
    assert all(not list((pending.parent / name).iterdir()) for name in categories)
    retry = await tool.execute(**args, category_creation_allowed=True)
    assert retry.success and retry.data["created_categories"] == []
    invalid = await tool.execute(
        "create_categories", categories=["其他", "../escape"], category_creation_allowed=True
    )
    assert not invalid.success and not (pending.parent / "其他").exists()


async def test_library_primitives_and_reopening_archived_paper(tmp_path: Path):
    config = ConfigManager(home_dir=tmp_path)
    store = StudioStore(config.data_dir / "studio.db")
    pending = tmp_path / "papers" / "remain_read"
    config.update_partial({"reader_preferences": {
        "download_directory": str(pending), "discussion_files_enabled": True,
    }})
    cached = config.data_dir / "papers" / "2501.12345" / "2501.12345.pdf"
    cached.parent.mkdir(parents=True)
    cached.write_bytes(b"%PDF-test")
    tools = PaperStudioAgent(config, store, ScriptedModel()).tools
    create = tools.get("create_markdown")
    write = tools.get("write_markdown")
    folder = tools.get("create_folder")
    move = tools.get("move_files")

    assert (await folder.execute(path="Notes", instruction="新建 Notes 文件夹")).success
    assert (await create.execute(path="Notes/reading.md", content="# Reading")).success
    assert not (await create.execute(path="Notes/reading.md", content="Should not replace")).success
    assert (await write.execute(path="Notes/reading.md", content="More notes")).success
    assert not (await write.execute(path="Notes/reading.md", content="No", replace=True)).success
    assert (pending.parent / "Notes" / "reading.md").read_text() == "# Reading\n\nMore notes"
    assert not (await tools.execute("create_markdown", {"path": "../escaped.md"})).success

    discussion = tools.get("paper_discussion_files")
    assert (await discussion.execute("note", "2501.12345", title="Paper A", markdown="Main discussion")).success
    assert not (await discussion.execute(
        "archive", "2501.12345", category="Notes"
    )).success
    assert (await discussion.execute("archive", "2501.12345", category="Notes", archive_allowed=True)).success
    files = ["Notes/Paper A.pdf", "Notes/Paper A.md"]
    assert not (await move.execute(sources=files, destination="remain_read", instruction="把 xxx 移回 remain_read")).success
    assert (await move.execute(
        sources=files, destination="remain_read", instruction="把 2501.12345 的 PDF 和笔记移回 remain_read"
    )).success

    reopened = await discussion.execute("prepare", "2501.12345")
    assert reopened.success
    assert reopened.data["category"] == ""
    assert Path(reopened.data["pdf_path"]).parent == pending
    assert "Main discussion" in (pending / "Paper A.md").read_text()
    assert not (pending.parent / files[0]).exists()


def test_desktop_library_can_manage_folders_and_files_through_api(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from papers_studio.api.app import create_app
    from papers_studio.api.library import DesktopLibrary

    cfg = ConfigManager(home_dir=tmp_path)
    library = tmp_path / "papers"
    cfg.update_partial({"reader_preferences": {"download_directory": str(library / "remain_read")}})
    assert cfg.reload().reader_preferences.download_directory == str(library)
    (library / ".example").mkdir(parents=True)
    trash = tmp_path / "mock-trash"
    trash.mkdir()
    monkeypatch.setattr(DesktopLibrary, "_trash", staticmethod(lambda path: path.rename(trash / path.name)))

    with TestClient(create_app(cfg)) as client:
        def change(action, path, **options):
            return client.post("/api/v1/library", headers={"X-Papers-Studio": "library"}, json={
                "action": action, "path": path, **options,
            })

        assert client.get("/api/v1/library").json()["root"] == str(library)
        assert change("folder", "remain_read").status_code == 200
        assert change("folder", "Methods").status_code == 200
        assert change("file", "remain_read/test.md").status_code == 200
        assert change("move", "remain_read/test.md", destination="Methods").status_code == 200
        assert change("move", "Methods", destination="remain_read").status_code == 200
        assert client.get("/api/v1/library", params={"path": "remain_read/Methods"}).json()["entries"][0]["name"] == "test.md"
        assert "remain_read/Methods" in client.get("/api/v1/library?folders=true").json()["folders"]
        assert change("trash", "remain_read/Methods/test.md").status_code == 200
        assert change("trash", "remain_read/Methods").status_code == 200
        assert (trash / "test.md").is_file()
        assert (trash / "Methods").is_dir()
        assert change("folder", "../outside").status_code == 400
        assert change("trash", "").status_code == 400
        assert client.post("/api/v1/library", json={"action": "folder", "path": "unauthorized"}).status_code == 403


async def test_desktop_move_updates_the_agent_paper_record(tmp_path):
    from papers_studio.api.library import DesktopLibrary

    cfg = ConfigManager(home_dir=tmp_path)
    root = tmp_path / "research"
    cfg.update_partial({"reader_preferences": {"download_directory": str(root), "discussion_files_enabled": True}})
    cached = cfg.data_dir / "papers" / "2501.12345" / "2501.12345.pdf"
    cached.parent.mkdir(parents=True)
    cached.write_bytes(b"%PDF-test")
    agent = PaperStudioAgent(cfg, StudioStore(cfg.data_dir / "studio.db"), ScriptedModel())
    tool = agent.tools.get("paper_discussion_files")
    assert (await tool.execute("note", "2501.12345", title="Paper", markdown="Original discussion")).success

    files = DesktopLibrary(cfg)
    files.change("folder", "Methods", "")
    files.change("move", "remain_read/Paper.pdf", "Methods")
    resumed = await tool.execute("note", "2501.12345", markdown="Follow-up discussion")
    assert resumed.success
    assert Path(resumed.data["pdf_path"]) == root / "Methods/Paper.pdf"
    assert "Follow-up discussion" in (root / "remain_read/Paper.md").read_text()

    files.change("move", "remain_read/Paper.md", "Methods")
    files.change("folder", "Archive", "")
    files.change("move", "Methods", "Archive")
    reopened = await tool.execute("prepare", "2501.12345")
    assert reopened.success
    assert reopened.data["category"] == "Archive/Methods"
    assert Path(reopened.data["note_path"]) == root / "Archive/Methods/Paper.md"


def test_library_preview_and_markdown_save_protect_existing_files(tmp_path):
    import fitz
    from fastapi.testclient import TestClient

    from papers_studio.api.app import create_app

    config = ConfigManager(home_dir=tmp_path)
    library = tmp_path / "library"
    library.mkdir()
    config.update_partial({"reader_preferences": {"download_directory": str(library)}})
    md = library / "Notes.md"
    md.write_text("# Original", encoding="utf-8")
    with fitz.open() as document:
        document.new_page()
        document.new_page()
        document.save(library / "Paper.pdf")

    with TestClient(create_app(config)) as client:
        url = "/api/v1/library/document"
        pdf = client.get(url, params={"path": "Paper.pdf"}).json()
        assert pdf == {"kind": "pdf", "pages": 2, "page_sizes": [[595, 842], [595, 842]]}
        page = client.get(f"{url}/page", params={"path": "Paper.pdf", "page": 2})
        assert page.headers["content-type"] == "image/png"
        assert page.content.startswith(b"\x89PNG")
        assert client.get(f"{url}/page", params={"path": "Paper.pdf", "page": 3}).status_code == 400
        assert client.get(url, params={"path": "../config.toml"}).status_code == 400

        current = client.get(url, params={"path": "Notes.md"}).json()
        payload = {"path": "Notes.md", "content": "# Updated", "revision": current["revision"]}
        assert client.put(url, json=payload).status_code == 403
        headers = {"X-Papers-Studio": "library"}
        saved = client.put(url, json=payload, headers=headers)
        assert saved.status_code == 200
        assert saved.json()["revision"] != current["revision"]
        assert md.read_text() == "# Updated"
        assert client.put(url, json=payload, headers=headers).status_code == 409
        assert md.read_text() == "# Updated"


async def test_archive_can_use_a_category_supplied_in_the_next_turn(tmp_path):
    from papers_studio.domain.models import PaperRecord

    config = ConfigManager(home_dir=tmp_path)
    root = tmp_path / "library"
    config.update_partial({"reader_preferences": {
        "download_directory": str(root), "discussion_files_enabled": True,
    }})
    store = StudioStore(config.data_dir / "studio.db")
    paper_id = "2612.05657"
    cache = config.data_dir / "papers" / paper_id / f"{paper_id}.pdf"
    cache.parent.mkdir(parents=True)
    cache.write_bytes(b"%PDF-test")
    store.upsert_papers([PaperRecord(paper_id=paper_id, title="HarnessTax: A Paper", local_pdf_path=str(cache))])
    archive = LLMResponse(tool_calls=[ToolCall("archive", "paper_discussion_files", {
        "action": "archive", "paper_id": paper_id, "category": "Agent-设计与评测",
    })])
    model = ScriptedModel(
        LLMResponse(content="请指定归档分类。"), archive, archive_intent(False), LLMResponse(content="无法归档。"),
        LLMResponse(content="已为 HarnessTax 更新笔记。"),
        LLMResponse(content="请指定归档分类。"), archive, archive_intent(True), LLMResponse(content="已归档。"),
    )
    agent = PaperStudioAgent(config, store, model)
    await agent.tools.execute("paper_discussion_files", {"action": "note", "paper_id": paper_id, "markdown": "Notes"})
    await agent.run_turn("把 xxx 归档")
    await agent.run_turn("Agent-设计与评测")
    assert list((root / "remain_read").glob("*.pdf"))
    assert "还没有确认" in model.calls[3][0][-1]["content"]
    await agent.run_turn("继续补充论文笔记")
    await agent.run_turn("这篇存一下档吧")
    result = await agent.run_turn("Agent-设计与评测\n吧")
    assert result.metadata["archive_completed"]
    import json
    semantic_input = json.loads(model.calls[-2][0][-1]["content"])
    assert semantic_input["current_user_message"] == "Agent-设计与评测\n吧"
    assert any(item["content"] == "这篇存一下档吧" for item in semantic_input["recent_conversation"])
    assert list((root / "Agent-设计与评测").glob("*.pdf"))
    assert not list((root / "remain_read").glob("*.pdf"))


async def test_recent_verified_paper_survives_followup_and_note_prepend(tmp_path):
    from papers_studio.domain.models import PaperRecord

    cfg = ConfigManager(home_dir=tmp_path)
    root = tmp_path / "library"
    cfg.update_partial({"reader_preferences": {"download_directory": str(root), "discussion_files_enabled": True}})
    store = StudioStore(cfg.data_dir / "studio.db")
    paper_id = "2610.30755"
    cache = cfg.data_dir / "papers" / paper_id / f"{paper_id}.pdf"
    cache.parent.mkdir(parents=True)
    cache.write_bytes(b"%PDF-test")
    store.upsert_papers([PaperRecord(paper_id=paper_id, title=paper_id, local_pdf_path=str(cache))])
    agent = PaperStudioAgent(cfg, store, ScriptedModel(LLMResponse(content="继续处理这篇。")))
    title = "Is Complex Agentic Memory Always Needed? Naive RAG Is Stronger Than We Thought"
    result = await agent.tools.execute("paper_discussion_files", {
        "action": "note", "paper_id": paper_id, "title": title, "markdown": "详细分析",
    })
    assert result.success
    assert store.find_papers("Complex Agentic Memory Naive RAG")[0].paper_id == paper_id
    store.append_message(role="assistant", content="已读原文。", kind="chat",
                         metadata={"source": "api", "discussion_paper_ids": [paper_id]})
    store.append_message(role="assistant", content="这是通俗解析。", kind="chat", metadata={"source": "api"})
    await agent.run_turn("就刚刚讨论的这篇继续")
    assert paper_id in agent.llm.calls[0][0][0]["content"]

    note = Path(result.data["note_path"])
    written = await agent.tools.execute("write_markdown", {
        "path": note.relative_to(root).as_posix(), "content": "## 通俗解析\n\n简洁说明", "prepend": True,
    })
    assert written.success
    assert note.read_text().startswith("## 通俗解析")
    assert "详细分析" in note.read_text()


async def test_manual_and_discussion_exports_use_a_verified_title(tmp_path):
    import httpx

    from papers_studio.knowledge.downloader import PaperDownloader

    config = ConfigManager(home_dir=tmp_path)
    store = StudioStore(config.data_dir / "studio.db")
    library = tmp_path / "library"
    config.update_partial({"reader_preferences": {"download_directory": str(library)}})
    paper_id = "2501.12345"
    cached = config.data_dir / "papers" / paper_id / f"{paper_id}.pdf"
    cached.parent.mkdir(parents=True)
    cached.write_bytes(b"%PDF-test")
    def respond(request):
        assert request.url.path == f"/abs/{paper_id}"
        return httpx.Response(200, text='<meta name="citation_title" content="A Paper: Methods">')

    downloader = PaperDownloader(config.config.network, transport=httpx.MockTransport(respond))
    agent = PaperStudioAgent(config, store, ScriptedModel(), downloader=downloader)
    saved = await agent.tools.execute("save_paper_to_library", {"paper_id": paper_id})
    assert saved.success and (library / "remain_read/A Paper_ Methods.pdf").is_file()
    assert not (library / "A Paper_ Methods.pdf").exists()
    assert not (library / f"{paper_id}.pdf").exists()
    assert store.get_paper(paper_id).title == "A Paper: Methods"
    assert Path(store.get_paper(paper_id).local_pdf_path) == library / "remain_read/A Paper_ Methods.pdf"
    assert cached.read_bytes() == b"%PDF-test"
    config.update_partial({"reader_preferences": {"discussion_files_enabled": True}})
    noted = await agent.tools.execute("paper_discussion_files", {
        "action": "note", "paper_id": paper_id, "markdown": "Discussion",
    })
    assert noted.success
    assert (library / "remain_read/A Paper_ Methods.pdf").is_file()
    assert (library / "remain_read/A Paper_ Methods.md").is_file()


async def test_discussion_reuses_pending_pdf_ignoring_title_punctuation(tmp_path):
    from unittest.mock import AsyncMock

    config = ConfigManager(home_dir=tmp_path)
    library = tmp_path / "library"
    pending = library / "remain_read"
    pending.mkdir(parents=True)
    config.update_partial({"reader_preferences": {
        "download_directory": str(library), "discussion_files_enabled": True,
    }})
    store = StudioStore(config.data_dir / "studio.db")
    agent = PaperStudioAgent(config, store, ScriptedModel())
    tool = agent.tools.get("paper_discussion_files")
    tool.download.execute = AsyncMock(side_effect=AssertionError("PDF download must not run"))
    tool.download.downloader.lookup_arxiv_title = AsyncMock(return_value="Example: A Method?")
    original = pending / "EXAMPLE — A Method.PDF"
    original.write_bytes(b"%PDF-original")

    result = await tool.execute("prepare", "2501.12345")
    assert result.success
    assert result.data["library_path"] == f"remain_read/{original.name}"
    assert set(pending.iterdir()) == {original, original.with_suffix(".md")}
    tool.download.execute.assert_not_awaited()

    assert (await tool.execute("note", "2501.12345", markdown="Test notes")).success
    assert original.with_suffix(".md").is_file()
    result = await tool.execute("archive", "2501.12345", category="Notes", archive_allowed=True)
    assert result.success
    assert Path(result.data["pdf_path"]).read_bytes() == b"%PDF-original"
    assert not list(pending.iterdir())


async def test_only_discussed_papers_get_parse_artifacts(tmp_path):
    import fitz
    import httpx
    from papers_studio.knowledge.downloader import PaperDownloader

    config = ConfigManager(home_dir=tmp_path)
    library = tmp_path / "papers"
    config.update_partial({"reader_preferences": {"download_directory": str(library)},
                           "parser": {"engine": "pymupdf"}})
    store = StudioStore(config.data_dir / "studio.db")
    requests = []

    def respond(request):
        requests.append(request.url.path)
        with fitz.open() as doc:
            doc.new_page().insert_text((20, 40), request.url.path)
            return httpx.Response(200, content=doc.tobytes())

    downloader = PaperDownloader(config.config.network, transport=httpx.MockTransport(respond))
    tools = PaperStudioAgent(config, store, ScriptedModel(), downloader=downloader).tools
    for n, tool in enumerate(("download_paper_pdf", "save_paper_to_library")):
        result = await tools.execute(tool, {"paper_id": f"2501.1234{n}", "title": f"Paper {n}"})
        assert result.success
        assert result.data["library_path"] == f"remain_read/Paper {n}.pdf"
        assert Path(result.data["note_path"]).read_text().startswith(f"# Paper {n}")
    pending = library / "remain_read"
    assert set(library.iterdir()) == {pending}
    assert len(list(pending.iterdir())) == 4
    assert not list(config.data_dir.rglob("document.json"))
    assert not list((config.data_dir / "papers").glob("*"))
    assert not list((config.data_dir / "discussion_files").rglob("*.json"))
    queue = await tools.execute("list_reading_queue", {})
    assert [p["status"] for p in queue.data["papers"]] == ["待研读", "待研读"]
    note = pending / "Paper 0.md"
    note.write_text("My own notes")
    repeat = await tools.execute("download_paper_pdf", {"paper_id": "2501.12340"})
    assert repeat.data["already_exists"] and note.read_text() == "My own notes"
    assert len(requests) == 2
    first = await tools.execute("parse_paper_pdf", {"paper_id": "2501.12340"})
    assert first.success and not first.data["cached"]
    same = await tools.execute("read_paper_evidence", {"library_path": "remain_read/Paper 0.pdf", "page": 1})
    assert same.data["cached"] and same.data["ir_path"] == first.data["ir_path"]
    assert len(list((config.data_dir / "papers").iterdir())) == 1
    assert not list(config.data_dir.rglob("*.pdf"))
    second = await tools.execute("parse_paper_pdf", {"library_path": "remain_read/Paper 1.pdf"})
    assert second.success and second.data["ir_path"] != first.data["ir_path"]
    assert len(list(config.data_dir.rglob("document.json"))) == 2
    assert note.read_text() == "My own notes" and len(requests) == 2
    config.update_partial({"reader_preferences": {"discussion_files_enabled": True}})
    archived = await tools.execute("paper_discussion_files", {
        "action": "archive", "library_path": "remain_read/Paper 0.pdf",
        "category": "Methods", "archive_allowed": True,
    })
    assert archived.success
    assert Path(store.get_paper("2501.12340").local_pdf_path) == library / "Methods/Paper 0.pdf"
    assert (library / "Methods/Paper 0.md").read_text() == "My own notes"


async def test_agent_can_save_preferences_without_trigger_words(tmp_path):
    config = ConfigManager(home_dir=tmp_path)
    store = StudioStore(config.data_dir / "studio.db")
    model = ScriptedModel(
        LLMResponse(tool_calls=[ToolCall("memory", "update_reader_preferences", {
            "add_notes": ["每篇论文先讲直觉，再讲公式"],
        })]),
        LLMResponse(content="已保存。"),
    )
    await PaperStudioAgent(config, store, model).run_turn("每篇论文都先讲直觉，再讲公式。")
    assert all("update_reader_preferences" in tools for _, tools in model.calls)
    assert config.reload().reader_preferences.reading_notes == ["每篇论文先讲直觉，再讲公式"]
