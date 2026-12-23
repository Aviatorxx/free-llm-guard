#!/usr/bin/env bash
# 20-second mobile-friendly colored terminal showcase for free-llm-guard.
# [Local Mock Demo]: spins up local mock upstreams (no live API keys required).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

if [[ -x ".venv/bin/python" ]]; then
  PY=".venv/bin/python"
else
  PY="${PYTHON_BIN:-python3}"
fi

RED='\033[1;31m'
GREEN='\033[1;32m'
YELLOW='\033[1;33m'
CYAN='\033[1;36m'
BOLD='\033[1m'
DIM='\033[2m'
RESET='\033[0m'

PAUSE="${DEMO_PAUSE:-1.8}"
TMP_CFG="$(mktemp /tmp/free-llm-guard-demo.XXXXXX.yaml)"
PIDS=()

cleanup() {
  for pid in "${PIDS[@]:-}"; do
    kill "$pid" 2>/dev/null || true
    wait "$pid" 2>/dev/null || true
  done
  rm -f "$TMP_CFG"
}
trap cleanup EXIT

cat > "$TMP_CFG" <<'YAML'
server:
  host: "127.0.0.1"
  port: 8787
  request_timeout_seconds: 10
guard:
  allowed_models:
    - "free-default"
    - "gemini-2.5-flash"
    - "openai/gpt-oss-20b"
    - "qwen2.5-coder:7b"
  block_multimodal_inputs: true
  max_tokens_per_request: 512
  default_max_tokens: 256
  max_requests_per_hour: 2
  max_requests_per_day: 20
  max_tokens_per_day: 5000
  fallback_status_codes: [429, 502, 503, 504]
fallback_chain:
  - provider: "google_ai_studio"
    base_url: "http://127.0.0.1:19001/v1"
    api_key_env: "DEMO_GEMINI_KEY"
    model: "gemini-2.5-flash"
    require_api_key: true
  - provider: "groq_free"
    base_url: "http://127.0.0.1:19002/v1"
    api_key_env: "DEMO_GROQ_KEY"
    model: "openai/gpt-oss-20b"
    require_api_key: true
  - provider: "ollama_local"
    base_url: "http://127.0.0.1:19003/v1"
    api_key_env: ""
    model: "qwen2.5-coder:7b"
    require_api_key: false
YAML

export DEMO_GEMINI_KEY="demo-local-only"
export DEMO_GROQ_KEY="demo-local-only"
export PYTHONPATH="$SCRIPT_DIR/src${PYTHONPATH:+:$PYTHONPATH}"

"$PY" "$SCRIPT_DIR/scripts/demo_upstreams.py" >/dev/null 2>&1 &
PIDS+=($!)
"$PY" -m free_llm_guard --config "$TMP_CFG" --port 8787 >/dev/null 2>&1 &
PIDS+=($!)

for _ in $(seq 1 40); do
  if curl -fsS http://127.0.0.1:8787/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.1
done

clear 2>/dev/null || true
echo -e "${CYAN}${BOLD}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${RESET}"
echo -e "${CYAN}${BOLD}  free-llm-guard | Local Free-Tier Firewall [Local Mock Demo] ${RESET}"
echo -e "${CYAN}${BOLD}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${RESET}"

echo -e "\n${BOLD}[1/4] Paid Model Request -> claude-opus-4${RESET}"
"$PY" - <<'PY'
import json, urllib.error, urllib.request
req = urllib.request.Request(
    "http://127.0.0.1:8787/v1/chat/completions",
    data=json.dumps({"model": "claude-opus-4", "messages": [{"role": "user", "content": "refactor"}]}).encode(),
    headers={"Content-Type": "application/json"},
)
try:
    urllib.request.urlopen(req)
except urllib.error.HTTPError as e:
    err = json.loads(e.read().decode())["error"]
    print(f"\033[1;31m  [BLOCKED {e.code}] Non-whitelisted/paid model rejected locally\033[0m")
    print(f"\033[2m  Reason: {err['code']} -> $0 sent upstream\033[0m")
PY
sleep "$PAUSE"

echo -e "\n${BOLD}[2/4] Primary Official Free Tier Hits 429 -> Cross-Platform Fallback${RESET}"
"$PY" - <<'PY'
import json, urllib.request
req = urllib.request.Request(
    "http://127.0.0.1:8787/v1/chat/completions",
    data=json.dumps({"model": "free-default", "messages": [{"role": "user", "content": "git rebase"}]}).encode(),
    headers={"Content-Type": "application/json"},
)
with urllib.request.urlopen(req) as r:
    body = json.loads(r.read().decode())
    prov = r.headers.get("X-Free-LLM-Guard-Provider")
    hops = r.headers.get("X-Free-LLM-Guard-Fallback-Count")
    toks = body["usage"]["total_tokens"]
    print(f"\033[1;33m  [429 -> FALLBACK #{hops}] google_ai_studio busy -> switched to {prov}\033[0m")
    print(f"\033[1;32m  [200 OK] model={body['model']}  tokens={toks}\033[0m")
PY
sleep "$PAUSE"

echo -e "\n${BOLD}[3/4] All Cloud Free Tiers Return 429 -> Local Ollama Fallback${RESET}"
"$PY" - <<'PY'
import json, urllib.request
req = urllib.request.Request(
    "http://127.0.0.1:8787/v1/chat/completions",
    data=json.dumps({"model": "free-default", "messages": [{"role": "user", "content": "pytest"}]}).encode(),
    headers={"Content-Type": "application/json"},
)
with urllib.request.urlopen(req) as r:
    body = json.loads(r.read().decode())
    prov = r.headers.get("X-Free-LLM-Guard-Provider")
    hops = r.headers.get("X-Free-LLM-Guard-Fallback-Count")
    print(f"\033[1;33m  [429 -> FALLBACK #{hops}] cloud busy -> local {prov}\033[0m")
    print(f"\033[1;32m  [200 OK] model={body['model']}  cloud_spend=$0\033[0m")
PY
sleep "$PAUSE"

echo -e "\n${BOLD}[4/4] Runaway Agent Loop -> Local Hourly Hard Cap (2 req/hr)${RESET}"
"$PY" - <<'PY'
import json, urllib.error, urllib.request
req = urllib.request.Request(
    "http://127.0.0.1:8787/v1/chat/completions",
    data=json.dumps({"model": "free-default", "messages": [{"role": "user", "content": "retry loop"}]}).encode(),
    headers={"Content-Type": "application/json"},
)
try:
    urllib.request.urlopen(req)
except urllib.error.HTTPError as e:
    err = json.loads(e.read().decode())["error"]
    print(f"\033[1;31m  [CIRCUIT BREAKER {e.code}] {err['message']}\033[0m")
PY
sleep "$PAUSE"

"$PY" - <<'PY'
import json, urllib.request
with urllib.request.urlopen("http://127.0.0.1:8787/guard/stats") as r:
    s = json.loads(r.read().decode())
print(
    f"\n\033[1;36m[GUARD STATS]\033[0m "
    f"allowed={s['daily_requests']}/{s['max_requests_per_hour']}hr  "
    f"tokens={s['daily_tokens']}  blocked={s['blocked_requests']}  fallbacks={s['fallback_events']}"
)
PY
echo -e "${DIM}Keys stay local | Zero paid drift | Zero same-platform multi-key rotation${RESET}"
