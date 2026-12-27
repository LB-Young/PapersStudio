"""Unified async LLM client supporting DeepSeek, local Ollama, and tool calling."""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import httpx

from papers_studio.config.schema import ModelProfile


class LLMError(RuntimeError):
    """Raised when an LLM request fails."""

    def __init__(self, message: str, exchange: LLMResponse | None = None):
        super().__init__(message)
        self.exchange = exchange


@dataclass(slots=True)
class ToolCall:
    """A single function tool call returned by the LLM."""

    id: str
    name: str
    arguments: dict[str, Any]


@dataclass(slots=True)
class LLMResponse:
    """Structured response from a chat completion with optional tool calls."""

    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    raw_message: dict[str, Any] = field(default_factory=dict)
    finish_reason: str = ""
    recovered_thinking_error: bool = False
    request_body: dict[str, Any] = field(default_factory=dict)
    response_body: dict[str, Any] = field(default_factory=dict)
    retry_attempts: list[dict[str, Any]] = field(default_factory=list)


def _chat_completions_url(profile: ModelProfile) -> str:
    base = profile.base_url.rstrip("/")
    if base.endswith("/chat/completions"):
        return base
    if profile.provider in {"ollama", "lmstudio"} and not base.endswith("/v1"):
        base += "/v1"
    return f"{base}/chat/completions"


def _build_headers(profile: ModelProfile) -> dict[str, str]:
    headers = {"Content-Type": "application/json"}
    api_key = profile.api_key.strip()
    if not api_key and profile.api_key_env:
        env_spec = profile.api_key_env.strip()
        if env_spec.startswith("sk-"):
            api_key = env_spec
        else:
            api_key = os.environ.get(env_spec, "").strip()
    if profile.provider == "lmstudio" and not api_key:
        from papers_studio.llm.lmstudio import server_url
        if profile.base_url.rstrip("/") == server_url() + "/v1":
            api_key = os.getenv("LM_STUDIO_API_TOKEN", "")
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    elif profile.api_key_env or profile.provider == "deepseek":
        env_hint = profile.api_key_env or "DEEPSEEK_API_KEY"
        raise LLMError(
            f"未检测到模型 '{profile.id}' 的 API Key（环境变量 '{env_hint}' 为空）。请在右上角「设置」中直接填写 API Key。"
        )
    return headers


def _parse_tool_calls(raw_calls: list[dict[str, Any]] | None) -> list[ToolCall]:
    parsed: list[ToolCall] = []
    for tc in raw_calls or []:
        fn = tc.get("function") or {}
        raw_args = fn.get("arguments") or "{}"
        if isinstance(raw_args, str):
            try:
                decoded = json.loads(raw_args) if raw_args.strip() else {}
                args = decoded if isinstance(decoded, dict) else {"_raw": raw_args}
            except json.JSONDecodeError:
                args = {"_raw": raw_args}
        elif isinstance(raw_args, dict):
            args = raw_args
        else:
            args = {}
        parsed.append(
            ToolCall(
                id=str(tc.get("id") or f"call_{len(parsed)}"),
                name=str(fn.get("name") or ""),
                arguments=args,
            )
        )
    return parsed


def _anthropic_request(
    profile: ModelProfile, headers: dict[str, str], payload: dict[str, Any]
) -> tuple[str, dict[str, str], dict[str, Any]]:
    base_url = profile.base_url.rstrip("/")
    if not base_url.endswith("/messages"):
        base_url += "/messages" if base_url.endswith("/v1") else "/v1/messages"
    headers = dict(headers)
    if authorization := headers.pop("Authorization", ""):
        headers["x-api-key"] = authorization.removeprefix("Bearer ")
    headers["anthropic-version"] = "2023-06-01"
    messages: list[dict[str, Any]] = []
    system: list[str] = []
    for message in payload["messages"]:
        role = message["role"]
        content = message.get("content")
        if role == "system":
            if content:
                system.append(content)
            continue
        blocks: list[dict[str, Any]] = []
        if role == "tool":
            role = "user"
            blocks.append({"type": "tool_result", "tool_use_id": message["tool_call_id"], "content": content or ""})
        elif isinstance(content, str) and content:
            blocks.append({"type": "text", "text": content})
        elif isinstance(content, list):
            for part in content:
                if part["type"] == "image_url":
                    prefix, image = part["image_url"]["url"].split(",", 1)
                    mime = prefix.removeprefix("data:").removesuffix(";base64")
                    blocks.append({"type": "image", "source": {"type": "base64", "media_type": mime, "data": image}})
                else:
                    blocks.append(part)
        for call in _parse_tool_calls(message.get("tool_calls")):
            blocks.append({"type": "tool_use", "id": call.id, "name": call.name, "input": call.arguments})
        if blocks:
            if messages and messages[-1]["role"] == role:
                messages[-1]["content"].extend(blocks)
            else:
                messages.append({"role": role, "content": blocks})
    converted = {**payload, "messages": messages}
    if system:
        converted["system"] = "\n\n".join(system)
    if "tools" in payload:
        converted["tools"] = [
            {"name": fn["name"], "description": fn.get("description", ""), "input_schema": fn["parameters"]}
            for tool in payload["tools"]
            for fn in [tool["function"]]
        ]
    return base_url, headers, converted


def _anthropic_response(data: dict[str, Any], **details: Any) -> LLMResponse:
    blocks = data["content"]
    return LLMResponse(
        **details,
        finish_reason=data.get("stop_reason") or "",
        content="\n".join(block["text"] for block in blocks if block["type"] == "text"),
        tool_calls=[
            ToolCall(block["id"], block["name"], block["input"])
            for block in blocks if block["type"] == "tool_use"
        ],
    )


def _missing_deepseek_reasoning(response: httpx.Response) -> bool:
    if response.status_code != 400:
        return False
    try:
        error = response.json()["error"]["message"]
    except (ValueError, KeyError, TypeError):
        return False
    return (isinstance(error, str) and "reasoning_content" in error
            and "must be passed back" in error.lower())


def _disable_thinking(payload: dict[str, Any]) -> None:
    # Only change the wire copy. Keep original assistant/tool pairs intact.
    payload["thinking"] = {"type": "disabled"}
    payload["messages"] = [
        {k: v for k, v in msg.items() if k != "reasoning_content"}
        if msg["role"] == "assistant" else msg for msg in payload["messages"]
    ]


class LLMClient:
    """Async OpenAI-compatible chat completion client for DeepSeek & Ollama."""

    def __init__(self, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._transport = transport

    async def complete(
        self,
        profile: ModelProfile,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        disable_thinking: bool = False,
    ) -> LLMResponse:
        """Execute a chat completion with optional tool schemas."""
        url = _chat_completions_url(profile)
        headers = _build_headers(profile)
        payload: dict[str, Any] = {
            "model": profile.model,
            "messages": messages,
            "stream": False,
            "temperature": profile.temperature if temperature is None else temperature,
            "max_tokens": profile.max_tokens if max_tokens is None else max_tokens,
        }
        deepseek = profile.provider == "deepseek" or httpx.URL(url).host == "api.deepseek.com"
        attempts = []
        if deepseek and disable_thinking:
            _disable_thinking(payload)
        if tools:
            payload["tools"] = tools
        if profile.provider == "anthropic_compatible":
            url, headers, payload = _anthropic_request(profile, headers, payload)

        async with httpx.AsyncClient(
            transport=self._transport, timeout=profile.timeout_seconds
        ) as client:
            try:
                resp = await client.post(url, headers=headers, json=payload)
                if deepseek and not disable_thinking and _missing_deepseek_reasoning(resp):
                    # Retry only the rejected completion, never the preceding tools.
                    attempts.append({"input": dict(payload), "output": resp.json(), "status": resp.status_code})
                    _disable_thinking(payload)
                    resp = await client.post(url, headers=headers, json=payload)
                resp.raise_for_status()
            except httpx.HTTPError as exc:
                detail = ""
                if isinstance(exc, httpx.HTTPStatusError):
                    detail = f" ({exc.response.status_code}: {exc.response.text[:300]})"
                body = {"error": type(exc).__name__}
                if isinstance(exc, httpx.HTTPStatusError):
                    try:
                        body["body"] = exc.response.json()
                    except ValueError:
                        body["body"] = exc.response.text
                    body["status"] = exc.response.status_code
                failed = LLMResponse(request_body=payload, response_body=body, retry_attempts=attempts,
                                     finish_reason="error")
                raise LLMError(f"LLM request failed for {profile.id}: {exc}{detail}", failed) from exc

        try:
            data = resp.json()
            details = dict(request_body=payload, response_body=data, retry_attempts=attempts,
                           recovered_thinking_error=bool(attempts))
            if profile.provider == "anthropic_compatible":
                return _anthropic_response(data, **details)
            choice = data["choices"][0]
            msg = choice["message"]
            if not isinstance(msg, dict):
                raise TypeError("Expected a message object")
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            failed = LLMResponse(request_body=payload, response_body={"body": resp.text},
                                 retry_attempts=attempts, finish_reason="error")
            raise LLMError(f"Unexpected LLM response shape: {resp.text[:300]}", failed) from exc

        return LLMResponse(
            content=msg.get("content") or "",
            tool_calls=_parse_tool_calls(msg.get("tool_calls")),
            raw_message=msg,
            **details,
            finish_reason=choice.get("finish_reason") or "",
        )

    async def inspect_image(self, profile: ModelProfile, prompt: str, image: str) -> str:
        """Return the model's visible answer to a question about a single image."""
        limit = profile.max_tokens
        query = (
            f"{prompt}\n回答长度限制：最多输出 {limit} tokens，无需用满。"
            "直接给出结论和必要的图表证据，不展开推理过程，不重复问题或整页内容。"
            "若内容过多，优先回答所问部分，并在限额内结束。"
        )
        for attempt in range(2):
            if attempt:
                query += "\n请只用一句话或一行数据回答。"
            if profile.provider == "ollama":
                message = {"role": "user", "content": query, "images": [image.split(",", 1)[1]]}
                async with httpx.AsyncClient(transport=self._transport, timeout=profile.timeout_seconds) as client:
                    response = await client.post(
                        f"{ollama_server_url(profile.base_url)}/api/chat",
                        headers=_build_headers(profile),
                        json={
                            "model": profile.model,
                            "messages": [message],
                            "stream": False,
                            "think": False,
                            "options": {"num_ctx": profile.context_window, "num_predict": limit, "temperature": 0},
                        },
                    )
                response.raise_for_status()
                data = response.json()
                content = data["message"].get("content") or ""
                finish = data.get("done_reason") or "unknown"
                error = f"Ollama 返回空正文（结束原因 {finish}，生成 {data.get('eval_count', '未知')} tokens）。"
            else:
                messages = [{"role": "user", "content": [
                    {"type": "text", "text": query},
                    {"type": "image_url", "image_url": {"url": image}},
                ]}]
                result = await self.complete(profile, messages, max_tokens=limit)
                content, finish = result.content, result.finish_reason
                error = "视觉模型返回空正文。请缩小图像区域或检查模型输出额度。"
            if content.strip():
                return content.strip()
            if finish in {"length", "max_tokens"}:
                break
        raise LLMError(error)

    async def stream(
        self,
        profile: ModelProfile,
        messages: list[dict[str, Any]],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> AsyncIterator[str]:
        """Stream assistant text deltas from chat completions."""
        url = _chat_completions_url(profile)
        headers = _build_headers(profile)
        payload: dict[str, Any] = {
            "model": profile.model,
            "messages": messages,
            "stream": True,
            "temperature": profile.temperature if temperature is None else temperature,
            "max_tokens": profile.max_tokens if max_tokens is None else max_tokens,
        }
        if profile.provider == "anthropic_compatible":
            url, headers, payload = _anthropic_request(profile, headers, payload)

        async with httpx.AsyncClient(
            transport=self._transport, timeout=profile.timeout_seconds
        ) as client:
            try:
                async with client.stream("POST", url, headers=headers, json=payload) as resp:
                    resp.raise_for_status()
                    async for line in resp.aiter_lines():
                        if not line:
                            continue
                        raw = line[6:].strip() if line.startswith("data: ") else line.strip()
                        if raw == "[DONE]":
                            break
                        try:
                            chunk = json.loads(raw)
                        except json.JSONDecodeError:
                            continue
                        if profile.provider == "anthropic_compatible":
                            if chunk.get("type") == "content_block_delta":
                                delta = chunk.get("delta") or {}
                                if delta.get("type") == "text_delta" and delta.get("text"):
                                    yield delta["text"]
                            elif chunk.get("type") == "error":
                                raise LLMError(f"Anthropic stream failed for {profile.id}")
                            continue
                        choices = chunk.get("choices") or []
                        if not choices:
                            continue
                        delta = choices[0].get("delta") or {}
                        text = delta.get("content")
                        if text:
                            yield text
            except httpx.HTTPError as exc:
                raise LLMError(f"LLM stream failed for {profile.id}: {exc}") from exc


def ollama_server_url(base_url: str) -> str:
    return base_url.rstrip("/").removesuffix("/chat/completions").removesuffix("/v1")


async def ollama_model_capabilities(base_url: str, names: list[str]) -> dict[str, list[str]]:
    """Read the server's capabilities for discovered models, with bounded parallelism."""
    limit = asyncio.Semaphore(8)
    async with httpx.AsyncClient(timeout=3.0) as client:
        async def read(name: str) -> tuple[str, list[str]]:
            async with limit:
                try:
                    url = f"{ollama_server_url(base_url)}/api/show"
                    response = await client.post(url, json={"model": name})
                    if response.status_code in (400, 404):
                        response = await client.post(url, json={"name": name})
                    response.raise_for_status()
                    data = response.json()
                    capabilities = [value for value in (data.get("capabilities") or []) if isinstance(value, str)]
                    if not capabilities:
                        model_info = data.get("model_info") or {}
                        architecture = model_info.get("general.architecture")
                        if data.get("projector_info") or architecture in {"qwen2vl", "qwen2_5_vl", "qwen3vl", "qwen3vlmoe"}:
                            capabilities.append("vision")
                    return name, capabilities
                except (httpx.HTTPError, ValueError, AttributeError, TypeError):
                    return name, []

        return dict(await asyncio.gather(*(read(name) for name in names)))


async def list_ollama_models(base_url: str = "http://127.0.0.1:11434/v1") -> list[str]:
    """Query local Ollama /api/tags to discover installed models."""
    url = f"{ollama_server_url(base_url)}/api/tags"
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            resp = await client.get(url)
            resp.raise_for_status()
            data = resp.json()
            return [m["name"] for m in data.get("models", []) if m.get("name")]
    except Exception:
        return []
