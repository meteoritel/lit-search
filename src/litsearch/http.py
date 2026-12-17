"""Http domain module."""

from __future__ import annotations

import json
import math
import re
import time
import urllib.request
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from threading import Event
from typing import Any, Callable

from .models import (
    POLITE_DELAY,
    RETRY_STATUS,
    TRANSPORT_ERRORS,
    USER_AGENT,
    NetworkError,
    SearchCancelled,
)


def check_cancelled(event: Event | None) -> None:
    if event is not None and event.is_set():
        raise SearchCancelled("检索已取消")


def _wait(seconds: float, sleep: Callable[[float], None], event: Event | None) -> None:
    if event is not None and sleep is time.sleep:
        event.wait(seconds)
    else:
        sleep(seconds)
    check_cancelled(event)


@dataclass
class Http:
    """urllib 薄封装。opener 可注入，便于测试完全离线。"""

    user_agent: str = USER_AGENT
    timeout: float = 30.0
    opener: Callable[..., Any] = urllib.request.urlopen
    polite: float = POLITE_DELAY
    sleep: Callable[[float], None] = time.sleep
    cancel_event: Event | None = None
    _has_requested: bool = field(default=False, init=False, repr=False)

    def get_bytes(self, url: str) -> bytes:
        check_cancelled(self.cancel_event)
        if self._has_requested and self.polite > 0:
            _wait(self.polite, self.sleep, self.cancel_event)
        self._has_requested = True
        req = urllib.request.Request(
            url,
            headers={"User-Agent": self.user_agent, "Accept": "application/json"},
        )
        with self.opener(req, timeout=self.timeout) as resp:
            body = resp.read()
        check_cancelled(self.cancel_event)
        return body


@dataclass
class RetryPolicy:
    attempts: int = 4
    base: float = 1.0
    cap: float = 30.0
    sleep: Callable[[float], None] = time.sleep
    now: Callable[[], float] = time.time

    def wait(self, attempt: int, retry_after: float, cancel_event: Event | None = None) -> None:
        _wait(max(self.delay(attempt), retry_after), self.sleep, cancel_event)

    def delay(self, attempt: int) -> float:
        return min(self.cap, self.base * (2**attempt))

    def retry_after(self, value: str | None) -> float:
        if not value:
            return 0.0
        try:
            seconds = float(value)
            return max(0.0, seconds) if math.isfinite(seconds) else 0.0
        except ValueError:
            try:
                return max(0.0, parsedate_to_datetime(value).timestamp() - self.now())
            except (TypeError, ValueError, OverflowError):
                return 0.0


def _redact_credentials(message: str) -> str:
    return re.sub(
        r"(?i)(api[_-]?key|access_token|token|mailto)(=|%3[dD])[^&\s'\"]+", r"\1\2[redacted]", message
    )


def request_with_backoff(http: Http, url: str, policy: RetryPolicy) -> bytes:
    """对 429/5xx 做指数退避重试；4xx（除 429）直接失败。"""
    last: Exception | None = None
    for attempt in range(max(1, policy.attempts)):
        retry_after = 0.0
        try:
            return http.get_bytes(url)
        except urllib.error.HTTPError as exc:
            if exc.code not in RETRY_STATUS:
                hint = ""
                if exc.code in (401, 403):
                    hint = "（请检查 API key 是否有效）"
                raise NetworkError(
                    f"HTTP {exc.code}: {_redact_credentials(str(exc.reason))}{hint}"
                ) from exc
            last = exc
            retry_after = policy.retry_after(exc.headers.get("Retry-After") if exc.headers else None)
        except TRANSPORT_ERRORS as exc:
            last = exc
        check_cancelled(http.cancel_event)
        if attempt + 1 < max(1, policy.attempts):
            policy.wait(attempt, retry_after, http.cancel_event)
    hint = ""
    if isinstance(last, urllib.error.HTTPError) and last.code == 429:
        hint = "；429 通常是超出每日预算或访问过频，请检查 API key 是否有效"
    raise NetworkError(
        f"请求失败（已尝试 {max(1, policy.attempts)} 次）：{_redact_credentials(str(last))}{hint}"
    )


def _reject_json_constant(token: str) -> None:
    raise ValueError(f"非法 JSON 数值：{token}")


_SURROGATE = re.compile(r"[\ud800-\udfff]")


def _validate_json_unicode(value: Any) -> None:
    if isinstance(value, str):
        if not value.isascii() and _SURROGATE.search(value):
            raise ValueError("JSON 字符串含未配对的 Unicode 代理码点")
    elif isinstance(value, dict):
        for key, item in value.items():
            _validate_json_unicode(key)
            _validate_json_unicode(item)
    elif isinstance(value, list):
        for item in value:
            _validate_json_unicode(item)


def decode_json(payload: bytes, source: str) -> dict:
    """外部响应必须是 UTF-8 编码的 JSON object。"""
    try:
        decoded = json.loads(payload.decode("utf-8"), parse_constant=_reject_json_constant)
        if not isinstance(decoded, dict):
            raise NetworkError(f"{source}: 响应根节点必须是 JSON object")
        _validate_json_unicode(decoded)
        return decoded
    except (ValueError, RecursionError) as exc:
        raise NetworkError(f"{source}: 远端返回的不是合法 JSON（{exc}）") from exc
