"""Resumable paper PDF downloader with %PDF validation."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import httpx

from papers_studio.config.schema import NetworkConfig


class PaperDownloadError(RuntimeError):
    """Raised when downloading or validating a paper PDF fails."""


class PaperDownloader:
    """Download paper PDFs with proxy support and %PDF header verification."""

    def __init__(self, network_config: NetworkConfig, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.network_config = network_config
        self._transport = transport

    def _effective_proxy(self) -> str | None:
        env_proxy = os.environ.get("HF_PROXY") or os.environ.get("https_proxy") or os.environ.get("http_proxy")
        proxy = (env_proxy or self.network_config.proxy_url or "").strip()
        return proxy or None

    async def download(self, url: str, dest_path: Path, *, overwrite: bool = False) -> Path:
        dest_path = Path(dest_path)
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        if dest_path.exists() and not overwrite and self._is_valid_pdf(dest_path):
            return dest_path

        part_path = dest_path.with_suffix(dest_path.suffix + ".part")
        kwargs: dict[str, Any] = {
            "timeout": max(self.network_config.request_timeout, 120.0),
            "follow_redirects": True,
            "headers": {"User-Agent": "Mozilla/5.0 PapersStudio/0.1"},
        }
        proxy = self._effective_proxy()
        if self._transport is not None:
            kwargs["transport"] = self._transport
        elif proxy:
            kwargs["proxy"] = proxy

        async with httpx.AsyncClient(**kwargs) as client:
            try:
                async with client.stream("GET", url) as resp:
                    resp.raise_for_status()
                    with part_path.open("wb") as f:
                        async for chunk in resp.aiter_bytes(chunk_size=65536):
                            f.write(chunk)
            except httpx.HTTPError as exc:
                part_path.unlink(missing_ok=True)
                raise PaperDownloadError(f"Failed to download PDF from {url}: {exc}") from exc

        if not self._is_valid_pdf(part_path):
            part_path.unlink(missing_ok=True)
            raise PaperDownloadError(f"Downloaded file from {url} is not a valid PDF.")

        part_path.replace(dest_path)
        return dest_path

    @staticmethod
    def _is_valid_pdf(path: Path) -> bool:
        try:
            with path.open("rb") as f:
                return f.read(5) == b"%PDF-"
        except OSError:
            return False
