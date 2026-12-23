"""CLI entrypoint for free-llm-guard."""

from __future__ import annotations

import argparse
import sys

import uvicorn

from .config import ConfigError, load_config
from .server import CYAN, GREEN, RED, RESET, create_app


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="free-llm-guard",
        description="Local OpenAI-compatible proxy with free-model whitelist, budget circuit breakers, and cross-platform official free-tier / Ollama fallback.",
    )
    parser.add_argument(
        "--config",
        "-c",
        default="config.yaml",
        help="Path to YAML config file (default: config.yaml)",
    )
    parser.add_argument("--host", default=None, help="Override bind host from config")
    parser.add_argument("--port", type=int, default=None, help="Override bind port from config")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        config = load_config(args.config)
    except ConfigError as exc:
        print(f"{RED}[free-llm-guard | CONFIG ERROR]{RESET} {exc}", file=sys.stderr)
        return 2

    host = args.host or config.host
    port = args.port or config.port
    app = create_app(config)

    print(f"{CYAN}=== free-llm-guard listening on http://{host}:{port}/v1 ==={RESET}", file=sys.stderr)
    print(f"{GREEN}Whitelisted models:{RESET} {', '.join(config.guard.allowed_models)}", file=sys.stderr)
    print(
        f"{GREEN}Circuit breakers:{RESET} max_tokens/req={config.guard.max_tokens_per_request}, "
        f"req/hr={config.guard.max_requests_per_hour}, req/day={config.guard.max_requests_per_day}, "
        f"tokens/day={config.guard.max_tokens_per_day}",
        file=sys.stderr,
    )
    print(
        f"{GREEN}Cross-platform fallback chain:{RESET} "
        + " -> ".join(f"{r.provider}({r.model})" for r in config.fallback_chain),
        file=sys.stderr,
    )

    uvicorn.run(app, host=host, port=port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
