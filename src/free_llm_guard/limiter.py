"""Local hard circuit breaker for hourly/daily request and token budgets."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import threading
import time
from typing import Callable

from .config import GuardPolicy


@dataclass(frozen=True)
class LimitDecision:
    allowed: bool
    reason: str = ""
    code: str = ""


class BudgetCircuitBreaker:
    """Thread-safe local budget and rate-limit circuit breaker."""

    def __init__(
        self,
        policy: GuardPolicy,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.policy = policy
        self._clock = clock or time.time
        self._lock = threading.Lock()
        self._hourly_timestamps: deque[float] = deque()
        self._day_key: str = self._current_day()
        self._daily_requests: int = 0
        self._daily_tokens: int = 0
        self._blocked_count: int = 0
        self._fallback_count: int = 0
        self._load_state()

    def _current_day(self) -> str:
        return datetime.fromtimestamp(self._clock(), tz=timezone.utc).strftime("%Y-%m-%d")

    def _rollover_if_needed(self, now: float) -> None:
        today = datetime.fromtimestamp(now, tz=timezone.utc).strftime("%Y-%m-%d")
        if today != self._day_key:
            self._day_key = today
            self._daily_requests = 0
            self._daily_tokens = 0
        cutoff = now - 3600.0
        while self._hourly_timestamps and self._hourly_timestamps[0] <= cutoff:
            self._hourly_timestamps.popleft()

    def _load_state(self) -> None:
        if not self.policy.state_file:
            return
        path = Path(self.policy.state_file)
        if not path.is_file():
            return
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        if saved.get("day_key") == self._day_key:
            self._daily_requests = int(saved.get("daily_requests", 0))
            self._daily_tokens = int(saved.get("daily_tokens", 0))
            now = self._clock()
            cutoff = now - 3600.0
            for ts in saved.get("hourly_timestamps", []):
                if float(ts) > cutoff:
                    self._hourly_timestamps.append(float(ts))

    def _persist_state(self) -> None:
        if not self.policy.state_file:
            return
        path = Path(self.policy.state_file)
        payload = {
            "day_key": self._day_key,
            "daily_requests": self._daily_requests,
            "daily_tokens": self._daily_tokens,
            "hourly_timestamps": list(self._hourly_timestamps),
        }
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(payload), encoding="utf-8")
        except OSError:
            pass

    def check_and_reserve(self, requested_max_tokens: int) -> LimitDecision:
        with self._lock:
            now = self._clock()
            self._rollover_if_needed(now)

            if requested_max_tokens > self.policy.max_tokens_per_request:
                self._blocked_count += 1
                return LimitDecision(
                    allowed=False,
                    code="max_tokens_exceeded",
                    reason=(
                        f"Requested max_tokens={requested_max_tokens} exceeds local hard cap "
                        f"({self.policy.max_tokens_per_request})."
                    ),
                )

            if len(self._hourly_timestamps) >= self.policy.max_requests_per_hour:
                self._blocked_count += 1
                return LimitDecision(
                    allowed=False,
                    code="hourly_request_limit",
                    reason=(
                        f"Hourly request circuit breaker tripped: "
                        f"{len(self._hourly_timestamps)}/{self.policy.max_requests_per_hour} requests in the last 60m."
                    ),
                )

            if self._daily_requests >= self.policy.max_requests_per_day:
                self._blocked_count += 1
                return LimitDecision(
                    allowed=False,
                    code="daily_request_limit",
                    reason=(
                        f"Daily request circuit breaker tripped: "
                        f"{self._daily_requests}/{self.policy.max_requests_per_day} requests on {self._day_key}."
                    ),
                )

            if self._daily_tokens >= self.policy.max_tokens_per_day:
                self._blocked_count += 1
                return LimitDecision(
                    allowed=False,
                    code="daily_token_limit",
                    reason=(
                        f"Daily token circuit breaker tripped: "
                        f"{self._daily_tokens}/{self.policy.max_tokens_per_day} tokens on {self._day_key}."
                    ),
                )

            self._hourly_timestamps.append(now)
            self._daily_requests += 1
            self._persist_state()
            return LimitDecision(allowed=True)

    def record_tokens(self, total_tokens: int) -> None:
        if total_tokens <= 0:
            return
        with self._lock:
            self._rollover_if_needed(self._clock())
            self._daily_tokens += int(total_tokens)
            self._persist_state()

    def record_block(self) -> None:
        with self._lock:
            self._blocked_count += 1

    def record_fallback(self) -> None:
        with self._lock:
            self._fallback_count += 1

    def snapshot(self) -> dict[str, int | str]:
        with self._lock:
            self._rollover_if_needed(self._clock())
            return {
                "day_utc": self._day_key,
                "hourly_requests": len(self._hourly_timestamps),
                "max_requests_per_hour": self.policy.max_requests_per_hour,
                "daily_requests": self._daily_requests,
                "max_requests_per_day": self.policy.max_requests_per_day,
                "daily_tokens": self._daily_tokens,
                "max_tokens_per_day": self.policy.max_tokens_per_day,
                "max_tokens_per_request": self.policy.max_tokens_per_request,
                "blocked_requests": self._blocked_count,
                "fallback_events": self._fallback_count,
            }
