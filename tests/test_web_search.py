from unittest.mock import AsyncMock

import httpx

from papers_studio.config.schema import NetworkConfig, SearchConfig
from papers_studio.domain.models import WebSearchHit
from papers_studio.knowledge.web_search import PlaywrightWebSearcher


async def test_deepseek_search_uses_official_endpoint_and_key():
    def respond(request):
        assert str(request.url) == "https://api.deepseek.com/v1/tools/search"
        assert request.headers["Authorization"] == "Bearer test-key"
        assert b'"count":50' in request.content
        return httpx.Response(200, json={"results": [
            {"title": "Paper", "url": "https://example.org/paper", "summary": "Abstract"},
        ]})

    search = PlaywrightWebSearcher(
        SearchConfig(), NetworkConfig(), deepseek_key=lambda: "test-key",
        transport=httpx.MockTransport(respond),
    )
    search._search_browser = AsyncMock()
    hits, attempts = await search.search_with_details("paper", max_results=100)
    assert hits[0].snippet == "Abstract"
    assert attempts == {"deepseek": "ok"}
    search._search_browser.assert_not_awaited()


async def test_search_switches_legacy_engine_and_falls_back_on_deepseek_error():
    search = PlaywrightWebSearcher(
        SearchConfig.model_validate({"engine": "duckduckgo"}), NetworkConfig(),
        deepseek_key=lambda: "test-key", transport=httpx.MockTransport(lambda _: httpx.Response(402)),
    )
    search._search_browser = AsyncMock(return_value=[WebSearchHit(title="Paper", url="https://example.org")])
    hits, attempts = await search.search_with_details("paper")
    assert len(hits) == 1
    assert attempts == {"deepseek": "HTTP 402", "bing": "ok"}
