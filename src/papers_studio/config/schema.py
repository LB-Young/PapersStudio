"""Unified configuration schema for PapersStudio."""

from __future__ import annotations

import os
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator


ModelProvider = Literal["deepseek", "ollama", "lmstudio", "openai_compatible", "anthropic_compatible"]


class ModelProfile(BaseModel):
    """Configuration for a single LLM model profile."""

    id: str
    label: str
    provider: ModelProvider
    model: str
    base_url: str
    api_key_env: str = ""
    api_key: str = ""
    timeout_seconds: float = 120.0
    temperature: float = 0.3
    max_tokens: int = 4096
    context_window: int = 64000


def default_model_profiles() -> dict[str, ModelProfile]:
    """Return built-in DeepSeek and local Ollama model profiles."""
    return {
        "deepseek-flash": ModelProfile(
            id="deepseek-flash",
            label="DeepSeek Flash",
            provider="deepseek",
            model="deepseek-flash",
            base_url="https://api.deepseek.com",
            api_key_env="DEEPSEEK_API_KEY",
            timeout_seconds=120.0,
            temperature=0.3,
            max_tokens=16384,
            context_window=64000,
        ),
        "deepseek-chat": ModelProfile(
            id="deepseek-chat",
            label="DeepSeek Chat",
            provider="deepseek",
            model="deepseek-chat",
            base_url="https://api.deepseek.com",
            api_key_env="DEEPSEEK_API_KEY",
            timeout_seconds=120.0,
            temperature=0.3,
            max_tokens=4096,
            context_window=64000,
        ),
        "deepseek-reasoner": ModelProfile(
            id="deepseek-reasoner",
            label="DeepSeek Reasoner",
            provider="deepseek",
            model="deepseek-reasoner",
            base_url="https://api.deepseek.com",
            api_key_env="DEEPSEEK_API_KEY",
            timeout_seconds=180.0,
            temperature=0.2,
            max_tokens=8192,
            context_window=64000,
        ),
        "ollama-local": ModelProfile(
            id="ollama-local",
            label="Ollama Local (qwen2.5:14b)",
            provider="ollama",
            model="qwen2.5:14b",
            base_url="http://127.0.0.1:11434/v1",
            api_key_env="",
            timeout_seconds=180.0,
            temperature=0.3,
            max_tokens=4096,
            context_window=32768,
        ),
    }


class NetworkConfig(BaseModel):
    """Proxy and Clash Verge fallback configuration."""

    proxy_url: str = "http://127.0.0.1:7897"
    clash_socket: str = "/var/run/clash-verge-service/users/501/verge-mihomo.sock"
    clash_group: str = "♛ 手动选择节点"
    fallback_nodes: list[str] = Field(
        default_factory=lambda: ["pro-台湾01", "pro-家庭宽带-台湾0101", "lite-香港-01"]
    )
    request_timeout: float = Field(default=45.0, ge=1, le=3600)


class ScheduleConfig(BaseModel):
    """In-app daily digest schedule configuration."""

    enabled: bool = True
    timezone: str = "Asia/Shanghai"
    daily_time: str = "21:30"
    catch_up_on_start: bool = True

    @field_validator("timezone")
    @classmethod
    def check_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ValueError, ZoneInfoNotFoundError) as exc:
            raise ValueError("时区无效，请填写 Asia/Shanghai 等时区名称。") from exc
        return value

    @field_validator("daily_time")
    @classmethod
    def check_daily_time(cls, value: str) -> str:
        from datetime import datetime
        try:
            return datetime.strptime(value, "%H:%M").strftime("%H:%M")
        except ValueError as exc:
            raise ValueError("推送时间应为 24 小时制 HH:MM。") from exc


class DigestConfig(BaseModel):
    """Daily Hugging Face paper collection and filtering rules."""

    hf_api_url: str = "https://huggingface.co/api/daily_papers"
    fetch_limit: int = Field(default=100, ge=1, le=200)
    small_batch_threshold: int = Field(default=15, ge=0, le=200)
    target_min: int = Field(default=10, ge=1, le=200)
    target_max: int = Field(default=15, ge=1, le=200)
    priority_topics: list[str] = Field(
        default_factory=lambda: [
            "LLM 技术报告/算法",
            "VLM 技术报告/算法",
            "Agent 模块设计与算法",
            "RL 算法",
            "世界模型（world model / world-action model / 交互式视频世界 / 4D 场景生成与仿真）",
        ]
    )
    excluded_topics: list[str] = Field(
        default_factory=lambda: [
            "纯图像/视频生成（世界模型/交互式环境除外）",
            "图像编辑",
            "3D 重建",
            "医学",
            "时序",
        ]
    )

    @model_validator(mode="after")
    def check_targets(self) -> "DigestConfig":
        if self.target_min > self.target_max:
            raise ValueError("推荐篇数下限不能超过上限。")
        return self


class SearchConfig(BaseModel):
    """DeepSeek web search and Playwright fallback configuration."""

    engine: Literal["bing", "google"] = "bing"
    use_deepseek: bool = True

    @field_validator("engine", mode="before")
    @classmethod
    def migrate_legacy_engine(cls, value: str) -> str:
        return "bing" if value == "duckduckgo" else value
    max_results: int = Field(default=5, ge=1, le=50)
    headless: bool = True
    timeout_seconds: float = Field(default=25.0, ge=1, le=3600)
    use_proxy: bool = True


class ParserConfig(BaseModel):
    """PaddleOCR + PyMuPDF PDF parsing configuration."""

    engine: Literal["paddle", "pymupdf"] = "paddle"
    dpi: int = Field(default=180, ge=36, le=600)
    enable_ocr: Literal["auto", "true", "false"] = "auto"
    layout_device: str = "auto"
    ocr_device: str = "auto"
    layout_model_name: str = "PP-DocLayout_plus-L"
    layout_model_dir: str = ""
    ocr_det_model_name: str = "PP-OCRv5_mobile_det"
    ocr_rec_model_name: str = "PP-OCRv5_mobile_rec"
    ocr_det_model_dir: str = ""
    ocr_rec_model_dir: str = ""

    def resolved_model_dirs(self) -> "ParserConfig":
        """Resolve paths for inference without persisting environment defaults."""
        paths = {}
        for field in ("layout_model_dir", "ocr_det_model_dir", "ocr_rec_model_dir"):
            value = getattr(self, field).strip() or os.getenv(f"PAPERS_STUDIO_{field.upper()}", "").strip()
            paths[field] = str(Path(value).expanduser()) if value else ""
        return self.model_copy(update=paths)


class ServerConfig(BaseModel):
    """Local FastAPI server configuration."""

    host: str = "127.0.0.1"
    port: int = 8765
    api_key_env: str = ""


class ReaderPreferences(BaseModel):
    """Durable, user-owned preferences for paper discovery and filing."""

    focus_topics: list[str] = Field(default_factory=list)
    excluded_topics: list[str] = Field(default_factory=list)
    reading_notes: list[str] = Field(default_factory=list)
    discussion_files_enabled: bool = False
    download_directory: str = ""

    @field_validator("focus_topics", "excluded_topics", "reading_notes")
    @classmethod
    def normalize_topics(cls, values: list[str]) -> list[str]:
        topics: dict[str, str] = {}
        for value in values:
            topic = " ".join(value.split())
            if len(topic) > 120:
                raise ValueError("每个主题最多可填写 120 个字符。")
            if topic:
                topics.setdefault(topic.casefold(), topic)
        if len(topics) > 40:
            raise ValueError("每组最多可保存 40 个主题。")
        return list(topics.values())

    @field_validator("download_directory")
    @classmethod
    def validate_directory(cls, value: str) -> str:
        value = value.strip()
        if value and ("\x00" in value or not (Path(value).is_absolute() or value == "~" or value.startswith("~/"))):
            raise ValueError("论文库根目录须为绝对路径，或以 ~/ 开头。")
        folder = Path(value)
        if value and folder.name == "remain_read":
            folder = folder.parent
            value = str(folder)
        if value and folder == folder.parent and folder.is_absolute():
            raise ValueError("论文库不能设为文件系统根目录。")
        return value


class AgentConfig(BaseModel):
    max_steps: int = Field(default=100, ge=1)
    history_compaction_percent: int = Field(default=50, ge=1, le=100)
    history_target_percent: int = Field(default=25, ge=1, le=100)
    # Preserve the existing settings key for in-turn compaction.
    compaction_percent: int = Field(default=75, ge=1, le=100)
    task_target_percent: int = Field(default=40, ge=1, le=100)
    emergency_compaction_percent: int = Field(default=90, ge=1, le=100)
    preserve_tool_rounds: int = Field(default=2, ge=1, le=10)
    preserve_turns: int = Field(default=3, ge=1)


class AppConfig(BaseModel):
    """Root unified configuration for PapersStudio."""

    data_dir: str = "~/.PapersStudio/data"
    active_model: str = "deepseek-flash"
    digest_model: str = ""
    vision_model: str = ""
    models: dict[str, ModelProfile] = Field(default_factory=default_model_profiles)
    agent: AgentConfig = Field(default_factory=AgentConfig)
    network: NetworkConfig = Field(default_factory=NetworkConfig)
    schedule: ScheduleConfig = Field(default_factory=ScheduleConfig)
    digest: DigestConfig = Field(default_factory=DigestConfig)
    reader_preferences: ReaderPreferences = Field(default_factory=ReaderPreferences)
    search: SearchConfig = Field(default_factory=SearchConfig)
    parser: ParserConfig = Field(default_factory=ParserConfig)
    server: ServerConfig = Field(default_factory=ServerConfig)

    def resolve_model(self, model_id: str | None = None) -> ModelProfile:
        """Resolve a model profile by id, falling back to active_model."""
        target = model_id or self.active_model
        if target in self.models:
            return self.models[target]
        if self.active_model in self.models:
            return self.models[self.active_model]
        return next(iter(self.models.values()))
