"""CLI entrypoints for PapersStudio."""

from __future__ import annotations

import asyncio

import typer
import uvicorn

from papers_studio.agent.runtime import DAILY_DIGEST_PROMPT, PaperStudioAgent
from papers_studio.api.app import create_app
from papers_studio.config.manager import ConfigManager
from papers_studio.desktop.app import launch_desktop_app
from papers_studio.llm.client import LLMClient
from papers_studio.storage.store import StudioStore

app = typer.Typer(help="PapersStudio - Local paper intelligence and deep-discussion studio.")


@app.callback(invoke_without_command=True)
def default_cmd(ctx: typer.Context) -> None:
    """Launch the native desktop app by default."""
    if ctx.invoked_subcommand is None:
        launch_desktop_app()


@app.command("app")
def cmd_app() -> None:
    """Launch the pywebview native desktop app."""
    launch_desktop_app()


@app.command("serve")
def cmd_serve(host: str = "", port: int = 0) -> None:
    """Run the FastAPI server without opening a GUI window (e.g., for API / FutureWork)."""
    cfg_mgr = ConfigManager()
    fastapi_app = create_app(cfg_mgr)
    uvicorn.run(
        fastapi_app,
        host=host or cfg_mgr.config.server.host,
        port=port or cfg_mgr.config.server.port,
    )


@app.command("digest")
def cmd_digest(date: str = "") -> None:
    """Run the daily Hugging Face paper digest through the unified agent."""
    cfg_mgr = ConfigManager()
    store = StudioStore(cfg_mgr.data_dir / "papers_studio.db")
    agent = PaperStudioAgent(cfg_mgr, store, LLMClient())
    instruction = DAILY_DIGEST_PROMPT + (f"（目标日期：{date}）" if date else "")
    msg = asyncio.run(
        agent.run_turn(instruction, kind="digest", record_user_message=False, source="cli")
    )
    typer.echo(msg.content)


def main() -> None:
    app()


if __name__ == "__main__":
    main()
