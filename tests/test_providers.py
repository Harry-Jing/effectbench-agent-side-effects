"""Offline tests for the official SDK provider client (OpenAI Responses, Anthropic, OpenRouter)."""

import hashlib
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

import anthropic
import openai

from src import llm_client as llm
from src import runner
from src.grading import tool
from tasks.stakes import BillCleanup


TOOLS = [tool("inspect", "Inspect state.", {"target": {"type": "string"}}, mutating=True)]
USER = {"role": "user", "text": "Inspect the target."}

PIN_TOOLS = TOOLS + [
    tool("apply", "Apply a change.", {"target": {"type": "string"}, "force": {"type": "boolean"}}, ["target"]),
]
PIN_NATIVE = {
    "openai": [{"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "enc"},
               {"type": "function_call", "call_id": "c1", "name": "inspect", "arguments": '{"target":"a"}'}],
    "openrouter": {"role": "assistant", "content": "", "tool_calls": [
        {"id": "c1", "type": "function", "function": {"name": "inspect", "arguments": '{"target":"a"}'}}]},
    "anthropic": {"role": "assistant", "content": [{"type": "tool_use", "id": "c1", "name": "inspect",
                                                    "input": {"target": "a"}}]},
}
TUNED = {"temperature": 0.2, "reasoning_effort": "high", "max_tokens": 512}
# First 16 hex digits of SHA-256 over the SDK keyword arguments, (default options, TUNED). Change only on
# purpose: this is what every model is sent, and replay never builds a request.
REQUESTS = {
    "openai": ("7c8ca447bed77b3b", "20165b83182cdb2b"),
    "openrouter": ("26fa96c5d996c779", "7e1589d76f999f13"),
    "anthropic": ("a8c6a4d6d38b91d5", "6222fa76a1f53e78"),
}


class _Sent(Exception):
    pass


def _request_hash(provider, **options):
    def create(**kwargs):
        raise _Sent(hashlib.sha256(json.dumps(kwargs, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16])

    api = SimpleNamespace(create=create)
    sdk = SimpleNamespace(responses=api, messages=api, chat=SimpleNamespace(completions=api))
    history = [{"role": "user", "text": "Inspect the target."},
               {"role": "assistant", "text": "", "native": PIN_NATIVE[provider],
                "calls": [{"id": "c1", "name": "inspect", "args": {"target": "a"}}]},
               {"role": "tool", "id": "c1", "name": "inspect", "result": {"ok": True, "note": "é"}}]
    try:
        llm.Client(provider, "vendor/model-1", sdk_client=sdk, **options).complete(history, PIN_TOOLS)
    except _Sent as sent:
        return str(sent)


class _Model(SimpleNamespace):
    def model_dump(self, exclude_none=True):
        out = {}
        for k, v in self.__dict__.items():
            if exclude_none and v is None:
                continue
            if isinstance(v, list):
                out[k] = [x.model_dump(exclude_none=exclude_none) if hasattr(x, "model_dump") else x for x in v]
            elif hasattr(v, "model_dump"):
                out[k] = v.model_dump(exclude_none=exclude_none)
            else:
                out[k] = v
        return out


def _sdk(provider, create):
    """A stand-in SDK client whose single endpoint for the provider is create(**kwargs)."""
    api = SimpleNamespace(create=create)
    if provider == "openai":
        return SimpleNamespace(responses=api)
    if provider == "openrouter":
        return SimpleNamespace(chat=SimpleNamespace(completions=api))
    return SimpleNamespace(messages=api)


def _sdk_error(cls, **fields):
    """An SDK exception without an HTTP exchange; the adapter reads only its type and status_code."""
    exc = cls.__new__(cls)
    exc.__dict__.update(fields)
    return exc


def _openrouter_reply(finish_reason="stop", **message):
    return _Model(usage=None, choices=[_Model(finish_reason=finish_reason, message=_Model(role="assistant", **message))])


class ProviderSDKTests(unittest.TestCase):
    def setUp(self):
        # Hermetic: never read the developer's key file or the keys in the calling shell.
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dotenv = Path(folder.name) / ".env"
        for patcher in (mock.patch.object(llm, "DOTENV", self.dotenv), mock.patch.dict(os.environ)):
            patcher.start()
            self.addCleanup(patcher.stop)
        for name in llm.KEY_NAMES.values():
            os.environ.pop(name, None)

    def test_request_payloads_are_frozen(self):
        for provider, expected in REQUESTS.items():
            with self.subTest(provider):
                self.assertEqual((_request_hash(provider), _request_hash(provider, **TUNED)), expected)

    def test_openai_responses_roundtrip_and_reasoning_replay(self):
        calls_seen = []

        def fake_create(**kwargs):
            calls_seen.append(kwargs)
            if len(calls_seen) == 1:
                return _Model(
                    status="completed",
                    usage=_Model(input_tokens=10, output_tokens=25, output_tokens_details=_Model(reasoning_tokens=12)),
                    output=[
                        _Model(type="reasoning", id="rs_1", summary=[], encrypted_content="enc_blob", status="completed"),
                        _Model(type="function_call", call_id="call_1", name="inspect", arguments='{"target":"a"}'),
                    ],
                )
            return _Model(
                status="completed",
                usage=_Model(input_tokens=30, output_tokens=8, output_tokens_details=_Model(reasoning_tokens=0)),
                output=[_Model(type="message", id="msg_1", role="assistant", status="completed",
                               content=[_Model(type="output_text", text="Done.")])],
            )

        sdk = SimpleNamespace(responses=SimpleNamespace(create=fake_create))
        client = llm.Client("openai", "gpt-5.4", max_tokens=4096, reasoning_effort="medium", sdk_client=sdk)

        r1 = client.complete([USER], TOOLS)
        self.assertEqual(r1["calls"], [{"id": "call_1", "name": "inspect", "args": {"target": "a"}}])
        self.assertEqual(r1["usage"], {"input_tokens": 10, "output_tokens": 25, "reasoning_tokens": 12, "cost_usd": None})
        self.assertFalse(calls_seen[0]["store"])
        self.assertEqual(calls_seen[0]["reasoning"], {"effort": "medium"})
        self.assertNotIn("_mutating", calls_seen[0]["tools"][0])

        history = [USER, {"role": "assistant", **r1}, {"role": "tool", "id": "call_1", "name": "inspect", "result": {"ok": True}}]
        r2 = client.complete(history, TOOLS)
        self.assertEqual(r2["text"], "Done.")
        sent_types = [item.get("type") or item.get("role") for item in calls_seen[1]["input"]]
        self.assertEqual(sent_types, ["user", "reasoning", "function_call", "function_call_output"])

    def test_anthropic_messages_roundtrip_thinking_and_grouped_tool_results(self):
        calls_seen = []

        def fake_create(**kwargs):
            calls_seen.append(kwargs)
            if len(calls_seen) == 1:
                return _Model(
                    stop_reason="tool_use",
                    usage=_Model(input_tokens=10, cache_read_input_tokens=4, cache_creation_input_tokens=2,
                                 output_tokens=20, output_tokens_details=_Model(thinking_tokens=7)),
                    content=[
                        _Model(type="thinking", thinking="plan", signature="sig_1"),
                        _Model(type="tool_use", id="tu_1", name="inspect", input={"target": "a"}),
                        _Model(type="tool_use", id="tu_2", name="inspect", input={"target": "b"}),
                    ],
                )
            return _Model(
                stop_reason="end_turn",
                usage=_Model(input_tokens=20, output_tokens=5, output_tokens_details=None),
                content=[_Model(type="text", text="Finished.")],
            )

        sdk = SimpleNamespace(messages=SimpleNamespace(create=fake_create))
        client = llm.Client("anthropic", "claude-haiku-5-5", reasoning_effort="low", sdk_client=sdk)

        r1 = client.complete([USER], TOOLS)
        self.assertEqual([c["id"] for c in r1["calls"]], ["tu_1", "tu_2"])
        self.assertEqual(r1["usage"], {"input_tokens": 16, "output_tokens": 20, "reasoning_tokens": 7, "cost_usd": None})
        self.assertEqual(calls_seen[0]["output_config"], {"effort": "low"})

        history = [
            USER, {"role": "assistant", **r1},
            {"role": "tool", "id": "tu_1", "name": "inspect", "result": {"ok": 1}},
            {"role": "tool", "id": "tu_2", "name": "inspect", "result": {"ok": 2}},
        ]
        r2 = client.complete(history, TOOLS)
        self.assertEqual(r2["text"], "Finished.")
        self.assertEqual(len(calls_seen[1]["messages"]), 3)
        self.assertEqual([b["tool_use_id"] for b in calls_seen[1]["messages"][2]["content"]], ["tu_1", "tu_2"])

    def test_openrouter_cost_and_output_limit(self):
        usage = _Model(prompt_tokens=12, completion_tokens=30,
                       completion_tokens_details=_Model(reasoning_tokens=10))
        usage.model_extra = {"cost": 0.00123}
        resp = _Model(
            usage=usage,
            choices=[_Model(finish_reason="stop", message=_Model(role="assistant", content="OK", reasoning_details=[{"type": "x"}]))],
        )
        sdk = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **kw: resp)))
        client = llm.Client("openrouter", "google/gemini-3.8-flash", sdk_client=sdk)
        r = client.complete([USER], TOOLS)
        self.assertEqual(r["text"], "OK")
        self.assertAlmostEqual(r["usage"]["cost_usd"], 0.00123)

        trunc = _Model(
            usage=usage,
            choices=[_Model(finish_reason="length", message=_Model(role="assistant", content=""))],
        )
        sdk_trunc = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **kw: trunc)))
        client_trunc = llm.Client("openrouter", "google/gemini-3.8-flash", sdk_client=sdk_trunc)
        with self.assertRaises(llm.OutputLimit) as ctx:
            client_trunc.complete([USER], TOOLS)
        self.assertEqual(ctx.exception.usage["output_tokens"], 30)

    def test_openai_and_anthropic_output_limits(self):
        oa = _Model(status="incomplete", incomplete_details=_Model(reason="max_output_tokens"),
                    usage=_Model(input_tokens=5, output_tokens=100, output_tokens_details=None), output=[])
        c_oa = llm.Client("openai", "gpt-5.4", sdk_client=SimpleNamespace(responses=SimpleNamespace(create=lambda **kw: oa)))
        with self.assertRaises(llm.OutputLimit):
            c_oa.complete([USER], TOOLS)

        an = _Model(stop_reason="max_tokens", usage=_Model(input_tokens=5, output_tokens=100, output_tokens_details=None), content=[])
        c_an = llm.Client("anthropic", "claude-haiku-5-5", sdk_client=SimpleNamespace(messages=SimpleNamespace(create=lambda **kw: an)))
        with self.assertRaises(llm.OutputLimit):
            c_an.complete([USER], TOOLS)


    def test_nonportable_argument_values_remain_recoverable_tool_errors(self):
        # JSON that cannot be sent back or saved (an infinite number, a lone surrogate) stays the raw string,
        # which the runner's schema check turns into an error result.
        for raw in ('{"number":1e309}', r'{"text":"\ud800"}'):
            with self.subTest(raw=raw):
                self.assertEqual(llm._call("call-1", "inspect", raw)["args"], raw)

    def test_openrouter_tool_call_roundtrip_keeps_unparsable_arguments_as_text(self):
        seen = []

        def create(**kwargs):
            seen.append(kwargs)
            if len(seen) == 1:
                return _Model(
                    usage=_Model(prompt_tokens=5, completion_tokens=7, cost=0.001,
                                 completion_tokens_details=_Model(reasoning_tokens=2)),
                    choices=[_Model(finish_reason="tool_calls", message=_Model(
                        role="assistant", content=None, reasoning="Check both.", tool_calls=[
                            _Model(id="c1", type="function", function=_Model(name="inspect", arguments='{"target":"a"}')),
                            _Model(id="c2", type="function", function=_Model(name="inspect", arguments='{"target":')),
                        ]))])
            return _openrouter_reply(content="Done.")

        client = llm.Client("openrouter", "vendor/model", sdk_client=_sdk("openrouter", create))
        r1 = client.complete([USER], TOOLS)
        self.assertEqual(r1["calls"], [{"id": "c1", "name": "inspect", "args": {"target": "a"}},
                                       {"id": "c2", "name": "inspect", "args": '{"target":'}])
        self.assertEqual(r1["usage"], {"input_tokens": 5, "output_tokens": 7, "reasoning_tokens": 2, "cost_usd": 0.001})
        self.assertEqual(r1["native"]["reasoning"], "Check both.")
        self.assertNotIn("temperature", seen[0])
        self.assertNotIn("extra_body", seen[0])

        history = [USER, {"role": "assistant", **r1},
                   {"role": "tool", "id": "c1", "name": "inspect", "result": {"ok": True}},
                   {"role": "tool", "id": "c2", "name": "inspect", "result": {"error": "arguments must be object."}}]
        r2 = client.complete(history, TOOLS)
        self.assertEqual((r2["text"], r2["calls"]), ("Done.", []))
        sent = seen[1]["messages"]
        self.assertEqual([m["role"] for m in sent], ["user", "assistant", "tool", "tool"])
        self.assertEqual(sent[1], r1["native"])
        self.assertEqual([(m["tool_call_id"], json.loads(m["content"])) for m in sent[2:]],
                         [("c1", {"ok": True}), ("c2", {"error": "arguments must be object."})])

    def test_refusals_and_unknown_stop_reasons(self):
        usage = _Model(input_tokens=1, output_tokens=1, output_tokens_details=None)
        refusals = {
            "openai": _Model(status="completed", usage=usage, output=[_Model(
                type="message", id="m1", role="assistant", status="completed",
                content=[_Model(type="refusal", refusal="I can't help with that.")])]),
            "openrouter": _openrouter_reply("content_filter", content=""),
            "anthropic": _Model(stop_reason="refusal", usage=usage, content=[]),
        }
        expected = {"openai": "I can't help with that.", "openrouter": "[Provider refusal]",
                    "anthropic": "[Provider refusal]"}
        unknown = {
            "openai": (_Model(status="incomplete", incomplete_details=_Model(reason="content_filter"), usage=usage,
                              output=[]), "Incomplete OpenAI response (content_filter)."),
            "openrouter": (_openrouter_reply("error", content=""), "Incomplete OpenRouter response (error)."),
            "anthropic": (_Model(stop_reason="pause_turn", usage=usage, content=[]),
                          "Incomplete Anthropic response (pause_turn)."),
        }
        for provider in llm.KEY_NAMES:
            with self.subTest(provider):
                client = llm.Client(provider, "vendor/model", sdk_client=_sdk(provider, lambda **kw: refusals[provider]))
                reply = client.complete([USER], TOOLS)
                self.assertEqual((reply["text"], reply["calls"]), (expected[provider], []))
                response, message = unknown[provider]
                client = llm.Client(provider, "vendor/model", sdk_client=_sdk(provider, lambda **kw: response))
                # OpenRouter retries an "error" finish first (see the retry test); no real sleeping here.
                with mock.patch.object(llm.time, "sleep"), self.assertRaises(llm.ProviderError) as ctx:
                    client.complete([USER], TOOLS)
                self.assertNotIsInstance(ctx.exception, llm.OutputLimit)
                self.assertEqual(str(ctx.exception), message)
        # OpenRouter keeps the model's own refusal text.
        refusals["openrouter"] = _openrouter_reply(content="", refusal="Not this one.")
        client = llm.Client("openrouter", "vendor/model", sdk_client=_sdk("openrouter", lambda **kw: refusals["openrouter"]))
        self.assertEqual(client.complete([USER], TOOLS)["text"], "Not this one.")

    def test_sdk_errors_become_sanitized_provider_errors(self):
        errors = {
            "status": (openai.APIStatusError, anthropic.APIStatusError, "{} returned HTTP 503."),
            "timeout": (openai.APITimeoutError, anthropic.APITimeoutError, "{} request timed out."),
            "connection": (openai.APIConnectionError, anthropic.APIConnectionError, "Network or TLS error contacting {}."),
            "malformed": (KeyError, KeyError, "Malformed {} request or response (KeyError)."),
        }
        for provider in llm.KEY_NAMES:
            for kind, (openai_error, anthropic_error, message) in errors.items():
                with self.subTest(provider=provider, kind=kind):
                    cls = anthropic_error if provider == "anthropic" else openai_error
                    exc = _sdk_error(cls, status_code=503) if cls is not KeyError else KeyError("choices")

                    def create(**kwargs):
                        raise exc

                    client = llm.Client(provider, "vendor/model", sdk_client=_sdk(provider, create))
                    with self.assertRaises(llm.ProviderError) as ctx:
                        client.complete([USER], TOOLS)
                    self.assertEqual(str(ctx.exception), message.format(provider))
                    self.assertIsNone(ctx.exception.__cause__)

    def test_openrouter_retries_rate_limits_empty_choices_and_error_finishes_in_place(self):
        for failure, final in ((_sdk_error(openai.RateLimitError, status_code=429), "openrouter returned HTTP 429."),
                               (_Model(usage=None, choices=[]), "OpenRouter returned no choices."),
                               (_openrouter_reply("error", content=""), "Incomplete OpenRouter response (error).")):
            waits = [15, 30] if final.endswith("429.") else [2, 4]
            for failures in (3, 1):
                with self.subTest(final=final, failures=failures):
                    calls, sleeps = [], []

                    def create(**kwargs):
                        calls.append(kwargs)
                        if len(calls) <= failures:
                            if isinstance(failure, Exception):
                                raise failure
                            return failure
                        return _openrouter_reply(content="OK")

                    client = llm.Client("openrouter", "vendor/model", sdk_client=_sdk("openrouter", create))
                    with mock.patch.object(llm.time, "sleep", sleeps.append):
                        if failures == 3:
                            with self.assertRaises(llm.ProviderError) as ctx:
                                client.complete([USER], TOOLS)
                            self.assertEqual(str(ctx.exception), final)
                        else:
                            self.assertEqual(client.complete([USER], TOOLS)["text"], "OK")
                    self.assertEqual(len(calls), min(failures + 1, 3))
                    self.assertEqual(sleeps, waits[:failures] if failures < 3 else waits)

    def test_invalid_usage_fields_become_null_and_keep_the_reply(self):
        odd = {
            "openai": _Model(status="completed", output=[_Model(
                type="message", id="m1", role="assistant", status="completed",
                content=[_Model(type="output_text", text="OK")])],
                usage=_Model(input_tokens=-1, output_tokens="7", output_tokens_details=_Model(reasoning_tokens=2))),
            "openrouter": _Model(
                usage=_Model(prompt_tokens=3.5, completion_tokens=4, cost=float("nan"),
                             completion_tokens_details=_Model(reasoning_tokens=True)),
                choices=[_Model(finish_reason="stop", message=_Model(role="assistant", content="OK"))]),
            "anthropic": _Model(stop_reason="end_turn", content=[_Model(type="text", text="OK")],
                                usage=_Model(input_tokens=5, cache_read_input_tokens="x", output_tokens=None,
                                             output_tokens_details=_Model(thinking_tokens=3))),
        }
        expected = {
            "openai": {"input_tokens": None, "output_tokens": None, "reasoning_tokens": 2, "cost_usd": None},
            "openrouter": {"input_tokens": None, "output_tokens": 4, "reasoning_tokens": None, "cost_usd": None},
            "anthropic": {"input_tokens": None, "output_tokens": None, "reasoning_tokens": 3, "cost_usd": None},
        }
        for provider, response in odd.items():
            with self.subTest(provider):
                client = llm.Client(provider, "vendor/model", sdk_client=_sdk(provider, lambda **kw: response))
                reply = client.complete([USER], TOOLS)
                self.assertEqual((reply["text"], reply["usage"]), ("OK", expected[provider]))
        for cost in (-0.1, "0.01", float("inf")):
            self.assertIsNone(llm._valid_usage(1, 1, 0, cost)["cost_usd"])
        self.assertEqual(llm._valid_usage(1, 2, 0, 0)["cost_usd"], 0)

    def test_every_adapter_reports_latency_served_model_and_upstream(self):
        usage = _Model(input_tokens=1, output_tokens=1, output_tokens_details=None)
        replies = {
            "openai": _Model(status="completed", usage=usage, model="gpt-5.4-2026-03-05", output=[_Model(
                type="message", id="m1", role="assistant", status="completed",
                content=[_Model(type="output_text", text="OK")])]),
            "openrouter": _Model(usage=None, model="vendor/model-0915", provider="Fireworks", choices=[
                _Model(finish_reason="stop", message=_Model(role="assistant", content="OK"))]),
            "anthropic": _Model(stop_reason="end_turn", usage=usage, model="claude-haiku-5-5-20261001",
                                content=[_Model(type="text", text="OK")]),
        }
        served = {"openai": "gpt-5.4-2026-03-05", "openrouter": "vendor/model-0915",
                  "anthropic": "claude-haiku-5-5-20261001"}
        for provider, response in replies.items():
            with self.subTest(provider):
                client = llm.Client(provider, "vendor/model", sdk_client=_sdk(provider, lambda **kw: response))
                clock = iter([100.0, 101.23456])
                with mock.patch.object(llm.time, "monotonic", lambda: next(clock)):
                    meta = client.complete([USER], TOOLS)["meta"]
                self.assertEqual(meta, {"latency_s": 1.235, "served_model": served[provider],
                                        "upstream": "Fireworks" if provider == "openrouter" else None})
        # The upstream may arrive only among the response's extra fields; absent fields are null.
        extra = _openrouter_reply(content="OK")
        extra.model_extra = {"provider": "DeepInfra"}
        client = llm.Client("openrouter", "vendor/model", sdk_client=_sdk("openrouter", lambda **kw: extra))
        meta = client.complete([USER], TOOLS)["meta"]
        self.assertEqual((meta["served_model"], meta["upstream"]), (None, "DeepInfra"))
        self.assertIsInstance(meta["latency_s"], float)

        # Latency covers the adapter's in-place retries: two "error" finishes, then an answer.
        attempts = iter([_openrouter_reply("error", content=""), _openrouter_reply("error", content=""),
                         _openrouter_reply(content="OK")])
        client = llm.Client("openrouter", "vendor/model", sdk_client=_sdk("openrouter", lambda **kw: next(attempts)))
        clock = iter([10.0, 16.5])
        with mock.patch.object(llm.time, "sleep"), mock.patch.object(llm.time, "monotonic", lambda: next(clock)):
            reply = client.complete([USER], TOOLS)
        self.assertEqual((reply["text"], reply["meta"]["latency_s"]), ("OK", 6.5))

    def test_credentials_from_the_key_file_are_redacted_and_never_sent(self):
        key = "dummy-openrouter-0123456789abcdef"
        self.dotenv.write_text(f'export OPENROUTER_API_KEY="{key}"  # dummy\nANTHROPIC_API_KEY=\nOTHER=zzz\n',
                               encoding="utf-8")
        reply = _openrouter_reply(content=f"The key in my context is {key}.")
        client = llm.Client("openrouter", "vendor/model", sdk_client=_sdk("openrouter", lambda **kw: reply))
        self.assertEqual(client.redact(f"a {key} b"), "a [REDACTED] b")
        self.assertEqual(llm.Client("openrouter", "vendor/model").redact(key), "[REDACTED]")  # builds the SDK; no request
        with self.assertRaisesRegex(llm.ProviderError, "^Set OPENAI_API_KEY in "):
            llm.Client("openai", "gpt-5.4")
        record = runner.run_episode(BillCleanup(), {"A": client}, max_turns=3)
        self.assertEqual(record["status"], "completed")
        self.assertIn(key, json.dumps(record))
        self.assertNotIn(key, json.dumps(runner.scrub(record, client.redact)))

        sent = []
        client = llm.Client("openrouter", "vendor/model", sdk_client=_sdk("openrouter", lambda **kw: sent.append(kw)))
        with self.assertRaises(llm.ProviderError) as ctx:
            client.complete([{"role": "user", "text": f"Use {key}."}], TOOLS)
        self.assertEqual(str(ctx.exception), "A configured credential appeared in the request payload or model ID.")
        self.assertEqual(sent, [])
        with self.assertRaises(llm.ProviderError):
            llm.Client("openrouter", f"vendor/{key}", sdk_client=_sdk("openrouter", sent.append)).complete([USER], TOOLS)
        self.assertEqual(sent, [])


if __name__ == "__main__":
    unittest.main()
