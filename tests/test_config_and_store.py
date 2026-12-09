"""Tests for unified configuration and SQLite storage."""

from __future__ import annotations

from pathlib import Path

from papers_studio.config.manager import ConfigManager
from papers_studio.config.schema import ModelProfile
from papers_studio.domain.models import DigestRecord, PaperRecord
from papers_studio.storage.store import StudioStore


def test_config_manager_defaults_and_persistence(tmp_path: Path) -> None:
    mgr = ConfigManager(home_dir=tmp_path)
    assert mgr.config.active_model == "deepseek-flash"
    ds = mgr.config.resolve_model("deepseek-flash")
    assert ds.base_url == "https://api.deepseek.com"
    assert ds.api_key_env == "DEEPSEEK_API_KEY"
    assert "ollama-local" in mgr.config.models

    custom = ModelProfile(
        id="ollama-qwen3",
        label="Ollama Qwen3",
        provider="ollama",
        model="qwen3:8b",
        base_url="http://127.0.0.1:11434/v1",
    )
    mgr.upsert_model(custom, set_active=True)

    reloaded = ConfigManager(home_dir=tmp_path)
    assert reloaded.config.active_model == "ollama-qwen3"
    assert reloaded.config.models["ollama-qwen3"].model == "qwen3:8b"


def test_studio_store_unified_messages_and_papers(tmp_path: Path) -> None:
    store = StudioStore(tmp_path / "test.db")
    m1 = store.append_message(role="assistant", content="digest", kind="digest")
    m2 = store.append_message(role="user", content="question", kind="chat")
    msgs = store.list_messages()
    assert [m.id for m in msgs] == [m1.id, m2.id]
    assert msgs[0].kind == "digest"

    paper = PaperRecord(
        paper_id="2501.00001",
        title="World Action Model",
        upvotes=42,
        abstract="We propose a world-action model.",
        hf_url="https://huggingface.co/papers/2501.00001",
    )
    store.upsert_papers([paper], digest_date="2026-12-09")
    fetched = store.get_paper("2501.00001")
    assert fetched is not None
    assert fetched.upvotes == 42

    digest = DigestRecord(
        digest_date="2026-12-09",
        total_fetched=1,
        selected_count=1,
        digest_markdown="test",
        pushed_paper_ids=["2501.00001"],
    )
    store.save_digest(digest)
    assert store.get_latest_digest(only_ok=True) is not None
