"""Abstract paper source interface for extensibility."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from papers_studio.domain.models import PaperRecord


@dataclass(slots=True)
class SourceFetchResult:
    """Result of fetching papers from a source for a given date."""

    date_str: str
    papers: list[PaperRecord] = field(default_factory=list)
    ok: bool = True
    error_message: str = ""
    proxy_note: str = ""


class PaperSource(Protocol):
    """Protocol for pluggable paper sources."""

    name: str

    async def fetch_by_date(self, date_str: str) -> SourceFetchResult:
        """Fetch papers for the given YYYY-MM-DD date."""
        ...
