"""Programmatic self-check validator for daily paper digests."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from papers_studio.domain.models import PaperRecord

HEADER_RE = re.compile(r"📄\s*HF\s*每日论文\s*·\s*(\d{4}-\d{2}-\d{2})（共\s*(\d+)\s*篇，入选\s*(\d+)\s*篇）")
LINK_RE = re.compile(r"https://huggingface\.co/papers/([^\s)>\]]+)")


@dataclass(slots=True)
class DigestValidationResult:
    ok: bool
    errors: list[str] = field(default_factory=list)


def validate_digest(
    markdown: str,
    *,
    expected_date: str,
    fetched_papers: list[PaperRecord],
    selected_papers: list[PaperRecord],
) -> DigestValidationResult:
    """Verify digest format, counts, links, and anti-hallucination rules."""
    errors: list[str] = []
    if not fetched_papers:
        return DigestValidationResult(ok=True)

    header_match = HEADER_RE.search(markdown)
    if not header_match:
        errors.append("缺少标准开头格式：📄 HF 每日论文 · YYYY-MM-DD（共 N 篇，入选 M 篇）")
    else:
        hdr_date, hdr_n, hdr_m = header_match.group(1), int(header_match.group(2)), int(header_match.group(3))
        if hdr_date != expected_date:
            errors.append(f"开头日期 {hdr_date} 与目标日期 {expected_date} 不一致")
        if hdr_n != len(fetched_papers):
            errors.append(f"开头总数 N={hdr_n} 与实际抓取数 {len(fetched_papers)} 不一致")
        if hdr_m != len(selected_papers):
            errors.append(f"开头入选数 M={hdr_m} 与实际入选数 {len(selected_papers)} 不一致")

    fetched_ids = {p.paper_id for p in fetched_papers}
    found_links = LINK_RE.findall(markdown)
    if len(found_links) != len(selected_papers):
        errors.append(f"正文链接数量 ({len(found_links)}) 与入选篇数 ({len(selected_papers)}) 不一致")
    for link_id in found_links:
        if link_id not in fetched_ids:
            errors.append(f"链接包含未在当日抓取列表中的论文 ID: {link_id}")

    return DigestValidationResult(ok=not errors, errors=errors)
