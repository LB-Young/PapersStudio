"""Canonical titles and portable filenames for exported papers."""

from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path

import fitz

ARXIV_ID = re.compile(r"\d{4}\.\d{4,5}(?:v\d+)?", re.I)


def clean_title(value: str, paper_id: str) -> str:
    title = " ".join(value.split())
    if not title or title.casefold() in {paper_id.casefold(), "untitled"} or ARXIV_ID.fullmatch(title):
        return ""
    if re.fullmatch(r"(?:arxiv\s*:\s*)?\d{4}\.\d{4,5}(?:v\d+)?(?:\.pdf)?", title, re.I):
        return ""
    return title


def pdf_title(path: Path, paper_id: str) -> str:
    try:
        with fitz.open(path) as document:
            return clean_title((document.metadata or {}).get("title") or "", paper_id)
    except (OSError, RuntimeError, ValueError):
        return ""


def paper_filename(title: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", title)
    return " ".join(cleaned.split()).encode()[:180].decode(errors="ignore").strip(" .")


class ArxivTitle(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.title = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "meta":
            return
        values = dict(attrs)
        if values.get("name") == "citation_title":
            self.title = values.get("content") or ""
