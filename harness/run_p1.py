"""P1: the real-question measurement (DECISIONS §102, §104, docs/GERCEK_SORU_OLCUMU.md).

    python -m harness.p1_items FOLDER --keys KEYS                            # validate the items first (no API)
    python -m harness.run_p1 --items FOLDER --keys KEYS --calibrate 5 --max-cost 4 --budget-total 16 --out OUT \\
                             --tag p1_kalib
    python -m harness.run_p1 --items FOLDER --keys KEYS --calibration OUT/p1_kalib_calibration.json --sample auto \\
                             --workers 1 --max-cost 16 --budget-total 16 --out OUT --tag p1 --resume-cache

Per question (the key letter stays in the harness, D2; it comes from a key file of its own, C5):
  question_tr + options -> extract_ir (the pipeline's extraction: extractor + two-judge round-trip + repairs)
  -> each of the five options verified as an answer-only claim (the option's letter, no steps) against that IR
  -> verdict vector A..E, read against the key only in `harness/p1_metrics.py`.
Optional `--second-extraction`: a second, independent extraction of the same question with another prompt (the other
half of the few-shot exemplars) and, if `--second-family` names one, another model family; both vectors are kept.

Why a harness of its own and not a mode of run_f3: run_f3's unit is (question, one structured solution, cell labels)
on the evaluation set's schema; here the unit is one question, one extraction and five answer-only claims, the items
have no hand IR, no solution and no cell, and the metrics are question-level (C, q, FAR).

Extraction sources (`--extraction`): `live` calls the extractor (the only one that can spend; in the cache mode
`replay` a cache miss marks the item "not run", not failed); `archive` reads the extracted IRs of a finished run_f3
results file (`--archive`; free); `hand` uses the evaluation set's hand-written IR (a baseline of the metrics code and
of the verifier, not a reading measurement).

Spend (review panel of e132f67, C1-C3; DECISIONS §104). A paid run (`live`, cache mode not `replay`) passes the shared
preflight and three guards of its own:
  1. Every LLM call goes through `GuardedClient`, which reserves the call's bound (`call_bound_usd`: input bytes as
     tokens, every input token at the cache-write rate, `max_tokens` of output, at the highest price of the requested
     model and its server-side fallback targets) before the call and refuses it when the run's ledger spend, the
     bounds of the calls in flight and this bound would cross the effective cap. The bound covers two attempts on an
     Anthropic model (a refused attempt and a server-side fallback; the ledger sees only the last). A call charged
     above its bound stops the run. So the ledger never passes the cap while each call stays within its bound, and
     the overrun is at most workers x the largest excess otherwise (`SpendGuard`).
  2. A new item starts only while the spend plus 2 x workers x the most expensive item so far fits under the cap.
  3. A spend file outside the repository (`--spend-ledger`, default next to the cache folder) holds every reservation
     and every charge of every paid run; each run reads it at the start, takes its lock, and its effective cap is
     min(--max-cost, --budget-total - what the file already holds). A crash leaves a reservation open, which counts
     at its bound.
A run that is not a calibration also needs `--calibration`: a valid calibration (every planned item measured, no API
failure, one worker) made on this folder (fingerprint) with this configuration; the projection (cost per item without
cache writes x items x margin + one cache write per worker + the admission reserve) must fit under the effective cap.
`--sample auto` takes the largest stratified sample that fits. Items run in a seeded order stratified by exam year x
exam x figure, so a run cut at the cap is a stratified sample of what it planned; the report lists the strata covered.
API failures, verifier infrastructure failures (sandbox unavailable, CAS timeouts, layer exceptions) and the guard's
refusals are not measurements: such an item leaves every denominator and is listed. Too many API failures stop a run
and mark it invalid.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import re
import statistics
import subprocess
import sys
import threading
import time
import traceback
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from harness import p1_items, p1_metrics, preflight  # noqa: E402
from harness.p1_metrics import LETTERS  # noqa: E402
from mathverify.llm.base import LLMFatalError  # noqa: E402

CALIBRATION_KEYS = ("extraction", "second_extraction", "second_family", "with_figure_description", "family_profile",
                    "models", "folder_fingerprint")
# A calibration measures one sequential worker: with several, the first calls of every worker all pay the prompt
# cache write and the cost per item reads high (C3).
CALIBRATION_WORKERS = 1
# Fewer items than this is not worth a paid run: --sample auto refuses instead.
MIN_AUTO_SAMPLE = 30


# ------------------------------------------------------------------------------------------------ spend guard (C1)
# Anthropic requests carry `fallbacks="default"` (llm/anthropic_client.py): a refused call may be answered by a
# fallback model, and the ledger then charges the served model's price. The permitted fallback targets of the models
# used here (claude-opus-5-5, claude-fable-5-2) are claude-opus-5 and claude-opus-4-8 (claude-api reference, model
# migration guide); a call's bound is priced at the highest of the requested model and these.
SERVER_FALLBACK_TARGETS = ("claude-opus-5", "claude-opus-4-8")
# Tokens the request adds beyond its texts (roles, the thinking and output configuration, the structured-output
# preamble). Measured on the 114 Anthropic records of llm_cache/: input_tokens / UTF-8 bytes of the texts (system,
# user, schema) is at most 0.83 (a 351-token call), and bytes + 1024 is at least twice the input tokens on every one.
INPUT_OVERHEAD_TOKENS = 1024
# What llm/anthropic_client.py charges to the ledger: a cache write at 1.25x the input price (the API's rule for a
# 5-minute write), a cache read at 0.1x (the API bills 0.05x on Opus 5.5 and 0.025x on Fable 5.2: the ledger reads
# high, never low).
CACHE_WRITE_MULT = 1.25
CACHE_READ_MULT = 0.10


class BudgetExhausted(LLMFatalError):
    """The spend guard refused a call: it would have crossed the cap, or the guard has stopped the run. Not an
    `LLMError`, so no layer turns it into an unavailable item and carries on: it reaches the harness, like a billing
    failure, and the item is not a measurement."""


def _prices(model: str) -> tuple[float, float]:
    from mathverify.llm.base import PRICING, canonical_model
    top = (max(v[0] for v in PRICING.values()), max(v[1] for v in PRICING.values()))
    own = PRICING.get(canonical_model(model or ""))
    if own is None:
        return top                       # as `cost_usd` charges an unpriced model: fail closed
    if str(model).startswith("claude-"):
        cands = [own] + [PRICING[m] for m in SERVER_FALLBACK_TARGETS if m in PRICING]
        return max(c[0] for c in cands), max(c[1] for c in cands)
    return own


def input_bytes(system, user, schema) -> int:
    blocks = [system] if isinstance(system, str) else list(system or [])
    n = sum(len(str(b).encode("utf-8")) for b in blocks if b) + len(str(user or "").encode("utf-8"))
    if schema is not None:
        n += len(json.dumps(schema, ensure_ascii=False).encode("utf-8"))
    return n


def attempts_of(model: str) -> int:
    """API attempts one call can bill: an Anthropic request carries server-side fallbacks, so a refusal can be
    followed by one attempt on a fallback model, and both are billed (the refused one at its own price). The ledger
    sees only the last (`usage` covers the final attempt; llm/anthropic_client.py does not read `usage.iterations`)."""
    return 2 if str(model or "").startswith("claude-") else 1


def attempt_bound_usd(model: str, system, user, schema, max_tokens) -> float:
    """The most one API attempt can bill: every input token at the cache-write rate, `max_tokens` of output (thinking
    included; the API never returns more), at the highest price the attempt can be served at. Input tokens are
    bounded by the UTF-8 bytes of the texts plus `INPUT_OVERHEAD_TOKENS`."""
    pin, pout = _prices(model)
    tokens_in = input_bytes(system, user, schema) + INPUT_OVERHEAD_TOKENS
    return (tokens_in * pin * CACHE_WRITE_MULT + int(max_tokens or 0) * pout) / 1_000_000


def call_bound_usd(model: str, system, user, schema, max_tokens) -> float:
    """The most one call can bill, every attempt included."""
    return attempts_of(model) * attempt_bound_usd(model, system, user, schema, max_tokens)


class SpendFile:
    """The spend of every paid run, across runs and processes, in one JSON-lines file outside the repository.

    Lines: {"ev": "start"|"reserve"|"settle"|"end", "run", "call", "usd", ...}. The total is every settled charge
    plus every reservation never settled (a run that crashed mid-call: its call counts at its bound). One paid run
    at a time per file: the run holds `<file>.lock` (created exclusively; a crash leaves it, and the message says how
    to clear it)."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.lock_path = self.path.with_name(self.path.name + ".lock")
        self._mu = threading.Lock()
        self._locked = False

    def acquire(self, tag: str) -> str | None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(str(self.lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            return (f"the spend file {self.path} is locked ({self.lock_path.name} exists): another paid run is using "
                    "it, or one crashed. If no run is going, delete the lock file and start again")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"pid": os.getpid(), "tag": tag, "t": time.strftime("%Y-%m-%dT%H:%M:%S")}))
        self._locked = True
        return None

    def release(self) -> None:
        if self._locked:
            try:
                self.lock_path.unlink()
            except FileNotFoundError:
                pass
            self._locked = False

    def total(self) -> dict[str, Any]:
        settled, reserved, settled_keys, runs = 0.0, {}, set(), set()
        if self.path.exists():
            for n, line in enumerate(self.path.read_text(encoding="utf-8").splitlines(), start=1):
                if not line.strip():
                    continue
                try:
                    ev = json.loads(line)
                    kind, run = ev["ev"], str(ev["run"])
                except (json.JSONDecodeError, KeyError, TypeError) as e:
                    raise ValueError(f"spend file {self.path} line {n} is not readable ({type(e).__name__}): the "
                                     "total spent cannot be known") from e
                runs.add(run)
                if kind == "reserve":
                    reserved[(run, ev["call"])] = float(ev["usd"])
                elif kind == "settle":
                    settled += float(ev["usd"])
                    settled_keys.add((run, ev["call"]))
        open_usd = sum(v for k, v in reserved.items() if k not in settled_keys)
        return {"settled_usd": round(settled, 6), "open_usd": round(open_usd, 6),
                "total_usd": round(settled + open_usd, 6), "runs": len(runs)}

    def append(self, ev: dict[str, Any]) -> None:
        line = json.dumps({"t": round(time.time(), 3), **ev}, ensure_ascii=False)
        with self._mu:
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
                fh.flush()
                os.fsync(fh.fileno())


class SpendGuard:
    """The run's cap, held per call (C1).

    Invariant: spent + reserved <= cap at every moment, where spent is the process ledger's fresh spend since the
    run began and reserved is the sum of the bounds of the calls in flight. A call is let through only if
    spent + reserved + its bound <= cap. When it returns, its bound leaves `reserved` and its charge is already in
    `spent` (the client adds it before returning). So spent stays <= cap as long as every charge is within its bound;
    a charge above its bound is recorded as a violation and stops the run (no later call starts). The overrun is then
    at most the sum, over the calls in flight at that moment (one per worker), of charge - bound."""

    def __init__(self, cap_usd: float, workers: int, spend_file: SpendFile | None = None, run_id: str = "",
                 item_max_prior: float = 0.0, stop_event: threading.Event | None = None):
        from mathverify.llm import base
        self.cap = float(cap_usd)
        self.workers = max(1, int(workers))
        self.file = spend_file
        self.run_id = run_id
        self._mu = threading.Lock()
        self._start = base.LEDGER.fresh_usd()
        self._reserved = 0.0
        self._uncertain = 0.0
        self.uncertain_calls = 0
        self._settled = 0.0
        self._calls = 0
        self.item_max = float(item_max_prior or 0.0)
        self.stop_event = stop_event
        self.stopped: str | None = None
        self.violations: list[dict[str, Any]] = []
        self.refused = 0
        self.max_bound = 0.0
        self.peak_spent = 0.0
        self.cache_read_tokens = 0
        self.cache_write_tokens = 0
        self.write_premium_usd = 0.0

    def spent(self) -> float:
        """The ledger's fresh spend since the run began, plus the bound of every call that failed with nothing on
        the ledger in a way that may still have been billed (`settle_failed`)."""
        from mathverify.llm import base
        return base.LEDGER.fresh_usd() - self._start + self._uncertain

    def _stop(self, why: str) -> None:
        if self.stopped is None:
            self.stopped = why
        if self.stop_event is not None:
            self.stop_event.set()

    def reserve(self, model: str, bound: float, tag: str = "") -> int:
        with self._mu:
            if self.stopped:
                self.refused += 1
                raise BudgetExhausted(f"spend guard: the run is stopped ({self.stopped})")
            s = self.spent()
            if s + self._reserved + bound > self.cap + 1e-12:
                self.refused += 1
                self._stop(f"a call bounded at ${bound:.4f} would cross the cap: spent ${s:.4f} + in flight "
                           f"${self._reserved:.4f} + ${bound:.4f} > ${self.cap:.2f}")
                raise BudgetExhausted("spend guard: " + self.stopped)
            self._reserved += bound
            self._calls += 1
            n = self._calls
            self.max_bound = max(self.max_bound, bound)
        if self.file is not None:
            self.file.append({"ev": "reserve", "run": self.run_id, "call": n, "usd": round(bound, 6),
                              "model": model, "tag": tag})
        return n

    def settle(self, n: int, model: str, bound: float, charged: float, resp=None, hidden: float = 0.0) -> None:
        """A call that returned. `charged` is what it put on the ledger; `hidden` is what the bill may hold beyond
        it (a fallback answered, so a refused first attempt was billed and the ledger did not see it: counted at
        that attempt's bound)."""
        from mathverify.llm.base import cost_usd
        with self._mu:
            self._reserved -= bound
            self._settled += charged
            self._uncertain += hidden
            if hidden:
                self.uncertain_calls += 1
            charged_all = charged + hidden
            self.peak_spent = max(self.peak_spent, self.spent())
            if charged_all > bound + 1e-9:
                self.violations.append({"call": n, "model": model, "bound_usd": round(bound, 6),
                                        "charged_usd": round(charged_all, 6),
                                        "served": getattr(resp, "model", None)})
                self._stop(f"call {n} ({model}) was charged ${charged_all:.4f}, above its bound ${bound:.4f}")
            if resp is not None and not getattr(resp, "cached", False):
                meta = getattr(resp, "meta", None) or {}
                cw, cr = int(meta.get("cache_write") or 0), int(meta.get("cache_read") or 0)
                self.cache_write_tokens += cw
                self.cache_read_tokens += cr
                # what a write costs beyond a read of the same tokens, as the ledger charges them
                self.write_premium_usd += cost_usd(resp.model, cw, 0) * (CACHE_WRITE_MULT - CACHE_READ_MULT)
        if self.file is not None:
            self.file.append({"ev": "settle", "run": self.run_id, "call": n, "usd": round(charged + hidden, 8),
                              **({"uncertain": True} if hidden else {})})

    def settle_failed(self, n: int, model: str, bound: float, charged: float, exc: BaseException) -> None:
        """A call that raised. What reached the ledger is its charge; if nothing did and the failure may have come
        after the API began generating (a stream cut, an unrecognised error), its bound counts as spent, here and in
        the spend file, because the bill may hold tokens the ledger never saw. Refusals the API does not bill (rate
        limit, authentication, billing, a 4xx rejection) and the guard's own refusals release the reservation."""
        unbilled = isinstance(exc, (BudgetExhausted,)) or _surely_unbilled(exc)
        extra = 0.0 if (charged > 0 or unbilled) else bound
        with self._mu:
            self._reserved -= bound
            self._settled += charged
            self._uncertain += extra
            if extra:
                self.uncertain_calls += 1
            self.peak_spent = max(self.peak_spent, self.spent())
            if charged > bound + 1e-9:
                self.violations.append({"call": n, "model": model, "bound_usd": round(bound, 6),
                                        "charged_usd": round(charged, 6), "served": None})
                self._stop(f"call {n} ({model}) was charged ${charged:.4f}, above its bound ${bound:.4f}")
        if self.file is not None:
            self.file.append({"ev": "settle", "run": self.run_id, "call": n, "usd": round(charged + extra, 8),
                              "failed": type(exc).__name__, "uncertain": bool(extra)})

    def admit_item(self) -> bool:
        """A new item starts only while spent + the bounds in flight + 2 x workers x the most expensive item so far
        fits under the cap (review condition C1: the effective cap is the remaining budget less 2 x workers x the
        most expensive item)."""
        with self._mu:
            if self.stopped:
                return False
            s = self.spent()
            need = 2 * self.workers * self.item_max
            if s + self._reserved + need > self.cap + 1e-12:
                self._stop(f"no room for another item: spent ${s:.4f} + in flight ${self._reserved:.4f} + 2 x "
                           f"{self.workers} x ${self.item_max:.4f} > ${self.cap:.2f}")
                return False
            return True

    def item_done(self, cost: float) -> None:
        with self._mu:
            self.item_max = max(self.item_max, float(cost or 0.0))

    def report(self) -> dict[str, Any]:
        with self._mu:
            return {"cap_usd": round(self.cap, 6), "spent_usd": round(self.spent(), 6),
                    "peak_spent_usd": round(max(self.peak_spent, self.spent()), 6), "calls": self._calls,
                    "refused": self.refused, "uncertain_calls": self.uncertain_calls,
                    "uncertain_usd": round(self._uncertain, 6), "settled_usd": round(self._settled, 8),
                    "max_call_bound_usd": round(self.max_bound, 6),
                    "item_max_usd": round(self.item_max, 6), "stopped": self.stopped, "violations": self.violations,
                    "cache_read_tokens": self.cache_read_tokens, "cache_write_tokens": self.cache_write_tokens,
                    "cache_write_premium_usd": round(self.write_premium_usd, 6)}


class GuardedClient:
    """A family's client with the guard in front of every call. Everything else is the wrapped client's."""

    def __init__(self, inner, guard: SpendGuard):
        self._inner = inner
        self._guard = guard

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def complete(self, system, user, *, schema=None, effort: str = "xhigh", max_tokens: int = 16000, tag: str = ""):
        from mathverify.llm import base
        model = str(getattr(self._inner, "model", "") or "")
        attempt = attempt_bound_usd(model, system, user, schema, max_tokens)
        bound = attempts_of(model) * attempt
        n = self._guard.reserve(model, bound, tag)
        with base.LEDGER.scope() as sc:
            try:
                resp = self._inner.complete(system, user, schema=schema, effort=effort, max_tokens=max_tokens,
                                            tag=tag)
            except BaseException as e:
                self._guard.settle_failed(n, model, bound, sc.fresh_usd, e)
                raise
        hidden = 0.0
        if resp is not None and not resp.cached and attempts_of(model) > 1 and resp.model \
                and not base.same_model(resp.model, model):
            hidden = attempt                       # a fallback served it: the refused first attempt was billed too
        self._guard.settle(n, model, bound, sc.fresh_usd, resp, hidden)
        return resp


def _surely_unbilled(exc: BaseException) -> bool:
    """A failure the API does not bill: refused before any generation (llm/anthropic_client.py's messages)."""
    from mathverify.llm import CacheMiss
    from mathverify.llm.base import LLMAuthError, LLMCreditError
    if isinstance(exc, (LLMAuthError, LLMCreditError, CacheMiss)):
        return True
    msg = str(exc)
    return msg.startswith("rate limited") or bool(re.match(r"anthropic API error 4\d\d", msg))


def install_guard(fams, guard: SpendGuard) -> dict[str, Any]:
    """Pin a guarded client for each family the run calls; returns the pins to restore afterwards."""
    from mathverify.llm import FAMILIES, client_override, get_client, set_client_override
    prev = {f: client_override(f) for f in FAMILIES}
    for f in fams:
        set_client_override(f, GuardedClient(get_client(f), guard))
    return prev


def restore_overrides(prev: dict[str, Any]) -> None:
    from mathverify.llm import clear_client_overrides, set_client_override
    clear_client_overrides()
    for f, c in prev.items():
        if c is not None:
            set_client_override(f, c)


def spend_file_path(args) -> Path | None:
    if args.spend_ledger:
        return Path(args.spend_ledger)
    d = (os.environ.get("MATHVERIFY_LLM_CACHE_DIR") or "").strip()
    return (Path(d).expanduser().resolve().parent / "mathverify_spend_ledger.jsonl") if d else None


# ------------------------------------------------------------------------------------------------ configuration
def _models() -> dict[str, str]:
    import os
    return {f: (os.environ.get(env) or "").strip() for f, env in preflight.MODEL_ENV.items()}


def run_config(args) -> dict[str, Any]:
    from mathverify.llm import family_profile
    return {"extraction": args.extraction, "second_extraction": bool(args.second_extraction),
            "second_family": args.second_family if args.second_extraction else None,
            "with_figure_description": bool(args.with_figure_description),
            "family_profile": family_profile(), "models": _models(), "commit": _commit(),
            "runtime": _runtime()}


def _runtime() -> dict[str, str]:
    """Interpreter and library versions: a repair prompt carries the parser's error texts (Python's SyntaxError, SymPy
    messages), so a replay under other versions can ask another question (DECISIONS §110)."""
    import platform
    import sympy
    return {"python": platform.python_version(), "sympy": sympy.__version__}


def _commit() -> str | None:
    try:
        return subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"], capture_output=True,
                              text=True, timeout=10).stdout.strip() or None
    except Exception:  # noqa: BLE001
        return None


def families(args) -> list[str]:
    from mathverify.llm import judge_families
    fams = ["anthropic", *judge_families()]
    if args.second_extraction:
        fams.append(args.second_family)
    return list(dict.fromkeys(fams))


def may_spend(args) -> bool:
    return args.extraction == "live" and preflight.may_spend()


def preflight_p1(args, paid: bool) -> list[str]:
    """What stops a run before its first call. The same checks as run_f3, over every family this run calls: the
    extractor's, both judges', and the second extraction's."""
    problems = preflight.check_tag(Path(args.out), args.tag, args.overwrite)
    if not paid:
        return problems
    try:
        fams = families(args)
    except ValueError as e:
        return problems + [str(e)]
    from mathverify.llm import judge_families
    return (problems + preflight.check_cap(args.max_cost) + preflight.check_reachable(fams)
            + [p for f in fams for p in preflight.check_family(f)]
            + preflight.check_distinct_judges(list(dict.fromkeys(["anthropic", *judge_families()])))
            + preflight.check_cache(args.resume_cache))


def projection(calib: dict[str, Any], n_items: int, margin: float, workers: int) -> dict[str, Any]:
    """What `n_items` would cost, from a calibration (C3). `per_item_usd` is the steady cost of one item with the
    prompt cache warm (the calibration's spend without the cache-write premium, over the items attempted);
    each worker pays one cache write at its start (`cache_write_premium_usd`). `needed_usd` is what the cap must
    hold for the whole of `n_items` to run: the projection, the admission reserve (2 x workers x the most expensive
    item) and one call bound per worker, which the per-call check holds for the calls in flight at the last items."""
    per = float(calib["per_item_usd"])
    premium = float(calib.get("cache_write_premium_usd") or 0.0)
    worst = float(calib.get("max_item_usd") or 0.0)
    bound = float(calib.get("max_call_bound_usd") or 0.0)
    projected = per * n_items * margin + workers * premium
    reserve = 2 * workers * worst + workers * bound
    return {"per_item_usd": per, "items": n_items, "margin": margin, "workers": workers,
            "cache_write_premium_usd": premium, "projected_usd": round(projected, 4),
            "reserve_usd": round(reserve, 4), "needed_usd": round(projected + reserve, 4), "worst_item_usd": worst}


def auto_sample_size(calib: dict[str, Any], n_folder: int, margin: float, workers: int, cap: float) -> int:
    """The largest n <= n_folder whose projection fits under `cap` (0 when none does)."""
    best = 0
    for n in range(1, n_folder + 1):
        if projection(calib, n, margin, workers)["needed_usd"] <= cap:
            best = n
        else:
            break
    return best


def check_calibration(args, calib: dict[str, Any] | None, config: dict[str, Any]) -> list[str]:
    """A paid run that is not itself a calibration needs a valid one, made on this folder with this configuration."""
    if calib is None:
        return ["a paid run needs --calibration FILE (from a --calibrate N run with the same configuration): the "
                "cost of the run is projected from it before the first call"]
    problems = []
    if not calib.get("valid"):
        problems.append("the calibration is not valid (" + "; ".join(calib.get("invalid_reasons") or ["no verdict"])
                        + "): calibrate again")
    for k in CALIBRATION_KEYS:
        if calib.get("config", {}).get(k) != config.get(k):
            problems.append(f"the calibration was made with {k}={str(calib.get('config', {}).get(k))[:16]!r}, this "
                            f"run has {str(config.get(k))[:16]!r}: calibrate this configuration")
    if not calib.get("attempted") or float(calib.get("per_item_usd") or 0) <= 0:
        problems.append("the calibration measured no fresh spend (every call came from a cache?): it is not a "
                        "calibration")
    return problems


def check_out(out: Path, tag: str) -> list[str]:
    """An --out inside the repository must be one git ignores for this run's results and calibration (the results
    hold every record, the extracted IRs of a real-question run among them); outside the repository nothing is
    tracked (C6). The report and the progress file carry ids and numbers only and may be tracked. Fails closed when
    git cannot answer."""
    if not p1_items.inside_repo(out):
        return []
    problems = []
    for name in (f"{tag}_results.json", f"{tag}_calibration.json"):
        path = (out / name).resolve()
        try:
            r = subprocess.run(["git", "-C", str(ROOT), "check-ignore", "-q", "--no-index", str(path)],
                               capture_output=True, text=True, timeout=10)
            ignored = r.returncode == 0
        except Exception:  # noqa: BLE001
            ignored = False
        if not ignored:
            problems.append(f"--out {out}: git would track {name} there; write the run outside the repository or "
                            "to an ignored folder")
    return problems


# ------------------------------------------------------------------------------------------------ items
def load(args) -> tuple[list[dict[str, Any]], str, list[str], str]:
    """(items, kind, problems, folder fingerprint). kind 'p1' for a real-question folder (validated with its key file,
    refused on any error; the keys merged here and only here) or 'evalset' for the synthetic set read through
    `p1_items.from_evalset`."""
    folder = Path(args.items)
    raw = p1_items.load_folder(folder)
    if p1_items.is_evalset_folder(raw):
        items = p1_items.from_evalset(raw)
        if not args.include_exemplars:
            from harness.run_f3 import exemplar_questions, _question_key
            exq = exemplar_questions(raw)
            items = [it for it in items if _question_key(it["question_tr"]) not in exq]
        return items, "evalset", [], p1_items.folder_fingerprint(items)
    if not args.keys:
        return [], "p1", ["a real-question folder needs --keys KEY_FILE (item id -> letter, outside the repository)"], ""
    keys, key_errors = p1_items.load_keys(Path(args.keys))
    errors, _ = p1_items.validate(raw, folder, keys, key_errors)
    if errors:
        return [], "p1", ["the items folder or its key file does not validate (python -m harness.p1_items FOLDER "
                          "--keys KEYS): " + "; ".join(errors[:5])
                          + (f" … (+{len(errors) - 5})" if len(errors) > 5 else "")], ""
    if args.extraction != "live":
        return [], "p1", [f"--extraction {args.extraction} is for the evaluation set only"], ""
    return p1_items.attach_keys(raw, keys), "p1", private_cache_problems(), p1_items.folder_fingerprint(raw)


def private_cache_problems() -> list[str]:
    """The LLM cache of a real-question run holds the questions verbatim (every prompt is a cache key and a record):
    it must live outside the public repository, like the items folder, also when it is a gitignored folder there
    (`olcum_cache/` is kept out only "until the owner decides to publish")."""
    import os
    d = (os.environ.get("MATHVERIFY_LLM_CACHE_DIR") or "").strip()
    if not d:
        return ["MATHVERIFY_LLM_CACHE_DIR is not set: a real-question run needs its own cache folder outside the "
                "repository (it holds the question texts)"]
    if p1_items.inside_repo(Path(d)):
        return ["MATHVERIFY_LLM_CACHE_DIR is inside the repository: the cache of a real-question run holds the "
                "question texts; put it in the private folder, outside the repository"]
    return []


def calibration_sample(items, n: int, seed: int) -> list[dict[str, Any]]:
    """n items, the (exam, figure) groups in turn, each group's order fixed by `seed`: a calibration of five sees
    TYT and AYT and, when there are any, figure items (run_f3.stratified_sample, by group instead of cell)."""
    rng = random.Random(seed)
    groups: dict[tuple, list] = {}
    for it in sorted(items, key=lambda i: i["id"]):
        groups.setdefault((str(it.get("exam")), bool(it.get("figure"))), []).append(it)
    for g in groups.values():
        rng.shuffle(g)
    out, keys = [], sorted(groups)
    while len(out) < n and any(groups.values()):
        for k in keys:
            if groups[k] and len(out) < n:
                out.append(groups[k].pop())
    return out


def stratum(item: dict[str, Any]) -> tuple[str, str, str]:
    """(exam year, exam, figure): the strata of the run order (C2)."""
    return (str(item.get("year") if item.get("year") is not None else "-"), p1_items.level_of(item),
            "şekilli" if item.get("figure") else "şekilsiz")


def stratum_label(st: tuple[str, str, str]) -> str:
    return " ".join(st)


def stratified_order(items: list[dict[str, Any]], seed: int) -> list[dict[str, Any]]:
    """Every item, in a seeded order in which each prefix is a stratified sample: within a stratum the order is a
    seeded shuffle; at each position the stratum furthest behind its share (k x share - taken, ties by stratum) gives
    the next item, so after any k items each stratum holds within one item of k x its share. A run cut at the cap,
    or a `--sample N`, is the first k items of this order (C2; before, `--limit` took the first k file names)."""
    rng = random.Random(seed)
    groups: dict[tuple, list] = {}
    for it in sorted(items, key=lambda i: str(i["id"])):
        groups.setdefault(stratum(it), []).append(it)
    keys = sorted(groups)
    for k in keys:
        rng.shuffle(groups[k])
    n = len(items)
    share = {k: len(groups[k]) / n for k in keys} if n else {}
    taken = {k: 0 for k in keys}
    out = []
    for pos in range(1, n + 1):
        k = max((k for k in keys if taken[k] < len(groups[k])), key=lambda k: (pos * share[k] - taken[k], -keys.index(k)))
        out.append(groups[k][taken[k]])
        taken[k] += 1
    return out


def strata_table(folder_items, planned, records) -> dict[str, dict[str, int]]:
    """Per stratum: items in the folder, planned for this run, measured, and not a measurement (C2: the report says
    which strata a cut run covered)."""
    by_id = {r["id"]: r for r in records}
    out: dict[str, dict[str, int]] = {}
    for it in folder_items:
        out.setdefault(stratum_label(stratum(it)), {"folder": 0, "planned": 0, "measured": 0, "not_measured": 0,
                                                    "not_run": 0})["folder"] += 1
    for it in planned:
        row = out[stratum_label(stratum(it))]
        row["planned"] += 1
        st = (by_id.get(it["id"]) or {}).get("status")
        if st in ("measured", "not_measured", "not_run"):
            row[st] += 1
    return dict(sorted(out.items()))


def load_archive(path: Path, evalset_items: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """The extracted IRs of a finished run_f3 results file, keyed by question text. The cells of one question were
    extracted separately; the one kept is the lowest item id whose extraction is a measurement (not an API failure),
    so the choice does not look at the outcome (preferring an accepted one would inflate acceptance)."""
    from harness.run_f3 import _question_key
    by_id = {it["id"]: it for it in evalset_items}
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    out: dict[str, dict[str, Any]] = {}

    def rank(r):
        return (1 if str(r.get("ir_reason") or "").startswith("llm_error") else 0, r["labels"]["id"])
    for r in data.get("records", []):
        it = by_id.get(r.get("labels", {}).get("id"))
        if it is None:
            continue
        k = _question_key(it["question_tr"])
        if k not in out or rank(r) < rank(out[k]):
            out[k] = r
    return out


# ------------------------------------------------------------------------------------------------ one item
def _reason_class(reason: str | None) -> str:
    return str(reason or "").split(":", 1)[0].strip() or "unknown"


def extraction_summary(ex: dict[str, Any], ms: float) -> dict[str, Any]:
    ir = ex.get("ir") if ex.get("accepted") else None
    rounds = ex.get("rounds") or []
    last = (rounds[-1].get("roundtrip") or {}) if rounds else {}
    return {"accepted": bool(ex.get("accepted")) and ir is not None, "reason": ex.get("reason"),
            "reason_class": _reason_class(ex.get("reason")), "rounds": len(rounds),
            "judge_scores": {f: j.get("score") for f, j in (last.get("judges") or {}).items()},
            "task_kind": ((ir or {}).get("task") or {}).get("kind"), "answer_shape": (ir or {}).get("answer_shape"),
            "ir_options": sorted(((ir or {}).get("options") or {}).keys()), "cost_usd": round(ex.get("cost_usd", 0.0), 4),
            "calls": ex.get("calls", 0), "ms": round(ms), "ir": ir,
            "round_stops": [r.get("stop") for r in rounds], "cache_calls": cache_calls(rounds)}


def cache_calls(rounds: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every LLM call of an extraction in order, with the cache key it used and how the cache answered (hit, terminal,
    recorded, terminal_recorded, off): a later replay that misses names the same round and stage, and the key shows
    whether the request changed (DECISIONS §110). Keys are hashes; no prompt text."""
    out: list[dict[str, Any]] = []
    for r in rounds:
        if "stop" in r or "cache_key" in r:
            out.append({"round": r.get("round"), "stage": "extract", "stop": r.get("stop"),
                        "key": r.get("cache_key"), "cache": r.get("cache")})
        for fam, j in ((r.get("roundtrip") or {}).get("judges") or {}).items():
            out.append({"round": r.get("round"), "stage": "roundtrip_judge", "family": fam,
                        "key": j.get("cache_key"), "cache": j.get("cache")})
    return out


# Verifier infrastructure, not a verdict (C4): the sandbox did not run the computation (`sandbox_unavailable`), a CAS
# call hit its time or memory limit (`cas_timeout`, `cas_worker_died`) or a layer raised (`layer_exception`). An
# UNKNOWN that carries one of these is a failure of the machine the verifier ran on, not of the reading: the item is
# not a measurement.
INFRA_FLAGS = ("sandbox_unavailable", "cas_timeout", "cas_worker_died", "layer_exception")
# DECISIONS §112: the time-out of a call made inside an optional attempt (`sandbox.pool.optional_attempt`: a
# certificate tried after the needed route abstained, with its own budget, abstaining when it fails) is not an
# infrastructure failure: the option keeps the needed route's abstention, which is measured, and the time-out is listed
# in `optional_timeouts` (a coverage that depends on the machine's speed). A worker that did not start or died is
# infrastructure wherever it happens.
OPTIONAL_TIMEOUT_EXEMPT = ("cas_timeout",)


def option_infra(res, failed: list) -> list[str]:
    flags = set(getattr(res, "flags", None) or [])
    for l in getattr(res, "layers", None) or []:
        flags.update(getattr(l, "flags", None) or [])
    for f in failed:
        fl = set(getattr(f, "flags", None) or [])
        if getattr(f, "optional", "") and getattr(f, "timed_out", False):
            fl -= set(OPTIONAL_TIMEOUT_EXEMPT)
        flags.update(fl)
    return sorted(flags & set(INFRA_FLAGS))


def optional_timeouts(failed: list) -> list[str]:
    """The optional attempts (by name) that ran out of time while the option was verified (DECISIONS §112)."""
    return sorted({f.optional for f in failed if getattr(f, "optional", "") and getattr(f, "timed_out", False)})


def verify_options(ir: dict[str, Any], note_flags: list[str]) -> tuple[dict[str, dict[str, Any]], float]:
    """Each option as an answer-only claim: the letter alone, as a solver that answers "C" gives it. The verifier fills
    the claim from the IR's own option (`verifier._from_letter`), so a misread option is part of the reading. An
    option the IR does not have is not verified (UNKNOWN). Each option's record carries `infra`: the infrastructure
    failures seen while it was verified (sandbox failures collected by `sandbox.pool.failures`, and layer flags)."""
    from mathverify.verifier import verify_layers, fuse_layers
    from mathverify.sandbox import pool as sandbox_pool
    out: dict[str, dict[str, Any]] = {}
    t_all = time.perf_counter()
    for L in LETTERS:
        t0 = time.perf_counter()
        if L not in (ir.get("options") or {}):
            out[L] = {"verdict": "UNKNOWN", "flags": ["option_missing_in_ir"], "argument": None, "decided_by": [],
                      "computed": None, "ms": 0, "infra": []}
            continue
        sol = {"claimed_answer": {"kind": "value", "option": L}, "steps": []}
        with sandbox_pool.failures() as failed:
            layers, flags = verify_layers(json.loads(json.dumps(ir)), sol)
            res = fuse_layers(layers, extra_flags=flags + list(note_flags), started=t0)
        out[L] = p1_metrics.option_record(res, (time.perf_counter() - t0) * 1000)
        out[L]["infra"] = option_infra(res, list(failed))
        out[L]["optional_timeouts"] = optional_timeouts(list(failed))
        # the failed sandbox calls themselves (function, error, time-out): what an infrastructure UNKNOWN was
        out[L]["sandbox_failures"] = [{"fn": f.fn, "error": str(f.error or "")[:240], "timed_out": bool(f.timed_out),
                                       "ms": round(f.ms), "flags": list(f.flags or []),
                                       "optional": getattr(f, "optional", "")} for f in failed]
    return out, (time.perf_counter() - t_all) * 1000


def infra_unknowns(options: dict[str, dict[str, Any]] | None) -> dict[str, list[str]]:
    """The options left UNKNOWN with an infrastructure failure: letter -> flags. Not empty: not a measurement."""
    return {L: o["infra"] for L, o in (options or {}).items()
            if o.get("verdict") == "UNKNOWN" and o.get("infra")}


def _archive_extraction(rec: dict[str, Any] | None) -> tuple[dict[str, Any], list[str]] | None:
    if rec is None:
        return None
    scores = rec.get("judge_scores") or {}
    rounds = [{} for _ in range(max(0, int(rec.get("ir_rounds") or 1) - 1))] + \
        [{"roundtrip": {"judges": {f: {"score": s} for f, s in scores.items()}}}]
    ex = {"ir": rec.get("extracted_ir"), "accepted": bool(rec.get("ir_accepted")), "reason": rec.get("ir_reason"),
          "rounds": rounds, "cost_usd": 0.0, "calls": 0}
    from mathverify.pipeline import extraction_flags
    return ex, (extraction_flags(rounds) if ex["accepted"] else [])


def _extract(item: dict[str, Any], args, variant: str) -> tuple[dict[str, Any], list[str]] | None:
    """One extraction of the item's question: (ExtractResult as a dict, note flags), or None when the source has no
    extraction for it (archive)."""
    inp, _ = p1_items.split_item(item)
    if args.extraction == "hand":
        return ({"ir": item["_hand_ir"], "accepted": True, "reason": "hand_ir", "rounds": [], "cost_usd": 0.0,
                 "calls": 0}, [])
    if args.extraction == "archive":
        from harness.run_f3 import _question_key
        return _archive_extraction(args.archive_map.get(_question_key(item["question_tr"])))
    from mathverify.extract import extract_ir, EXEMPLAR_IDS
    from mathverify.pipeline import extraction_flags
    q = p1_items.question_for_pipeline(item, args.with_figure_description)
    exclude = list(item.get("_item_ids") or [])          # an evalset question never sees its own hand IR
    if variant == "a":
        ex = extract_ir(q, inp["options"], inp["level"], exclude_ids=exclude or None, effort="max")
    else:
        from mathverify.llm import get_client
        ids = [i for i in EXEMPLAR_IDS[1::2] if i not in set(exclude)]
        ex = extract_ir(q, inp["options"], inp["level"], client=get_client(args.second_family),
                        exemplar_ids=ids, effort="max")
    d = ex.to_dict()
    return d, (extraction_flags(ex.rounds) if ex.accepted else [])


def _scoped_extract(item, args, variant: str, rec: dict[str, Any]):
    """One extraction inside its own ledger scope. Its cost goes on the record even when the extraction raises (a
    billing failure on the second judge still paid for the extractor)."""
    from mathverify.llm import base as llm_base
    with llm_base.LEDGER.scope() as sc:
        te = time.perf_counter()
        try:
            got = _extract(item, args, variant)
        finally:
            rec["cost"][f"fresh_usd_{variant}"] = round(rec["cost"][f"fresh_usd_{variant}"] + sc.fresh_usd, 6)
            rec["cost"]["replayed_usd"] = round(rec["cost"]["replayed_usd"] + sc.replayed_usd, 6)
    return got, (time.perf_counter() - te) * 1000


API_FAILURE_REASONS = ("extraction_api_failure",)


def run_item(item: dict[str, Any], args) -> dict[str, Any]:
    """One question: extraction A, its five verdicts, optionally extraction B and its five. Status `measured` (A gave
    a result, accepted or not), `not_measured` (A failed on the API, the verifier's infrastructure, the spend guard or
    the harness; listed, in no denominator), `not_run` (no extraction in the source: a replay cache miss, no
    archived record) or `skipped` (the run stopped, or the guard admitted no new item, before it started). B never
    changes A's status: a B that failed is dropped and noted, and the item stays a measurement of A."""
    stop = getattr(args, "stop", None)
    guard = getattr(args, "guard", None)
    _, labels = p1_items.split_item(item)
    rec: dict[str, Any] = {"id": item["id"], "labels": labels}
    if stop is not None and stop.is_set():
        rec.update(status="skipped", status_reason="run_stopped")
        return rec
    if guard is not None and not guard.admit_item():
        rec.update(status="skipped", status_reason="budget_admission")
        return rec
    from mathverify.llm import LLMFatalError, CacheMiss
    t0 = time.perf_counter()
    rec["cost"] = {"fresh_usd_a": 0.0, "fresh_usd_b": 0.0, "replayed_usd": 0.0}
    try:
        try:
            got, ems = _scoped_extract(item, args, "a", rec)
            if got is None:
                rec.update(status="not_run", status_reason="no_extraction_in_source")
                return rec
            ex, notes = got
            rec["extraction"] = extraction_summary(ex, ems)
            if rec["extraction"]["reason_class"] == "llm_error":
                rec.update(status="not_measured", status_reason="extraction_api_failure")
                return rec
            if rec["extraction"]["accepted"]:
                rec["options"], vms = verify_options(rec["extraction"]["ir"], notes)
                rec["verify_ms"] = round(vms)
                infra = infra_unknowns(rec["options"])
                if infra:
                    rec.update(status="not_measured", status_reason="verifier_infrastructure", infra=infra)
                    return rec
            rec["status"] = "measured"
        except CacheMiss as e:
            # which call missed: round, stage, family, key, request part fingerprints, nearest cached request (§110)
            rec.update(status="not_run", status_reason="cache_miss", cache_miss=e.report())
            rec.pop("extraction", None)
            return rec
        except BudgetExhausted as e:
            rec.update(status="not_measured", status_reason="budget_stop", budget=str(e)[:300])
            rec.pop("options", None)
            return rec
        except LLMFatalError as e:
            rec.update(status="not_measured", status_reason="llm_fatal", fatal=f"{type(e).__name__}: {e}")
            return rec
        except Exception as e:  # noqa: BLE001
            rec.update(status="not_measured", status_reason=f"harness_exception: {type(e).__name__}",
                       error=f"{type(e).__name__}: {e}", tb=traceback.format_exc()[-800:])
            rec.pop("options", None)
            return rec
        finally:
            rec["ms"] = round((time.perf_counter() - t0) * 1000)
        if args.second_extraction and not (stop is not None and stop.is_set()):
            try:
                got_b, ems_b = _scoped_extract(item, args, "b", rec)
                if got_b is not None:
                    ex_b, notes_b = got_b
                    b = extraction_summary(ex_b, ems_b)
                    if b["reason_class"] == "llm_error":
                        rec["second_not_measured"] = "extraction_api_failure"
                    else:
                        rec["extraction_b"] = b
                        if b["accepted"]:
                            rec["options_b"], _ = verify_options(b["ir"], notes_b)
                            infra_b = infra_unknowns(rec["options_b"])
                            if infra_b:
                                rec["second_not_measured"] = "verifier_infrastructure"
                                rec["infra_b"] = infra_b
            except CacheMiss as e:
                rec["second_not_measured"] = "cache_miss"
                rec["cache_miss_b"] = e.report()
            except BudgetExhausted as e:
                rec["second_not_measured"] = "budget_stop"
                rec["budget"] = str(e)[:300]
            except LLMFatalError as e:
                rec["second_not_measured"] = "llm_fatal"
                rec["fatal"] = f"{type(e).__name__}: {e}"          # stops the run; A stays measured
            except Exception as e:  # noqa: BLE001
                rec["second_not_measured"] = f"harness_exception: {type(e).__name__}"
                rec["error_b"] = f"{type(e).__name__}: {e}"
            if rec.get("second_not_measured"):
                rec.pop("extraction_b", None)
                rec.pop("options_b", None)
            rec["ms"] = round((time.perf_counter() - t0) * 1000)
        return rec
    finally:
        if guard is not None:
            guard.item_done((rec.get("cost") or {}).get("fresh_usd_a", 0.0)
                            + (rec.get("cost") or {}).get("fresh_usd_b", 0.0))


def api_failures(records: list[dict[str, Any]]) -> int:
    return sum(1 for r in records if r.get("status_reason") in API_FAILURE_REASONS) + \
        sum(1 for r in records if r.get("second_not_measured") in API_FAILURE_REASONS)


def run_and_account(item: dict[str, Any], args) -> tuple[dict[str, Any], str | None]:
    """`run_item`, then the stop decision on the worker's own thread, before it can take the next item."""
    rec = run_item(item, args)
    with args.lock:
        if rec.get("status") != "skipped":
            args.done.append(rec)
        return rec, _account(args, rec, args.done)


def _account(args, rec, records) -> str | None:
    """After each item (the caller holds `args.lock`): the reason to stop new items, or None. A billing or
    authentication failure; the spend guard's stop; the ledger at the cap; too many API failures (in a calibration,
    one)."""
    from mathverify.llm import base as llm_base
    why = None
    spent = llm_base.LEDGER.fresh_usd() - args.ledger_start
    attempted = [r for r in records if r.get("status") in ("measured", "not_measured")]
    fails = api_failures(records)
    if rec.get("fatal"):
        why = "provider billing/auth failure: " + rec["fatal"][:200]
    elif args.guard is not None and args.guard.stopped:
        why = "spend guard: " + args.guard.stopped
    elif args.cap_eff and spent >= args.cap_eff:
        why = f"spend cap reached: ${spent:.2f} >= ${args.cap_eff:.2f}"
    elif args.calibrate and fails:
        why = f"API failure during calibration ({fails}): the calibration is not valid"
    elif fails >= args.api_error_min and attempted and fails / len(attempted) >= args.max_api_error_rate:
        why = (f"API failure rate {fails}/{len(attempted)} >= {args.max_api_error_rate}: the run is not a "
               "measurement of the extractor")
        args.invalid.append(why)
    if why:
        args.stop.set()
    return why


def progress_line(rec: dict[str, Any]) -> dict[str, Any]:
    """What the progress file keeps of a record: ids, statuses and counts; no text, no IR, no key letter."""
    o = p1_metrics.outcome(rec.get("options"), rec["labels"]["answer_key"]) or {}
    ex = rec.get("extraction") or {}
    return {"id": rec["id"], "status": rec.get("status"), "status_reason": rec.get("status_reason"),
            "accepted": ex.get("accepted"), "reason_class": ex.get("reason_class"), "task_kind": ex.get("task_kind"),
            "rounds": ex.get("rounds"), "key_verdict": o.get("key_verdict"), "other_correct": o.get("other_correct"),
            "fresh_usd_a": (rec.get("cost") or {}).get("fresh_usd_a"),
            "fresh_usd_b": (rec.get("cost") or {}).get("fresh_usd_b"), "ms": rec.get("ms"),
            **({"cache_miss": miss_line(rec["cache_miss"])} if rec.get("cache_miss") else {})}


def miss_line(m: dict[str, Any]) -> str:
    """One line for a replay miss: where it happened and which part of the request differs from the nearest record."""
    near = m.get("nearest") or {}
    where = f"round {m.get('round')} {m.get('stage') or m.get('tag')}" + (f" [{m['family']}]" if m.get("family") else "")
    if m.get("unreadable_record"):
        return where + ": record unreadable"
    if not near.get("key"):
        return where + f": no record with this model and tag ({near.get('scanned', 0)} scanned)"
    diff = ",".join(near.get("differs_in") or []) or "nothing (?)"
    sect = (near.get("user") or {}).get("section")
    return where + f": nearest record differs in {diff}" + (f" (user prompt from '{sect}')" if sect else "") \
        + (" [terminal]" if near.get("terminal") else "")


# ------------------------------------------------------------------------------------------------ main
def _calibration_record(args, config, records, planned, meta, guard, n_folder, aborted) -> dict[str, Any]:
    attempted = [r for r in records if r.get("status") in ("measured", "not_measured")]
    measured = [r for r in records if r.get("status") == "measured"]
    cost = lambda r: (r.get("cost") or {}).get("fresh_usd_a", 0.0) + (r.get("cost") or {}).get("fresh_usd_b", 0.0)  # noqa: E731
    fresh = meta["ledger"]["fresh_usd"]
    g = guard.report() if guard is not None else {}
    premium = float(g.get("cache_write_premium_usd") or 0.0)
    n = len(attempted)
    reasons = []
    if aborted:
        reasons.append("the run stopped: " + aborted)
    if len(measured) != len(planned):
        reasons.append(f"{len(measured)} of {len(planned)} planned items measured (needs all)")
    if api_failures(records):
        reasons.append(f"{api_failures(records)} API failure(s)")
    if g.get("violations"):
        reasons.append(f"{len(g['violations'])} call(s) charged above their bound")
    if fresh <= 0:
        reasons.append("no fresh spend (every call came from a cache?)")
    if args.workers != CALIBRATION_WORKERS:
        reasons.append(f"{args.workers} workers (a calibration runs {CALIBRATION_WORKERS})")
    cal = {"config": config, "valid": not reasons, "invalid_reasons": reasons, "workers": args.workers,
           "planned": len(planned), "attempted": n, "measured": len(measured), "api_failures": api_failures(records),
           "fresh_usd": fresh,
           "per_item_raw_usd": round(fresh / n, 6) if n else 0.0,
           "per_item_usd": round(max(fresh - premium, 0.0) / n, 6) if n else 0.0,
           "cache_write_premium_usd": round(premium, 6),
           "cache_read_tokens": g.get("cache_read_tokens", 0), "cache_write_tokens": g.get("cache_write_tokens", 0),
           "per_item_a_usd": round(statistics.mean([(r.get("cost") or {}).get("fresh_usd_a", 0.0)
                                                    for r in attempted]), 6) if attempted else 0.0,
           "per_item_b_usd": round(statistics.mean([(r.get("cost") or {}).get("fresh_usd_b", 0.0)
                                                    for r in attempted]), 6) if attempted else 0.0,
           "max_item_usd": round(max(cost(r) for r in attempted), 6) if attempted else 0.0,
           "max_call_bound_usd": g.get("max_call_bound_usd", 0.0),
           "rounds": dict(Counter((r.get("extraction") or {}).get("rounds") for r in attempted)),
           "ids": [r["id"] for r in attempted], "items_in_folder": n_folder,
           "ms_per_item": round(statistics.mean([r.get("ms") or 0 for r in attempted])) if attempted else None}
    return cal


def main(argv=None):
    ap = argparse.ArgumentParser(description="P1: real exam questions, five answer-only claims per extracted IR")
    ap.add_argument("--items", required=True, help="items folder (P1 schema, outside the repository) or evalset/items")
    ap.add_argument("--keys", default=None, help="key file of a P1 folder: one JSON object, id -> letter (outside "
                                                 "the repository); the evaluation set needs none")
    ap.add_argument("--out", default=str(ROOT / "reports"))
    ap.add_argument("--tag", default="p1")
    ap.add_argument("--extraction", choices=["live", "archive", "hand"], default="live")
    ap.add_argument("--archive", default=None, help="run_f3 results JSON whose extracted IRs --extraction archive reads")
    ap.add_argument("--max-cost", type=float, default=None, help="this run's fresh spend cap in USD (required when paid)")
    ap.add_argument("--budget-total", type=float, default=None,
                    help="ceiling of every paid run together, in USD, as the spend file counts it (required when paid)")
    ap.add_argument("--spend-ledger", default=None,
                    help="the spend file (default: mathverify_spend_ledger.jsonl next to MATHVERIFY_LLM_CACHE_DIR)")
    ap.add_argument("--calibrate", type=int, default=None, help="run N items on one worker and write the cost per item")
    ap.add_argument("--calibration", default=None, help="calibration JSON of this configuration (paid run)")
    ap.add_argument("--projection-margin", type=float, default=1.5)
    ap.add_argument("--sample", default=None,
                    help="N: the first N items of the stratified order; auto: the most that fit the cap (paid runs)")
    ap.add_argument("--limit", type=int, default=None, help=argparse.SUPPRESS)
    ap.add_argument("--ids", default=None)
    ap.add_argument("--seed", type=int, default=20261211)
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--max-api-error-rate", type=float, default=0.2,
                    help="stop (and mark the run invalid) at this share of items failed on the API")
    ap.add_argument("--api-error-min", type=int, default=3, help="... once at least this many have failed")
    ap.add_argument("--second-extraction", action="store_true",
                    help="a second, independent extraction (other exemplars; --second-family) — about doubles cost")
    ap.add_argument("--second-family", choices=["anthropic", "anthropic_b", "meta"], default="anthropic")
    ap.add_argument("--with-figure-description", action="store_true",
                    help="append figure_description to the question of figure items (default: the question as printed)")
    ap.add_argument("--include-exemplars", action="store_true", help="evalset only: keep the few-shot questions")
    ap.add_argument("--overwrite", action="store_true")
    ap.add_argument("--resume-cache", action="store_true",
                    help="continue this measurement's own MATHVERIFY_LLM_CACHE_DIR (e.g. the calibration's)")
    args = ap.parse_args(argv)
    if args.limit is not None:
        raise SystemExit("--limit took the first N file names; use --sample N (a stratified sample)")
    if args.projection_margin < 1.0:
        raise SystemExit("--projection-margin must be at least 1")
    if args.extraction == "archive" and not args.archive:
        raise SystemExit("--extraction archive needs --archive RESULTS_JSON")
    if args.sample not in (None, "auto") and not str(args.sample).isdigit():
        raise SystemExit("--sample takes a number or auto")
    if args.calibrate and args.sample:
        raise SystemExit("--calibrate picks its own items; leave out --sample")
    if args.calibrate and args.workers != CALIBRATION_WORKERS:
        print(f"kalibrasyon: --workers {args.workers} yerine {CALIBRATION_WORKERS} (öğe başına maliyet tek işçiyle, "
              "önbellek ısınmış ölçülür)", flush=True)
        args.workers = CALIBRATION_WORKERS
    args.workers = max(1, args.workers)
    from mathverify.llm import base as llm_base
    paid = may_spend(args)
    out = Path(args.out)
    problems = preflight_p1(args, paid) + check_out(out, args.tag)
    items, kind, load_problems, fingerprint = load(args)
    problems += load_problems
    if args.extraction == "hand" and kind != "evalset":
        problems.append("--extraction hand needs the evaluation set (it has no hand IR otherwise)")
    config = run_config(args)
    config["folder_fingerprint"] = fingerprint
    folder_items = list(items)
    n_folder = len(items)
    if args.ids:
        want = set(args.ids.split(","))
        items = [it for it in items if it["id"] in want]
    if args.calibrate:
        items = calibration_sample(items, args.calibrate, args.seed)
    else:
        items = stratified_order(items, args.seed)
        if args.sample and args.sample != "auto":
            items = items[:int(args.sample)]
    if paid:
        if args.budget_total is None:
            problems.append("a paid run needs --budget-total USD: the ceiling of every paid run together")
        if not problems and float(args.budget_total) <= 0:
            problems.append("--budget-total must be positive")
    if args.sample == "auto" and not args.calibration:
        problems.append("--sample auto needs --calibration (the sample is sized from its cost per item)")
    if problems:
        for pr in problems:
            print("!! ÖN KONTROL: " + pr, flush=True)
        raise SystemExit(2)

    spend_file, prior, cap_eff = None, None, args.max_cost
    if paid:
        path = spend_file_path(args)
        if path is None or p1_items.inside_repo(path):
            problems.append("the spend file needs a place outside the repository: --spend-ledger FILE, or "
                            "MATHVERIFY_LLM_CACHE_DIR (the file goes next to it)")
        else:
            spend_file = SpendFile(path)
            err = spend_file.acquire(args.tag)
            if err:
                problems.append(err)
                spend_file = None
            else:
                try:
                    prior = spend_file.total()["total_usd"]
                except ValueError as e:
                    problems.append(str(e))
                    prior = None
                if prior is not None:
                    cap_eff = min(float(args.max_cost), float(args.budget_total) - prior)
                    if cap_eff <= 0:
                        problems.append(f"the spend file already holds ${prior:.2f} of --budget-total "
                                        f"${args.budget_total:.2f}: nothing left for this run")
    calib = None
    if not problems and args.calibration and not args.calibrate:
        calib = json.loads(Path(args.calibration).read_text(encoding="utf-8"))
        if paid or args.sample == "auto":
            problems += check_calibration(args, calib, config)
        if not problems and args.sample == "auto":
            n = auto_sample_size(calib, len(items), args.projection_margin, args.workers, cap_eff or 0.0)
            if n < min(MIN_AUTO_SAMPLE, len(items)):
                problems.append(f"--sample auto: only {n} items fit the cap ${cap_eff or 0:.2f} (minimum "
                                f"{MIN_AUTO_SAMPLE}): not worth a paid run")
            items = items[:n]
    elif paid and not args.calibrate and not problems:
        problems += check_calibration(args, None, config)
    pj = None
    if not problems and calib is not None and paid:
        pj = projection(calib, len(items), args.projection_margin, args.workers)
        if pj["needed_usd"] > cap_eff:
            problems.append(f"projected cost ${pj['projected_usd']:.2f} + admission reserve ${pj['reserve_usd']:.2f} "
                            f"(= {len(items)} items x ${pj['per_item_usd']:.4f} x {args.projection_margin} + "
                            f"{args.workers} cache write(s)) exceeds the cap ${cap_eff:.2f}: use --sample auto")
    if problems:
        if spend_file is not None:
            spend_file.release()
        for pr in problems:
            print("!! ÖN KONTROL: " + pr, flush=True)
        raise SystemExit(2)
    if pj is not None:
        print(f"öngörü: {len(items)} öğe × ${pj['per_item_usd']:.4f} × {args.projection_margin} + "
              f"{args.workers} önbellek yazımı = ${pj['projected_usd']:.2f}; kabul payıyla ${pj['needed_usd']:.2f} ≤ "
              f"sınır ${cap_eff:.2f}", flush=True)
    if paid:
        print(f"harcama: önceki koşular ${prior:.2f}, --budget-total ${args.budget_total:.2f}, --max-cost "
              f"${args.max_cost:.2f} → bu koşunun sınırı ${cap_eff:.2f}", flush=True)
    if args.extraction == "archive":
        args.archive_map = load_archive(Path(args.archive), p1_items.load_folder(Path(args.items)))
    out.mkdir(parents=True, exist_ok=True)
    progress = out / f"{args.tag}_progress.jsonl"
    progress.write_text("", encoding="utf-8")
    args.stop, args.lock, args.invalid, args.done = threading.Event(), threading.Lock(), [], []
    args.cap_eff = cap_eff
    args.ledger_start, replay_start = llm_base.LEDGER.fresh_usd(), llm_base.LEDGER.replayed_usd()
    run_id = f"{args.tag}-{time.strftime('%Y%m%dT%H%M%S')}-{os.getpid()}"
    args.guard = None
    prev_overrides = None
    if paid:
        args.guard = SpendGuard(cap_eff, args.workers, spend_file, run_id,
                                item_max_prior=float((calib or {}).get("max_item_usd") or 0.0), stop_event=args.stop)
        spend_file.append({"ev": "start", "run": run_id, "tag": args.tag, "cap_usd": round(cap_eff, 6),
                           "budget_total_usd": args.budget_total, "prior_usd": prior, "workers": args.workers})
    records: list[dict[str, Any]] = []
    aborted = None
    t_all = time.perf_counter()
    print(f"P1: {len(items)} öğe ({kind}), çıkarım {args.extraction}, ücretli={paid}, işçi {args.workers}", flush=True)
    try:
        if paid:
            prev_overrides = install_guard(families(args), args.guard)
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futs = {pool.submit(run_and_account, it, args): it for it in items}
            for k, fut in enumerate(as_completed(futs), start=1):
                rec, why = fut.result()
                if rec.get("status") != "skipped":
                    records.append(rec)
                    with progress.open("a", encoding="utf-8") as fh:
                        fh.write(json.dumps(progress_line(rec), ensure_ascii=False) + "\n")
                if why and not aborted:
                    aborted = why
                    print("\n!! DURDURULDU: " + aborted + "\n", flush=True)
                if rec.get("status") == "skipped":
                    continue
                spent = llm_base.LEDGER.fresh_usd() - args.ledger_start
                pl = progress_line(rec)
                print(f"[{k}/{len(items)}] {rec['id']:<22} {pl['status']:<12} ir={pl['accepted']}/{pl['reason_class']} "
                      f"tür={pl['task_kind']} anahtar={pl['key_verdict']} öteki_CORRECT={pl['other_correct']} "
                      f"${pl['fresh_usd_a'] or 0:.3f}+${pl['fresh_usd_b'] or 0:.3f} (toplam ${spent:.2f}) "
                      f"{(rec.get('ms') or 0) / 1000:.0f}s" + (f" ERR {rec['error']}" if rec.get("error") else "")
                      + (f" MISS {pl['cache_miss']}" if pl.get("cache_miss") else ""),
                      flush=True)
    finally:
        if prev_overrides is not None:
            restore_overrides(prev_overrides)
        if spend_file is not None:
            g = args.guard.report()
            # a fresh charge no guarded client saw (a family outside this run's list) goes into the file all the same
            unguarded = llm_base.LEDGER.fresh_usd() - args.ledger_start - g["settled_usd"]
            if unguarded > 1e-9:
                spend_file.append({"ev": "settle", "run": run_id, "call": "unguarded", "usd": round(unguarded, 8)})
            spend_file.append({"ev": "end", "run": run_id, "spent_usd": g["spent_usd"], "stopped": g["stopped"],
                               "violations": len(g["violations"])})
            spend_file.release()
    fails, attempted = api_failures(records), [r for r in records if r.get("status") in ("measured", "not_measured")]
    if not args.invalid and fails >= args.api_error_min and attempted \
            and fails / len(attempted) >= args.max_api_error_rate:
        args.invalid.append(f"API failure rate {fails}/{len(attempted)} >= {args.max_api_error_rate}")
    if aborted is None and args.guard is not None and args.guard.stopped:
        aborted = "spend guard: " + args.guard.stopped
    records.sort(key=lambda r: r["id"])
    summary = p1_metrics.summarize(records)
    from mathverify.llm import same_vendor_pairing
    meta = {"title": args.tag, "extraction_source": args.extraction + (f" ({Path(args.archive).name})"
                                                                       if args.archive else ""),
            "items_kind": kind, "config": config, "aborted": aborted, "planned": len(items),
            "invalid": list(args.invalid), "workers": args.workers,
            "order": {"kind": "calibration" if args.calibrate else "stratified", "seed": args.seed,
                      "sample": args.sample, "strata": "exam year x exam x figure"},
            "strata": strata_table(folder_items, items, records),
            "roundtrip_same_vendor": args.extraction == "live" and same_vendor_pairing(),
            "total_ms": round((time.perf_counter() - t_all) * 1000),
            "ledger": {"fresh_usd": round(llm_base.LEDGER.fresh_usd() - args.ledger_start, 4),
                       "replayed_usd": round(llm_base.LEDGER.replayed_usd() - replay_start, 4),
                       "served_models": llm_base.LEDGER.served_models(),
                       "served_mismatches": llm_base.LEDGER.served_mismatches()}}
    if paid:
        meta["spend"] = {"guard": args.guard.report(), "budget_total_usd": args.budget_total,
                         "prior_usd": prior, "cap_usd": round(cap_eff, 6), "max_cost_usd": args.max_cost,
                         "spend_file": spend_file.path.name, "projection": pj}
    if args.calibrate:
        cal = _calibration_record(args, config, records, items, meta, args.guard, n_folder, aborted)
        if cal["attempted"]:
            pj_all = projection(cal, n_folder, args.projection_margin, 2)
            cal["projection_full_set_2_workers"] = pj_all
            print(f"\nKALİBRASYON ({'GEÇERLİ' if cal['valid'] else 'GEÇERSİZ: ' + '; '.join(cal['invalid_reasons'])}): "
                  f"{cal['attempted']} öğe, taze harcama ${cal['fresh_usd']:.4f}, öğe başına ${cal['per_item_usd']:.4f} "
                  f"(önbellek yazımı hariç; ham ${cal['per_item_raw_usd']:.4f}, yazım primi "
                  f"${cal['cache_write_premium_usd']:.4f}), en pahalı öğe ${cal['max_item_usd']:.4f}; bütün küme "
                  f"({n_folder} öğe, 2 işçi) için öngörü ${pj_all['projected_usd']:.2f}, kabul payıyla "
                  f"${pj_all['needed_usd']:.2f}", flush=True)
        out.joinpath(f"{args.tag}_calibration.json").write_text(json.dumps(cal, ensure_ascii=False, indent=1),
                                                                encoding="utf-8")
        meta["calibration"] = cal
        if not cal["valid"]:
            meta["invalid"].append("calibration: " + "; ".join(cal["invalid_reasons"]))
    (out / f"{args.tag}_results.json").write_text(
        json.dumps({"summary": summary, "meta": meta, "records": records}, ensure_ascii=False, indent=1, default=str),
        encoding="utf-8")
    md = p1_metrics.render_md(summary, meta)
    (out / f"{args.tag}_report.md").write_text(md, encoding="utf-8")
    print(md)
    return summary, meta


if __name__ == "__main__":
    main()
