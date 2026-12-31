"""Check the desktop presets through connection storage and HTTP serialization."""

import json
from pathlib import Path
from xml.etree import ElementTree

import httpx
import pytest
from fastapi.testclient import TestClient

from papers_studio.api.app import create_app
from papers_studio.config.manager import ConfigManager
from papers_studio.llm.client import LLMClient


@pytest.mark.parametrize("protocol", ["OpenAI", "Anthropic"])
async def test_zhongkey_connection(tmp_path, protocol):
    static = Path(__file__).resolve().parents[1] / "src/papers_studio/desktop/static"
    buttons = [ElementTree.fromstring(line.strip()) for line in
               (static / "index.html").read_text().splitlines() if "data-zhongkey-path" in line]
    preset = next(button.attrib for button in buttons if button.text == protocol)
    config = ConfigManager(home_dir=tmp_path)
    with TestClient(create_app(config)) as client:
        result = client.post("/api/v1/models/connections", json={
            "base_url": "https://www.zhongkey.com" + preset["data-zhongkey-path"],
            "label": protocol, "model": preset["data-model"],
            "api_key": "test-key", "context_window": 32768,
        })
        assert result.status_code == 200
        profile = config.reload().models[result.json()["id"]]

    def handle(request):
        assert json.loads(request.content)["model"] == preset["data-model"]
        if protocol == "Anthropic":
            assert str(request.url) == "https://www.zhongkey.com/v1/messages"
            assert request.headers["x-api-key"] == "test-key"
            return httpx.Response(200, json={"content": [{"type": "text", "text": "ok"}]})
        assert str(request.url) == "https://www.zhongkey.com/v1/chat/completions"
        assert request.headers["Authorization"] == "Bearer test-key"
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    llm = LLMClient(transport=httpx.MockTransport(handle))
    response = await llm.complete(profile, [{"role": "user", "content": "hello"}])
    assert response.content == "ok"
