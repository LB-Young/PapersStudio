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


def test_chat_agent_reads_native_table_and_sends_page_image(tmp_path):
    config = ConfigManager(home_dir=tmp_path)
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
            assert "tools" not in payload
            image_url = payload["messages"][-1]["content"][1]["image_url"]["url"]
            prefix, encoded = image_url.split(",", 1)
            assert prefix == "data:image/jpeg;base64"
            assert base64.b64decode(encoded).startswith(b"\xff\xd8")
            message = {"role": "assistant", "content": "Table 1 reports 95.2% accuracy for Ours."}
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
    assert len(requests) == 3


async def test_evidence_keeps_page_text_without_configured_vision_model(tmp_path):
    config = ConfigManager(home_dir=tmp_path)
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
    assert "Figure 1. Outline" in evidence.data["text"]
