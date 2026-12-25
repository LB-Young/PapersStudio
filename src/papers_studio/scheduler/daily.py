"""In-app daily digest scheduler (dispatches into the unified PaperStudioAgent)."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from loguru import logger

from papers_studio.agent.runtime import DAILY_DIGEST_PROMPT, PaperStudioAgent
from papers_studio.config.manager import ConfigManager
from papers_studio.domain.models import ChatMessage
from papers_studio.storage.store import StudioStore
from papers_studio.tools.base import ToolResult


class DailyDigestScheduler:
    """Runs inside the app process to trigger the 21:30 Asia/Shanghai digest via the unified agent."""

    def __init__(
        self,
        config_manager: ConfigManager,
        store: StudioStore,
        agent: PaperStudioAgent,
        on_digest: Callable[[ChatMessage], Awaitable[None]] | None = None,
    ) -> None:
        self.config_manager = config_manager
        self.store = store
        self.agent = agent
        self.on_digest = on_digest
        self._task: asyncio.Task[None] | None = None
        self._running = False
        self._skipped_date = ""
        self._run_lock = asyncio.Lock()

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._running = True
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        self._running = False
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    async def _loop(self) -> None:
        await asyncio.sleep(2.0)
        await self._check_and_run(is_startup=True)
        while self._running:
            await asyncio.sleep(30.0)
            await self._check_and_run(is_startup=False)

    async def _check_and_run(self, *, is_startup: bool) -> None:
        cfg = self.config_manager.config
        if not cfg.schedule.enabled:
            return
        try:
            tz = ZoneInfo(cfg.schedule.timezone)
            now = datetime.now(tz)
            hh, mm = [int(x) for x in cfg.schedule.daily_time.split(":", 1)]
        except Exception:
            return

        today_str = now.strftime("%Y-%m-%d")
        if (now.hour, now.minute) < (hh, mm):
            return
        if is_startup and not cfg.schedule.catch_up_on_start:
            self._skipped_date = today_str
        if self._skipped_date == today_str:
            return

        existing = self.store.get_digest(today_str)
        if existing is not None and existing.status in {"ok", "empty"}:
            return
        retry_after = self.store.get_digest_job(today_str).get("retry_after")
        if retry_after and now < datetime.fromisoformat(retry_after):
            return

        msg = await self.run_digest(today_str, source="schedule")
        if msg and self.on_digest is not None:
            await self.on_digest(msg)

    def status(self, date: str) -> dict:
        job = self.store.get_digest_job(date)
        return {"date": date, **{key: value for key, value in job.items() if key != "fetch"}}

    async def run_digest(self, date: str, *, source: str, refresh: bool = False) -> ChatMessage | None:
        async with self._run_lock:
            saved = self.store.get_digest(date)
            if source == "schedule" and saved and saved.status in {"ok", "empty"}:
                return None

            now = datetime.now(ZoneInfo(self.config_manager.config.schedule.timezone))
            job = self.store.get_digest_job(date)
            state = {"attempted_at": now.isoformat(), "status": "running"}
            fetch = None if refresh else job.get("fetch")
            if fetch:
                state["fetch"] = fetch
            self.store.save_digest_job(date, state)
            try:
                if not fetch:
                    result = await self.agent.tools.execute("fetch_hf_daily_papers", {"date": date})
                    if not result.success:
                        raise RuntimeError(f"论文抓取失败：{result.content}")
                    fetch = {"content": result.content, "data": result.data}
                    state["fetch"] = fetch
                    self.store.save_digest_job(date, state)

                total = fetch["data"]["total_fetched"]
                if total == 0 and saved and saved.status == "ok":
                    self.store.save_digest_job(date, {"attempted_at": state["attempted_at"], "status": "ok"})
                    return ChatMessage(id=f"digest-status-{date}", role="assistant", kind="digest", metadata={"digest_date": date}, content="当天已有摘要，本次未抓取到新增论文。")
                if total == 0:
                    content = f"📄 HF 每日论文 · {date}（共 0 篇）"
                    result = await self.agent.tools.execute("save_daily_digest", {
                        "date": date, "digest_markdown": content, "selected_paper_ids": [], "status": "empty",
                    })
                    if not result.success:
                        raise RuntimeError(result.content)
                    msg = self.store.append_message(role="assistant", content=content, kind="digest", metadata={"digest_date": date})
                else:
                    msg = await self.agent.run_turn(
                        f"{DAILY_DIGEST_PROMPT}（目标日期：{date}）",
                        kind="digest", model_id=self.config_manager.config.digest_model or None,
                        record_user_message=False, source=source,
                        digest_seed=ToolResult(True, **fetch),
                    )
                    current = self.store.get_digest(date)
                    if not current or current.status not in {"ok", "empty"} or (
                        current == saved and bool(fetch["data"]["new_paper_ids_for_supplement"])
                    ):
                        raise RuntimeError(msg.content[:300] or "摘要未保存。")
                    if msg.kind == "error":
                        msg = self.store.append_message(role="assistant", content=current.digest_markdown, kind="digest", metadata={"digest_date": date})

                self.store.save_digest_job(date, {"attempted_at": state["attempted_at"], "status": "ok"})
                return msg
            except Exception as exc:
                state.update(
                    status="failed", error=str(exc)[:300],
                    retry_after=(datetime.now(now.tzinfo) + timedelta(minutes=15)).isoformat(),
                )
                self.store.save_digest_job(date, state)
                logger.warning("Daily digest for {} is incomplete: {}", date, state["error"])
                return None
