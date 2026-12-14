"""Unified configuration schema for PapersStudio."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, field_validator


ModelProvider = Literal["deepseek", "ollama", "openai_compatible", "anthropic_compatible"]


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
    request_timeout: float = 45.0


class ScheduleConfig(BaseModel):
    """In-app daily digest schedule configuration."""

    enabled: bool = True
    timezone: str = "Asia/Shanghai"
    daily_time: str = "21:30"
    catch_up_on_start: bool = True


class DigestConfig(BaseModel):
    """Daily Hugging Face paper collection and filtering rules."""

    hf_api_url: str = "https://huggingface.co/api/daily_papers"
    fetch_limit: int = 100
    small_batch_threshold: int = 15
    target_min: int = 10
    target_max: int = 15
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


class SearchConfig(BaseModel):
    """DeepSeek web search and Playwright fallback configuration."""

    engine: Literal["bing", "google"] = "bing"
    use_deepseek: bool = True

    @field_validator("engine", mode="before")
    @classmethod
    def migrate_legacy_engine(cls, value: str) -> str:
        return "bing" if value == "duckduckgo" else value
    max_results: int = 5
    headless: bool = True
    timeout_seconds: float = 25.0
    use_proxy: bool = True


class ParserConfig(BaseModel):
    """PaddleOCR + PyMuPDF PDF parsing configuration."""

    engine: Literal["paddle", "pymupdf"] = "paddle"
    dpi: int = 180
    enable_ocr: Literal["auto", "true", "false"] = "auto"
    layout_device: str = "auto"
    ocr_device: str = "auto"
    layout_model_name: str = "PP-DocLayout_plus-L"
    layout_model_dir: str = ""
    ocr_det_model_name: str = "PP-OCRv5_mobile_det"
    ocr_rec_model_name: str = "PP-OCRv5_mobile_rec"
    ocr_det_model_dir: str = ""
    ocr_rec_model_dir: str = ""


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


class AppConfig(BaseModel):
    """Root unified configuration for PapersStudio."""

    data_dir: str = "~/.PapersStudio/data"
    active_model: str = "deepseek-flash"
    digest_model: str = ""
    vision_model: str = ""
    models: dict[str, ModelProfile] = Field(default_factory=default_model_profiles)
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
