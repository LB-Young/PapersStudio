"""SQLite persistence for the unified chat session, daily digests, and papers."""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from papers_studio.domain.models import ChatMessage, DigestRecord, PaperRecord


class StudioStore:
    """Thread-safe SQLite store for PapersStudio."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS process_logs (
                    id INTEGER PRIMARY KEY,
                    created_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
                    run_id TEXT NOT NULL,
                    source TEXT NOT NULL,
                    event TEXT NOT NULL,
                    data_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS table_changes (
                    id INTEGER PRIMARY KEY,
                    created_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
                    table_name TEXT NOT NULL,
                    operation TEXT NOT NULL,
                    record_id TEXT
                );

                CREATE TABLE IF NOT EXISTS messages (
                    id TEXT PRIMARY KEY,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    kind TEXT NOT NULL DEFAULT 'chat',
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS legacy_parse_keys (
                    digest TEXT PRIMARY KEY,
                    cache_key TEXT NOT NULL UNIQUE
                );

                CREATE TABLE IF NOT EXISTS digests (
                    digest_date TEXT PRIMARY KEY,
                    total_fetched INTEGER NOT NULL,
                    selected_count INTEGER NOT NULL,
                    digest_markdown TEXT NOT NULL,
                    pushed_paper_ids_json TEXT NOT NULL DEFAULT '[]',
                    status TEXT NOT NULL DEFAULT 'ok',
                    proxy_note TEXT NOT NULL DEFAULT '',
                    error_message TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS digest_jobs (
                    digest_date TEXT PRIMARY KEY,
                    state_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS papers (
                    paper_id TEXT PRIMARY KEY,
                    digest_date TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL,
                    authors_json TEXT NOT NULL DEFAULT '[]',
                    upvotes INTEGER NOT NULL DEFAULT 0,
                    abstract TEXT NOT NULL DEFAULT '',
                    hf_url TEXT NOT NULL DEFAULT '',
                    pdf_url TEXT NOT NULL DEFAULT '',
                    published_date TEXT NOT NULL DEFAULT '',
                    selected INTEGER NOT NULL DEFAULT 0,
                    priority_tier TEXT NOT NULL DEFAULT 'unclassified',
                    topic_tag TEXT NOT NULL DEFAULT '',
                    reason TEXT NOT NULL DEFAULT '',
                    local_pdf_path TEXT NOT NULL DEFAULT '',
                    parsed_md_path TEXT NOT NULL DEFAULT '',
                    parsed_ir_path TEXT NOT NULL DEFAULT '',
                    assets_dir TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL
                );
                """
            )

            # Upgrade the original single-checkpoint table without losing saved summaries.
            conn.execute("BEGIN IMMEDIATE")
            columns = conn.execute("PRAGMA table_info(context_summaries)").fetchall()
            legacy = any(c["name"] == "source" and c["pk"] for c in columns)
            if legacy:
                conn.execute("ALTER TABLE context_summaries RENAME TO legacy_context_summaries")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS context_summaries (
                    id INTEGER PRIMARY KEY,
                    source TEXT NOT NULL,
                    preserve_turns INTEGER NOT NULL,
                    through_id TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
            """)
            if legacy:
                conn.execute("""INSERT INTO context_summaries(source, preserve_turns, through_id, summary)
                                SELECT source, preserve_turns, through_id, summary FROM legacy_context_summaries""")
                conn.execute("DROP TABLE legacy_context_summaries")
            conn.execute("""CREATE INDEX IF NOT EXISTS summary_source
                            ON context_summaries(source, preserve_turns, id DESC)""")

            if not any(r["name"] == "stats" for r in conn.execute("PRAGMA table_info(context_summaries)")):
                conn.execute("ALTER TABLE context_summaries ADD COLUMN stats TEXT NOT NULL DEFAULT '{}'")

            # Install after migrations so schema upgrades do not appear as user edits.
            keys = {"messages": "id", "context_summaries": "id", "papers": "paper_id",
                    "digests": "digest_date", "digest_jobs": "digest_date", "legacy_parse_keys": "digest"}
            for table, key in keys.items():
                for operation in ("INSERT", "UPDATE", "DELETE"):
                    row = "OLD" if operation == "DELETE" else "NEW"
                    conn.execute(f"""
                        CREATE TRIGGER IF NOT EXISTS monitor_{table}_{operation}
                        AFTER {operation} ON {table} BEGIN
                            INSERT INTO table_changes(table_name, operation, record_id)
                            VALUES ('{table}', '{operation}', {row}.{key});
                        END
                    """)

    def log_process(self, run_id: str, source: str, event: str, data: dict[str, Any]) -> None:
        try:
            with self._lock, self._connect() as conn:
                conn.execute("INSERT INTO process_logs(run_id, source, event, data_json) VALUES (?,?,?,?)",
                             (run_id, source, event, json.dumps(data, ensure_ascii=False)))
        except (sqlite3.Error, ValueError, TypeError):
            logging.getLogger(__name__).warning("Could not save monitor event", exc_info=True)

    def legacy_parse_key(self, digest: str, key: str = "") -> str:
        with self._lock, self._connect() as conn:
            if key:
                conn.execute("INSERT OR IGNORE INTO legacy_parse_keys VALUES (?, ?)", (digest, key))
            row = conn.execute("SELECT cache_key FROM legacy_parse_keys WHERE digest = ?", (digest,)).fetchone()
        return row["cache_key"] if row else ""

    def get_digest_job(self, date: str) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT state_json FROM digest_jobs WHERE digest_date = ?", (date,)).fetchone()
        return json.loads(row["state_json"]) if row else {}

    def save_digest_job(self, date: str, state: dict[str, Any]) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("""
                INSERT INTO digest_jobs (digest_date, state_json) VALUES (?, ?)
                ON CONFLICT(digest_date) DO UPDATE SET state_json = excluded.state_json
            """, (date, json.dumps(state, ensure_ascii=False)))

        # The full fetch payload is already stored in digest_jobs.
        details = {k: state[k] for k in ("attempted_at", "status", "retry_after", "error") if k in state}
        self.log_process(f"digest:{date}:{state.get('attempted_at', '')}", "digest", "digest_job",
                         {"date": date, "has_fetch": bool(state.get("fetch")), **details})

    def append_message(
        self,
        *,
        role: str,
        content: str,
        kind: str = "chat",
        metadata: dict[str, Any] | None = None,
        msg_id: str | None = None,
    ) -> ChatMessage:
        msg = ChatMessage(
            id=msg_id or str(uuid.uuid4()),
            role=role,  # type: ignore[arg-type]
            content=content,
            kind=kind,  # type: ignore[arg-type]
            metadata=metadata or {},
            created_at=datetime.now().isoformat(),
        )
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO messages (id, role, content, kind, metadata_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    msg.id,
                    msg.role,
                    msg.content,
                    msg.kind,
                    json.dumps(msg.metadata, ensure_ascii=False),
                    msg.created_at,
                ),
            )
        return msg

    def list_messages(self, limit: int = 200) -> list[ChatMessage]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, role, content, kind, metadata_json, created_at
                FROM (
                    SELECT rowid AS _rid, id, role, content, kind, metadata_json, created_at
                    FROM messages ORDER BY rowid DESC LIMIT ?
                ) ORDER BY _rid ASC
                """,
                (limit,),
            ).fetchall()
        return [
            ChatMessage(
                id=r["id"],
                role=r["role"],
                content=r["content"],
                kind=r["kind"],
                metadata=json.loads(r["metadata_json"] or "{}"),
                created_at=r["created_at"],
            )
            for r in rows
        ]

    def context_history(self, source: str, keep: int) -> tuple[str, list[ChatMessage]]:
        """Load only this chat source's messages after its last valid summary."""
        with self._lock, self._connect() as conn:
            checkpoint = conn.execute(
                """SELECT m.rowid AS boundary, c.summary FROM context_summaries c
                   JOIN messages m ON m.id = c.through_id
                   WHERE c.source = ? AND c.preserve_turns = ?
                   ORDER BY m.rowid DESC, c.id DESC LIMIT 1""", (source, keep)
            ).fetchone()
            rows = conn.execute(
                """SELECT * FROM messages WHERE rowid > ? AND role IN ('user', 'assistant')
                   AND kind IN ('chat', 'error')
                   AND COALESCE(json_extract(metadata_json, '$.source'),
                       CASE WHEN kind = 'chat' THEN 'ui' END) = ? ORDER BY rowid""",
                (checkpoint["boundary"] if checkpoint else 0, source),
            ).fetchall()
        return (checkpoint["summary"] if checkpoint else ""), [
            ChatMessage(id=r["id"], role=r["role"], content=r["content"], kind=r["kind"],
                        metadata=json.loads(r["metadata_json"]), created_at=r["created_at"]) for r in rows
        ]

    def context_summaries(self, source: str) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("""
                SELECT c.* FROM context_summaries c JOIN messages m ON m.id = c.through_id
                WHERE c.source = ? ORDER BY m.rowid, c.id
            """, (source,)).fetchall()
        return [{**dict(row), **json.loads(row["stats"])} for row in rows]

    def save_context_summary(self, source: str, keep: int, through_id: str, summary: str,
                             **stats: Any) -> bool:
        with self._lock, self._connect() as conn:
            return conn.execute(
                """INSERT INTO context_summaries(source, preserve_turns, through_id, summary, stats)
                   SELECT ?, ?, id, ?, ? FROM messages WHERE id = ?""",
                (source, keep, summary, json.dumps(stats, ensure_ascii=False), through_id),
            ).rowcount == 1

    def search_history(self, source: str, query: str, role: str, before_id: str,
                       limit: int, offset: int) -> list[dict[str, Any]]:
        """Search original chat text only. Treat SQL wildcards as literal characters."""
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """SELECT role, created_at, content, instr(lower(content), lower(:query)) AS pos
                   FROM messages
                   WHERE kind = 'chat' AND role IN ('user', 'assistant')
                     AND (:role = '' OR role = :role)
                     AND COALESCE(json_extract(metadata_json, '$.source'), 'ui') = :source
                     AND (:before = '' OR rowid < (SELECT rowid FROM messages WHERE id = :before))
                     AND instr(lower(content), lower(:query)) > 0
                   ORDER BY rowid DESC LIMIT :limit OFFSET :offset""",
                dict(source=source, query=query, role=role, before=before_id, limit=limit, offset=offset),
            ).fetchall()
        return [dict(row) for row in rows]

    def clear_messages(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM context_summaries")
            conn.execute("DELETE FROM messages")
            conn.execute("DELETE FROM process_logs")

    def save_digest(self, record: DigestRecord) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO digests (
                    digest_date, total_fetched, selected_count, digest_markdown,
                    pushed_paper_ids_json, status, proxy_note, error_message, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(digest_date) DO UPDATE SET
                    total_fetched = excluded.total_fetched,
                    selected_count = excluded.selected_count,
                    digest_markdown = excluded.digest_markdown,
                    pushed_paper_ids_json = excluded.pushed_paper_ids_json,
                    status = excluded.status,
                    proxy_note = excluded.proxy_note,
                    error_message = excluded.error_message,
                    created_at = excluded.created_at
                """,
                (
                    record.digest_date,
                    record.total_fetched,
                    record.selected_count,
                    record.digest_markdown,
                    json.dumps(record.pushed_paper_ids, ensure_ascii=False),
                    record.status,
                    record.proxy_note,
                    record.error_message,
                    record.created_at,
                ),
            )

    def get_digest(self, digest_date: str) -> DigestRecord | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM digests WHERE digest_date = ?", (digest_date,)
            ).fetchone()
        return self._row_to_digest(row) if row else None

    def get_latest_digest(self, *, only_ok: bool = False) -> DigestRecord | None:
        query = "SELECT * FROM digests"
        if only_ok:
            query += " WHERE status = 'ok'"
        query += " ORDER BY digest_date DESC LIMIT 1"
        with self._lock, self._connect() as conn:
            row = conn.execute(query).fetchone()
        return self._row_to_digest(row) if row else None

    def list_digests(self, limit: int = 30) -> list[DigestRecord]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM digests ORDER BY digest_date DESC LIMIT ?", (limit,)
            ).fetchall()
        return [self._row_to_digest(r) for r in rows]

    @staticmethod
    def _row_to_digest(row: sqlite3.Row) -> DigestRecord:
        return DigestRecord(
            digest_date=row["digest_date"],
            total_fetched=row["total_fetched"],
            selected_count=row["selected_count"],
            digest_markdown=row["digest_markdown"],
            pushed_paper_ids=json.loads(row["pushed_paper_ids_json"] or "[]"),
            status=row["status"],
            proxy_note=row["proxy_note"],
            error_message=row["error_message"],
            created_at=row["created_at"],
        )

    def upsert_papers(self, papers: list[PaperRecord], *, digest_date: str = "") -> None:
        now = datetime.now().isoformat()
        with self._lock, self._connect() as conn:
            for p in papers:
                conn.execute(
                    """
                    INSERT INTO papers (
                        paper_id, digest_date, title, authors_json, upvotes, abstract,
                        hf_url, pdf_url, published_date, selected, priority_tier, topic_tag,
                        reason, local_pdf_path, parsed_md_path, parsed_ir_path, assets_dir, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(paper_id) DO UPDATE SET
                        digest_date = CASE WHEN excluded.digest_date != '' THEN excluded.digest_date ELSE papers.digest_date END,
                        title = excluded.title,
                        authors_json = excluded.authors_json,
                        upvotes = excluded.upvotes,
                        abstract = CASE WHEN excluded.abstract != '' THEN excluded.abstract ELSE papers.abstract END,
                        hf_url = excluded.hf_url,
                        pdf_url = CASE WHEN excluded.pdf_url != '' THEN excluded.pdf_url ELSE papers.pdf_url END,
                        published_date = excluded.published_date,
                        selected = excluded.selected,
                        priority_tier = excluded.priority_tier,
                        topic_tag = excluded.topic_tag,
                        reason = excluded.reason,
                        local_pdf_path = CASE WHEN excluded.local_pdf_path != '' THEN excluded.local_pdf_path ELSE papers.local_pdf_path END,
                        parsed_md_path = CASE WHEN excluded.parsed_md_path != '' THEN excluded.parsed_md_path ELSE papers.parsed_md_path END,
                        parsed_ir_path = CASE WHEN excluded.parsed_ir_path != '' THEN excluded.parsed_ir_path ELSE papers.parsed_ir_path END,
                        assets_dir = CASE WHEN excluded.assets_dir != '' THEN excluded.assets_dir ELSE papers.assets_dir END,
                        updated_at = excluded.updated_at
                    """,
                    (
                        p.paper_id,
                        digest_date or p.published_date,
                        p.title,
                        json.dumps(p.authors, ensure_ascii=False),
                        p.upvotes,
                        p.abstract,
                        p.hf_url,
                        p.pdf_url,
                        p.published_date,
                        1 if p.selected else 0,
                        p.priority_tier,
                        p.topic_tag,
                        p.reason,
                        p.local_pdf_path,
                        p.parsed_md_path,
                        p.parsed_ir_path,
                        p.assets_dir,
                        now,
                    ),
                )

    def list_cached_papers(self) -> list[PaperRecord]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM papers WHERE local_pdf_path != ''").fetchall()
        return [self._row_to_paper(row) for row in rows]

    def relocate_library_pdf(self, previous: Path, destination: Path) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("UPDATE papers SET local_pdf_path = ? WHERE local_pdf_path = ?",
                         (str(destination), str(previous)))

    def update_cached_pdf_path(self, paper_id: str, previous: str, path: str, title: str) -> bool:
        with self._lock, self._connect() as conn:
            return conn.execute(
                "UPDATE papers SET local_pdf_path = ?, title = ? WHERE paper_id = ? AND local_pdf_path = ?",
                (path, title, paper_id, previous),
            ).rowcount == 1

    def get_paper(self, paper_id: str) -> PaperRecord | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM papers WHERE paper_id = ?", (paper_id,)).fetchone()
        return self._row_to_paper(row) if row else None

    def list_papers(self, *, digest_date: str = "", limit: int = 100) -> list[PaperRecord]:
        with self._lock, self._connect() as conn:
            if digest_date:
                rows = conn.execute(
                    "SELECT * FROM papers WHERE digest_date = ? ORDER BY upvotes DESC LIMIT ?",
                    (digest_date, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM papers ORDER BY digest_date DESC, upvotes DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        return [self._row_to_paper(r) for r in rows]

    def fill_missing_paper_title(self, paper_id: str, title: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE papers SET title = ? WHERE paper_id = ? AND (title = '' OR title = paper_id)",
                (title, paper_id),
            )

    def find_papers(self, query: str, limit: int = 5) -> list[PaperRecord]:
        q = query.strip()
        if not q:
            return []
        exact = self.get_paper(q)
        if exact:
            return [exact]
        like = f"%{q}%"
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM papers
                WHERE paper_id LIKE ? OR title LIKE ? OR abstract LIKE ?
                ORDER BY digest_date DESC, upvotes DESC
                LIMIT ?
                """,
                (like, like, like, limit),
            ).fetchall()
            if not rows:
                terms = list(dict.fromkeys(re.findall(r"[\w]{2,}", q)))[:12]
                if len(terms) > 1:
                    fields = ["(title LIKE ? OR abstract LIKE ?)" for _ in terms]
                    args = [pattern for term in terms for pattern in (f"%{term}%", f"%{term}%")]
                    rows = conn.execute(
                        f"SELECT * FROM papers WHERE {' AND '.join(fields)} "
                        "ORDER BY digest_date DESC, upvotes DESC LIMIT ?", (*args, limit),
                    ).fetchall()
        return [self._row_to_paper(r) for r in rows]

    @staticmethod
    def _row_to_paper(row: sqlite3.Row) -> PaperRecord:
        return PaperRecord(
            paper_id=row["paper_id"],
            title=row["title"],
            authors=json.loads(row["authors_json"] or "[]"),
            upvotes=row["upvotes"],
            abstract=row["abstract"],
            hf_url=row["hf_url"],
            pdf_url=row["pdf_url"],
            published_date=row["published_date"],
            selected=bool(row["selected"]),
            priority_tier=row["priority_tier"],
            topic_tag=row["topic_tag"],
            reason=row["reason"],
            local_pdf_path=row["local_pdf_path"],
            parsed_md_path=row["parsed_md_path"],
            parsed_ir_path=row["parsed_ir_path"],
            assets_dir=row["assets_dir"],
        )
