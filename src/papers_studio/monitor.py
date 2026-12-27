"""Local read-only viewer for persisted PapersStudio records."""

import argparse
import sqlite3
import webbrowser
from contextlib import asynccontextmanager, closing
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException, Query
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from papers_studio.config.manager import ConfigManager


def quote(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def create_monitor_app(db: Path, open_url: str = "") -> FastAPI:
    @asynccontextmanager
    async def lifespan(app):
        if open_url:
            import asyncio

            asyncio.get_running_loop().call_later(0.6, webbrowser.open, open_url)
        yield

    app = FastAPI(openapi_url=None, lifespan=lifespan)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])

    @app.middleware("http")
    async def secure_response(request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = "default-src 'self'; frame-ancestors 'none'"
        return response

    @app.get("/records")
    def records(view: str = "", page: int = Query(1, ge=1, le=10**9), q: str = ""):
        if not db.is_file():
            raise HTTPException(404, "未找到数据库，请启动 PapersStudio 或检查数据目录。")
        try:
            with closing(sqlite3.connect(db.absolute().as_uri() + "?mode=ro", uri=True)) as conn:
                conn.row_factory = sqlite3.Row
                conn.execute("BEGIN")
                tables = [r[0] for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT GLOB 'sqlite_*' ORDER BY name")]
                table = view or ("process_logs" if "process_logs" in tables else "messages")
                if table not in tables:
                    raise HTTPException(404, "找不到数据表，请刷新页面。")
                schema = [dict(r) for r in conn.execute("SELECT * FROM pragma_table_info(?)", (table,))]
                clause = "FROM " + quote(table)
                if q:
                    clause += " WHERE " + " OR ".join(
                        f"instr(lower({quote(col['name'])}),lower(:q))" for col in schema)
                size = 20
                params = {"q": q, "offset": (page - 1) * size, "size": size}
                total = conn.execute("SELECT count(*) " + clause, params).fetchone()[0]
                rows = conn.execute(f"SELECT * {clause} ORDER BY rowid DESC LIMIT :size OFFSET :offset",
                                    params).fetchall()
                return {"tables": tables, "table": table, "schema": schema,
                        "items": [dict(row) for row in rows], "total": total, "size": size}
        except sqlite3.Error as exc:
            raise HTTPException(503, f"数据库读取失败。{exc}") from exc

    app.mount("/", StaticFiles(directory=Path(__file__).with_name("monitor_static"), html=True))
    return app


def main():
    parser = argparse.ArgumentParser(description="PapersStudio 实时监控")
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--no-open", action="store_true", help="不自动打开浏览器")
    parser.add_argument("--db", type=Path, help="指定 SQLite 数据库")
    args = parser.parse_args()
    db = args.db or Path(ConfigManager().config.data_dir) / "papers_studio.db"
    url = f"http://127.0.0.1:{args.port}/"
    print(f"{db.expanduser()} → {url}")
    uvicorn.run(create_monitor_app(db.expanduser(), "" if args.no_open else url),
                host="127.0.0.1", port=args.port, access_log=False)


if __name__ == "__main__":
    main()
