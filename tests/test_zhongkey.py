"""Check the standard remote connections through connection storage and HTTP serialization."""

import json

import httpx
import pytest
from fastapi.testclient import TestClient

from papers_studio.api.app import create_app
from papers_studio.config.manager import ConfigManager
from papers_studio.llm.client import LLMClient


@pytest.mark.parametrize(("protocol", "path", "model"), [
    ("OpenAI", "/v1", "deepseek-v4.1-flash"),
    ("Anthropic", "/v1/messages", "deepseek-v4.1-flash-dsh"),
])
async def test_zhongkey_connection(tmp_path, protocol, path, model):
    config = ConfigManager(home_dir=tmp_path)
    with TestClient(create_app(config)) as client:
        result = client.post("/api/v1/models/connections", json={
            "base_url": "https://www.zhongkey.com" + path,
            "label": protocol, "model": model,
            "api_key": "test-key", "context_window": 32768,
        })
        assert result.status_code == 200
        profile = config.reload().models[result.json()["id"]]

    def handle(request):
        assert json.loads(request.content)["model"] == model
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
