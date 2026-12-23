<div align="center">

# free-llm-guard

**Local OpenAI-compatible firewall, budget circuit breaker, and cross-platform official free-tier / Ollama fallback proxy.**

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB.svg)](pyproject.toml)
[![OpenAI Compatible](https://img.shields.io/badge/API-OpenAI%20Compatible-10A37F.svg)](#client-protocol-compatibility)
[![Zero Key Leak](https://img.shields.io/badge/Security-Zero--Key--Leak-2EA043.svg)](#compliance--security-boundaries)

[Quick Start](#quick-start) · [Architecture](#architecture) · [Client Compatibility](#client-protocol-compatibility) · [Free-Tier Providers](#recommended-official-free-tier-llm-apis-no-credit-card-2026) · [中文简介](#中文简介)

</div>

---

### Core Capabilities

- **Model Whitelist Lockdown**: Pins allowed free text models in `config.yaml` and blocks non-whitelisted/paid models (plus optional multimodal payloads) locally with `HTTP 403` before any request leaves your machine.
- **Local Budget & Loop Circuit Breakers**: Enforces hard local caps for `max_tokens_per_request`, `max_requests_per_hour`, `max_requests_per_day`, and `max_tokens_per_day` to stop runaway coding-agent loops automatically.
- **Cross-Platform Legal Fallback**: Exposes `http://127.0.0.1:8787/v1`; when one official free-tier provider returns `429` (or `502`/`503`/`504`), falls back to the next distinct official free provider or local Ollama (`127.0.0.1:11434/v1`).

> Core proxy logic (`src/free_llm_guard/server.py`) is ~260 lines of auditable Python (~583 lines total across `config.py`, `limiter.py`, and `server.py`). API keys are read strictly from local environment variables and never leave your machine except to their official endpoints.

---

## Architecture

```mermaid
flowchart LR
    A["OpenClaw / OpenAI-Compatible Client<br/>(Codex & Claude Code via Local Bridge)"] -->|"POST http://127.0.0.1:8787/v1/chat/completions"| B["Gate 1: Model Whitelist<br/>& Multimodal Check"]
    B -->|"Paid / Unlisted Model"| X1["HTTP 403 BLOCKED<br/>(Local Red Alert, $0 Sent)"]
    B -->|"Whitelisted Free Model"| C["Gate 2: Budget Circuit Breaker<br/>(max_tokens / req/hr / req/day / tok/day)"]
    C -->|"Cap Exceeded"| X2["HTTP 400/429 TRIPPED<br/>(Stop Runaway Agent Loop)"]
    C -->|"Within Budget"| D["Gate 3: Cross-Platform Fallback"]
    D -->|"1st"| P1["Official Free Tier A<br/>(e.g. Google AI Studio)"]
    P1 -->|"HTTP 429"| P2["Official Free Tier B<br/>(e.g. Groq Free Tier)"]
    P2 -->|"HTTP 429"| P3["Local Ollama<br/>(127.0.0.1:11434/v1)"]
```

---

## Quick Start

Run in 3 lines:

```bash
git clone https://github.com/<your-handle>/free-llm-guard.git && cd free-llm-guard
cp config.example.yaml config.yaml
uv venv && uv pip install -e . && .venv/bin/free-llm-guard --config config.yaml
```

Export only the official API keys you actually use (never hardcode keys into `config.yaml`):

```bash
export GROQ_API_KEY="your-official-groq-api-key"
export GEMINI_API_KEY="your-official-gemini-api-key"
```

Send a standard OpenAI Chat Completions request to `http://127.0.0.1:8787/v1`:

```bash
curl http://127.0.0.1:8787/v1/chat/completions \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer local-guard" \
  -d '{"model":"free-default","messages":[{"role":"user","content":"Reply with OK"}]}'
```

Inspect live counters at any time:

```bash
curl http://127.0.0.1:8787/guard/stats
```

### Sample Terminal Output (Sanitized)

**1. Live Groq Free-Tier Verification (`openai/gpt-oss-20b`, non-streaming + SSE streaming + local blocking):**

```text
=== free-llm-guard listening on http://127.0.0.1:8787/v1 ===
Whitelisted models: free-default, openai/gpt-oss-20b, qwen/qwen3.8-27b
Circuit breakers: max_tokens/req=512, req/hr=2, req/day=20, tokens/day=50000
Cross-platform fallback chain: groq_free(openai/gpt-oss-20b)

[free-llm-guard | BLOCKED] BLOCKED non-whitelisted/paid model 'gpt-4o'.        -> HTTP 403
[free-llm-guard | ALLOWED] openai/gpt-oss-20b -> groq_free, tokens=120         -> HTTP 200 (46 ms)
[free-llm-guard | ALLOWED (STREAM)] free-default -> groq_free                  -> HTTP 200 SSE (125 chunks + [DONE])
[free-llm-guard | CIRCUIT BREAKER] Hourly limit tripped: 2/2 req in last 60m   -> HTTP 429
```

**2. Self-Contained 20-Second Mock Demo (No API Keys Needed):**

```bash
./demo.sh
```

```text
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
  free-llm-guard | Local Free-Tier Firewall [Local Mock Demo]
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

[1/4] Paid Model Request -> claude-opus-4
  [BLOCKED 403] Non-whitelisted/paid model rejected locally
  Reason: model_not_whitelisted -> $0 sent upstream

[2/4] Primary Official Free Tier Hits 429 -> Cross-Platform Fallback
  [429 -> FALLBACK #1] google_ai_studio busy -> switched to groq_free
  [200 OK] model=openai/gpt-oss-20b  tokens=62

[3/4] All Cloud Free Tiers Return 429 -> Local Ollama Fallback
  [429 -> FALLBACK #2] cloud busy -> local ollama_local
  [200 OK] model=qwen2.5-coder:7b  cloud_spend=$0

[4/4] Runaway Agent Loop -> Local Hourly Hard Cap (2 req/hr)
  [CIRCUIT BREAKER 429] Hourly request circuit breaker tripped: 2/2 requests in the last 60m.

[GUARD STATS] allowed=2/2hr  tokens=128  blocked=2  fallbacks=3
```

---

## Client Protocol Compatibility

| Client / SDK | Wire Protocol | Integration Mode | Configuration Hint |
|---|---|---|---|
| **OpenClaw** | OpenAI Chat Completions (`/v1/chat/completions`) | **Native Direct** | Set `baseUrl: "http://127.0.0.1:8787/v1"` and `api: "openai-completions"` |
| **OpenAI Python / Node SDK, curl, Aider** | OpenAI Chat Completions (`/v1/chat/completions`) | **Native Direct** | Point `OPENAI_BASE_URL=http://127.0.0.1:8787/v1` |
| **Codex CLI** | OpenAI Responses API (`/v1/responses`) | **Via Local Protocol Bridge** | Run a local Responses-to-Chat bridge (e.g., LiteLLM) forwarding to `http://127.0.0.1:8787/v1` |
| **Claude Code** | Anthropic Messages API (`/v1/messages`) | **Via Local Protocol Bridge** | Run a local Anthropic-to-OpenAI bridge (e.g., LiteLLM / `claude-code-router`) pointing to `http://127.0.0.1:8787/v1`, then set `ANTHROPIC_BASE_URL` |

---

## Recommended Official Free-Tier LLM APIs (No Credit Card, 2026)

If you use `free-llm-guard` for local development, learning, or agent prototyping, here are legitimate official free tiers with OpenAI-compatible endpoints (always verify live model IDs and quotas in each provider's console):

| Provider | OpenAI-Compatible Base URL | Free Tier Highlights | Boundaries & Notes |
|---|---|---|---|
| **Groq** | `https://api.groq.com/openai/v1` | Fast inference; org-level RPM / RPD / TPM / TPD caps (live-verified `openai/gpt-oss-20b`: 100 RPD / 8,000 TPM) | Active free text models include `openai/gpt-oss-120b`, `openai/gpt-oss-20b`, `qwen/qwen3.8-27b`; great primary upstream for testing 429 fallback |
| **Google AI Studio** | `https://generativelanguage.googleapis.com/v1beta/openai/` | Project-level daily free quota (resets midnight PT) | Do not attach Cloud Billing to the same project (attaching billing switches to paid tier); free tier prompts may be used to improve models |
| **OpenRouter (`:free`)** | `https://openrouter.ai/api/v1` | 20 RPM / 50 RPD default (1,000 RPD after $10 lifetime credit purchase); resets 00:00 UTC | Failed requests also count toward daily cap; check per-model data retention policies |
| **NVIDIA NIM** | `https://integrate.api.nvidia.com/v1` | Free developer prototyping quota across open models | Strictly for development, testing, and research (not production) |
| **Cloudflare Workers AI** | `https://api.cloudflare.com/client/v4/accounts/<ACCOUNT_ID>/ai/v1` | 10,000 Neurons/day across models (resets 00:00 UTC) | Hard stop at daily limit; no silent overage billing |
| **SambaNova Cloud** | `https://api.sambanova.ai/v1` | 20 RPM / 20 RPD / 200,000 TPD per free model | Unlinked payment method only; evaluation/preview models |
| **Cohere (Trial)** | `https://api.cohere.ai/compatibility/v1` | 20 RPM / 1,000 calls/month shared across endpoints | Non-commercial evaluation only; trial data may be used for research |
| **Ollama (Local)** | `http://127.0.0.1:11434/v1` | Unlimited local inference, zero cloud cost, zero data leaves device | Recommended final fallback in `fallback_chain` and mandatory path for private code |

---

## Compliance & Security Boundaries

- **No Same-Platform Multi-Account / Multi-Key Rotation**: `src/free_llm_guard/config.py` enforces startup validation and **refuses to start** if duplicate `provider` names or identical `base_url` endpoints appear in `fallback_chain`. Only cross-platform official free tiers and local Ollama fallback are permitted.
- **Zero-Key-Leak Design**: Secrets are loaded exclusively from environment variables referenced by `api_key_env`. Keep `config.yaml` and `.env` out of version control (both are ignored in `.gitignore`).
- **Private Code Isolation**: Never send proprietary company source code, `.env` secrets, or PII to cloud free tiers that log or train on prompts; route private workloads to local Ollama or paid Zero Data Retention (ZDR) endpoints.

---

## Running Tests

```bash
uv pip install -e ".[dev]"
.venv/bin/pytest -v
```

---

## 中文简介

`free-llm-guard` 是一个面向独立开发者与学生党的本地 OpenAI 兼容代理，核心代理逻辑（`server.py`）约 260 行，专门防止编程 Agent 跑长任务时“默认切付费模型”和“死循环烧穿额度”：

1. **免费模型白名单锁死**：在 `config.yaml` 中写死允许的免费文本模型（并可选拦截图片/音频多模态载荷），命中付费或非白名单模型时本地直接 `HTTP 403` 拦截。
2. **本地预算与频率硬熔断**：支持单次 `max_tokens`、每小时请求数、单日请求数与单日 Token 硬上限，超限自动返回 `400/429` 刹车。
3. **跨平台官方免费层 / 本地 Ollama 合法回退**：原生暴露 `http://127.0.0.1:8787/v1`（`/v1/chat/completions`），可直接接入 OpenClaw 及各类 OpenAI 兼容客户端（Codex CLI 走 `/v1/responses`、Claude Code 走 `/v1/messages` 需配合本地协议桥）。单家官方免费源返 `429` 时自动切换到另一家官方免费源或本机 Ollama。
4. **代码级合规护栏**：启动配置校验硬性拒绝重复 `provider` 或同一 `base_url`，严禁同平台多账号/多 Key 轮换，API Key 仅保留在本地环境变量中。

---

## License

MIT License — see [LICENSE](LICENSE).
