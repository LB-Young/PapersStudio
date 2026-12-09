"""Paper sources package."""

from papers_studio.sources.base import PaperSource, SourceFetchResult
from papers_studio.sources.hf_daily import HuggingFaceDailySource, shanghai_today

__all__ = ["HuggingFaceDailySource", "PaperSource", "SourceFetchResult", "shanghai_today"]
