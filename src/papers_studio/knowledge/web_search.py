"""Playwright-based web search and page content extractor."""

from __future__ import annotations

import os
import re
import urllib.parse
from typing import Any

from papers_studio.config.schema import NetworkConfig, SearchConfig
from papers_studio.domain.models import WebSearchHit


class PlaywrightSearchError(RuntimeError):
    """Raised when Playwright search fails."""


class PlaywrightWebSearcher:
    """Search the web and extract article/blog text using headless Playwright Chromium."""

    def __init__(self, search_config: SearchConfig, network_config: NetworkConfig) -> None:
        self.search_config = search_config
        self.network_config = network_config

    def _proxy_settings(self) -> dict[str, str] | None:
        if not self.search_config.use_proxy:
            return None
        proxy = (
            os.environ.get("HF_PROXY")
            or os.environ.get("https_proxy")
            or self.network_config.proxy_url
            or ""
        ).strip()
        return {"server": proxy} if proxy else None

    async def search(self, query: str, *, max_results: int | None = None) -> list[WebSearchHit]:
        limit = max_results or self.search_config.max_results
        try:
            from playwright.async_api import async_playwright
        except ImportError as exc:
            raise PlaywrightSearchError("playwright is not installed.") from exc

        launch_kwargs: dict[str, Any] = {"headless": self.search_config.headless}
        proxy = self._proxy_settings()
        if proxy:
            launch_kwargs["proxy"] = proxy

        timeout_ms = int(self.search_config.timeout_seconds * 1000)
        q = urllib.parse.quote_plus(query)

        async with async_playwright() as p:
            browser = await p.chromium.launch(**launch_kwargs)
            try:
                context = await browser.new_context(
                    user_agent=(
                        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
                    )
                )
                page = await context.new_page()
                page.set_default_timeout(timeout_ms)

                if self.search_config.engine == "bing":
                    hits = await self._search_bing(page, q, limit)
                elif self.search_config.engine == "google":
                    hits = await self._search_google(page, q, limit)
                else:
                    hits = await self._search_duckduckgo(page, q, limit)
                return hits
            finally:
                await browser.close()

    async def fetch_pages(self, urls: list[str], *, max_chars: int = 6000) -> dict[str, str]:
        """Fetch and extract readable text from a list of URLs using Playwright."""
        if not urls:
            return {}
        from playwright.async_api import async_playwright

        launch_kwargs: dict[str, Any] = {"headless": self.search_config.headless}
        proxy = self._proxy_settings()
        if proxy:
            launch_kwargs["proxy"] = proxy

        timeout_ms = int(self.search_config.timeout_seconds * 1000)
        out: dict[str, str] = {}
        async with async_playwright() as p:
            browser = await p.chromium.launch(**launch_kwargs)
            try:
                context = await browser.new_context()
                for url in urls:
                    page = await context.new_page()
                    page.set_default_timeout(timeout_ms)
                    try:
                        await page.goto(url, wait_until="domcontentloaded")
                        await page.wait_for_timeout(800)
                        text = await page.evaluate(
                            """() => {
                                const root = document.querySelector('article, main') || document.body;
                                return root ? root.innerText : '';
                            }"""
                        )
                        cleaned = re.sub(r"\n{3,}", "\n\n", (text or "").strip())
                        out[url] = cleaned[:max_chars]
                    except Exception:
                        out[url] = ""
                    finally:
                        await page.close()
            finally:
                await browser.close()
        return out

    @staticmethod
    async def _search_duckduckgo(page: Any, encoded_query: str, limit: int) -> list[WebSearchHit]:
        await page.goto(f"https://html.duckduckgo.com/html/?q={encoded_query}", wait_until="domcontentloaded")
        raw = await page.evaluate(
            """(limit) => {
                const nodes = Array.from(document.querySelectorAll('.result')).slice(0, limit);
                return nodes.map(n => {
                    const a = n.querySelector('a.result__a');
                    const snip = n.querySelector('.result__snippet');
                    return {
                        title: a ? a.innerText.trim() : '',
                        url: a ? a.href : '',
                        snippet: snip ? snip.innerText.trim() : '',
                    };
                }).filter(x => x.url && x.title);
            }""",
            limit,
        )
        return [WebSearchHit(**item) for item in raw]

    @staticmethod
    async def _search_bing(page: Any, encoded_query: str, limit: int) -> list[WebSearchHit]:
        await page.goto(f"https://www.bing.com/search?q={encoded_query}", wait_until="domcontentloaded")
        raw = await page.evaluate(
            """(limit) => {
                const nodes = Array.from(document.querySelectorAll('li.b_algo')).slice(0, limit);
                return nodes.map(n => {
                    const a = n.querySelector('h2 a');
                    const snip = n.querySelector('.b_caption p');
                    return {
                        title: a ? a.innerText.trim() : '',
                        url: a ? a.href : '',
                        snippet: snip ? snip.innerText.trim() : '',
                    };
                }).filter(x => x.url && x.title);
            }""",
            limit,
        )
        return [WebSearchHit(**item) for item in raw]

    @staticmethod
    async def _search_google(page: Any, encoded_query: str, limit: int) -> list[WebSearchHit]:
        await page.goto(f"https://www.google.com/search?q={encoded_query}&hl=en", wait_until="domcontentloaded")
        raw = await page.evaluate(
            """(limit) => {
                const nodes = Array.from(document.querySelectorAll('div.g')).slice(0, limit);
                return nodes.map(n => {
                    const a = n.querySelector('a');
                    const h3 = n.querySelector('h3');
                    const snip = n.querySelector('div[data-sncf], .VwiC3b');
                    return {
                        title: h3 ? h3.innerText.trim() : '',
                        url: a ? a.href : '',
                        snippet: snip ? snip.innerText.trim() : '',
                    };
                }).filter(x => x.url && x.title);
            }""",
            limit,
        )
        return [WebSearchHit(**item) for item in raw]
