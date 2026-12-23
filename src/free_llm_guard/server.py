"""FastAPI local OpenAI-compatible proxy with whitelist lockdown and 429 fallback."""

from __future__ import annotations

from contextlib import asynccontextmanager
import json
import sys
from typing import Any, Callable

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse
import httpx

from . import __version__
from .config import AppConfig, ProviderRoute
from .limiter import BudgetCircuitBreaker

RED = "\033[1;31m"
YELLOW = "\033[1;33m"
GREEN = "\033[1;32m"
CYAN = "\033[1;36m"
RESET = "\033[0m"


def _log(color: str, tag: str, message: str) -> None:
    print(f"{color}[free-llm-guard | {tag}]{RESET} {message}", file=sys.stderr, flush=True)


def _openai_error(message: str, err_type: str, code: str, status_code: int) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={
            "error": {
                "message": message,
                "type": err_type,
                "code": code,
            }
        },
    )


def _contains_multimodal_content(messages: Any) -> bool:
    if not isinstance(messages, list):
        return False
    for msg in messages:
        content = msg.get("content") if isinstance(msg, dict) else None
        if isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and str(part.get("type", "text")).lower() != "text":
                    return True
    return False


def _estimate_tokens(payload: dict[str, Any], response_data: dict[str, Any] | None = None) -> int:
    if isinstance(response_data, dict):
        usage = response_data.get("usage")
        if isinstance(usage, dict) and isinstance(usage.get("total_tokens"), int):
            return max(0, int(usage["total_tokens"]))
    raw_chars = len(json.dumps(payload, ensure_ascii=False))
    if isinstance(response_data, dict):
        raw_chars += len(json.dumps(response_data, ensure_ascii=False))
    return max(1, raw_chars // 4)


def _ordered_routes(config: AppConfig, requested_model: str) -> list[ProviderRoute]:
    routes = list(config.fallback_chain)
    # Prefer the route whose upstream model matches the requested model, then fall back across remaining distinct platforms.
    matching = [r for r in routes if r.model == requested_model]
    others = [r for r in routes if r.model != requested_model]
    return matching + others


def create_app(
    config: AppConfig,
    http_client: httpx.AsyncClient | None = None,
    clock: Callable[[], float] | None = None,
) -> FastAPI:
    breaker = BudgetCircuitBreaker(config.guard, clock=clock)
    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=config.request_timeout_seconds)

    @asynccontextmanager
    async def _lifespan(_app: FastAPI):
        try:
            yield
        finally:
            if owns_client:
                await client.aclose()

    app = FastAPI(title="free-llm-guard", version=__version__, lifespan=_lifespan)
    app.state.config = config
    app.state.breaker = breaker

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "version": __version__,
            "allowed_models": list(config.guard.allowed_models),
            "providers": [r.provider for r in config.fallback_chain],
        }

    @app.get("/guard/stats")
    async def stats() -> dict[str, Any]:
        return breaker.snapshot()

    @app.get("/v1/models")
    async def list_models() -> dict[str, Any]:
        return {
            "object": "list",
            "data": [
                {"id": m, "object": "model", "owned_by": "free-llm-guard-whitelist"}
                for m in config.guard.allowed_models
            ],
        }

    @app.post("/v1/chat/completions")
    async def chat_completions(request: Request) -> Any:
        try:
            payload = await request.json()
        except Exception:
            return _openai_error("Request body must be valid JSON.", "invalid_request_error", "invalid_json", 400)

        if not isinstance(payload, dict):
            return _openai_error("JSON body must be an object.", "invalid_request_error", "invalid_body", 400)

        requested_model = str(payload.get("model", "")).strip()
        if not requested_model or requested_model not in config.guard.allowed_models:
            breaker.record_block()
            allowed_str = ", ".join(config.guard.allowed_models)
            msg = (
                f"BLOCKED non-whitelisted/paid model '{requested_model or '<empty>'}'. "
                f"Allowed free models: [{allowed_str}]."
            )
            _log(RED, "BLOCKED", msg)
            return _openai_error(msg, "guard_policy_error", "model_not_whitelisted", 403)

        if config.guard.block_multimodal_inputs and _contains_multimodal_content(payload.get("messages")):
            breaker.record_block()
            msg = "BLOCKED multimodal input (image/audio/video) to prevent accidental paid tier charges."
            _log(RED, "BLOCKED", msg)
            return _openai_error(msg, "guard_policy_error", "multimodal_blocked", 403)

        req_max_tokens = payload.get("max_completion_tokens", payload.get("max_tokens"))
        if req_max_tokens is None:
            effective_max_tokens = config.guard.default_max_tokens
            payload["max_tokens"] = effective_max_tokens
        else:
            try:
                effective_max_tokens = int(req_max_tokens)
            except (TypeError, ValueError):
                return _openai_error("max_tokens must be an integer.", "invalid_request_error", "invalid_max_tokens", 400)
            if effective_max_tokens <= 0:
                return _openai_error("max_tokens must be positive.", "invalid_request_error", "invalid_max_tokens", 400)

        decision = breaker.check_and_reserve(effective_max_tokens)
        if not decision.allowed:
            _log(RED, "CIRCUIT BREAKER", decision.reason)
            status = 400 if decision.code == "max_tokens_exceeded" else 429
            return _openai_error(decision.reason, "guard_circuit_breaker", decision.code, status)

        routes = _ordered_routes(config, requested_model)
        is_stream = bool(payload.get("stream", False))
        attempts: list[str] = []
        fallback_hops = 0

        for route in routes:
            api_key = route.resolve_api_key()
            if route.require_api_key and not api_key:
                attempts.append(f"{route.provider}: skipped (missing env {route.api_key_env})")
                _log(YELLOW, "SKIP", f"{route.provider} skipped because env '{route.api_key_env}' is unset.")
                continue

            upstream_payload = dict(payload)
            upstream_payload["model"] = route.model
            headers = {"Content-Type": "application/json"}
            if api_key:
                headers["Authorization"] = f"Bearer {api_key}"

            target_url = f"{route.base_url}/chat/completions"

            try:
                if is_stream:
                    req = client.build_request("POST", target_url, headers=headers, json=upstream_payload)
                    upstream_resp = await client.send(req, stream=True)
                else:
                    upstream_resp = await client.post(target_url, headers=headers, json=upstream_payload)
            except httpx.HTTPError as exc:
                attempts.append(f"{route.provider}: network error ({exc.__class__.__name__})")
                fallback_hops += 1
                breaker.record_fallback()
                _log(YELLOW, "FALLBACK", f"{route.provider} unreachable ({exc.__class__.__name__}); trying next official provider.")
                continue

            if upstream_resp.status_code in config.guard.fallback_status_codes:
                status_code = upstream_resp.status_code
                if is_stream:
                    await upstream_resp.aclose()
                attempts.append(f"{route.provider}: HTTP {status_code}")
                fallback_hops += 1
                breaker.record_fallback()
                _log(YELLOW, "FALLBACK", f"{route.provider} returned HTTP {status_code}; switching to next official free source.")
                continue

            resp_headers = {
                "X-Free-LLM-Guard-Provider": route.provider,
                "X-Free-LLM-Guard-Model": route.model,
                "X-Free-LLM-Guard-Fallback-Count": str(fallback_hops),
            }

            if is_stream and upstream_resp.status_code < 400:
                breaker.record_tokens(_estimate_tokens(upstream_payload))
                _log(GREEN, "ALLOWED (STREAM)", f"{requested_model} -> {route.provider} ({route.model}), fallbacks={fallback_hops}")

                async def _stream_body():
                    try:
                        async for chunk in upstream_resp.aiter_bytes():
                            yield chunk
                    finally:
                        await upstream_resp.aclose()

                return StreamingResponse(
                    _stream_body(),
                    status_code=upstream_resp.status_code,
                    media_type=upstream_resp.headers.get("content-type", "text/event-stream"),
                    headers=resp_headers,
                )

            if is_stream:
                raw_body = await upstream_resp.aread()
                await upstream_resp.aclose()
                try:
                    data = json.loads(raw_body.decode("utf-8"))
                except Exception:
                    data = {"error": {"message": raw_body.decode("utf-8", errors="replace")}}
            else:
                try:
                    data = upstream_resp.json()
                except Exception:
                    data = {"error": {"message": upstream_resp.text}}

            if upstream_resp.status_code < 400:
                used_tokens = _estimate_tokens(upstream_payload, data)
                breaker.record_tokens(used_tokens)
                _log(
                    GREEN,
                    "ALLOWED",
                    f"{requested_model} -> {route.provider} ({route.model}), tokens={used_tokens}, fallbacks={fallback_hops}",
                )
            else:
                _log(RED, "UPSTREAM ERROR", f"{route.provider} returned HTTP {upstream_resp.status_code}.")

            return JSONResponse(status_code=upstream_resp.status_code, content=data, headers=resp_headers)

        summary = "; ".join(attempts) or "no configured provider had credentials"
        msg = f"All official free providers in fallback_chain failed or were skipped: {summary}"
        _log(RED, "EXHAUSTED", msg)
        return _openai_error(msg, "guard_upstream_exhausted", "all_providers_failed", 503)

    return app
