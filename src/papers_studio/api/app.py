"""FastAPI application for local desktop UI, REST/SSE API, and FutureWork integration."""

from __future__ import annotations

import asyncio
import json
import re
from contextlib import asynccontextmanager
from datetime import date as CalendarDate, datetime
from zoneinfo import ZoneInfo
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, HttpUrl

from papers_studio.agent.context import ContextBudget, estimate_tokens
from papers_studio.agent.runtime import PaperStudioAgent
from papers_studio.config.manager import ConfigManager
from papers_studio.config.schema import MIN_CONTEXT_WINDOW, MIN_MAX_TOKENS, AppConfig, ModelProfile, ModelProvider
from papers_studio.api.library import DesktopLibrary
from papers_studio.domain.models import ChatMessage
from papers_studio.llm.client import LLMClient, list_ollama_models, ollama_model_capabilities, ollama_server_url
from papers_studio.llm import lmstudio
from papers_studio.scheduler.daily import DailyDigestScheduler
from papers_studio.storage.store import StudioStore

STATIC_DIR = Path(__file__).resolve().parent.parent / "desktop" / "static"


class LibraryChangeRequest(BaseModel):
    action: Literal["file", "folder", "move", "trash"]
    path: str
    destination: str = ""


class LibraryDocumentRequest(BaseModel):
    path: str
    content: str = Field(max_length=4_000_000)
    revision: str


class ChatStreamRequest(BaseModel):
    message: str
    use_web_search: bool = True
    library_path: str = Field(default="", max_length=4096)
    model_id: str | None = None


class DigestRunRequest(BaseModel):
    date: str | None = None
    force: bool = False


class SetActiveModelRequest(BaseModel):
    model_id: str


class SetModelRolesRequest(BaseModel):
    active_model: str
    vision_model: str = ""
    digest_model: str | None = None


class GenerationSettings(BaseModel):
    context_window: int | None = Field(default=None, ge=MIN_CONTEXT_WINDOW)
    max_tokens: int = Field(ge=MIN_MAX_TOKENS)
    timeout_seconds: float = Field(gt=0, allow_inf_nan=False)
    temperature: float = Field(ge=0, le=2)


class ModelConnectionRequest(BaseModel):
    profile_id: str = ""
    base_url: HttpUrl
    model: str = Field(min_length=1)
    api_key: str = ""
    context_window: int = Field(default=MIN_CONTEXT_WINDOW, ge=MIN_CONTEXT_WINDOW)
    label: str = Field(min_length=1)


class UpsertModelRequest(BaseModel):
    id: str
    label: str = ""
    provider: ModelProvider = "deepseek"
    model: str
    base_url: str
    api_key_env: str = ""
    api_key: str = ""


class FutureWorkAgentRequest(BaseModel):
    protocol: str = "futurework-agent-v1"
    agent_id: str = "papers_studio"
    scope: dict[str, Any] = Field(default_factory=dict)
    message: str
    history: list[dict[str, Any]] = Field(default_factory=list)


def _sse(event: str, data: Any) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def create_app(config_manager: ConfigManager | None = None) -> FastAPI:
    """Build and wire the PapersStudio FastAPI application around a single PaperStudioAgent."""
    cfg_mgr = config_manager or ConfigManager()
    store = StudioStore(cfg_mgr.data_dir / "papers_studio.db")
    llm = LLMClient()
    agent = PaperStudioAgent(cfg_mgr, store, llm)

    event_subscribers: set[asyncio.Queue[dict[str, Any]]] = set()

    async def broadcast(event_type: str, payload: Any) -> None:
        for q in list(event_subscribers):
            await q.put({"event": event_type, "data": payload})

    async def on_scheduled_digest(msg: ChatMessage) -> None:
        await broadcast("digest_pushed", msg.model_dump())

    scheduler = DailyDigestScheduler(cfg_mgr, store, agent, on_digest=on_scheduled_digest)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        scheduler.start()
        try:
            yield
        finally:
            await scheduler.stop()

    app = FastAPI(title="PapersStudio API", version="0.1.0", lifespan=lifespan)

    if STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    library = DesktopLibrary(cfg_mgr)

    @app.get("/api/v1/library")
    async def library_entries(path: str = "", folders: bool = False) -> dict[str, Any]:
        try:
            return await asyncio.to_thread(library.entries, path, folders)
        except (ValueError, OSError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/v1/library")
    async def change_library(req: LibraryChangeRequest, x_papers_studio: str = Header(default="")) -> dict[str, bool]:
        if x_papers_studio != "library":
            raise HTTPException(status_code=403, detail="此操作必须从论文库界面发起。")
        try:
            async with agent.tools.get("paper_discussion_files").lock:
                await asyncio.to_thread(library.change, req.action, req.path, req.destination)
        except (ValueError, OSError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True}

    @app.get("/api/v1/library/document")
    async def library_document(path: str) -> dict[str, Any]:
        try:
            return await asyncio.to_thread(library.document, path)
        except (ValueError, RuntimeError, OSError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/v1/library/document/page")
    async def library_document_page(path: str, page: int = 1) -> Response:
        try:
            image = await asyncio.to_thread(library.pdf_page, path, page)
        except (ValueError, RuntimeError, OSError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return Response(image, media_type="image/png", headers={"Cache-Control": "no-store"})

    @app.put("/api/v1/library/document")
    async def save_library_document(
        request: LibraryDocumentRequest, x_papers_studio: str = Header(default="")
    ) -> dict[str, str]:
        if x_papers_studio != "library":
            raise HTTPException(status_code=403, detail="此操作必须从论文库界面发起。")
        try:
            async with agent.tools.get("paper_discussion_files").lock:
                revision = await asyncio.to_thread(
                    library.save_document, request.path, request.content, request.revision,
                )
        except FileExistsError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except (ValueError, OSError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"revision": revision}

    @app.get("/")
    async def index() -> FileResponse:
        index_file = STATIC_DIR / "index.html"
        if not index_file.is_file():
            raise HTTPException(status_code=404, detail="Desktop UI static assets not found.")
        return FileResponse(index_file)

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "active_model": cfg_mgr.config.active_model,
            "schedule": cfg_mgr.config.schedule.daily_time,
            "tools": agent.tools.list_names(),
            "skills": agent.skills.list_names(),
        }

    @app.get("/api/v1/session/messages")
    async def get_messages(limit: int = 200) -> dict[str, Any]:
        msgs = store.list_messages(limit=limit)
        return {"messages": [m.model_dump() for m in msgs]}

    session_lock = asyncio.Lock()

    def ui_context():
        cfg = cfg_mgr.config
        summary, history = store.context_history("ui", cfg.agent.preserve_turns)
        budget = ContextBudget(cfg.resolve_model(), cfg.agent, agent.llm, store, "ui", history, summary)
        messages = agent._build_initial_messages("", history)[:-1]
        return budget, messages

    @app.get("/api/v1/session/context")
    async def get_context() -> dict[str, Any]:
        budget, messages = ui_context()
        summaries = store.context_summaries("ui")
        active = next((item for item in reversed(summaries) if item["preserve_turns"] == budget.keep), None)
        return {
            "summaries": summaries, "active": active["id"] if active else None,
            "history": [m.id for m in budget.history],
            "tokens": estimate_tokens(budget._messages(messages), []),
            "window": budget.profile.context_window, "threshold": cfg_mgr.config.agent.history_compaction_percent,
        }

    @app.post("/api/v1/session/compact")
    async def compact_context() -> dict[str, Any]:
        if session_lock.locked():
            raise HTTPException(409, "对话处理中，请稍后重试。")
        async with session_lock:
            budget, messages = ui_context()
            ok, notice = await budget.compact(messages, [], "manual")
            return {"success": ok, "message": notice}

    @app.post("/api/v1/session/clear")
    async def clear_messages() -> dict[str, str]:
        if session_lock.locked():
            raise HTTPException(409, "对话处理中，请稍后重试。")
        store.clear_messages()
        return {"status": "cleared"}

    @app.post("/api/v1/session/chat/stream")
    async def chat_stream(req: ChatStreamRequest) -> StreamingResponse:
        async def generator():
            async with session_lock:
                async for event in run_chat():
                    yield event

        async def run_chat():
            pending = False
            steps = []
            try:
                async for item in agent.stream_turn(
                    req.message,
                    kind="chat",
                    model_id=req.model_id,
                    record_user_message=True,
                    source="ui",
                    use_web_search=req.use_web_search,
                    library_path=req.library_path,
                ):
                    if item["event"] == "user_message":
                        pending = True
                    elif item["event"] == "trace":
                        steps.append(item["data"])
                    elif item["event"] in {"done", "error"}:
                        pending = False
                    yield _sse(item["event"], item["data"])
            finally:
                # StreamingResponse cancels the in-flight agent await on disconnect.
                if pending:
                    store.append_message(role="assistant", content="已停止回答", kind="chat",
                                         metadata={"source": "ui", "stop_reason": "interrupted",
                                                   "execution_trace": steps})

        return StreamingResponse(generator(), media_type="text/event-stream")

    def digest_date(value: str | None) -> str:
        if not value:
            return datetime.now(ZoneInfo(cfg_mgr.config.schedule.timezone)).date().isoformat()
        try:
            return CalendarDate.fromisoformat(value).isoformat()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="请选择有效的日报日期。") from exc

    @app.get("/api/v1/digests/status")
    async def digest_status(date: str | None = None) -> dict[str, Any]:
        target = digest_date(date)
        status = scheduler.status(target)
        if "status" not in status:
            saved = store.get_digest(target)
            status["status"] = saved.status if saved else "pending"
        return status

    @app.post("/api/v1/digests/run")
    async def run_digest(req: DigestRunRequest) -> dict[str, Any]:
        target = digest_date(req.date)
        msg = await scheduler.run_digest(target, source="ui_button", refresh=req.force)
        if msg:
            await broadcast("session_message", msg.model_dump())
        return {"message": msg.model_dump() if msg else None, "job": scheduler.status(target)}

    @app.get("/api/v1/digests")
    async def list_digests(limit: int = 30) -> dict[str, Any]:
        return {"digests": [d.model_dump() for d in store.list_digests(limit=limit)]}

    @app.get("/api/v1/papers")
    async def list_papers(digest_date: str = "", limit: int = 100) -> dict[str, Any]:
        return {"papers": [p.model_dump() for p in store.list_papers(digest_date=digest_date, limit=limit)]}

    @app.get("/api/v1/papers/{paper_id}/assets/{asset_path:path}")
    async def get_paper_asset(paper_id: str, asset_path: str) -> FileResponse:
        papers_root = (cfg_mgr.data_dir / "papers").resolve()
        assets_root = (papers_root / paper_id / "parsed" / "assets").resolve()
        target = (assets_root / asset_path).resolve()
        if not assets_root.is_relative_to(papers_root) or not target.is_relative_to(assets_root) or not target.is_file():
            raise HTTPException(status_code=404, detail="Paper asset not found.")
        return FileResponse(target)

    def ollama_base_url() -> str:
        profile = cfg_mgr.config.models.get("ollama-local")
        if profile and profile.provider == "ollama":
            return profile.base_url
        return "http://127.0.0.1:11434/v1"

    async def discover_lmstudio():
        try:
            return await lmstudio.list_lmstudio_models(), ""
        except httpx.HTTPStatusError as exc:
            return {}, f"LM Studio 返回 HTTP {exc.response.status_code}，请检查服务版本和认证设置。"
        except (httpx.HTTPError, ValueError, TypeError, AttributeError):
            return {}, "无法读取 LM Studio 模型，请检查 Local Server 和服务地址。"

    @app.get("/api/v1/models")
    async def list_models(include_capabilities: bool = False) -> dict[str, Any]:
        cfg = cfg_mgr.config
        ollama_url = ollama_base_url()
        discovered_ollama, (studio, studio_error) = await asyncio.gather(
            list_ollama_models(ollama_url), discover_lmstudio()
        )
        models_out = []
        for m in cfg.models.values():
            d = m.model_dump(exclude={"api_key"})
            d["has_key"] = cfg_mgr.has_api_key(m)
            models_out.append(d)
        return {
            "active_model": cfg.active_model,
            "vision_model": cfg.vision_model,
            "digest_model": cfg.digest_model,
            "models": models_out,
            "lmstudio_models": studio,
            "lmstudio_error": studio_error,
            "lmstudio_base_url": lmstudio.server_url() + "/v1",
            "discovered_ollama": discovered_ollama,
            "ollama_base_url": ollama_url,
            "ollama_capabilities": (
                await ollama_model_capabilities(ollama_url, discovered_ollama) if include_capabilities else {}
            ),
        }

    @app.put("/api/v1/models/roles")
    async def set_model_roles(req: SetModelRolesRequest) -> dict[str, Any]:
        selections = req.model_dump(exclude_none=True)
        local_names = list(dict.fromkeys(
            model.removeprefix("ollama:") for model in selections.values() if model.startswith("ollama:")
        ))
        base_url = ollama_base_url()
        caps = await ollama_model_capabilities(base_url, local_names) if local_names else {}
        profiles = dict(cfg_mgr.config.models)
        new_profiles = {}
        studio = {}
        for role, selection in selections.items():
            existing = profiles.get(selection)
            if existing and existing.provider == "lmstudio":
                # Preserve unchanged roles even if the local server is temporarily offline.
                if getattr(cfg_mgr.config, role) == selection:
                    continue
                selection = "lmstudio:" + existing.model
            provider, _, name = selection.partition(":")
            if provider not in {"ollama", "lmstudio"} or not name:
                continue
            options = {}
            if provider == "lmstudio":
                if not studio:
                    studio, error = await discover_lmstudio()
                    if error:
                        raise HTTPException(status_code=422, detail=error)
                info = studio.get(name, {})
                abilities = info.get("capabilities", [])
                url = lmstudio.server_url() + "/v1"
                if info:
                    options = {key: info[key] for key in ("context_window", "max_tokens")}
                label = "LM Studio"
            else:
                abilities = caps.get(name, [])
                url = base_url
                label = "Ollama"
            required = {"completion", "tools"} if role != "vision_model" else {"vision"}
            if not required.issubset(abilities):
                raise HTTPException(status_code=422, detail=f"{label} 模型 {name} 不可用或缺少所需能力。")
            model_id = next((
                profile.id for profile in profiles.values()
                if profile.provider == provider and profile.model == name
                and ollama_server_url(profile.base_url) == ollama_server_url(url)
            ), None)
            if model_id is None:
                slug = provider + "-" + re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
                model_id = slug
                suffix = 2
                while model_id in profiles:
                    model_id = f"{slug}-{suffix}"
                    suffix += 1
                profile = ModelProfile(id=model_id, label=name, provider=provider, model=name, base_url=url, **options)
                profiles[model_id] = profile
                new_profiles[model_id] = profile.model_dump()
            selections[role] = model_id
        try:
            updated = cfg_mgr.update_partial({**selections, "models": new_profiles})
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"active_model": updated.active_model, "vision_model": updated.vision_model}

    @app.post("/api/v1/models/active")
    async def set_active_model(req: SetActiveModelRequest) -> dict[str, Any]:
        try:
            updated = cfg_mgr.set_active_model(req.model_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {"active_model": updated.active_model}

    @app.put("/api/v1/models/{model_id}/generation")
    async def set_generation(model_id: str, req: GenerationSettings) -> dict[str, Any]:
        profile = cfg_mgr.config.models.get(model_id)
        if not profile:
            raise HTTPException(status_code=404, detail="找不到模型。")
        if req.max_tokens >= (req.context_window or profile.context_window):
            raise HTTPException(status_code=422, detail="输出上限须小于上下文长度。")
        settings = req.model_dump(exclude_none=True)
        cfg_mgr.upsert_model(profile.model_copy(update=settings))
        return settings

    @app.post("/api/v1/models/connections")
    async def save_model_connection(req: ModelConnectionRequest) -> dict[str, str]:
        base_url = str(req.base_url).rstrip("/")
        model, label = req.model.strip(), req.label.strip()
        if not model or not label or req.base_url.username or req.base_url.password or req.base_url.query or req.base_url.fragment:
            raise HTTPException(status_code=422, detail="请填写平台模型、别名和有效的 API 地址。")
        existing = cfg_mgr.config.models.get(req.profile_id)
        if req.profile_id and (existing is None or existing.provider in {"ollama", "lmstudio"}):
            raise HTTPException(status_code=404, detail="找不到此远程模型连接。")

        if existing and existing.max_tokens >= req.context_window:
            raise HTTPException(status_code=422, detail="上下文窗口必须大于已配置的最大输出。")
        provider: ModelProvider = "openai_compatible"
        if req.base_url.host == "api.anthropic.com" or base_url.endswith("/messages"):
            provider = "anthropic_compatible"
        elif req.base_url.host == "api.deepseek.com":
            provider = "deepseek"

        model_id = existing.id if existing else f"remote-{uuid4().hex}"
        old_url = urlsplit(existing.base_url) if existing else None
        same_host = old_url is not None and old_url.scheme == req.base_url.scheme and (
            old_url.hostname == req.base_url.host
            and (old_url.port or (443 if old_url.scheme == "https" else 80)) == req.base_url.port
        )
        env_name = existing.api_key_env if same_host else ""
        direct_key = existing.api_key if same_host else ""
        new_key = req.api_key.strip()
        if new_key:
            if any(char in new_key for char in "\r\n"):
                raise HTTPException(status_code=422, detail="API Key 必须为单行。")
            env_id = re.sub(r"[^A-Z0-9]+", "_", model_id.upper())
            env_name = f"PAPERS_STUDIO_{env_id}_KEY"
            cfg_mgr.set_env_secret(env_name, new_key)
            direct_key = ""

        profile = ModelProfile(
            id=model_id, label=label, provider=provider, model=model, base_url=base_url,
            api_key_env=env_name, api_key=direct_key, context_window=req.context_window,
            timeout_seconds=existing.timeout_seconds if existing else 120.0,
            temperature=existing.temperature if existing else 0.3,
            max_tokens=existing.max_tokens if existing else MIN_MAX_TOKENS,
        )
        cfg_mgr.upsert_model(profile)
        return {"id": model_id}

    @app.post("/api/v1/models")
    async def upsert_model(req: UpsertModelRequest, set_active: bool = True) -> dict[str, Any]:
        env_name = req.api_key_env.strip()
        raw_key = req.api_key.strip()
        if env_name.startswith("sk-") and not raw_key:
            raw_key = env_name
            env_name = "DEEPSEEK_API_KEY" if req.provider == "deepseek" else f"PAPERS_STUDIO_{req.id.upper().replace('-', '_')}_KEY"

        if not env_name and req.provider == "deepseek":
            env_name = "DEEPSEEK_API_KEY"

        if raw_key:
            target_env = env_name or f"PAPERS_STUDIO_{req.id.upper().replace('-', '_')}_KEY"
            cfg_mgr.set_env_secret(target_env, raw_key)
            env_name = target_env

        existing = cfg_mgr.config.models.get(req.id)
        profile = ModelProfile(
            id=req.id,
            label=req.label or req.id,
            provider=req.provider,
            model=req.model,
            base_url=req.base_url,
            api_key_env=env_name,
            api_key=existing.api_key if existing and not env_name else "",
            timeout_seconds=existing.timeout_seconds if existing else 120.0,
            temperature=existing.temperature if existing else 0.3,
            max_tokens=existing.max_tokens if existing else MIN_MAX_TOKENS,
            context_window=existing.context_window if existing else MIN_CONTEXT_WINDOW,
        )
        updated = cfg_mgr.upsert_model(profile, set_active=set_active)
        return {
            "active_model": updated.active_model,
            "models": [
                {**m.model_dump(exclude={"api_key"}), "has_key": cfg_mgr.has_api_key(m)}
                for m in updated.models.values()
            ],
        }

    @app.get("/api/v1/config/defaults")
    async def system_defaults() -> dict[str, Any]:
        return AppConfig().model_dump(include={"agent", "schedule", "parser", "search", "network", "digest"})

    @app.get("/api/v1/config")
    async def get_config() -> dict[str, Any]:
        return cfg_mgr.config.model_dump()

    @app.patch("/api/v1/config")
    async def patch_config(patch: dict[str, Any]) -> dict[str, Any]:
        try:
            updated = cfg_mgr.update_partial(patch)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        agent.source.digest_config = updated.digest
        agent.source.network_config = updated.network
        agent.downloader.network_config = updated.network
        agent.web_searcher.network_config = updated.network
        agent.web_searcher.search_config = updated.search
        return updated.model_dump()

    @app.get("/api/v1/events")
    async def sse_events() -> StreamingResponse:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        event_subscribers.add(q)

        async def generator():
            try:
                while True:
                    item = await q.get()
                    yield _sse(item["event"], item["data"])
            finally:
                event_subscribers.discard(q)

        return StreamingResponse(generator(), media_type="text/event-stream")

    @app.post("/api/v1/futurework/agent")
    async def futurework_agent(req: FutureWorkAgentRequest) -> dict[str, str]:
        msg = await agent.run_turn(
            req.message,
            kind="chat",
            record_user_message=True,
            source="futurework",
        )
        return {"text": msg.content}

    app.state.config_manager = cfg_mgr
    app.state.store = store
    app.state.agent = agent
    return app
