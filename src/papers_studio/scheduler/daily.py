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
        self._retry_after: datetime | None = None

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
        if self._skipped_date == today_str or (self._retry_after and now < self._retry_after):
            return

        existing = self.store.get_digest(today_str)
        if existing is not None and existing.status in {"ok", "empty"}:
            return

        # An unsaved or failed digest should not run again on every polling tick.
        self._retry_after = now + timedelta(minutes=15)
        try:
            logger.info(f"Running scheduled daily digest for {today_str} via PaperStudioAgent")
            msg = await self.agent.run_turn(
                f"{DAILY_DIGEST_PROMPT}（目标日期：{today_str}）",
                kind="digest",
                model_id=cfg.digest_model or None,
                record_user_message=False,
                source="schedule",
            )
            saved = self.store.get_digest(today_str)
            if saved is None or saved.status not in {"ok", "empty"}:
                logger.warning(f"Daily digest for {today_str} is incomplete; retrying after the cooldown")
                return
            self._retry_after = None
            if self.on_digest is not None:
                await self.on_digest(msg)
        except Exception as exc:
            logger.exception(f"Scheduled daily digest failed: {exc}")
