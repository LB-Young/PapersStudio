"""Resume archived discussions with the original PDF, parsed evidence and user notes."""

import hashlib
import json
from unittest.mock import AsyncMock, Mock

import fitz
import pytest

from papers_studio.agent.runtime import PaperStudioAgent
from papers_studio.config.manager import ConfigManager
from papers_studio.domain.models import PaperRecord
from papers_studio.llm.client import LLMResponse, ToolCall
from papers_studio.storage.store import StudioStore


@pytest.mark.parametrize("legacy", [False, True])
async def test_archive_resume_preserves_evidence_and_notes(tmp_path, legacy):
    config = ConfigManager(home_dir=tmp_path)
    library = tmp_path / "library"
    pending = library / "remain_read"
    pending.mkdir(parents=True)
    config.update_partial({"reader_preferences": {
        "download_directory": str(library), "discussion_files_enabled": True,
    }, "parser": {"engine": "pymupdf"}})
    pdf = pending / "Example.pdf"
    with fitz.open() as doc:
        doc.new_page().insert_text((20, 40), "Evidence 42")
        doc.save(pdf)
    original = "上次的结论" + "旧" * 9000 + "下一步要核对表二"
    pdf.with_suffix(".md").write_text(original)
    store = StudioStore(config.data_dir / "test.db")
    pid = "2501.12345"
    store.upsert_papers([PaperRecord(paper_id=pid, title="Example", local_pdf_path=str(pdf))])
    agent = PaperStudioAgent(config, store, AsyncMock())
    parsed = await agent.tools.execute("parse_paper_pdf", {"library_path": "remain_read/Example.pdf"})
    assert parsed.success
    ir = next(config.data_dir.rglob("document.json"))
    if legacy:
        # Reproduce an installation where the first action after upgrading is archive.
        key = "library-" + hashlib.sha256(str(pdf).encode()).hexdigest()[:24]
        document = json.loads(ir.read_text())
        document["fingerprint"] = dict(version=3, source=str(pdf), size=pdf.stat().st_size,
                                       mtime_ns=pdf.stat().st_mtime_ns,
                                       parser_config=document["fingerprint"]["parser_config"])
        ir.write_text(json.dumps(document))
        ir.parent.parent.rename(ir.parent.parent.with_name(key))
        ir = next(config.data_dir.rglob("document.json"))
    else:
        assert (await agent.tools.execute("paper_discussion_files", {"action": "prepare", "paper_id": pid})).success
    archived = await agent.tools.execute("paper_discussion_files", {
        "action": "archive", "library_path": "remain_read/Example.pdf", "category": "Methods",
        "archive_allowed": True,
    })
    assert archived.success and archived.data["library_path"] == "Methods/Example.pdf"
    model = AsyncMock()
    model.complete.side_effect = [
        LLMResponse(tool_calls=[ToolCall("prepare", "paper_discussion_files", {"paper_id": pid, "action": "prepare"})]),
        LLMResponse(tool_calls=[ToolCall("read", "read_paper_evidence", {"paper_id": pid, "page": 1})]),
        LLMResponse(tool_calls=[ToolCall("note", "paper_discussion_files", {
            "action": "note", "paper_id": pid, "markdown": "补充结论 42",
        })]),
        LLMResponse(content="已补充"),
    ]
    resumed = PaperStudioAgent(ConfigManager(home_dir=tmp_path), StudioStore(store.db_path), model)
    resumed.downloader.download = AsyncMock(side_effect=AssertionError("unexpected download"))
    resumed.pdf_parser.parse = Mock(side_effect=AssertionError("unexpected parse"))
    result = await resumed.run_turn("接着讨论这篇并补充笔记", source="ui")
    note = json.loads(model.complete.await_args_list[1].args[1][-1]["content"])["discussion_note"]
    assert note["partial"] and note["path"] == "Methods/Example.md"
    assert "上次的结论" in note["excerpt"] and "下一步要核对表二" in note["excerpt"]
    evidence = json.loads(model.complete.await_args_list[2].args[1][-1]["content"])
    assert evidence["cached"] and evidence["ir_path"] == str(ir) and "Evidence 42" in evidence["text"]
    assert "discussion_note" not in evidence
    assert result.metadata["library_path"] == "Methods/Example.pdf"
    updated = (library / "Methods/Example.md").read_text()
    assert updated.startswith(original) and "补充结论 42" in updated
    assert not list(pending.iterdir())
    resumed.downloader.download.assert_not_awaited()
    resumed.pdf_parser.parse.assert_not_called()


async def test_archived_path_only_and_content_change(tmp_path):
    config = ConfigManager(home_dir=tmp_path)
    folder = tmp_path / "library/Methods"
    folder.mkdir(parents=True)
    config.update_partial({"reader_preferences": {"download_directory": str(folder.parent)},
                           "parser": {"engine": "pymupdf"}})
    pdf = folder / "Local.pdf"
    with fitz.open() as doc:
        doc.new_page().insert_text((30, 60), "Version one")
        doc.save(pdf)
    pdf.with_suffix(".md").write_text("上次笔记")
    llm = AsyncMock()
    llm.complete.side_effect = [
        LLMResponse(tool_calls=[ToolCall("parse", "parse_paper_pdf", {"library_path": "Methods/Local.pdf"})]),
        LLMResponse(content="继续"),
    ]
    agent = PaperStudioAgent(config, StudioStore(config.data_dir / "test.db"), llm)
    await agent.run_turn("继续讨论 Local", source="ui")
    result = json.loads(llm.complete.await_args.args[1][-1]["content"])
    assert result["discussion_note"]["excerpt"] == "上次笔记"
    pdf.rename(folder / "Moved.pdf")
    moved = await agent.tools.execute("parse_paper_pdf", {"library_path": "Methods/Moved.pdf"})
    assert moved.data["cached"] and moved.data["ir_path"] == result["ir_path"]
    with fitz.open() as doc:
        doc.new_page().insert_text((30, 60), "Version two")
        doc.save(folder / "Moved.pdf")
    changed = await agent.tools.execute("parse_paper_pdf", {"library_path": "Methods/Moved.pdf"})
    assert not changed.data["cached"] and "Version two" in changed.data["preview"]
