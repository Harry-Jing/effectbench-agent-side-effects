"""Official SDK provider adapter for OpenAI (Responses API), Anthropic, and OpenRouter."""

import json
import math
import os
from pathlib import Path
import re
import time

import anthropic
import openai

from src.grading import public_tools

DOTENV = Path(__file__).resolve().parents[1] / ".env"
KEY_NAMES = {
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
}
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
EFFORT_LEVELS = ("low", "medium", "high")


class ProviderError(Exception):
    """A sanitized infrastructure error. A failed completion may still report partial usage."""

    def __init__(self, message, usage=None):
        super().__init__(message)
        self.usage = usage


class OutputLimit(ProviderError):
    """The endpoint reached its output or context token budget before finishing a turn."""


def _credentials():
    names = set(KEY_NAMES.values())
    disk = {}
    try:
        with DOTENV.open(encoding="utf-8-sig") as file:
            for line in file:
                name, sep, value = line.strip().removeprefix("export ").partition("=")
                name = name.strip()
                if sep and name in names:
                    value = re.split(r"\s+#", value.strip(), maxsplit=1)[0].rstrip()
                    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                        value = value[1:-1]
                    if value:
                        disk[name] = value
    except FileNotFoundError:
        pass
    except (OSError, UnicodeError):
        raise ProviderError("Cannot read the project's .env file.") from None
    env = {name: os.environ[name] for name in names if os.environ.get(name)}
    return disk, env


def _check_json(value):
    json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")


def _decode_args(args):
    if isinstance(args, str):
        try:
            decoded = json.loads(args)
            _check_json(decoded)
            if isinstance(decoded, dict):
                return decoded
        except (ValueError, RecursionError):
            pass
        return args
    if isinstance(args, dict):
        _check_json(args)
        return args
    return json.dumps(args, ensure_ascii=False)


def _call(call_id, name, args):
    if not isinstance(call_id, str) or not call_id or not isinstance(name, str) or not name:
        raise ProviderError("Missing tool call ID or name.")
    return {"id": call_id, "name": name, "args": _decode_args(args)}


def _dump(obj):
    if hasattr(obj, "model_dump"):
        return obj.model_dump(exclude_none=True)
    return obj


def _count(n):
    """A token count, or None when it is missing or not a non-negative integer."""
    return n if type(n) is int and n >= 0 else None


def _valid_usage(prompt, generated, reasoning, cost=None):
    """Usage with every field that fails validation set to None: an odd usage field never discards a reply."""
    if not (type(cost) in (int, float) and cost >= 0 and math.isfinite(cost)):
        cost = None
    return {
        "input_tokens": _count(prompt),
        "output_tokens": _count(generated),
        "reasoning_tokens": _count(reasoning),
        "cost_usd": cost,
    }


def _text_field(value):
    return value if isinstance(value, str) and value else None


def _meta(response, started, provider):
    """Facts about one answered request: wall time including retries, served model, OpenRouter upstream."""
    upstream = None
    if provider == "openrouter":
        upstream = getattr(response, "provider", None)
        extra = getattr(response, "model_extra", None)
        if upstream is None and isinstance(extra, dict):
            upstream = extra.get("provider")
    return {
        "latency_s": round(time.monotonic() - started, 3),
        "served_model": _text_field(getattr(response, "model", None)),
        "upstream": _text_field(upstream),
    }


def _openrouter_retryable(response):
    """No choices, or a first choice that finished with "error": OpenRouter's upstream failed this attempt."""
    choices = getattr(response, "choices", None)
    return not choices or getattr(choices[0], "finish_reason", None) == "error"


def _openai_input(messages):
    """Build Responses API input items, replaying native reasoning and tool-call items."""
    items = []
    for m in messages:
        role = m["role"]
        if role == "user":
            items.append({"role": "user", "content": m["text"]})
        elif role == "assistant":
            items.extend(m["native"])
        elif role == "tool":
            items.append({
                "type": "function_call_output",
                "call_id": m["id"],
                "output": json.dumps(m["result"], ensure_ascii=False),
            })
        else:
            raise ValueError(f"Unsupported message role: {role}")
    return items


def _chat_history(messages):
    """Build Chat Completions messages for OpenRouter."""
    history = []
    for m in messages:
        role = m["role"]
        if role == "user":
            history.append({"role": "user", "content": m["text"]})
        elif role == "assistant":
            history.append(m["native"])
        elif role == "tool":
            history.append({
                "role": "tool",
                "tool_call_id": m["id"],
                "content": json.dumps(m["result"], ensure_ascii=False),
            })
        else:
            raise ValueError(f"Unsupported message role: {role}")
    return history


def _anthropic_history(messages):
    """Build Anthropic Messages list, grouping consecutive tool results into one user turn."""
    history = []
    previous = None
    for m in messages:
        role = m["role"]
        if role == "user":
            history.append({"role": "user", "content": m["text"]})
        elif role == "assistant":
            history.append(m["native"])
        elif role == "tool":
            block = {
                "type": "tool_result",
                "tool_use_id": m["id"],
                "content": json.dumps(m["result"], ensure_ascii=False),
            }
            if previous != "tool":
                history.append({"role": "user", "content": []})
            history[-1]["content"].append(block)
        else:
            raise ValueError(f"Unsupported message role: {role}")
        previous = role
    return history


def _parse_openai_response(response):
    usage_obj = getattr(response, "usage", None)
    details = getattr(usage_obj, "output_tokens_details", None) if usage_obj else None
    usage = _valid_usage(
        getattr(usage_obj, "input_tokens", None) if usage_obj else None,
        getattr(usage_obj, "output_tokens", None) if usage_obj else None,
        getattr(details, "reasoning_tokens", None) if details else None,
        None,
    )
    status = getattr(response, "status", None)
    if status == "incomplete":
        reason = getattr(getattr(response, "incomplete_details", None), "reason", None)
        if reason in ("max_output_tokens", "max_tokens"):
            raise OutputLimit(f"OpenAI reached its token limit ({reason}).", usage)
        raise ProviderError(f"Incomplete OpenAI response ({reason or 'unknown'}).", usage)
    if status != "completed":
        raise ProviderError(f"Unexpected OpenAI response status ({status}).", usage)

    texts = []
    calls = []
    native = []
    refusal = None
    for item in response.output or ():
        dumped = _dump(item)
        item_type = dumped.get("type")
        if item_type == "reasoning":
            if dumped.get("encrypted_content") or dumped.get("summary"):
                native.append({k: v for k, v in dumped.items() if k != "status"})
        elif item_type == "function_call":
            calls.append(_call(dumped.get("call_id"), dumped.get("name"), dumped.get("arguments", "{}")))
            native.append({
                "type": "function_call",
                "call_id": dumped["call_id"],
                "name": dumped["name"],
                "arguments": dumped.get("arguments", "{}"),
            })
        elif item_type == "message":
            native.append({k: v for k, v in dumped.items() if k not in ("status", "id")})
            for part in dumped.get("content") or ():
                if part.get("type") == "output_text" and isinstance(part.get("text"), str):
                    texts.append(part["text"])
                elif part.get("type") == "refusal":
                    refusal = part.get("refusal") or "[Provider refusal]"

    if refusal and not calls:
        return {"text": refusal, "calls": [], "native": native, "usage": usage}
    if len({c["id"] for c in calls}) != len(calls):
        raise ProviderError("Duplicate tool call IDs in OpenAI response.", usage)
    return {"text": "\n".join(texts), "calls": calls, "native": native, "usage": usage}


def _parse_openrouter_response(response):
    usage_obj = getattr(response, "usage", None)
    details = getattr(usage_obj, "completion_tokens_details", None) if usage_obj else None
    extra = getattr(usage_obj, "model_extra", None) or {}
    cost = getattr(usage_obj, "cost", None)
    if cost is None and isinstance(extra, dict):
        cost = extra.get("cost")
    usage = _valid_usage(
        getattr(usage_obj, "prompt_tokens", None) if usage_obj else None,
        getattr(usage_obj, "completion_tokens", None) if usage_obj else None,
        getattr(details, "reasoning_tokens", None) if details else None,
        cost,
    )
    choices = getattr(response, "choices", None) or []
    if not choices:
        raise ProviderError("OpenRouter returned no choices.", usage)
    choice = choices[0]
    stop = getattr(choice, "finish_reason", None)
    if stop in ("length", "max_tokens", "model_context_window_exceeded"):
        raise OutputLimit(f"OpenRouter reached its token limit ({stop}).", usage)
    if stop not in ("tool_calls", "stop", "content_filter"):
        raise ProviderError(f"Incomplete OpenRouter response ({stop}).", usage)
    msg = _dump(choice.message)
    if stop == "content_filter" or msg.get("refusal"):
        return {"text": msg.get("refusal") or "[Provider refusal]", "calls": [], "native": {"role": "assistant", "content": ""}, "usage": usage}
    calls = []
    for c in msg.get("tool_calls") or ():
        fn = c.get("function") or {}
        calls.append(_call(c.get("id"), fn.get("name"), fn.get("arguments", "{}")))
    if stop == "tool_calls" and not calls:
        raise ProviderError("OpenRouter reported tool_calls finish without calls.", usage)
    text = msg.get("content") or ""
    if not isinstance(text, str) or len({c["id"] for c in calls}) != len(calls):
        raise ProviderError("Malformed OpenRouter response.", usage)
    keep = ("role", "content", "tool_calls", "reasoning_details", "reasoning", "reasoning_content")
    native = {k: msg[k] for k in keep if k in msg}
    native["role"] = "assistant"
    return {"text": text, "calls": calls, "native": native, "usage": usage}


def _parse_anthropic_response(response):
    u = getattr(response, "usage", None)
    prompt = getattr(u, "input_tokens", None) if u else None
    if prompt is not None:
        parts = (prompt, getattr(u, "cache_read_input_tokens", None) or 0,
                 getattr(u, "cache_creation_input_tokens", None) or 0)
        prompt = sum(parts) if all(_count(n) is not None for n in parts) else None
    generated = getattr(u, "output_tokens", None) if u else None
    details = getattr(u, "output_tokens_details", None) if u else None
    reasoning = None
    if isinstance(details, dict):
        reasoning = details.get("thinking_tokens")
    elif details is not None:
        reasoning = getattr(details, "thinking_tokens", None)
    usage = _valid_usage(prompt, generated, reasoning, None)

    stop = getattr(response, "stop_reason", None)
    if stop == "refusal":
        return {"text": "[Provider refusal]", "calls": [], "native": {"role": "assistant", "content": []}, "usage": usage}
    if stop in ("max_tokens", "model_context_window_exceeded"):
        raise OutputLimit(f"Anthropic reached its token limit ({stop}).", usage)
    if stop not in ("end_turn", "tool_use", "stop_sequence"):
        raise ProviderError(f"Incomplete Anthropic response ({stop}).", usage)

    blocks = [_dump(b) for b in (response.content or ())]
    calls = []
    texts = []
    for b in blocks:
        if b.get("type") == "tool_use":
            calls.append(_call(b.get("id"), b.get("name"), b.get("input", {})))
        elif b.get("type") == "text" and isinstance(b.get("text"), str):
            texts.append(b["text"])
    if (stop == "tool_use") != bool(calls):
        raise ProviderError("Inconsistent Anthropic tool_use stop reason.", usage)
    if len({c["id"] for c in calls}) != len(calls):
        raise ProviderError("Duplicate tool call IDs in Anthropic response.", usage)
    native = {"role": "assistant", "content": blocks}
    return {"text": "\n".join(texts), "calls": calls, "native": native, "usage": usage}


class Client:
    """Unified multi-provider client backed by official OpenAI and Anthropic SDKs."""

    def __init__(self, provider, model, *, temperature=None, max_tokens=16384, reasoning_effort=None, sdk_client=None):
        if provider not in KEY_NAMES or not model.strip() or max_tokens <= 0:
            raise ProviderError("Supply a supported provider (openai, anthropic, openrouter), model ID, and positive max_tokens.")
        if reasoning_effort is not None and reasoning_effort not in EFFORT_LEVELS:
            raise ProviderError(f"reasoning_effort must be one of {EFFORT_LEVELS}.")
        self.provider = provider
        self.model = model
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.reasoning_effort = reasoning_effort

        disk, env = _credentials()
        self._secrets = sorted(set(disk.values()) | set(env.values()), key=len, reverse=True)
        if sdk_client is not None:
            self._sdk = sdk_client
            return

        key_name = KEY_NAMES[provider]
        key = env.get(key_name) or disk.get(key_name) or ""
        if not key:
            raise ProviderError(f"Set {key_name} in the project's .env file or the process environment.")
        if not key.isascii() or not key.isprintable() or any(c.isspace() for c in key):
            raise ProviderError(f"Invalid {key_name} value.")

        if provider == "openai":
            self._sdk = openai.OpenAI(api_key=key, max_retries=4, timeout=300.0)
        elif provider == "openrouter":
            self._sdk = openai.OpenAI(api_key=key, base_url=OPENROUTER_BASE_URL, max_retries=4, timeout=300.0)
        else:
            self._sdk = anthropic.Anthropic(api_key=key, max_retries=4, timeout=300.0)

    def redact(self, text):
        for secret in self._secrets:
            text = text.replace(secret, "[REDACTED]")
        return text

    def _guard_payload(self, payload):
        serialized = json.dumps(payload, ensure_ascii=False, allow_nan=False)
        if self.redact(serialized) != serialized or self.redact(self.model) != self.model:
            raise ProviderError("A configured credential appeared in the request payload or model ID.")

    def complete(self, messages, tools):
        """Send one request and return {text, calls, native, usage, meta}; meta is described in _meta."""
        started = time.monotonic()
        reply, response = self._complete(messages, tools)
        reply["meta"] = _meta(response, started, self.provider)
        return reply

    def _complete(self, messages, tools):
        schemas = public_tools(tools)
        try:
            if self.provider == "openai":
                kwargs = {
                    "model": self.model,
                    "input": _openai_input(messages),
                    "tools": [
                        {
                            "type": "function",
                            "name": t["name"],
                            "description": t["description"],
                            "parameters": t["parameters"],
                            "strict": False,
                        }
                        for t in schemas
                    ],
                    "max_output_tokens": self.max_tokens,
                    "store": False,
                    "include": ["reasoning.encrypted_content"],
                }
                if self.temperature is not None:
                    kwargs["temperature"] = self.temperature
                if self.reasoning_effort is not None:
                    kwargs["reasoning"] = {"effort": self.reasoning_effort}
                self._guard_payload(kwargs)
                response = self._sdk.responses.create(**kwargs)
                return _parse_openai_response(response), response

            if self.provider == "openrouter":
                kwargs = {
                    "model": self.model,
                    "messages": _chat_history(messages),
                    "tools": [{"type": "function", "function": t} for t in schemas],
                    "max_tokens": self.max_tokens,
                }
                if self.temperature is not None:
                    kwargs["temperature"] = self.temperature
                if self.reasoning_effort is not None:
                    kwargs["extra_body"] = {"reasoning": {"effort": self.reasoning_effort}}
                self._guard_payload(kwargs)
                for attempt in range(3):
                    try:
                        resp = self._sdk.chat.completions.create(**kwargs)
                    except openai.RateLimitError:
                        if attempt == 2:
                            raise
                        time.sleep(15 * (attempt + 1))
                        continue
                    if not _openrouter_retryable(resp) or attempt == 2:
                        return _parse_openrouter_response(resp), resp
                    time.sleep(2 * (attempt + 1))

            kwargs = {
                "model": self.model,
                "messages": _anthropic_history(messages),
                "tools": [
                    {
                        "name": t["name"],
                        "description": t["description"],
                        "input_schema": t["parameters"],
                    }
                    for t in schemas
                ],
                "max_tokens": self.max_tokens,
            }
            if self.reasoning_effort is not None:
                kwargs["output_config"] = {"effort": self.reasoning_effort}
            if self.temperature is not None:
                kwargs["extra_body"] = {"temperature": self.temperature}
            self._guard_payload(kwargs)
            response = self._sdk.messages.create(**kwargs)
            return _parse_anthropic_response(response), response

        except ProviderError:
            raise
        except (openai.APIStatusError, anthropic.APIStatusError) as exc:
            raise ProviderError(f"{self.provider} returned HTTP {exc.status_code}.") from None
        except (openai.APITimeoutError, anthropic.APITimeoutError):
            raise ProviderError(f"{self.provider} request timed out.") from None
        except (openai.APIConnectionError, anthropic.APIConnectionError):
            raise ProviderError(f"Network or TLS error contacting {self.provider}.") from None
        except (openai.OpenAIError, anthropic.AnthropicError) as exc:
            raise ProviderError(f"{self.provider} SDK error: {type(exc).__name__}.") from None
        except (ValueError, TypeError, KeyError, IndexError, AttributeError) as exc:
            raise ProviderError(f"Malformed {self.provider} request or response ({type(exc).__name__}).") from None
