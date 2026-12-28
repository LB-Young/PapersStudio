"""Tests for FastAPI endpoints, FutureWork integration, and PDF parser."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock

import fitz
from fastapi.testclient import TestClient

from papers_studio.api.app import create_app
from papers_studio.config.manager import ConfigManager
from papers_studio.config.schema import ParserConfig
from papers_studio.domain.models import ChatMessage
from papers_studio.knowledge.pdf_parser import PaddlePDFParser


def test_pdf_parser_pymupdf_fallback_and_ir(tmp_path: Path) -> None:
    pdf_path = tmp_path / "sample.pdf"
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), "PapersStudio Test Paper\nMethod achieves 95.2% accuracy.")
    doc.save(pdf_path)
    doc.close()

    parser = PaddlePDFParser(ParserConfig(engine="pymupdf"))
    res = parser.parse(pdf_path, tmp_path / "out")
    assert res.page_count == 1
    assert res.markdown_path.is_file()
    assert res.ir_path.is_file()
    assert "95.2% accuracy" in res.markdown_text


def test_fastapi_endpoints_and_futurework_contract(tmp_path: Path) -> None:
    cfg_mgr = ConfigManager(home_dir=tmp_path)
    app = create_app(cfg_mgr)
    app.state.agent.run_turn = AsyncMock(
        return_value=ChatMessage(
            id="m1",
            role="assistant",
            content="这是来自 PapersStudio 的论文分析结果。",
            kind="chat",
        )
    )

    with TestClient(app) as client:
        r_health = client.get("/health")
        assert r_health.status_code == 200
        assert r_health.json()["status"] == "ok"

        r_models = client.get("/api/v1/models")
        assert r_models.status_code == 200
        assert r_models.json()["active_model"] == "deepseek-flash"

        r_switch = client.post("/api/v1/models/active", json={"model_id": "ollama-local"})
        assert r_switch.status_code == 200
        assert r_switch.json()["active_model"] == "ollama-local"

        r_fw = client.post(
            "/api/v1/futurework/agent",
            json={
                "protocol": "futurework-agent-v1",
                "agent_id": "papers_studio",
                "scope": {"type": "agent", "id": "papers_studio"},
                "message": "分析一下今天的论文",
                "history": [],
            },
        )
        assert r_fw.status_code == 200
        assert r_fw.json() == {"text": "这是来自 PapersStudio 的论文分析结果。"}

        # Saving API key from GUI persists to .env and updates has_key immediately
        r_save = client.post(
            "/api/v1/models?set_active=true",
            json={
                "id": "deepseek-flash",
                "label": "DeepSeek Flash",
                "provider": "deepseek",
                "model": "deepseek-flash",
                "base_url": "https://api.deepseek.com",
                "api_key_env": "TEST_DS_GUI_KEY",
                "api_key": "sk-gui-test-key",
            },
        )
        assert r_save.status_code == 200
        saved_ds = next(m for m in r_save.json()["models"] if m["id"] == "deepseek-flash")
        assert saved_ds["has_key"] is True
        assert (tmp_path / ".env").is_file()
        assert "TEST_DS_GUI_KEY=sk-gui-test-key" in (tmp_path / ".env").read_text(encoding="utf-8")


def test_layout_coordinates_are_serializable_with_numpy_scalars(tmp_path: Path, monkeypatch) -> None:
    import json

    import numpy as np

    pdf = tmp_path / "figure.pdf"
    with fitz.open() as document:
        document.new_page()
        document.save(pdf)

    class Layout:
        def predict(self, _path):
            return [{"boxes": [{"label": "figure", "coordinate": np.array([10, 20, 110, 120], dtype=np.float32)}]}]

    parser = PaddlePDFParser(ParserConfig(enable_ocr="false"))
    monkeypatch.setattr(parser, "_init_layout_detector", lambda: Layout())
    result = parser.parse(pdf, tmp_path / "out")
    assert result.figure_paths[0].is_file()
    ir = json.loads(result.ir_path.read_text())
    assert ir["pages"][0]["layout_items"][0]["coordinate"] == [10.0, 20.0, 110.0, 120.0]


def test_language_and_vision_profiles_can_use_either_backend(tmp_path: Path) -> None:
    cfg = ConfigManager(home_dir=tmp_path)
    app = create_app(cfg)
    profiles = {
        "local": {"provider": "ollama", "model": "qwen3-vl:2b", "base_url": "http://127.0.0.1:11434"},
        "remote": {"provider": "openai_compatible", "model": "vision-chat", "base_url": "https://example.test/v1"},
    }

    with TestClient(app) as client:
        for profile_id, profile in profiles.items():
            response = client.post("/api/v1/models?set_active=false", json={"id": profile_id, **profile})
            assert response.status_code == 200
            assert response.json()["active_model"] == "deepseek-flash"

        for language, vision in (("local", "remote"), ("remote", "local")):
            response = client.patch("/api/v1/config", json={"active_model": language, "vision_model": vision})
            assert response.status_code == 200
            persisted = cfg.reload()
            assert persisted.resolve_model().id == language
            assert persisted.vision_model == vision

        response = client.patch("/api/v1/config", json={"active_model": "local", "vision_model": "missing"})
        assert response.status_code == 422
        assert cfg.config.active_model == "remote"
        assert cfg.config.vision_model == "local"


def test_assign_discovered_ollama_models_without_manual_profiles(tmp_path: Path, monkeypatch) -> None:
    from papers_studio.api import app as app_module

    caps = {
        "qwen3:8b": ["completion", "tools"],
        "qwen3-vl:2b": ["completion", "vision", "tools"],
        "nomic-embed-text:latest": ["embedding"],
    }
    monkeypatch.setattr(app_module, "list_ollama_models", AsyncMock(return_value=list(caps)))
    monkeypatch.setattr(
        app_module, "ollama_model_capabilities", AsyncMock(side_effect=lambda _url, names: {n: caps[n] for n in names})
    )
    cfg = ConfigManager(home_dir=tmp_path)
    with TestClient(create_app(cfg)) as client:
        data = client.get("/api/v1/models?include_capabilities=true").json()
        assert data["ollama_capabilities"] == caps
        response = client.put(
            "/api/v1/models/roles",
            json={"active_model": "ollama:qwen3:8b", "vision_model": "ollama:qwen3-vl:2b"},
        )
        assert response.status_code == 200
        assert response.json() == {"active_model": "ollama-qwen3-8b", "vision_model": "ollama-qwen3-vl-2b"}
        assert cfg.reload().resolve_model().model == "qwen3:8b"
        assert cfg.config.models[cfg.config.vision_model].model == "qwen3-vl:2b"

        response = client.put(
            "/api/v1/models/roles",
            json={"active_model": "deepseek-flash", "vision_model": "ollama:nomic-embed-text:latest"},
        )
        assert response.status_code == 422
        assert cfg.config.active_model == "ollama-qwen3-8b"


def test_save_remote_connection_with_alias_context_and_key(tmp_path: Path) -> None:
    cfg = ConfigManager(home_dir=tmp_path)
    with TestClient(create_app(cfg)) as client:
        fields = {
            "base_url": "https://gateway.test/v1/messages", "model": "claude",
            "api_key": "test-key", "context_window": 128000, "label": "论文视觉",
        }
        response = client.post("/api/v1/models/connections", json=fields)
        assert response.status_code == 200
        profile_id = response.json()["id"]
        profile = cfg.reload().models[profile_id]
        assert profile.provider == "anthropic_compatible"
        assert profile.label == "论文视觉"
        assert profile.context_window == 128000
        assert profile.api_key == "" and cfg.has_api_key(profile)
        assert cfg.config.active_model == "deepseek-flash"
        response = client.post("/api/v1/models/connections", json={
            **fields, "profile_id": profile_id, "label": "新别名", "api_key": "",
        })
        assert response.json()["id"] == profile_id
        assert cfg.reload().models[profile_id].api_key_env == profile.api_key_env


def test_system_settings_defaults_validation_and_live_updates(tmp_path):
    config = ConfigManager(home_dir=tmp_path)
    config.update_partial({"schedule": {"enabled": False}})
    app = create_app(config)
    with TestClient(app) as client:
        defaults = client.get("/api/v1/config/defaults").json()
        assert defaults["agent"]["max_steps"] == 100
        assert "models" not in defaults and "reader_preferences" not in defaults
        patch = {
            "agent": {"max_steps": 37, "compaction_percent": 75, "preserve_turns": 4},
            "search": {"engine": "google", "max_results": 9},
            "network": {"request_timeout": 66},
            "digest": {"fetch_limit": 90, "target_min": 4, "target_max": 7},
        }
        assert client.patch("/api/v1/config", json=patch).is_success
        agent = app.state.agent
        assert agent.max_steps == 37
        assert agent.source.digest_config.fetch_limit == 90
        assert agent.web_searcher.search_config.max_results == 9
        assert agent.downloader.network_config.request_timeout == 66
        assert agent.web_searcher.network_config.request_timeout == 66
        history = [ChatMessage(id=str(i), role="user", content=f"{i} hello") for i in range(2)]
        messages = agent._build_initial_messages("test", history)
        assert len(messages) == 4 and messages[1]["content"] == "0 hello"
        assert "精选 4 至 7 篇" in messages[0]["content"]
        for invalid in ({"agent": {"max_steps": 0}}, {"digest": {"target_min": 9}},
                        {"schedule": {"timezone": "invalid"}}, {"parser": {"dpi": 0}}):
            assert client.patch("/api/v1/config", json=invalid).status_code == 422
        assert config.reload().agent.max_steps == 37
        assert config.config.digest.target_min == 4
        assert config.config.agent.compaction_percent == 75
        assert config.config.agent.preserve_turns == 4


def test_per_model_parameters_and_digest_role(tmp_path):
    config = ConfigManager(home_dir=tmp_path)
    config.update_partial({"schedule": {"enabled": False}})
    with TestClient(create_app(config)) as client:
        settings = {"temperature": 0, "max_tokens": 11000, "timeout_seconds": 180}
        url = "/api/v1/models/deepseek-flash/generation"
        assert all((m.context_window, m.max_tokens) == (32768, 8192) for m in config.config.models.values())
        for invalid in ({"context_window": 32767}, {"max_tokens": 8191}):
            assert client.put(url, json={**settings, **invalid}).status_code == 422
        assert config.reload().resolve_model().max_tokens == 8192
        assert client.put(url, json=settings).json() == settings
        assert client.put(url, json={**settings, "max_tokens": 64000}).status_code == 422
        assert client.put("/api/v1/models/roles", json={
            "active_model": "deepseek-flash", "digest_model": "deepseek-chat",
        }).is_success
        cfg = config.reload()
        assert cfg.digest_model == "deepseek-chat"
        assert cfg.resolve_model().max_tokens == 11000
        assert cfg.resolve_model().temperature == 0
        assert cfg.resolve_model("deepseek-chat").max_tokens == 8192


async def test_chat_disconnect_cancels_model_and_allows_next_turn(tmp_path):
    import asyncio

    from papers_studio.llm.client import LLMResponse

    app = create_app(ConfigManager(home_dir=tmp_path))
    agent = app.state.agent
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def slow_model(*args, **kwargs):
        started.set()
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    agent.llm.complete = AsyncMock(side_effect=slow_model)
    scope = {
        "type": "http", "method": "POST", "path": "/api/v1/session/chat/stream",
        "headers": [(b"content-type", b"application/json")], "query_string": b"",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
    }
    incoming = asyncio.Queue()
    await incoming.put({"type": "http.request", "body": b'{"message":"first"}'})
    task = asyncio.create_task(app(scope, incoming.get, AsyncMock()))
    await asyncio.wait_for(started.wait(), 3)
    await incoming.put({"type": "http.disconnect"})
    await asyncio.wait_for(task, 3)
    assert cancelled.is_set()
    assert agent.store.list_messages()[-1].metadata["stop_reason"] == "interrupted"
    agent.llm.complete = AsyncMock(return_value=LLMResponse(content="done"))
    assert (await agent.run_turn("next", source="ui")).content == "done"
