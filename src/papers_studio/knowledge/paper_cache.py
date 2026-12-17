"""Title-based PDF names with compatibility for ID-named cache entries."""

from __future__ import annotations

import hashlib
import json
import logging
from functools import lru_cache
from pathlib import Path

from papers_studio.knowledge.downloader import PaperDownloader
from papers_studio.knowledge.paper_titles import clean_title, paper_filename, pdf_title
from papers_studio.storage.store import StudioStore

logger = logging.getLogger(__name__)


def title_path(source: Path, title: str) -> Path:
    """Publish a title-based path while keeping the source available to indexed readers."""
    stem = paper_filename(title)
    if not stem or source.is_symlink():
        return source
    destination = source.with_name(f"{stem}.pdf")
    if destination == source:
        return source
    try:
        destination.hardlink_to(source)
    except FileExistsError:
        if destination.is_symlink() or not destination.samefile(source):
            return source
    except OSError:
        return source
    return destination


def retire_previous_name(source: Path, destination: Path) -> None:
    if source == destination:
        return
    try:
        if not source.is_symlink() and not destination.is_symlink() and source.samefile(destination):
            source.unlink()
    except OSError:
        logger.debug("Could not remove old PDF cache name", exc_info=True)


def upgrade_cached_pdf_names(cache_root: Path, store: StudioStore) -> int:
    """Migrate indexed legacy PDFs offline without changing other cache assets."""
    migrated = 0
    if cache_root.is_symlink():
        return 0
    cache_root = cache_root.resolve()
    for paper in store.list_cached_papers():
        source = Path(paper.local_pdf_path)
        try:
            if (
                source.name != f"{paper.paper_id}.pdf"
                or source.parent.name != paper.paper_id
                or source.parent.is_symlink()
                or source.parent.resolve().parent != cache_root
                or source.is_symlink()
                or not PaperDownloader._is_valid_pdf(source)
            ):
                continue
            title = clean_title(paper.title, paper.paper_id) or pdf_title(source, paper.paper_id)
            destination = title_path(source, title)
            if destination != source and store.update_cached_pdf_path(paper.paper_id, str(source), str(destination), title):
                retire_previous_name(source, destination)
                migrated += 1
        except OSError:
            logger.debug("Could not migrate PDF cache name for %s", paper.paper_id, exc_info=True)
    return migrated

@lru_cache(maxsize=128)
def _digest(path: Path, identity: tuple[int, ...]) -> str:
    # Stat fields invalidate the in-memory memo, never the persisted cache.
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def pdf_digest(path: Path) -> str:
    stat = path.stat()
    return _digest(path, (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns))


def index_legacy_parse(root: Path, pdf: Path, store: StudioStore) -> str:
    """Bind a v3 path-based cache to its PDF while the original is still available."""
    key = "library-" + hashlib.sha256(str(pdf).encode()).hexdigest()[:24]
    ir = root / key / "parsed" / "document.json"
    try:
        if not ir.is_file() or ir.resolve() != ir:
            return ""
        stat = pdf.stat()
        document = json.loads(ir.read_text(encoding="utf-8"))
        fp = document.get("fingerprint") if isinstance(document, dict) else None
        if (not isinstance(fp, dict) or fp.get("version") != 3 or fp.get("source") != str(pdf)
                or fp.get("size") != stat.st_size or fp.get("mtime_ns") != stat.st_mtime_ns):
            return ""
        return store.legacy_parse_key(pdf_digest(pdf), key)
    except (OSError, ValueError):
        return ""
