"""
test_retry.py - Offline unit tests for call_gemini_with_retry in brain.py.

Never calls the Gemini API and monkeypatches time.sleep so all tests run instantly.
"""

from __future__ import annotations

import sys
import time
from typing import Any, List

from google.genai import types

import brain


class _FakeModels:
    def __init__(self, outcomes: List[Any]) -> None:
        self._outcomes = list(outcomes)
        self.calls = 0

    def generate_content(self, **_kwargs: Any) -> Any:
        self.calls += 1
        item = self._outcomes.pop(0) if len(self._outcomes) > 1 else self._outcomes[0]
        if isinstance(item, BaseException):
            raise item
        return item


class _FakeClient:
    def __init__(self, outcomes: List[Any]) -> None:
        self.models = _FakeModels(outcomes)


def main() -> int:
    orig_sleep = time.sleep
    sleeps: List[float] = []
    time.sleep = lambda sec: sleeps.append(float(sec))

    dummy_contents = [types.Content(role="user", parts=[types.Part.from_text(text="hi")])]
    dummy_config = types.GenerateContentConfig(temperature=0.0)
    failures = 0

    def check(name: str, ok: bool, detail: str = "") -> None:
        nonlocal failures
        if not ok:
            failures += 1
        suffix = f" ({detail})" if detail else ""
        print(f"[{'PASS' if ok else 'FAIL'}] {name}{suffix}")

    try:
        # 1. ConnectionResetError twice then success -> succeeds on 3rd call
        sleeps.clear()
        sentinel = object()
        c1 = _FakeClient([ConnectionResetError("reset 1"), ConnectionResetError("reset 2"), sentinel])
        got = brain.call_gemini_with_retry(c1, "gemini-3.1-flash-lite", dummy_contents, dummy_config)
        check(
            "ConnectionResetError x2 then success returns answer on call 3",
            got is sentinel and c1.models.calls == 3 and sleeps == [1.0, 2.0],
            f"calls={c1.models.calls}, sleeps={sleeps}",
        )

        # 2. Always fails with a connection error -> raises original error after 3 retries
        sleeps.clear()
        always_err = ConnectionResetError("persistent reset")
        c2 = _FakeClient([always_err])
        raised_exc = None
        try:
            brain.call_gemini_with_retry(c2, "gemini-3.1-flash-lite", dummy_contents, dummy_config)
        except Exception as exc:
            raised_exc = exc
        check(
            "Always connection error raises after 3 retries (4 calls)",
            raised_exc is always_err and c2.models.calls == 4 and sleeps == [1.0, 2.0, 4.0],
            f"calls={c2.models.calls}, sleeps={sleeps}, exc={type(raised_exc).__name__ if raised_exc else None}",
        )

        # 3. 429 RESOURCE_EXHAUSTED still uses the 60s busy retry path
        sleeps.clear()
        c3 = _FakeClient([RuntimeError("429 RESOURCE_EXHAUSTED")])
        raised_429 = None
        try:
            brain.call_gemini_with_retry(c3, "gemini-3.1-flash-lite", dummy_contents, dummy_config)
        except Exception as exc:
            raised_429 = exc
        check(
            "429 RESOURCE_EXHAUSTED uses 60s busy path",
            raised_429 is not None and c3.models.calls == 5 and sleeps == [60.0, 60.0, 60.0, 60.0],
            f"calls={c3.models.calls}, sleeps={sleeps}",
        )
    finally:
        time.sleep = orig_sleep

    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
