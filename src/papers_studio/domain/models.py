"""Core domain models for PapersStudio."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


class PaperRecord(BaseModel):
    """A paper item fetched from a paper source."""

    paper_id: str
    title: str
    authors: list[str] = Field(default_factory=list)
    upvotes: int = 0
    abstract: str = ""
    hf_url: str = ""
    pdf_url: str = ""
    published_date: str = ""
    selected: bool = False
    priority_tier: Literal["core", "secondary", "excluded", "unclassified"] = "unclassified"
    topic_tag: str = ""
    reason: str = ""
    local_pdf_path: str = ""
    parsed_md_path: str = ""
    parsed_ir_path: str = ""
    assets_dir: str = ""


class DigestRecord(BaseModel):
    """A daily digest run persisted in storage."""

    digest_date: str
    total_fetched: int
    selected_count: int
    digest_markdown: str
    pushed_paper_ids: list[str] = Field(default_factory=list)
    status: Literal["ok", "empty", "failed"] = "ok"
    proxy_note: str = ""
    error_message: str = ""
    created_at: str = Field(default_factory=lambda: datetime.now().isoformat())


class ChatMessage(BaseModel):
    """A message inside the unified chat session."""

    id: str
    role: Literal["user", "assistant", "system"]
    content: str
    kind: Literal["chat", "digest", "supplement", "error"] = "chat"
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: str = Field(default_factory=lambda: datetime.now().isoformat())


class WebSearchHit(BaseModel):
    """A web search result returned by PlaywrightSearchProvider."""

    title: str
    url: str
    snippet: str = ""
    extracted_markdown: str = ""
