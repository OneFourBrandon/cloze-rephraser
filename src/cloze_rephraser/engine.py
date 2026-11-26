"""Generating rewrites: mask -> model -> validate, on daemon worker threads.

No Anki imports. ``generate`` is the pure unit; ``Engine`` adds threading,
de-duplication and back-off so a broken key or a flaky network costs nothing
and never reaches the review screen.
"""

from __future__ import annotations

import queue
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Hashable

from . import cloze, prompt
from .openrouter import ApiError

# chat(messages, max_tokens) -> model text; raises ApiError
ChatFn = Callable[[list[dict[str, str]], int], str]

FAILED_RETRY_SECONDS = 600.0
# After these errors every call would fail the same way, so stop calling for
# a while. Other failures (one slow or broken response) only block that note.
PAUSE_SECONDS = {
    "auth": 300.0, "credits": 300.0, "model": 300.0, "bad_request": 120.0,
    "rate_limit": 30.0, "offline": 30.0,
}


@dataclass
class Result:
    text: str | None  # rewritten field text, None on failure
    kind: str  # ok | unsupported | invalid | api | error
    reason: str = ""
    attempts: int = 0
    api_kind: str = ""
    math: bool = False  # a calculation given new numbers (cloze answers differ from the note)

    @property
    def ok(self) -> bool:
        return self.text is not None


def generate(
    field_text: str,
    chat: ChatFn,
    *,
    avoid: list[str] | None = None,
    check: ChatFn | None = None,
    math_check: ChatFn | None = None,
    max_attempts: int = 2,
    min_words: int = 3,
    max_chars: int = 3000,
) -> Result:
    try:
        template = cloze.analyze_field(field_text, min_words=min_words, max_chars=max_chars)
    except cloze.Unsupported as e:
        return Result(None, "unsupported", str(e))
    # New numbers are only allowed when there is a checker to verify them.
    allow_math = math_check is not None
    base = prompt.build_messages(
        template.llm_text, [cloze.prompt_plain(a) for a in (avoid or [])], allow_math=allow_math
    )
    messages = base
    budget = prompt.max_tokens_for(template.llm_text)
    reason = ""
    attempts = 0
    for _ in range(max(1, max_attempts)):
        attempts += 1
        try:
            output = chat(messages, budget)
        except ApiError as e:
            return Result(None, "api", e.message, attempts, e.kind)
        is_math, text = prompt.split_flag(output)
        is_math = is_math and allow_math
        try:
            rewritten = cloze.restore(template, text, vary_numbers=is_math)
        except cloze.ValidationError as e:
            reason = str(e)
            messages = prompt.retry_messages(base, output, reason)
            continue
        if any(cloze.same_wording(rewritten, a) for a in (avoid or [])):
            reason = "same as a wording that is already stored"
            messages = prompt.retry_messages(base, output, reason)
            continue
        if is_math:
            # The answers changed, so nothing can be compared with the note.
            # A second call works the new numbers through.
            try:
                reply = math_check(  # type: ignore[misc]
                    prompt.math_check_messages(cloze.prompt_plain(field_text), cloze.prompt_plain(rewritten)),
                    prompt.MATH_CHECK_MAX_TOKENS,
                )
            except ApiError as e:
                return Result(None, "api", e.message, attempts, e.kind)
            objection = prompt.math_check_verdict(reply)
            if objection:
                reason = f"the new numbers do not hold up: {objection}"
                messages = prompt.retry_messages(base, output, reason)
                continue
            return Result(rewritten, "ok", "", attempts, math=True)
        if check is not None:
            # The rules above cannot see grammar or meaning; ask for a second opinion.
            try:
                reply = check(
                    prompt.check_messages(cloze.prompt_plain(field_text), cloze.prompt_plain(rewritten)),
                    prompt.CHECK_MAX_TOKENS,
                )
            except ApiError as e:
                return Result(None, "api", e.message, attempts, e.kind)
            objection = prompt.check_verdict(reply)
            if objection:
                reason = f"it reads wrongly or changes the meaning: {objection}"
                messages = prompt.retry_messages(base, output, reason)
                continue
        return Result(rewritten, "ok", "", attempts)
    return Result(None, "invalid", reason, attempts)


class Engine:
    """Runs ``generate`` jobs in the background.

    ``dispatch(fn)`` must run ``fn`` on the thread that owns the cache (the
    Qt main thread inside Anki).
    """

    def __init__(self, dispatch: Callable[[Callable[[], None]], None], workers: int = 3) -> None:
        self._dispatch = dispatch
        self._queue: "queue.Queue[tuple[Any, ...] | None]" = queue.Queue()
        self._lock = threading.Lock()
        self._inflight: set[Hashable] = set()
        self._failed: dict[Hashable, float] = {}
        self._paused_until = 0.0
        self._closed = False
        self.stats = {"ok": 0, "invalid": 0, "api": 0, "unsupported": 0, "error": 0}
        self.last_error = ""
        self._threads = [
            threading.Thread(target=self._work, daemon=True, name=f"cloze-rephraser-{i}")
            for i in range(workers)
        ]
        for t in self._threads:
            t.start()

    # -- main thread -----------------------------------------------------------
    def can_submit(self, key: Hashable) -> bool:
        now = time.monotonic()
        with self._lock:
            if self._closed or now < self._paused_until or key in self._inflight:
                return False
            return self._failed.get(key, 0.0) <= now

    def submit(
        self,
        key: Hashable,
        field_text: str,
        chat: ChatFn,
        on_done: Callable[[Hashable, Result], None],
        **options: Any,
    ) -> bool:
        if not self.can_submit(key):
            return False
        with self._lock:
            self._inflight.add(key)
        self._queue.put((key, field_text, chat, on_done, options))
        return True

    def pending(self) -> int:
        with self._lock:
            return len(self._inflight)

    def reset(self) -> None:
        """Settings changed: forget failures and pauses."""
        with self._lock:
            self._failed.clear()
            self._paused_until = 0.0
            self.last_error = ""

    def shutdown(self) -> None:
        with self._lock:
            self._closed = True
        for _ in self._threads:
            self._queue.put(None)

    # -- worker threads ----------------------------------------------------------
    def _work(self) -> None:
        while True:
            job = self._queue.get()
            if job is None:
                return
            key, field_text, chat, on_done, options = job
            try:
                result = generate(field_text, chat, **options)
            except Exception as e:  # never let a worker die
                result = Result(None, "error", f"{type(e).__name__}: {e}")
            now = time.monotonic()
            with self._lock:
                self._inflight.discard(key)
                self.stats[result.kind] = self.stats.get(result.kind, 0) + 1
                if not result.ok:
                    self._failed[key] = now + FAILED_RETRY_SECONDS
                    if result.kind != "unsupported":
                        self.last_error = result.reason
                if result.kind == "api":
                    pause = PAUSE_SECONDS.get(result.api_kind, 0.0)
                    self._paused_until = max(self._paused_until, now + pause)
                closed = self._closed
            if closed:
                continue
            try:
                self._dispatch(lambda key=key, result=result: on_done(key, result))
            except Exception:
                pass
