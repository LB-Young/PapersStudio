"""Hugging Face Daily Papers API source with proxy and Clash node fallback."""

from __future__ import annotations

import json
import os
import re
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx

from papers_studio.config.schema import DigestConfig, NetworkConfig
from papers_studio.domain.models import PaperRecord
from papers_studio.sources.base import SourceFetchResult

SHANGHAI_TZ = timezone(timedelta(hours=8))
ARXIV_ID_RE = re.compile(r"^\d{4}\.\d{4,5}(?:v\d+)?$")


def shanghai_today() -> str:
    """Return today's YYYY-MM-DD string in Asia/Shanghai timezone."""
    return datetime.now(SHANGHAI_TZ).strftime("%Y-%m-%d")


class HuggingFaceDailySource:
    """Fetch Hugging Face Daily Papers via the official JSON API."""

    name = "huggingface_daily"

    def __init__(
        self,
        digest_config: DigestConfig,
        network_config: NetworkConfig,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.digest_config = digest_config
        self.network_config = network_config
        self._transport = transport

    def _effective_proxy(self) -> str | None:
        env_proxy = os.environ.get("HF_PROXY") or os.environ.get("https_proxy") or os.environ.get("http_proxy")
        proxy = (env_proxy or self.network_config.proxy_url or "").strip()
        return proxy or None

    async def _http_get_json(self, url: str, proxy: str | None) -> list[dict[str, Any]]:
        kwargs: dict[str, Any] = {
            "timeout": self.network_config.request_timeout,
            "follow_redirects": True,
        }
        if self._transport is not None:
            kwargs["transport"] = self._transport
        elif proxy:
            kwargs["proxy"] = proxy

        async with httpx.AsyncClient(**kwargs) as client:
            resp = await client.get(url)
            resp.raise_for_status()
            data = resp.json()
            if not isinstance(data, list):
                raise ValueError(f"Expected JSON list from HF API, got {type(data).__name__}")
            return data

    async def _clash_api(self, path: str, method: str = "GET", body: dict[str, Any] | None = None) -> str:
        sock = Path(self.network_config.clash_socket)
        if not sock.exists():
            return ""
        transport = httpx.AsyncHTTPTransport(uds=str(sock))
        async with httpx.AsyncClient(transport=transport, timeout=8.0) as client:
            url = f"http://localhost{path}"
            if method == "GET":
                resp = await client.get(url)
            else:
                resp = await client.request(method, url, json=body)
            return resp.text

    async def _try_switch_clash_node(self, api_url: str, proxy: str | None) -> tuple[list[dict[str, Any]] | None, str]:
        sock = Path(self.network_config.clash_socket)
        if not sock.exists() or not self.network_config.fallback_nodes:
            return None, ""
        test_target = urllib.parse.quote(self.digest_config.hf_api_url, safe="")
        for node in self.network_config.fallback_nodes:
            q_node = urllib.parse.quote(node, safe="")
            delay_out = await self._clash_api(f"/proxies/{q_node}/delay?url={test_target}&timeout=8000")
            if '"delay"' not in delay_out:
                continue
            q_group = urllib.parse.quote(self.network_config.clash_group, safe="")
            await self._clash_api(f"/proxies/{q_group}", method="PUT", body={"name": node})
            try:
                data = await self._http_get_json(api_url, proxy)
                return data, f"已自动切换代理节点至 `{node}` 后重试成功。"
            except Exception:
                continue
        return None, ""

    async def fetch_by_date(self, date_str: str | None = None) -> SourceFetchResult:
        target_date = date_str or shanghai_today()
        url = f"{self.digest_config.hf_api_url}?date={target_date}&limit={self.digest_config.fetch_limit}"
        proxy = self._effective_proxy()
        proxy_note = ""

        try:
            raw_items = await self._http_get_json(url, proxy)
        except Exception as primary_exc:
            raw_items, proxy_note = await self._try_switch_clash_node(url, proxy)
            if raw_items is None:
                return SourceFetchResult(
                    date_str=target_date,
                    ok=False,
                    error_message=f"抓取 Hugging Face Daily Papers 失败（{target_date}）：{primary_exc}",
                )

        papers: list[PaperRecord] = []
        for item in raw_items:
            p = item.get("paper") or {}
            paper_id = str(p.get("id") or "").strip()
            if not paper_id:
                continue
            authors = [str(a.get("name") or "").strip() for a in (p.get("authors") or []) if a.get("name")]
            pdf_url = f"https://arxiv.org/pdf/{paper_id}.pdf" if ARXIV_ID_RE.match(paper_id) else ""
            papers.append(
                PaperRecord(
                    paper_id=paper_id,
                    title=str(p.get("title") or "").strip(),
                    authors=authors,
                    upvotes=int(p.get("upvotes") or 0),
                    abstract=" ".join(str(p.get("summary") or "").split()),
                    hf_url=f"https://huggingface.co/papers/{paper_id}",
                    pdf_url=pdf_url,
                    published_date=target_date,
                )
            )

        papers.sort(key=lambda x: -x.upvotes)
        return SourceFetchResult(date_str=target_date, papers=papers, ok=True, proxy_note=proxy_note)
