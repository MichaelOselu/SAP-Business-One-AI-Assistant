"""Provider-neutral LLM types.

Internal message format (what the agent loop works with):
  {"role": "user",      "content": str}
  {"role": "assistant", "content": str, "tool_calls": [ToolCall, ...]}
  {"role": "tool",      "tool_call_id": str, "name": str, "content": str, "is_error": bool}
Each provider converts this to its own wire format.
"""
from dataclasses import dataclass, field
from typing import Protocol


class LLMError(Exception):
    """Any failure talking to the model provider (never includes the API key)."""


@dataclass
class ToolSpec:
    name: str
    description: str
    input_schema: dict


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict
    extra: dict = field(default_factory=dict)   # provider-specific data to echo back (e.g. Gemini thoughtSignature)


@dataclass
class LLMResponse:
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    stop_reason: str = ""
    usage: dict = field(default_factory=dict)


class LLMProvider(Protocol):
    name: str
    model: str

    async def complete(
        self,
        system: str,
        messages: list[dict],
        tools: list[ToolSpec],
    ) -> LLMResponse: ...
