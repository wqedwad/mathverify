"""Common LLM client contract. Two model *families* are used (handoff §3 rule 3): the solver
and every verifier-side judgement of that solver's work must come from different families."""
from __future__ import annotations

import contextlib
import json
import re
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Protocol

__all__ = ["LLMResponse", "LLMClient", "LLMError", "LLMFatalError", "LLMCreditError", "LLMAuthError",
           "extract_json", "PRICING", "cost_usd", "SpendLedger", "LEDGER", "cacheable", "canonical_model",
           "same_model", "MEASUREMENT_MODELS", "LedgerScope", "uncacheable_reason"]


class LLMError(RuntimeError):
    """A call failed for a reason that is still a *measurement*: the item is recorded as
    unavailable and the sweep continues. Every layer catches this and degrades gracefully."""


class LLMFatalError(RuntimeError):
    """A failure that is NOT a measurement (DECISIONS §23): the run must stop.

    Deliberately **not** a subclass of `LLMError`. Every layer wraps its single call in
    `except LLMError` and turns the failure into a recorded, unavailable item; if these were
    LLMErrors, an empty balance would be silently recorded 218 times instead of stopping the
    sweep once. Measured: the F3 run of 18 Sep 2026 burned 151 items this way, because the
    swallowed message was then truncated below the word the harness was grepping for.
    Whoever genuinely wants to continue must catch this class by name."""


class LLMCreditError(LLMFatalError):
    """The account cannot pay for the call (empty balance / quota). Retrying is pointless:
    the harness aborts the run instead of burning the remaining items."""


class LLMAuthError(LLMFatalError):
    """Bad or missing credentials."""


@dataclass
class LLMResponse:
    text: str
    parsed: Any | None
    provider: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    latency_ms: float = 0.0
    cached: bool = False
    stop_reason: str | None = None
    request_id: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.stop_reason not in ("refusal", "error", "max_tokens") and bool(self.text or self.parsed is not None)


class LLMClient(Protocol):
    provider: str
    family: str
    model: str

    def complete(self, system: str, user: str, *, schema: dict | None = None, effort: str = "xhigh",
                 max_tokens: int = 16000, tag: str = "") -> LLMResponse: ...


# USD per million tokens (input, output). Anthropic first-party list rates (claude-api reference,
# cached 2026-11-03). Meta Model API rates from dev.meta.ai at the time of writing. A model missing
# here is charged at the highest rates in the table (see `cost_usd`), never at 0.
PRICING: dict[str, tuple[float, float]] = {
    # Anthropic list prices, USD per million input / output tokens (claude-api reference, cached 2026-11-03)
    "claude-fable-5-2": (8.0, 40.0),
    "claude-fable-5-1": (10.0, 50.0),
    "claude-fable-5": (10.0, 50.0),
    "claude-opus-5-5": (4.0, 20.0),
    "claude-opus-5": (5.0, 25.0),
    "claude-opus-4-8": (5.0, 25.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-sonnet-5": (2.0, 10.0),
    "claude-haiku-4-5": (1.0, 5.0),
    # Meta Model API standard tier (dev.meta.ai/docs/pricing-rate-limits, fetched 2026-09-18)
    "muse-spark-1.3": (1.25, 4.25),
    "muse-spark-1.2": (1.25, 4.25),
    "muse-spark-1.1": (1.25, 4.25),
    "muse-spark-1.3-contributor": (0.10, 0.20),
    "muse-spark-1.2-contributor": (0.10, 0.20),
}

# The models a paid measurement may name (DECISIONS §95, design D9): one list, read by every harness that spends
# (`harness/preflight.py`). Haiku models are not used in this project's measurements; a model outside this list
# stops the run before its first call.
MEASUREMENT_MODELS = frozenset({"claude-fable-5-2", "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5",
                                "muse-spark-1.3"})
assert not any("haiku" in m for m in MEASUREMENT_MODELS)
assert MEASUREMENT_MODELS <= set(PRICING)


_DATED = re.compile(r"^(?P<base>.+)-20\d{6}$")


def canonical_model(model: str) -> str:
    """The model's id as `PRICING` names it: a dated snapshot id the API may report for an alias
    ('claude-opus-5-5-20260401' for 'claude-opus-5-5') maps to its alias when the alias is priced.
    Without this a dated id would be charged at the highest rate and never cached (architecture
    confirmation of 10 Dec 2026)."""
    if model in PRICING:
        return model
    m = _DATED.match(model or "")
    return m.group("base") if m and m.group("base") in PRICING else model


def same_model(served: str, requested: str) -> bool:
    """Did the provider serve the model that was requested (a dated id of the same alias counts)?"""
    return canonical_model(served) == canonical_model(requested)


def cost_usd(model: str, input_tokens: int, output_tokens: int) -> float:
    """Cost of one call in USD.

    A model missing from `PRICING` is charged at the highest input and output rates in the table,
    so a spending cap (`--max-cost`) stops early rather than never (fail-closed). Until 2026-12-10
    an unknown model cost 0 and silently switched the cap off (DECISIONS §95)."""
    pin, pout = PRICING.get(canonical_model(model)) or (max(v[0] for v in PRICING.values()),
                                       max(v[1] for v in PRICING.values()))
    return (input_tokens * pin + output_tokens * pout) / 1_000_000


_FENCE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)


def extract_json(text: str) -> Any:
    """Parse JSON from a model reply: raw JSON, fenced JSON, or the outermost {...} block."""
    if text is None:
        raise LLMError("empty reply")
    t = text.strip()
    try:
        return json.loads(t)
    except json.JSONDecodeError:
        pass
    m = _FENCE.search(t)
    if m:
        return json.loads(m.group(1))
    start, end = t.find("{"), t.rfind("}")
    if start != -1 and end > start:
        return json.loads(t[start:end + 1])
    raise LLMError(f"no JSON object in reply: {t[:200]!r}")


def now_ms() -> float:
    return time.perf_counter() * 1000


class SpendLedger:
    """Process-wide record of what the LLM clients actually spent (DECISIONS §95, panel F5/F11).

    Every client adds the cost of a FRESH (billed) response here and the would-be cost of a
    response replayed from `llm_cache/` separately. A harness spending cap reads `fresh_usd()`,
    so it counts every billed call, including path-b calls, retries and calls of an item that
    later raised; before this ledger the cap only saw costs that reached an item's record.
    Thread-safe: `run_f3` runs items in a thread pool."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._fresh = 0.0
        self._replayed = 0.0
        self._served: Counter[str] = Counter()
        self._mismatch = 0
        self._local = threading.local()

    def add(self, resp: "LLMResponse", requested_model: str | None = None) -> None:
        with self._lock:
            if resp.cached:
                self._replayed += resp.cost_usd
            else:
                self._fresh += resp.cost_usd
                self._served[resp.model] += 1
                if requested_model is not None and not same_model(resp.model, requested_model):
                    self._mismatch += 1
        for s in getattr(self._local, "scopes", ()):     # this thread's open scopes (`scope`)
            s.add(resp)

    @contextlib.contextmanager
    def scope(self):
        """Count what the calls made by THIS thread spend while the block runs (`LedgerScope`), next to the
        process-wide totals. A harness that runs items in a thread pool reads one item's fresh cost from it: the
        totals alone cannot attribute a cost to an item once workers overlap (P1, DECISIONS §102). Scopes nest; a
        call made on another thread is not counted."""
        s = LedgerScope()
        stack = getattr(self._local, "scopes", None)
        if stack is None:
            stack = self._local.scopes = []
        stack.append(s)
        try:
            yield s
        finally:
            stack.remove(s)

    def fresh_usd(self) -> float:
        with self._lock:
            return self._fresh

    def replayed_usd(self) -> float:
        with self._lock:
            return self._replayed

    def served_models(self) -> dict[str, int]:
        """Histogram of the models that served fresh calls (the API's `model` field)."""
        with self._lock:
            return dict(self._served)

    def served_mismatches(self) -> int:
        with self._lock:
            return self._mismatch

    def reset(self) -> None:
        with self._lock:
            self._fresh = self._replayed = 0.0
            self._served.clear()
            self._mismatch = 0


class LedgerScope:
    """Fresh and replayed spend of the calls one thread made inside `SpendLedger.scope`."""

    def __init__(self) -> None:
        self.fresh_usd = 0.0
        self.replayed_usd = 0.0
        self.fresh_calls = 0
        self.replayed_calls = 0

    def add(self, resp: "LLMResponse") -> None:
        if resp.cached:
            self.replayed_usd += resp.cost_usd
            self.replayed_calls += 1
        else:
            self.fresh_usd += resp.cost_usd
            self.fresh_calls += 1


LEDGER = SpendLedger()

# A response with one of these stop reasons is not a complete answer: replaying it from the cache
# would freeze a truncation or a refusal into every later run (two `max_tokens` records of the
# Meta solver sat in llm_cache/ on 10 Dec 2026).
_UNCACHEABLE_STOPS = frozenset(("refusal", "max_tokens", "error"))


def cacheable(resp: "LLMResponse", requested_model: str) -> bool:
    """May this fresh response be written to the cache? No when it was refused, cut off, or served
    by another model than the one requested (e.g. a server-side refusal fallback): the cache key
    names the requested model, so a later run would silently replay another model's answer."""
    return resp.stop_reason not in _UNCACHEABLE_STOPS and same_model(resp.model, requested_model)


def uncacheable_reason(resp: "LLMResponse", requested_model: str) -> str | None:
    """Why `cacheable` refuses a fresh response (its stop reason, or `served_model_mismatch`); None when it may be
    cached. A refused response is kept as a terminal record (llm/cache.py), which only a replay reads."""
    if resp.stop_reason in _UNCACHEABLE_STOPS:
        return str(resp.stop_reason)
    if not same_model(resp.model, requested_model):
        return "served_model_mismatch"
    return None
