"""LLM providers: Gemini (default) with Groq fallback, Anthropic, and any OpenAI-compatible server.

The wire-format conversion is in module-level pure functions so it can be
unit-tested without network access.
"""
import asyncio
import json
import logging
import re
import time
import uuid

import httpx

from app.core.config import settings
from app.llm.base import LLMError, LLMResponse, ToolCall, ToolSpec

log = logging.getLogger(__name__)

GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta/models"
ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_VERSION = "2023-06-01"
OPENAI_BASE = "https://api.openai.com/v1"

_RETRY_STATUS = {408, 429, 500, 502, 503, 504, 529}


# ----------------------------------------------------------------------
# Anthropic format
# ----------------------------------------------------------------------
def to_anthropic_messages(messages: list[dict]) -> list[dict]:
    out: list[dict] = []

    for m in messages:
        role = m["role"]

        if role == "user":
            out.append({"role": "user", "content": m["content"]})

        elif role == "assistant":
            blocks = []
            if m.get("content"):
                blocks.append({"type": "text", "text": m["content"]})
            for tc in m.get("tool_calls") or []:
                blocks.append({
                    "type": "tool_use", "id": tc.id, "name": tc.name, "input": tc.arguments
                })
            out.append({"role": "assistant", "content": blocks or [{"type": "text", "text": ""}]})

        elif role == "tool":
            block = {
                "type": "tool_result",
                "tool_use_id": m["tool_call_id"],
                "content": m["content"],
            }
            if m.get("is_error"):
                block["is_error"] = True

            # All results for one assistant turn must share a single user message
            if out and out[-1]["role"] == "user" and isinstance(out[-1]["content"], list) \
                    and out[-1]["content"] and out[-1]["content"][0].get("type") == "tool_result":
                out[-1]["content"].append(block)
            else:
                out.append({"role": "user", "content": [block]})

    return out


def anthropic_payload(system, messages, tools, model, max_tokens, temperature) -> dict:
    payload = {
        "model": model,
        "max_tokens": max_tokens,
        "system": system,
        "messages": to_anthropic_messages(messages),
    }
    if temperature is not None:
        payload["temperature"] = temperature
    if tools:
        payload["tools"] = [
            {"name": t.name, "description": t.description, "input_schema": t.input_schema}
            for t in tools
        ]
    return payload


def parse_anthropic(data: dict) -> LLMResponse:
    text_parts, calls = [], []

    for block in data.get("content", []):
        if block.get("type") == "text":
            text_parts.append(block.get("text", ""))
        elif block.get("type") == "tool_use":
            calls.append(ToolCall(block["id"], block["name"], block.get("input") or {}))

    usage = data.get("usage", {})
    return LLMResponse(
        text="".join(text_parts).strip(),
        tool_calls=calls,
        stop_reason=data.get("stop_reason", ""),
        usage={"input_tokens": usage.get("input_tokens", 0), "output_tokens": usage.get("output_tokens", 0)},
    )


# ----------------------------------------------------------------------
# OpenAI-compatible format
# ----------------------------------------------------------------------
def to_openai_messages(system: str, messages: list[dict]) -> list[dict]:
    out = [{"role": "system", "content": system}]

    for m in messages:
        role = m["role"]

        if role == "user":
            out.append({"role": "user", "content": m["content"]})

        elif role == "assistant":
            msg = {"role": "assistant", "content": m.get("content") or None}
            if m.get("tool_calls"):
                msg["tool_calls"] = [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {"name": tc.name, "arguments": json.dumps(tc.arguments)},
                    }
                    for tc in m["tool_calls"]
                ]
            out.append(msg)

        elif role == "tool":
            out.append({"role": "tool", "tool_call_id": m["tool_call_id"], "content": m["content"]})

    return out


def openai_payload(system, messages, tools, model, max_tokens, temperature, *, official: bool) -> dict:
    payload = {"model": model, "messages": to_openai_messages(system, messages)}

    # api.openai.com expects max_completion_tokens and rejects non-default
    # temperature on some models; compatible servers use the classic names.
    if official:
        payload["max_completion_tokens"] = max_tokens
    else:
        payload["max_tokens"] = max_tokens
        if temperature is not None:
            payload["temperature"] = temperature

    if tools:
        payload["tools"] = [
            {"type": "function",
             "function": {"name": t.name, "description": t.description, "parameters": t.input_schema}}
            for t in tools
        ]
    return payload


def parse_openai(data: dict) -> LLMResponse:
    try:
        choice = data["choices"][0]
        msg = choice["message"]
    except (KeyError, IndexError, TypeError) as exc:
        raise LLMError(f"Unexpected response from model server: {str(data)[:200]}") from exc

    calls = []
    for tc in msg.get("tool_calls") or []:
        fn = tc.get("function", {})
        try:
            args = json.loads(fn.get("arguments") or "{}")
        except json.JSONDecodeError:
            args = {"_unparseable_arguments": fn.get("arguments")}
        calls.append(ToolCall(tc.get("id", ""), fn.get("name", ""), args))

    usage = data.get("usage", {})
    return LLMResponse(
        text=(msg.get("content") or "").strip(),
        tool_calls=calls,
        stop_reason=choice.get("finish_reason", ""),
        usage={"input_tokens": usage.get("prompt_tokens", 0), "output_tokens": usage.get("completion_tokens", 0)},
    )


# ----------------------------------------------------------------------
# Gemini format
# ----------------------------------------------------------------------
_GEMINI_SCHEMA_KEYS = {"type", "description", "enum", "items", "properties", "required", "nullable",
                       "minItems", "maxItems", "minimum", "maximum", "minLength", "maxLength"}


def gemini_schema(schema):
    """JSON Schema -> the OpenAPI subset Gemini accepts (drops additionalProperties, default, format, ...)."""
    if not isinstance(schema, dict):
        return schema
    out = {}
    for key, value in schema.items():
        if key not in _GEMINI_SCHEMA_KEYS:
            continue
        if key == "type":
            if isinstance(value, list):                     # ["string", "null"]
                kinds = [v for v in value if v != "null"]
                value = kinds[0] if kinds else "string"
                if "null" in schema["type"]:
                    out["nullable"] = True
            out["type"] = str(value).upper()
        elif key == "properties":
            out["properties"] = {k: gemini_schema(v) for k, v in value.items()}
        elif key == "items":
            out["items"] = gemini_schema(value)
        else:
            out[key] = value
    if out.get("type") == "OBJECT" and not out.get("properties"):
        out["properties"] = {}
    return out


def to_gemini_contents(messages: list[dict]) -> list[dict]:
    contents: list[dict] = []

    for m in messages:
        role = m["role"]

        if role == "user":
            contents.append({"role": "user", "parts": [{"text": m["content"]}]})

        elif role == "assistant":
            parts = []
            if m.get("content"):
                parts.append({"text": m["content"]})
            for tc in m.get("tool_calls") or []:
                part = {"functionCall": {"name": tc.name, "args": tc.arguments}}
                # Gemini 2.5/3 "thinking" models require their signature to be sent back with the call.
                if tc.extra.get("thoughtSignature"):
                    part["thoughtSignature"] = tc.extra["thoughtSignature"]
                parts.append(part)
            if parts:
                contents.append({"role": "model", "parts": parts})

        elif role == "tool":
            name = m.get("name")
            if not name:
                raise LLMError("Gemini tool response is missing its function name.")
            try:
                result = json.loads(m.get("content", ""))
            except (TypeError, json.JSONDecodeError):
                result = {"result": str(m.get("content", ""))}
            if not isinstance(result, dict):
                result = {"result": result}
            if m.get("is_error"):
                result = {"error": result}
            part = {"functionResponse": {"name": name, "response": result}}

            # All results for one model turn go into a single user message, in call order.
            last = contents[-1] if contents else None
            if last and last["role"] == "user" and last["parts"] and "functionResponse" in last["parts"][0]:
                last["parts"].append(part)
            else:
                contents.append({"role": "user", "parts": [part]})

    return contents


def gemini_payload(system, messages, tools, model, max_tokens, temperature) -> dict:
    payload = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": to_gemini_contents(messages),
        "generationConfig": {"maxOutputTokens": max_tokens},
    }
    if temperature is not None:
        payload["generationConfig"]["temperature"] = temperature
    if tools:
        decls = []
        for t in tools:
            decl = {"name": t.name, "description": t.description}
            params = gemini_schema(t.input_schema)
            if params.get("properties"):                    # Gemini rejects an OBJECT with no properties
                decl["parameters"] = params
            decls.append(decl)
        payload["tools"] = [{"functionDeclarations": decls}]
    return payload


def parse_gemini(data: dict) -> LLMResponse:
    try:
        candidate = data["candidates"][0]
        parts = candidate.get("content", {}).get("parts") or []
    except (KeyError, IndexError, TypeError) as exc:
        block = (data.get("promptFeedback") or {}).get("blockReason") if isinstance(data, dict) else None
        raise LLMError(f"Gemini returned no answer{' (blocked: ' + block + ')' if block else ''}: {str(data)[:200]}") from exc

    text_parts, calls = [], []
    for part in parts:
        if part.get("thought"):                             # thought summaries are not part of the answer
            continue
        if "text" in part:
            text_parts.append(part["text"])
        elif "functionCall" in part:
            fn = part["functionCall"]
            extra = {"thoughtSignature": part["thoughtSignature"]} if part.get("thoughtSignature") else {}
            calls.append(ToolCall(fn.get("id") or f"call_{uuid.uuid4().hex[:12]}", fn["name"], fn.get("args") or {}, extra))

    reason = candidate.get("finishReason", "")
    if not text_parts and not calls and reason in {"MALFORMED_FUNCTION_CALL", "SAFETY", "RECITATION", "PROHIBITED_CONTENT", "OTHER"}:
        raise LLMError(f"Gemini stopped without an answer ({reason}).")   # lets the Groq fallback take over

    usage = data.get("usageMetadata", {})
    return LLMResponse(
        text="".join(text_parts).strip(),
        tool_calls=calls,
        stop_reason=reason,
        usage={"input_tokens": usage.get("promptTokenCount", 0), "output_tokens": usage.get("candidatesTokenCount", 0)},
    )


# ----------------------------------------------------------------------
# HTTP providers
# ----------------------------------------------------------------------
MAX_RATE_LIMIT_WAIT = 20.0


def retry_after_seconds(resp, message: str, default: float) -> float:
    """How long a 429 says to wait: Retry-After header, else 'try again in 9.6s' / '1m2s' in the message."""
    try:
        return float(resp.headers.get("retry-after")) + 0.5
    except (TypeError, ValueError):
        pass
    m = re.search(r"try again in\s+(?:(\d+)m)?\s*([\d.]+)s", message, re.I)
    if m:
        return int(m.group(1) or 0) * 60 + float(m.group(2)) + 0.5
    return default

class _HTTPProvider:
    name = "base"

    def __init__(self, model=None):
        self.model = model or settings.LLM_MODEL
        self.http = httpx.AsyncClient(timeout=settings.LLM_TIMEOUT)

    async def _post(self, url: str, headers: dict, payload: dict) -> dict:
        last = "unknown error"
        attempts = 4

        for attempt in range(attempts):
            wait = 1.5 * (attempt + 1)
            try:
                resp = await self.http.post(url, headers=headers, json=payload)
            except httpx.TimeoutException:
                last = "request timed out"
            except httpx.RequestError as exc:
                last = f"connection error: {type(exc).__name__}"
            else:
                if resp.status_code == 200:
                    try:
                        return resp.json()
                    except ValueError as exc:
                        raise LLMError(f"{self.name} returned invalid JSON.") from exc
                last = f"HTTP {resp.status_code}: {self._error_text(resp)}"
                if resp.status_code not in _RETRY_STATUS:
                    break
                if resp.status_code == 429:
                    wait = retry_after_seconds(resp, last, wait)
                    if wait > MAX_RATE_LIMIT_WAIT:      # e.g. daily quota: waiting is pointless, let the fallback act
                        break

            if attempt < attempts - 1:
                await asyncio.sleep(wait)

        raise LLMError(f"{self.name} request failed ({last})")

    @staticmethod
    def _error_text(resp) -> str:
        try:
            err = resp.json().get("error", {})
            return (err.get("message") if isinstance(err, dict) else str(err))[:300]
        except Exception:
            return resp.text[:300]

    async def aclose(self):
        await self.http.aclose()


class AnthropicProvider(_HTTPProvider):
    name = "anthropic"

    async def complete(self, system, messages, tools: list[ToolSpec]) -> LLMResponse:
        payload = anthropic_payload(
            system, messages, tools, self.model,
            settings.LLM_MAX_TOKENS, settings.LLM_TEMPERATURE,
        )
        url = (settings.LLM_BASE_URL.rstrip("/") + "/v1/messages") if settings.LLM_BASE_URL else ANTHROPIC_URL
        headers = {
            "x-api-key": settings.LLM_API_KEY,
            "anthropic-version": ANTHROPIC_VERSION,
            "content-type": "application/json",
        }
        return parse_anthropic(await self._post(url, headers, payload))


class GeminiProvider(_HTTPProvider):
    name = "gemini"

    def __init__(self):
        super().__init__(settings.GEMINI_MODEL)

    async def complete(self, system, messages, tools: list[ToolSpec]) -> LLMResponse:
        if not settings.GEMINI_API_KEY:
            raise LLMError("GEMINI_API_KEY is missing.")
        payload = gemini_payload(system, messages, tools, self.model, settings.LLM_MAX_TOKENS, settings.LLM_TEMPERATURE)
        # The key goes in a header, not the URL, so it can never end up in access logs or error messages.
        headers = {"content-type": "application/json", "x-goog-api-key": settings.GEMINI_API_KEY}
        return parse_gemini(await self._post(f"{GEMINI_BASE}/{self.model}:generateContent", headers, payload))


class OpenAICompatibleProvider(_HTTPProvider):
    name = "openai"

    def __init__(self, model=None, api_key=None, base_url=None):
        super().__init__(model)
        self.api_key = settings.LLM_API_KEY if api_key is None else api_key
        self.base_url = (settings.LLM_BASE_URL if base_url is None else base_url).rstrip("/")

    async def complete(self, system, messages, tools: list[ToolSpec]) -> LLMResponse:
        base = self.base_url or OPENAI_BASE
        official = "api.openai.com" in base

        payload = openai_payload(
            system, messages, tools, self.model,
            settings.LLM_MAX_TOKENS, settings.LLM_TEMPERATURE, official=official,
        )
        headers = {"content-type": "application/json"}
        if self.api_key:
            headers["authorization"] = f"Bearer {self.api_key}"

        return parse_openai(await self._post(base + "/chat/completions", headers, payload))



class FallbackProvider:
    """Multi-provider fallback with independent provider cooldowns."""

    COOLDOWN_SECONDS = 60
    MODEL_UNAVAILABLE_COOLDOWN = 3600

    def __init__(self, *providers, cooldown: float | None = None):
        if len(providers) < 2:
            raise ValueError("FallbackProvider requires at least two providers.")

        self.providers = list(providers)

        self.primary = self.providers[0]
        self.fallback = self.providers[1]

        self.name = "+".join(p.name for p in self.providers)
        self.model = self.primary.model

        self.last_provider = self.primary.name
        self.last_model = self.primary.model

        self.cooldown = (
            self.COOLDOWN_SECONDS if cooldown is None else cooldown
        )

        # Each provider maintains its own cooldown.
        self._skip_until = {
            provider.name: 0.0
            for provider in self.providers
        }

    @staticmethod
    def _should_cooldown(error: LLMError) -> bool:
        message = str(error).lower()

        indicators = (
            "http 429",
            "http 503",
            "resource_exhausted",
            "quota exceeded",
            "quota has been exceeded",
            "rate limit",
            "too many requests",
            "service unavailable",
            "high demand",
            "overloaded",
            "no longer available",
            "model not found",
        )

        return any(item in message for item in indicators)

    def _get_cooldown_duration(self, error: LLMError) -> float:
        message = str(error).lower()

        # A permanently unavailable model should not be retried
        # on every incoming request.
        if (
            "http 404" in message
            and (
                "model" in message
                or "not found" in message
            )
        ):
            return self.MODEL_UNAVAILABLE_COOLDOWN

        # Respect provider-supplied retry durations.
        patterns = (
            r"try again in\s+(?:(\d+)h)?\s*(?:(\d+)m)?\s*([\d.]+)s",
            r"retry after\s+([\d.]+)\s*seconds?",
            r"retry in\s+([\d.]+)\s*seconds?",
        )

        for pattern in patterns:
            match = re.search(pattern, message, re.I)

            if match:
                if len(match.groups()) == 3:
                    hours = int(match.group(1) or 0)
                    minutes = int(match.group(2) or 0)
                    seconds = float(match.group(3) or 0)

                    return max(
                        self.cooldown,
                        hours * 3600 + minutes * 60 + seconds + 1
                    )

                return max(
                    self.cooldown,
                    float(match.group(1)) + 1
                )

        return self.cooldown

    async def complete(self, system, messages, tools: list[ToolSpec]) -> LLMResponse:

        errors = []
        now = time.monotonic()

        for provider in self.providers:

            skip_until = self._skip_until[provider.name]

            # Skip providers currently in cooldown.
            if now < skip_until:
                remaining = int(skip_until - now)

                log.info(
                    "%s is in cooldown for another %d seconds.",
                    provider.name,
                    remaining
                )

                errors.append(
                    f"{provider.name}: temporarily unavailable "
                    f"(cooldown: {remaining}s remaining)"
                )

                continue

            try:
                log.info(
                    "Trying AI provider: %s (%s)",
                    provider.name,
                    provider.model
                )

                response = await provider.complete(
                    system,
                    messages,
                    tools
                )

                self.last_provider = provider.name
                self.last_model = provider.model

                log.info(
                    "AI request successfully handled by %s (%s).",
                    provider.name,
                    provider.model
                )

                return response

            except LLMError as error:

                duration = self.cooldown

                if self._should_cooldown(error):
                    duration = self._get_cooldown_duration(error)

                    self._skip_until[provider.name] = (
                        time.monotonic() + duration
                    )

                    log.warning(
                        "%s failed. Activating independent cooldown "
                        "for %.1f seconds. Error: %s",
                        provider.name,
                        duration,
                        error
                    )

                else:
                    log.warning(
                        "%s failed without cooldown: %s",
                        provider.name,
                        error
                    )

                errors.append(
                    f"{provider.name}: {error}"
                )

        # All providers either failed or were already in cooldown.
        raise LLMError(
            "All configured AI providers are currently unavailable. "
            + " | ".join(errors)
        )

    async def aclose(self):
        await asyncio.gather(
            *[
                provider.aclose()
                for provider in self.providers
            ],
            return_exceptions=True
        )

def build_provider():
    kind = settings.LLM_PROVIDER.lower()

    if kind == "gemini":

        if not settings.GEMINI_API_KEY:
            raise LLMError(
                "LLM_PROVIDER=gemini but GEMINI_API_KEY is empty. "
                "Set it in backend/.env."
            )

        providers = []

        # 1. Primary: Gemini
        gemini = GeminiProvider()
        providers.append(gemini)

        # 2. First fallback: Groq
        if settings.GROQ_API_KEY:
            groq = OpenAICompatibleProvider(
                model=settings.GROQ_MODEL,
                api_key=settings.GROQ_API_KEY,
                base_url=settings.GROQ_BASE_URL
            )
            groq.name = "groq"
            providers.append(groq)
        else:
            log.warning("GROQ_API_KEY is empty. Groq fallback disabled.")

        # 3. Second fallback: OpenRouter
        if settings.OPENROUTER_API_KEY:
            openrouter = OpenAICompatibleProvider(
                model=settings.OPENROUTER_MODEL,
                api_key=settings.OPENROUTER_API_KEY,
                base_url=settings.OPENROUTER_BASE_URL
            )
            openrouter.name = "openrouter"
            providers.append(openrouter)
        else:
            log.warning(
                "OPENROUTER_API_KEY is empty. "
                "OpenRouter fallback disabled."
            )

        # 4. Third fallback: NVIDIA NIM
        if settings.NVIDIA_API_KEY:
            nvidia = OpenAICompatibleProvider(
                model=settings.NVIDIA_MODEL,
                api_key=settings.NVIDIA_API_KEY,
                base_url=settings.NVIDIA_BASE_URL
            )
            nvidia.name = "nvidia"
            providers.append(nvidia)
        else:
            log.warning(
                "NVIDIA_API_KEY is empty. NVIDIA fallback disabled."
            )

        # 5. Fourth fallback: Cloudflare Workers AI
        if settings.CLOUDFLARE_API_KEY and settings.CLOUDFLARE_ACCOUNT_ID:
            cloudflare_base = (
                "https://api.cloudflare.com/client/v4/accounts/"
                f"{settings.CLOUDFLARE_ACCOUNT_ID}/ai/v1"
            )

            cloudflare = OpenAICompatibleProvider(
                model=settings.CLOUDFLARE_MODEL,
                api_key=settings.CLOUDFLARE_API_KEY,
                base_url=cloudflare_base
            )
            cloudflare.name = "cloudflare"
            providers.append(cloudflare)
        else:
            log.warning(
                "Cloudflare credentials are incomplete. "
                "Cloudflare fallback disabled."
            )

        if len(providers) == 1:
            log.warning(
                "Only Gemini is configured. No fallback providers available."
            )
            return gemini

        log.info(
            "LLM provider chain: %s",
            " -> ".join(
                f"{p.name} ({p.model})"
                for p in providers
            )
        )

        return FallbackProvider(*providers)

    # Other primary-provider configurations remain unchanged.
    if not settings.llm_configured:
        raise LLMError(
            "No LLM is configured. Set LLM_API_KEY "
            "and LLM_PROVIDER / LLM_MODEL in backend/.env."
        )

    base = (settings.LLM_BASE_URL or "").lower()

    if kind == "anthropic" and base and "anthropic.com" not in base:
        raise LLMError(
            f"LLM_PROVIDER=anthropic but LLM_BASE_URL is "
            f"{settings.LLM_BASE_URL!r}. Services such as Groq, "
            "OpenRouter or OpenAI use the OpenAI-compatible API."
        )

    if kind == "anthropic":
        return AnthropicProvider()

    if kind == "openai":
        return OpenAICompatibleProvider()

    raise LLMError(
        f"Unknown LLM_PROVIDER {settings.LLM_PROVIDER!r}. "
        "Use 'gemini', 'anthropic' or 'openai'."
    )
