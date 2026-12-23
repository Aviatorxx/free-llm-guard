"""Configuration loading and strict compliance validation for free-llm-guard."""

from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
from typing import Any

import yaml


@dataclass(frozen=True)
class ProviderRoute:
    provider: str
    base_url: str
    model: str
    api_key_env: str = ""
    require_api_key: bool = True

    def resolve_api_key(self) -> str | None:
        if not self.api_key_env:
            return None
        val = os.environ.get(self.api_key_env, "").strip()
        return val or None


@dataclass(frozen=True)
class GuardPolicy:
    allowed_models: tuple[str, ...]
    block_multimodal_inputs: bool = True
    max_tokens_per_request: int = 2048
    default_max_tokens: int = 1024
    max_requests_per_hour: int = 60
    max_requests_per_day: int = 250
    max_tokens_per_day: int = 200_000
    state_file: str | None = None
    fallback_status_codes: tuple[int, ...] = (429, 502, 503, 504)


@dataclass(frozen=True)
class AppConfig:
    host: str
    port: int
    request_timeout_seconds: float
    guard: GuardPolicy
    fallback_chain: tuple[ProviderRoute, ...] = field(default_factory=tuple)


class ConfigError(ValueError):
    """Raised when the configuration violates structural or compliance rules."""


def _normalize_provider_key(name: str) -> str:
    return name.strip().lower().replace("-", "_")


def load_config(path: str | Path) -> AppConfig:
    raw_path = Path(path)
    if not raw_path.is_file():
        raise ConfigError(f"Config file not found: {raw_path}")
    data = yaml.safe_load(raw_path.read_text(encoding="utf-8")) or {}
    return parse_config(data)


def parse_config(data: dict[str, Any]) -> AppConfig:
    server = data.get("server") or {}
    guard_raw = data.get("guard") or {}
    chain_raw = data.get("fallback_chain") or []

    allowed_models = tuple(str(m).strip() for m in (guard_raw.get("allowed_models") or []) if str(m).strip())
    if not allowed_models:
        raise ConfigError("guard.allowed_models must list at least one free model ID.")

    max_tok_req = int(guard_raw.get("max_tokens_per_request", 2048))
    default_tok = int(guard_raw.get("default_max_tokens", min(1024, max_tok_req)))
    max_req_hr = int(guard_raw.get("max_requests_per_hour", 60))
    max_req_day = int(guard_raw.get("max_requests_per_day", 250))
    max_tok_day = int(guard_raw.get("max_tokens_per_day", 200_000))

    for label, val in (
        ("max_tokens_per_request", max_tok_req),
        ("default_max_tokens", default_tok),
        ("max_requests_per_hour", max_req_hr),
        ("max_requests_per_day", max_req_day),
        ("max_tokens_per_day", max_tok_day),
    ):
        if val <= 0:
            raise ConfigError(f"guard.{label} must be > 0, got {val}.")
    if default_tok > max_tok_req:
        raise ConfigError("guard.default_max_tokens cannot exceed guard.max_tokens_per_request.")

    fallback_codes = tuple(int(c) for c in (guard_raw.get("fallback_status_codes") or [429, 502, 503, 504]))

    if not chain_raw:
        raise ConfigError("fallback_chain must contain at least one provider route.")

    routes: list[ProviderRoute] = []
    seen_providers: set[str] = set()
    seen_urls: set[str] = set()
    for idx, item in enumerate(chain_raw):
        provider = str(item.get("provider", "")).strip()
        base_url = str(item.get("base_url", "")).strip().rstrip("/")
        model = str(item.get("model", "")).strip()
        if not provider or not base_url or not model:
            raise ConfigError(f"fallback_chain[{idx}] requires provider, base_url, and model.")

        norm_provider = _normalize_provider_key(provider)
        norm_url = base_url.lower()
        # Compliance guard: reject same-platform multi-account / multi-key rotation.
        if norm_provider in seen_providers or norm_url in seen_urls:
            raise ConfigError(
                f"Duplicate provider/endpoint detected at fallback_chain[{idx}] ({provider} -> {base_url}). "
                "Same-platform multi-account or multi-key rotation is strictly prohibited; "
                "only cross-platform official free tiers and local Ollama fallback are allowed."
            )
        seen_providers.add(norm_provider)
        seen_urls.add(norm_url)

        routes.append(
            ProviderRoute(
                provider=provider,
                base_url=base_url,
                model=model,
                api_key_env=str(item.get("api_key_env", "")).strip(),
                require_api_key=bool(item.get("require_api_key", True)),
            )
        )

    policy = GuardPolicy(
        allowed_models=allowed_models,
        block_multimodal_inputs=bool(guard_raw.get("block_multimodal_inputs", True)),
        max_tokens_per_request=max_tok_req,
        default_max_tokens=default_tok,
        max_requests_per_hour=max_req_hr,
        max_requests_per_day=max_req_day,
        max_tokens_per_day=max_tok_day,
        state_file=guard_raw.get("state_file"),
        fallback_status_codes=fallback_codes,
    )

    return AppConfig(
        host=str(server.get("host", "127.0.0.1")),
        port=int(server.get("port", 8787)),
        request_timeout_seconds=float(server.get("request_timeout_seconds", 60.0)),
        guard=policy,
        fallback_chain=tuple(routes),
    )
