"""Playwright-based web search and page content extractor."""

from __future__ import annotations

import os
import re
import urllib.parse
from collections.abc import Callable
from typing import Any

import httpx

from papers_studio.config.schema import NetworkConfig, SearchConfig
from papers_studio.domain.models import WebSearchHit


class PlaywrightSearchError(RuntimeError):
    """Raised when Playwright search fails."""


class PlaywrightWebSearcher:
    """Search the web and extract article/blog text using headless Playwright Chromium."""

    def __init__(
        self, search_config: SearchConfig, network_config: NetworkConfig, *,
        deepseek_key: Callable[[], str] | None = None, transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.search_config = search_config
        self.network_config = network_config
        self._deepseek_key = deepseek_key or (lambda: os.environ.get("DEEPSEEK_API_KEY", ""))
        self._transport = transport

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
        hits, _ = await self.search_with_details(query, max_results=max_results)
        return hits

    async def search_with_details(
        self, query: str, *, max_results: int | None = None,
    ) -> tuple[list[WebSearchHit], dict[str, str]]:
        limit = max(1, min(max_results or self.search_config.max_results, 50))
        attempts: dict[str, str] = {}
        key = self._deepseek_key().strip() if self.search_config.use_deepseek else ""
        if key:
            try:
                hits = await self._search_deepseek(query, limit, key)
                attempts["deepseek"] = "ok" if hits else "empty"
                if hits:
                    return hits, attempts
            except httpx.HTTPStatusError as exc:
                attempts["deepseek"] = f"HTTP {exc.response.status_code}"
            except (httpx.RequestError, ValueError, KeyError, TypeError):
                attempts["deepseek"] = "request_or_response_error"

        engine = self.search_config.engine
        try:
            hits = await self._search_browser(query, limit)
        except PlaywrightSearchError as exc:
            attempts[engine] = str(exc)
            return [], attempts
        except Exception as exc:
            attempts[engine] = type(exc).__name__
            return [], attempts
        attempts[engine] = "ok" if hits else "no_extractable_results"
        return hits, attempts

    async def _search_deepseek(self, query: str, limit: int, key: str) -> list[WebSearchHit]:
        proxy = self._proxy_settings()
        async with httpx.AsyncClient(
            timeout=self.search_config.timeout_seconds, transport=self._transport,
            proxy=proxy["server"] if proxy and self._transport is None else None,
            trust_env=self.search_config.use_proxy,
        ) as client:
            response = await client.post(
                "https://api.deepseek.com/v1/tools/search",
                headers={"Authorization": f"Bearer {key}"},
                json={"query": query, "count": limit},
            )
            response.raise_for_status()
            payload = response.json()
        if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
            raise ValueError("invalid DeepSeek search response")
        return [
            WebSearchHit(
                title=item["title"], url=item["url"],
                snippet=item.get("summary") or item.get("snippet") or "",
            ) for item in payload["results"][:limit]
        ]

    async def _search_browser(self, query: str, limit: int) -> list[WebSearchHit]:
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

                if self.search_config.engine == "google":
                    return await self._search_google(page, q, limit)
                return await self._search_bing(page, q, limit)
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
    async def _search_bing(page: Any, encoded_query: str, limit: int) -> list[WebSearchHit]:
        response = await page.goto(f"https://www.bing.com/search?q={encoded_query}", wait_until="domcontentloaded")
        if response and not response.ok:
            raise PlaywrightSearchError(f"HTTP {response.status}")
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
        response = await page.goto(f"https://www.google.com/search?q={encoded_query}&hl=en", wait_until="domcontentloaded")
        if response and not response.ok:
            raise PlaywrightSearchError(f"HTTP {response.status}")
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
