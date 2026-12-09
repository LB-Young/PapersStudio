"""Base abstractions for agent tools."""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class ToolResult:
    """Result returned by executing a tool."""

    success: bool
    content: str
    data: dict[str, Any] = field(default_factory=dict)

    def to_message_content(self) -> str:
        if self.data:
            return json.dumps({"success": self.success, "message": self.content, **self.data}, ensure_ascii=False)
        return self.content


class Tool(ABC):
    """Abstract base class for pluggable PapersStudio tools."""

    name: str
    description: str

    @abstractmethod
    def parameters_schema(self) -> dict[str, Any]:
        """Return JSON schema for tool parameters."""

    def to_openai_schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters_schema(),
            },
        }

    @abstractmethod
    async def execute(self, **kwargs: Any) -> ToolResult:
        """Execute the tool with the given keyword arguments."""
