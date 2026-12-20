"""LM Studio discovery and persistent model roles."""

from unittest.mock import AsyncMock

import httpx
from fastapi.testclient import TestClient

from papers_studio.api.app import create_app
from papers_studio.config.manager import ConfigManager
from papers_studio.llm import lmstudio


def test_lmstudio_roles(tmp_path, monkeypatch):
    catalog = lmstudio.model_catalog({"models": [
        {"type": "embedding", "key": "embed"},
        {"type": "llm", "key": "google/gemma-4-e4b", "max_context_length": 131072,
         "loaded_instances": [{"id": "gemma", "config": {"context_length": 32768}}],
         "capabilities": {"vision": True, "trained_for_tool_use": True}},
        {"type": "llm", "key": "text", "capabilities": {"trained_for_tool_use": True}},
    ]})
    assert set(catalog) == {"gemma", "text"}
    assert not catalog["text"]["loaded"]
    monkeypatch.setattr(lmstudio, "list_lmstudio_models", AsyncMock(return_value=catalog))
    monkeypatch.setattr("papers_studio.api.app.list_ollama_models", AsyncMock(return_value=[]))
    cfg = ConfigManager(home_dir=tmp_path)
    roles = dict.fromkeys(["active_model", "vision_model", "digest_model"], "lmstudio:gemma")
    with TestClient(create_app(cfg)) as client:
        assert client.get("/api/v1/models").json()["lmstudio_models"] == catalog
        assert client.put("/api/v1/models/roles", json=roles).status_code == 200
        saved = cfg.reload()
        assert saved.active_model == saved.digest_model == saved.vision_model == "lmstudio-gemma"
        profile = saved.resolve_model()
        assert profile.context_window == 32768 and profile.provider == "lmstudio"
        assert profile.model == "gemma"
        roles["vision_model"] = "lmstudio:text"
        assert client.put("/api/v1/models/roles", json=roles).status_code == 422
        assert cfg.reload().vision_model == "lmstudio-gemma"


def test_lmstudio_offline_does_not_block_ollama(tmp_path, monkeypatch):
    monkeypatch.setattr(lmstudio, "list_lmstudio_models", AsyncMock(side_effect=httpx.ConnectError("offline")))
    monkeypatch.setattr("papers_studio.api.app.list_ollama_models", AsyncMock(return_value=["local"]))
    with TestClient(create_app(ConfigManager(home_dir=tmp_path))) as client:
        data = client.get("/api/v1/models").json()
        assert data["lmstudio_error"] and data["discovered_ollama"] == ["local"]
        assert client.put("/api/v1/models/roles", json={"active_model": "lmstudio:no"}).status_code == 422
