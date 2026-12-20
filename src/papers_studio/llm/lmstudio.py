"""Discover LM Studio models without loading them or running inference."""

import os
from typing import Any

import httpx


def server_url() -> str:
    return os.getenv("LM_STUDIO_BASE_URL", "http://127.0.0.1:1234").rstrip("/").removesuffix("/v1")


def model_catalog(payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    catalog = {}
    for model in payload.get("models", []):
        if model.get("type") != "llm" or not model.get("key"):
            continue
        caps = model.get("capabilities") or {}
        abilities = ["completion"]
        if caps.get("vision"):
            abilities.append("vision")
        if caps.get("trained_for_tool_use"):
            abilities.append("tools")
        instances = model.get("loaded_instances") or []
        for instance in instances or [{}]:
            name = instance.get("id") or model["key"]
            context = (instance.get("config") or {}).get("context_length")
            if not context:
                context = min(model.get("max_context_length") or 4096, 32768)
            catalog[name] = {
                "capabilities": abilities, "loaded": bool(instances),
                "context_window": context, "max_tokens": min(4096, context // 2),
            }
    return catalog


async def list_lmstudio_models() -> dict[str, dict[str, Any]]:
    token = os.getenv("LM_STUDIO_API_TOKEN")
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    async with httpx.AsyncClient(timeout=3, trust_env=False, headers=headers) as client:
        response = await client.get(f"{server_url()}/api/v1/models")
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict) or not isinstance(data.get("models"), list):
            raise ValueError("Invalid LM Studio model list")
        return model_catalog(data)
