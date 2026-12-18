"""Exercise visual evidence through the unified agent and chat-completions transport."""

import base64
import json

import fitz
import httpx
from fastapi.testclient import TestClient

from papers_studio.api.app import create_app
from papers_studio.config.manager import ConfigManager
from papers_studio.domain.models import PaperRecord
from papers_studio.llm.client import LLMClient
from papers_studio.tools.paper_evidence import ReadPaperEvidenceTool


def test_chat_agent_reads_native_table_and_sends_page_image(tmp_path):
    config = ConfigManager(home_dir=tmp_path)
    config.update_partial({"parser": {"engine": "pymupdf"}})
    config.upsert_model(config.config.models["ollama-local"].model_copy(
        update={"context_window": 24576, "max_tokens": 3123}))
    config.update_partial({"vision_model": "ollama-local", "schedule": {"enabled": False}})
    app = create_app(config)
    agent = app.state.agent
    pdf = config.data_dir / "papers" / "2501.12345" / "paper.pdf"
    pdf.parent.mkdir(parents=True)
    with fitz.open() as document:
        page = document.new_page()
        page.insert_text((60, 90), "Table 1. Accuracy")
        for x in (60, 160, 260):
            page.draw_line((x, 110), (x, 190))
        for y in (110, 150, 190):
            page.draw_line((60, y), (260, y))
        for point, text in [
            ((70, 140), "Method"), ((170, 140), "Accuracy"),
            ((70, 180), "Ours"), ((170, 180), "95.2%"),
        ]:
            page.insert_text(point, text)
        document.save(pdf)
    agent.store.upsert_papers([PaperRecord(paper_id="2501.12345", title="Sample", local_pdf_path=str(pdf))])

    requests = []

    def respond(request):
        payload = json.loads(request.content)
        requests.append(payload)
        if len(requests) == 1:
            names = {item["function"]["name"] for item in payload["tools"]}
            assert agent.tools.get("playwright_web_search") is not None
            assert "playwright_web_search" not in names
            assert "read_paper_evidence" in names
            message = {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": call_id,
                        "type": "function",
                        "function": {"name": "read_paper_evidence", "arguments": json.dumps(args)},
                    }
                    for call_id, args in [
                        ("index", {"paper_id": "2501.12345"}),
                        ("page", {"paper_id": "2501.12345", "page": 1, "visual_question": "Check Table 1"}),
                    ]
                ],
            }
        elif len(requests) == 2:
            assert payload["model"] == config.config.models["ollama-local"].model
            assert request.url.path == "/api/chat"
            assert payload["think"] is False
            assert payload["options"]["num_ctx"] == 24576
            assert payload["options"]["num_predict"] == 3123
            assert "最多输出 3123 tokens" in payload["messages"][0]["content"]
            assert base64.b64decode(payload["messages"][-1]["images"][0]).startswith(b"\xff\xd8")
            return httpx.Response(200, json={"message": {"content": ""}})
        elif len(requests) == 3:
            assert payload["options"]["num_predict"] == 3123
            assert payload["options"]["num_ctx"] == 24576
            return httpx.Response(200, json={"message": {"content": "Table 1 reports 95.2% accuracy for Ours."}})
        else:
            index, evidence = (json.loads(m["content"]) for m in payload["messages"][-2:])
            assert index["captions"] == [{"page": 1, "captions": ["Table 1. Accuracy"]}]
            assert evidence["page"] == 1
            assert evidence["tables"][0]["rows"] == [["Method", "Accuracy"], ["Ours", "95.2%"]]
            assert evidence["visual_status"] == "ok"
            assert "95.2%" in evidence["visual_analysis"]
            message = {"role": "assistant", "content": "Table 1（PDF 第 1 页）：Ours 为 95.2%。"}
        return httpx.Response(200, json={"choices": [{"message": message}]})

    llm = LLMClient(transport=httpx.MockTransport(respond))
    agent.llm = llm
    evidence_tool = agent.tools.get("read_paper_evidence")
    evidence_tool.llm = llm
    config.upsert_model(config.config.models["deepseek-flash"].model_copy(update={"api_key": "test-key"}))

    with TestClient(app) as client:
        response = client.post(
            "/api/v1/session/chat/stream",
            json={"message": "解释 2501.12345 的 Table 1", "use_web_search": False},
        )
    assert "event: done" in response.text
    assert "95.2%" in response.text
    assert len(requests) == 4


async def test_evidence_keeps_page_text_without_configured_vision_model(tmp_path):
    config = ConfigManager(home_dir=tmp_path)
    config.update_partial({"parser": {"engine": "pymupdf"}})
    agent = create_app(config).state.agent
    pdf = config.data_dir / "papers" / "paper.pdf"
    pdf.parent.mkdir()
    with fitz.open() as document:
        document.new_page().insert_text((60, 90), "Figure 1. Outline")
        document.save(pdf)
    agent.store.upsert_papers([PaperRecord(paper_id="sample", title="Sample", local_pdf_path=str(pdf))])
    evidence = await agent.tools.execute(
        "read_paper_evidence", {"paper_id": "sample", "page": 1, "visual_question": "Read Figure 1"}
    )
    assert evidence.success
    assert evidence.data["visual_status"] == "unavailable"
    assert evidence.data["image_markdown"].startswith("![PDF 第 1 页")
    assert "Figure 1. Outline" in evidence.data["text"]


def test_figure_panel_crop_excludes_neighboring_columns(tmp_path):
    pdf = tmp_path / "panels.pdf"
    with fitz.open() as document:
        page = document.new_page(width=600, height=800)
        page.draw_rect((60, 80, 540, 340))
        for x, title in [(120, "(a) Memora"), (280, "(b) EverMemOS"), (430, "(c) RAW-RAG")]:
            page.insert_text((x, 105), title)
        page.insert_text((65, 355), "Figure 3 | Memory systems")
        document.save(pdf)
        rect, panels, matched = ReadPaperEvidenceTool._figure_region(page, "3", "EverMemOS")
        assert panels == ["(a) Memora", "(b) EverMemOS", "(c) RAW-RAG"]
        assert matched and 170 < rect.x0 < 280 and 340 < rect.x1 < 430

    result, image = ReadPaperEvidenceTool._read_pdf(
        pdf, 1, 1, True, "3", visual_question="Where does the EverMemOS no arrow point?"
    )
    assert result.data["panel_crop_matched"]
    assert result.data["visual_scope"] == "Figure 3，子图 b"
    cropped = fitz.Pixmap(base64.b64decode(image.split(",", 1)[1]))
    assert cropped.width < cropped.height


async def test_ollama_chat_and_remote_vision_use_their_respective_protocols():
    from papers_studio.config.schema import ModelProfile

    local = ModelProfile(
        id="local", label="Ollama", provider="ollama", model="chat", base_url="http://localhost:11434"
    )
    remote = ModelProfile(
        id="remote", label="Remote", provider="openai_compatible", model="vision",
        base_url="https://example.test/v1", api_key="test-remote-key",
    )
    image = "data:image/jpeg;base64,ZmFrZQ=="
    calls = []

    def respond(request):
        calls.append(request.url.host)
        payload = json.loads(request.content)
        assert request.url.path == "/v1/chat/completions"
        if request.url.host == "localhost":
            assert payload["model"] == "chat" and payload["tools"]
        else:
            assert request.headers["authorization"] == "Bearer test-remote-key"
            assert payload["max_tokens"] == remote.max_tokens
            assert f"最多输出 {remote.max_tokens} tokens" in payload["messages"][0]["content"][0]["text"]
            assert payload["model"] == "vision"
            assert payload["messages"][0]["content"][1]["image_url"]["url"] == image
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    llm = LLMClient(transport=httpx.MockTransport(respond))
    tools = [{"type": "function", "function": {"name": "read_paper_evidence"}}]
    assert (await llm.complete(local, [{"role": "user", "content": "Read the paper"}], tools=tools)).content == "ok"
    assert await llm.inspect_image(remote, "Read Figure 3", image) == "ok"
    assert calls == ["localhost", "example.test"]


async def test_anthropic_connection_translates_agent_tools_and_images():
    from papers_studio.config.schema import ModelProfile

    profile = ModelProfile(
        id="remote", label="Remote", provider="anthropic_compatible", model="claude",
        base_url="https://gateway.test/v1/messages", api_key="test-key",
    )
    requests = []

    def respond(request):
        assert request.url.path == "/v1/messages"
        assert request.headers["x-api-key"] == "test-key"
        assert request.headers["anthropic-version"] == "2023-06-01"
        assert "authorization" not in request.headers
        payload = json.loads(request.content)
        requests.append(payload)
        if len(requests) == 1:
            assert payload["system"] == "Use paper evidence"
            assert payload["tools"][0]["input_schema"] == {"type": "object"}
            assert payload["messages"] == [{"role": "user", "content": [{"type": "text", "text": "Read Figure 3"}]}]
            blocks = [{"type": "tool_use", "id": "toolu_1", "name": "read_paper_evidence", "input": {"page": 4}}]
        elif len(requests) == 2:
            tool_use, tool_result = payload["messages"][-2:]
            assert tool_use["content"][0]["input"] == {"page": 4}
            assert tool_result["content"] == [{"type": "tool_result", "tool_use_id": "toolu_1", "content": "page 4"}]
            blocks = [{"type": "text", "text": "Found it"}]
        else:
            assert payload["max_tokens"] == profile.max_tokens
            assert f"最多输出 {profile.max_tokens} tokens" in payload["messages"][0]["content"][0]["text"]
            assert payload["messages"][0]["content"][1] == {
                "type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": "ZmFrZQ=="}
            }
            blocks = [{"type": "text", "text": "Rewrite"}]
        return httpx.Response(200, json={"content": blocks})

    llm = LLMClient(transport=httpx.MockTransport(respond))
    messages = [{"role": "system", "content": "Use paper evidence"}, {"role": "user", "content": "Read Figure 3"}]
    tools = [{"type": "function", "function": {"name": "read_paper_evidence", "parameters": {"type": "object"}}}]
    result = await llm.complete(profile, messages, tools=tools)
    assert result.tool_calls[0].arguments == {"page": 4}
    messages.extend([
        {"role": "assistant", "tool_calls": [{"id": "toolu_1", "function": {
            "name": "read_paper_evidence", "arguments": '{"page": 4}',
        }}]},
        {"role": "tool", "tool_call_id": "toolu_1", "content": "page 4"},
    ])
    assert (await llm.complete(profile, messages, tools=tools)).content == "Found it"
    assert await llm.inspect_image(profile, "Follow the arrow", "data:image/jpeg;base64,ZmFrZQ==") == "Rewrite"


async def test_paper_image_can_be_embedded_without_a_vision_model(tmp_path):
    config = ConfigManager(home_dir=tmp_path)
    config.update_partial({"parser": {"engine": "pymupdf"}})
    app = create_app(config)
    agent = app.state.agent
    pdf = config.data_dir / "papers" / "sample" / "sample.pdf"
    pdf.parent.mkdir(parents=True)
    with fitz.open() as document:
        document.new_page().draw_rect((60, 60, 230, 190))
        document.save(pdf)
    agent.store.upsert_papers([PaperRecord(paper_id="sample", title="Sample", local_pdf_path=str(pdf))])

    args = {"paper_id": "sample", "page": 1, "include_image": True}
    result = await agent.tools.execute("read_paper_evidence", args)
    assert result.success
    embed = result.data["image_markdown"]
    assert embed.startswith("![PDF 第 1 页")
    url = embed.split("](", 1)[1][:-1]
    with TestClient(app) as client:
        response = client.get(url)
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/jpeg"
    assert response.content.startswith(b"\xff\xd8")
    repeated = await agent.tools.execute("read_paper_evidence", args)
    assert repeated.data["image_markdown"] == embed


def test_numbered_table_scope_excludes_neighboring_figure(tmp_path):
    pdf = tmp_path / "two-columns.pdf"
    with fitz.open() as document:
        document.new_page(width=600, height=800)
        page = document.new_page(width=600, height=800)
        page.insert_text((50, 95), "Table 2. Harness cost and success")
        page.insert_text((54, 111), "Model   Cost   Gap")
        page.insert_text((54, 127), "Luna     5.1x    +2.2")
        page.insert_text((54, 165), "Unrelated paragraph below.")
        page.draw_rect((325, 80, 540, 158))
        page.insert_text((345, 125), "Pooled 15.9")
        page.insert_text((325, 177), "Figure 4. Success")
        document.save(pdf)

    result, _ = ReadPaperEvidenceTool._read_pdf(pdf, 1, 1, True, table="2")
    assert result.data["page"] == 2 and result.data["requested_page"] == 1
    assert result.data["visual_scope"] == "Table 2"
    assert result.data["target_crop_matched"]
    assert "5.1x" in result.data["text"]
    assert "15.9" not in result.data["text"]
    assert "Unrelated" not in result.data["text"]

    result, _ = ReadPaperEvidenceTool._read_pdf(pdf, 1, 1, False, figure="4")
    assert result.data["target_crop_matched"]
    assert "15.9" in result.data["text"]
    assert "5.1x" not in result.data["text"]
    assert result.data["tables"] == []


async def test_layout_cache_and_page_assets(tmp_path, monkeypatch):
    from pathlib import Path
    from papers_studio.knowledge.pdf_parser import PaddlePDFParser

    class Layout:
        def predict(self, path):
            return [{"boxes": [
                {"label": "figure", "coordinate": [10, 10, 120, 120]},
                {"label": "table", "coordinate": [130, 10, 300, 120]},
            ]}]

    monkeypatch.setattr(PaddlePDFParser, "_init_layout_detector", lambda self: Layout())
    cfg = ConfigManager(home_dir=tmp_path)
    cfg.update_partial({"reader_preferences": {"download_directory": str(tmp_path)},
                        "parser": {"dpi": 72, "enable_ocr": "false"}})
    with fitz.open() as pdf:
        for n in range(3):
            pdf.new_page().insert_text((20, 50), f"Figure {n+1}. Test")
        pdf.save(tmp_path / "Local.pdf")
    tools = create_app(cfg).state.agent.tools
    args = {"library_path": "Local.pdf"}
    parsed = await tools.execute("parse_paper_pdf", args)
    assert parsed.success and not parsed.data["cached"]
    assert parsed.data["engine_used"] == "paddle+pymupdf"
    assert len(parsed.data["figure_urls"]) == len(parsed.data["table_urls"]) == 3
    with monkeypatch.context() as patch:
        def reject(*args, **kwargs):
            raise AssertionError("Reopened PDF")
        patch.setattr(fitz, "open", reject)
        batch = await tools.execute("read_paper_evidence", dict(args, text_pages=2, markdown=True))
        assert batch.data["next_start_page"] == 3
        assert "![Figure]" in batch.data["text"] and "Figure 3." not in batch.data["text"]
        page = await tools.execute("read_paper_evidence", dict(args, page=1, include_image=True))
        assert page.data["cached"] and page.data["image_markdown"]
        for asset in page.data["parsed_figures"] + page.data["parsed_tables"]:
            crop = await tools.execute("read_paper_evidence", dict(args, page=1, asset=asset, include_image=True))
            assert crop.data["target_crop_matched"] and crop.data["image_markdown"]
    Path(parsed.data["ir_path"]).write_text("[]")
    assert not (await tools.execute("parse_paper_pdf", args)).data["cached"]
    cfg.update_partial({"parser": {"engine": "pymupdf"}})
    assert (await tools.execute("parse_paper_pdf", args)).data["engine_used"] == "pymupdf"


def test_paddle_text_first_with_per_page_fallback(tmp_path, monkeypatch):
    from papers_studio.config.schema import ParserConfig
    from papers_studio.knowledge.pdf_parser import PaddlePDFParser

    class OCR:
        def predict(self, path):
            if path.endswith("002.png"):
                raise RuntimeError("page failed")
            if path.endswith("003.png"):
                return [{"rec_texts": [" "]}]
            return [{"rec_texts": ["short OCR"], "rec_boxes": [[10, 10, 100, 40]]}]

    parser = PaddlePDFParser(ParserConfig(dpi=72))
    monkeypatch.setattr(parser, "_init_layout_detector", lambda: None)
    monkeypatch.setattr(parser, "_init_ocr_engine", OCR)
    pdf = tmp_path / "paper.pdf"
    with fitz.open() as doc:
        for _ in range(4):
            doc.new_page().insert_text((20, 60), "Native " * 15)
        doc.save(pdf)
    native = parser._extract_native_text
    calls = []

    def record(page):
        calls.append(page.number)
        return native(page)

    monkeypatch.setattr(parser, "_extract_native_text", record)
    result = parser.parse(pdf, tmp_path / "parsed")
    pages = json.loads(result.ir_path.read_text())["pages"]
    assert calls == [1, 2]
    assert [p["text_source"] for p in pages] == ["paddleocr", "pymupdf", "pymupdf", "paddleocr"]
    assert pages[0]["text"] == "short OCR"
    assert result.markdown_text.count("short OCR") == 2
    monkeypatch.setattr(parser, "_init_ocr_engine", lambda: None)
    result = parser.parse(pdf, tmp_path / "fallback")
    assert result.engine_used == "pymupdf"
    assert calls[2:] == [0, 1, 2, 3]


async def test_vision_length_exhaustion_does_not_retry(tmp_path):
    import pytest
    from papers_studio.llm.client import LLMError

    profile = ConfigManager(home_dir=tmp_path).config.models["ollama-local"]
    calls = []

    def respond(request):
        calls.append(json.loads(request.content))
        return httpx.Response(200, json={
            "message": {"content": ""}, "done_reason": "length", "eval_count": profile.max_tokens,
        })

    llm = LLMClient(transport=httpx.MockTransport(respond))
    with pytest.raises(LLMError, match="length"):
        await llm.inspect_image(profile, "Read Figure 9", "data:image/jpeg;base64,ZmFrZQ==")
    assert len(calls) == 1
