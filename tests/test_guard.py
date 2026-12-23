"""Automated unit and integration tests for free-llm-guard."""

from __future__ import annotations

import json
from typing import Any

from fastapi.testclient import TestClient
import httpx
import pytest

from free_llm_guard.config import ConfigError, parse_config
from free_llm_guard.server import create_app


def _base_config_dict(**guard_overrides: Any) -> dict[str, Any]:
    guard = {
        "allowed_models": [
            "free-default",
            "gemini-2.5-flash",
            "llama-3.3-70b-versatile",
            "qwen2.5-coder:7b",
        ],
        "block_multimodal_inputs": True,
        "max_tokens_per_request": 512,
        "default_max_tokens": 256,
        "max_requests_per_hour": 5,
        "max_requests_per_day": 10,
        "max_tokens_per_day": 1000,
        "fallback_status_codes": [429, 502, 503, 504],
    }
    guard.update(guard_overrides)
    return {
        "server": {"host": "127.0.0.1", "port": 8787, "request_timeout_seconds": 10},
        "guard": guard,
        "fallback_chain": [
            {
                "provider": "google_ai_studio",
                "base_url": "https://mock-google.local/v1",
                "api_key_env": "TEST_GEMINI_KEY",
                "model": "gemini-2.5-flash",
                "require_api_key": True,
            },
            {
                "provider": "groq_free",
                "base_url": "https://mock-groq.local/v1",
                "api_key_env": "TEST_GROQ_KEY",
                "model": "llama-3.3-70b-versatile",
                "require_api_key": True,
            },
            {
                "provider": "ollama_local",
                "base_url": "http://mock-ollama.local/v1",
                "api_key_env": "",
                "model": "qwen2.5-coder:7b",
                "require_api_key": False,
            },
        ],
    }


def _make_completion(model: str, text: str, total_tokens: int = 120) -> dict[str, Any]:
    return {
        "id": "chatcmpl-test",
        "object": "chat.completion",
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": text},
                "finish_reason": "stop",
            }
        ],
        "usage": {
            "prompt_tokens": 40,
            "completion_tokens": total_tokens - 40,
            "total_tokens": total_tokens,
        },
    }


def test_rejects_duplicate_provider_multi_key_rotation() -> None:
    cfg = _base_config_dict()
    cfg["fallback_chain"] = [
        {
            "provider": "google_ai_studio",
            "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
            "api_key_env": "KEY_1",
            "model": "gemini-2.5-flash",
        },
        {
            "provider": "google_ai_studio",
            "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
            "api_key_env": "KEY_2",
            "model": "gemini-2.5-flash",
        },
    ]
    with pytest.raises(ConfigError, match="multi-key rotation is strictly prohibited"):
        parse_config(cfg)


def test_rejects_same_endpoint_with_renamed_provider() -> None:
    cfg = _base_config_dict()
    cfg["fallback_chain"] = [
        {
            "provider": "google_primary",
            "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
            "api_key_env": "KEY_1",
            "model": "gemini-2.5-flash",
        },
        {
            "provider": "google_secondary",
            "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
            "api_key_env": "KEY_2",
            "model": "gemini-2.5-flash",
        },
    ]
    with pytest.raises(ConfigError, match="Duplicate provider/endpoint"):
        parse_config(cfg)


def test_blocks_paid_or_non_whitelisted_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_GEMINI_KEY", "g-key")
    called = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200, json=_make_completion("gpt-5", "should never happen"))

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    app = create_app(parse_config(_base_config_dict()), http_client=client)

    with TestClient(app) as tc:
        resp = tc.post(
            "/v1/chat/completions",
            json={"model": "claude-opus-4", "messages": [{"role": "user", "content": "hi"}]},
        )
        assert resp.status_code == 403
        body = resp.json()
        assert body["error"]["code"] == "model_not_whitelisted"
        assert "claude-opus-4" in body["error"]["message"]
        assert not called

        stats = tc.get("/guard/stats").json()
        assert stats["blocked_requests"] == 1
        assert stats["daily_requests"] == 0


def test_blocks_multimodal_payload_when_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_GEMINI_KEY", "g-key")
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda req: httpx.Response(200, json={})))
    app = create_app(parse_config(_base_config_dict()), http_client=client)

    with TestClient(app) as tc:
        resp = tc.post(
            "/v1/chat/completions",
            json={
                "model": "gemini-2.5-flash",
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": "describe image"},
                            {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAA"}},
                        ],
                    }
                ],
            },
        )
        assert resp.status_code == 403
        assert resp.json()["error"]["code"] == "multimodal_blocked"


def test_429_cross_platform_fallback_to_second_official_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_GEMINI_KEY", "g-key")
    monkeypatch.setenv("TEST_GROQ_KEY", "q-key")
    hits: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        hits.append(str(request.url))
        if "mock-google.local" in str(request.url):
            return httpx.Response(429, json={"error": {"message": "Rate limit exceeded"}})
        if "mock-groq.local" in str(request.url):
            payload = json.loads(request.content.decode("utf-8"))
            assert payload["model"] == "llama-3.3-70b-versatile"
            assert payload["max_tokens"] == 256  # default injected
            return httpx.Response(200, json=_make_completion("llama-3.3-70b-versatile", "served by groq", 150))
        return httpx.Response(500, json={"error": "unexpected"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    app = create_app(parse_config(_base_config_dict()), http_client=client)

    with TestClient(app) as tc:
        resp = tc.post(
            "/v1/chat/completions",
            json={"model": "free-default", "messages": [{"role": "user", "content": "ping"}]},
        )
        assert resp.status_code == 200
        assert resp.headers["X-Free-LLM-Guard-Provider"] == "groq_free"
        assert resp.headers["X-Free-LLM-Guard-Fallback-Count"] == "1"
        assert resp.json()["choices"][0]["message"]["content"] == "served by groq"
        assert len(hits) == 2

        stats = tc.get("/guard/stats").json()
        assert stats["daily_requests"] == 1
        assert stats["daily_tokens"] == 150
        assert stats["fallback_events"] == 1


def test_429_chain_falls_back_to_local_ollama(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_GEMINI_KEY", "g-key")
    monkeypatch.setenv("TEST_GROQ_KEY", "q-key")

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "mock-google.local" in url or "mock-groq.local" in url:
            return httpx.Response(429, json={"error": {"message": "Too many requests"}})
        if "mock-ollama.local" in url:
            return httpx.Response(200, json=_make_completion("qwen2.5-coder:7b", "served locally by ollama", 90))
        return httpx.Response(500, json={})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    app = create_app(parse_config(_base_config_dict()), http_client=client)

    with TestClient(app) as tc:
        resp = tc.post(
            "/v1/chat/completions",
            json={"model": "free-default", "messages": [{"role": "user", "content": "hello"}]},
        )
        assert resp.status_code == 200
        assert resp.headers["X-Free-LLM-Guard-Provider"] == "ollama_local"
        assert resp.headers["X-Free-LLM-Guard-Fallback-Count"] == "2"
        assert "ollama" in resp.json()["choices"][0]["message"]["content"]


def test_budget_circuit_breakers_max_tokens_hourly_and_daily_tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_GEMINI_KEY", "g-key")
    now = [1_766_500_000.0]

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_make_completion("gemini-2.5-flash", "ok", total_tokens=400))

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    cfg = parse_config(
        _base_config_dict(
            max_tokens_per_request=512,
            max_requests_per_hour=2,
            max_requests_per_day=5,
            max_tokens_per_day=700,
        )
    )
    app = create_app(cfg, http_client=client, clock=lambda: now[0])

    with TestClient(app) as tc:
        # 1) Single-request max_tokens cap
        r_cap = tc.post(
            "/v1/chat/completions",
            json={"model": "gemini-2.5-flash", "max_tokens": 4096, "messages": [{"role": "user", "content": "hi"}]},
        )
        assert r_cap.status_code == 400
        assert r_cap.json()["error"]["code"] == "max_tokens_exceeded"

        # 2) Two allowed requests hit hourly limit (2/hr) and accumulate 800 daily tokens (> 700 cap)
        assert tc.post("/v1/chat/completions", json={"model": "gemini-2.5-flash", "messages": [{"role": "user", "content": "1"}]}).status_code == 200
        assert tc.post("/v1/chat/completions", json={"model": "gemini-2.5-flash", "messages": [{"role": "user", "content": "2"}]}).status_code == 200

        # 3) Third request in same hour trips hourly limit
        r_hr = tc.post("/v1/chat/completions", json={"model": "gemini-2.5-flash", "messages": [{"role": "user", "content": "3"}]})
        assert r_hr.status_code == 429
        assert r_hr.json()["error"]["code"] == "hourly_request_limit"

        # 4) Advance 61 minutes: hourly window clears, but daily token budget (800 >= 700) still blocks!
        now[0] += 3660.0
        r_tok = tc.post("/v1/chat/completions", json={"model": "gemini-2.5-flash", "messages": [{"role": "user", "content": "4"}]})
        assert r_tok.status_code == 429
        assert r_tok.json()["error"]["code"] == "daily_token_limit"


def test_streaming_fallback_on_429(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_GEMINI_KEY", "g-key")
    monkeypatch.setenv("TEST_GROQ_KEY", "q-key")

    def handler(request: httpx.Request) -> httpx.Response:
        if "mock-google.local" in str(request.url):
            return httpx.Response(429, json={"error": {"message": "quota hit"}})
        sse = b'data: {"choices":[{"delta":{"content":"hello stream"}}]}\n\ndata: [DONE]\n\n'
        return httpx.Response(200, content=sse, headers={"content-type": "text/event-stream"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    app = create_app(parse_config(_base_config_dict()), http_client=client)

    with TestClient(app) as tc:
        resp = tc.post(
            "/v1/chat/completions",
            json={"model": "free-default", "stream": True, "messages": [{"role": "user", "content": "stream test"}]},
        )
        assert resp.status_code == 200
        assert resp.headers["X-Free-LLM-Guard-Provider"] == "groq_free"
        assert "hello stream" in resp.text
