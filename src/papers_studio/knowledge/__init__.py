"""Knowledge acquisition: PDF download, Paddle PDF parsing, and Playwright web search."""

from papers_studio.knowledge.downloader import PaperDownloader, PaperDownloadError
from papers_studio.knowledge.pdf_parser import PaddlePDFParser, ParsedPaperResult
from papers_studio.knowledge.web_search import PlaywrightSearchError, PlaywrightWebSearcher

__all__ = [
    "PaddlePDFParser",
    "PaperDownloadError",
    "PaperDownloader",
    "ParsedPaperResult",
    "PlaywrightSearchError",
    "PlaywrightWebSearcher",
]
