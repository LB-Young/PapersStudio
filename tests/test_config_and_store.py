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


def test_parser_model_directory_resolution(tmp_path, monkeypatch):
    import sys
    from types import SimpleNamespace
    from unittest.mock import Mock
    from papers_studio.knowledge.pdf_parser import PaddlePDFParser

    layout, ocr = Mock(), Mock()
    monkeypatch.setitem(sys.modules, "paddleocr", SimpleNamespace(LayoutDetection=layout, PaddleOCR=ocr))
    manager = ConfigManager(home_dir=tmp_path)
    for key in ("LAYOUT_MODEL_DIR", "OCR_DET_MODEL_DIR", "OCR_REC_MODEL_DIR"):
        monkeypatch.delenv("PAPERS_STUDIO_" + key, raising=False)
    parser = PaddlePDFParser(manager.config.parser)
    layout.assert_not_called()
    ocr.assert_not_called()
    parser._init_layout_detector()
    parser._init_ocr_engine()
    assert "model_dir" not in layout.call_args.kwargs
    assert not any(key.endswith("_model_dir") for key in ocr.call_args.kwargs)

    monkeypatch.setenv("PAPERS_STUDIO_LAYOUT_MODEL_DIR", "~/layout")
    monkeypatch.setenv("PAPERS_STUDIO_OCR_DET_MODEL_DIR", "~/det")
    monkeypatch.setenv("PAPERS_STUDIO_OCR_REC_MODEL_DIR", "~/rec")
    manager.update_partial({"parser": {"layout_model_dir": "~/custom"}})
    parser = PaddlePDFParser(manager.reload().parser)
    parser._init_layout_detector()
    parser._init_ocr_engine()
    assert layout.call_args.kwargs["model_dir"] == str(Path.home() / "custom")
    assert ocr.call_args.kwargs["text_detection_model_dir"] == str(Path.home() / "det")
    assert ocr.call_args.kwargs["text_recognition_model_dir"] == str(Path.home() / "rec")
    assert manager.config.parser.ocr_det_model_dir == ""
    manager.update_partial({"parser": {"layout_model_dir": ""}})
    assert manager.config.parser.resolved_model_dirs().layout_model_dir == str(Path.home() / "layout")
