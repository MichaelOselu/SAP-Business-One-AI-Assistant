"""Tool registry: the only way the LLM can touch SAP.

Every call goes through execute(), which enforces (in order):
  1. the tool exists and is allowed for this agent
  2. the user's role grants the tool's permission
  3. the arguments match the JSON schema (unknown arguments are rejected)
  4. the call is audited, and oversized results are shrunk before the model sees them
"""
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from app.core import security
from app.integrations.odata import QueryError
from app.integrations.sap_service_layer import SAPServiceLayerError
from app.llm.base import ToolSpec

log = logging.getLogger(__name__)


class ToolError(Exception):
    """A problem the model can understand and fix (bad argument, failed validation)."""


@dataclass
class ToolContext:
    sap: Any
    store: Any
    user: dict                       # {"username": ..., "role": ...}
    conversation_id: str | None = None
    proposals_created: list = field(default_factory=list)


@dataclass
class Tool:
    name: str
    description: str
    schema: dict
    handler: Callable[..., Awaitable[Any]]
    permission: str | None = security.READ
    kind: str = "read"               # "read" | "proposal" (proposal tools never write to SAP)

    def spec(self) -> ToolSpec:
        return ToolSpec(self.name, self.description, self.schema)


@dataclass
class ToolResult:
    call_id: str
    name: str
    args: dict
    ok: bool
    data: Any = None
    error: str | None = None
    duration_ms: int = 0

    def payload(self) -> dict:
        return {"ok": True, "result": self.data} if self.ok else {"ok": False, "error": self.error}


# ----------------------------------------------------------------------
# JSON-schema subset validation
# ----------------------------------------------------------------------
_TYPES = {
    "string": lambda v: isinstance(v, str),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool)
                         or (isinstance(v, float) and v.is_integer()),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "boolean": lambda v: isinstance(v, bool),
    "array": lambda v: isinstance(v, list),
    "object": lambda v: isinstance(v, dict),
}


def validate(value, schema: dict, path: str = "arguments") -> list[str]:
    errors = []
    expected = schema.get("type")

    if expected and not _TYPES[expected](value):
        return [f"{path}: expected {expected}"]

    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path}: must be one of {schema['enum']}")

    if expected in {"integer", "number"}:
        if "minimum" in schema and value < schema["minimum"]:
            errors.append(f"{path}: must be >= {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            errors.append(f"{path}: must be <= {schema['maximum']}")

    if expected == "string":
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            errors.append(f"{path}: longer than {schema['maxLength']} characters")
        if "minLength" in schema and len(value) < schema["minLength"]:
            errors.append(f"{path}: shorter than {schema['minLength']} characters")

    if expected == "array":
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            errors.append(f"{path}: more than {schema['maxItems']} items")
        if "minItems" in schema and len(value) < schema["minItems"]:
            errors.append(f"{path}: needs at least {schema['minItems']} item(s)")
        if "items" in schema:
            for i, v in enumerate(value):
                errors += validate(v, schema["items"], f"{path}[{i}]")

    if expected == "object":
        props = schema.get("properties", {})
        for req in schema.get("required", []):
            if req not in value:
                errors.append(f"{path}: missing required '{req}'")
        for k, v in value.items():
            if k not in props:
                if schema.get("additionalProperties", True) is False:
                    errors.append(f"{path}: unknown argument '{k}'")
            else:
                errors += validate(v, props[k], f"{path}.{k}")

    return errors


# ----------------------------------------------------------------------
# Result shrinking
# ----------------------------------------------------------------------
def _cut_lists(obj, limit, notes, path="$"):
    if isinstance(obj, list):
        items = [_cut_lists(v, limit, notes, f"{path}[]") for v in obj[:limit]]
        if len(obj) > limit:
            notes.append(f"{path}: showing {limit} of {len(obj)}")
        return items
    if isinstance(obj, dict):
        return {k: _cut_lists(v, limit, notes, f"{path}.{k}") for k, v in obj.items()}
    return obj


def shrink(data, max_chars: int) -> tuple[str, list[str]]:
    """JSON text of data within max_chars, trimming long lists first."""
    text = json.dumps(data, default=str, ensure_ascii=False)

    if len(text) <= max_chars:
        return text, []

    for limit in (50, 25, 12, 6, 3):
        notes: list[str] = []
        cut = _cut_lists(data, limit, notes)

        if isinstance(cut, dict):
            cut["_truncated"] = notes
        text = json.dumps(cut, default=str, ensure_ascii=False)

        if len(text) <= max_chars:
            return text, notes

    return text[:max_chars] + '..."[truncated]', ["hard-truncated"]


def summarize(data) -> str:
    """One-line description of a tool result for the evidence panel."""
    if isinstance(data, dict):
        bits = []
        for k, v in data.items():
            if isinstance(v, list):
                bits.append(f"{k}: {len(v)} rows")
            elif isinstance(v, (int, float, str)) and k in {
                "count", "total_outstanding", "items_analysed", "items_needing_order",
                "anomalies_found", "possible_duplicates", "entity", "status", "proposal_id",
            }:
                bits.append(f"{k}={v}")
        return "; ".join(bits[:6]) or "ok"
    if isinstance(data, list):
        return f"{len(data)} rows"
    return str(data)[:80]


# ----------------------------------------------------------------------
# Registry
# ----------------------------------------------------------------------
class ToolRegistry:
    def __init__(self):
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool):
        if tool.name in self._tools:
            raise ValueError(f"duplicate tool {tool.name}")
        self._tools[tool.name] = tool

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return list(self._tools)

    def allowed(self, role: str, names: set[str] | None = None) -> list[Tool]:
        return [
            t for t in self._tools.values()
            if (names is None or t.name in names) and security.has_permission(role, t.permission)
        ]

    def specs_for(self, role: str, names: set[str] | None = None) -> list[ToolSpec]:
        return [t.spec() for t in self.allowed(role, names)]

    async def execute(
        self,
        call_id: str,
        name: str,
        args: dict,
        ctx: ToolContext,
        *,
        allowed_names: set[str] | None = None,
    ) -> ToolResult:
        started = time.monotonic()
        username = ctx.user.get("username")
        res = ToolResult(call_id=call_id, name=name, args=args, ok=False)

        tool = self._tools.get(name)

        if tool is None or (allowed_names is not None and name not in allowed_names):
            res.error = f"Unknown tool '{name}'."
        elif not security.has_permission(ctx.user.get("role", ""), tool.permission):
            res.error = f"Your role is not permitted to use '{name}'."
            await ctx.store.audit(username, "tool_denied", name, {"args": args}, ok=False)
        else:
            errors = validate(args, tool.schema) if isinstance(args, dict) else ["arguments must be an object"]

            if errors:
                res.error = "Invalid arguments: " + "; ".join(errors)
            else:
                try:
                    res.data = await tool.handler(ctx, **args)
                    res.ok = True
                except (ToolError, QueryError) as exc:
                    res.error = str(exc)
                except SAPServiceLayerError as exc:
                    res.error = f"SAP error: {exc}"
                except Exception:      # never leak internals to the model
                    log.exception("Tool %s crashed", name)
                    res.error = "Internal error while running this tool."

        res.duration_ms = int((time.monotonic() - started) * 1000)

        await ctx.store.audit(
            username, "tool_call", name,
            {"args": args, "ok": res.ok, "error": res.error, "ms": res.duration_ms,
             "conversation": ctx.conversation_id},
            ok=res.ok,
        )
        return res
