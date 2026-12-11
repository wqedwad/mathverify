"""Output contract (handoff §1). Field names/semantics are frozen."""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from enum import Enum
from typing import Any, Literal

Verdict = Literal["CORRECT", "INCORRECT", "UNKNOWN"]
LayerVerdict = Literal["pass", "fail", "unknown"]


class ArgumentStatus(str, Enum):
    """What was read of the written argument (P2, DECISIONS §101): a second axis next to `verdict`, which keeps its
    meaning (DECISIONS §2: the answer is certified and no step was refuted). Mutually exclusive, and exhaustive for a
    CORRECT verdict. A closed enum because code reads it: `solution_verdict` below and the harness's solution-level
    metrics (`harness/metrics.py`); the run records and reports (`run_eval`, `run_f3`, `run_solver`, `argument_fuzz`,
    `p1_metrics`) only write it. No acceptance gate reads it (none exists; DECISIONS §103 corrects §101.8). Never
    sent back to a solver (design D1): it tells whether a written value equals the certified answer."""
    REACHES_ANSWER = "reaches_answer"     # every claim read and verified, one of them states the claimed answer
    CLAIMS_VERIFIED = "claims_verified"   # every claim read and verified, none states the answer
    PARTLY_READ = "partly_read"           # at least one claim unread or undecided
    ANSWER_ONLY = "answer_only"           # no machine-readable claim written (no steps, prose only)
    REFUTED = "refuted"                   # a step was refuted (verdict INCORRECT)


class ArgumentGap(str, Enum):
    """Why an argument status is not `reaches_answer` (closed; several may hold at once)."""
    CLAIM_UNDECIDED = "claim_undecided"                            # an eq/compute claim the checkers left undecided
    CLAIM_UNREAD_SYMBOL = "claim_unread_symbol"                    # a claim in a symbol nothing defines or ties
    UNCHECKED_KIND_CLAIM_UNREAD = "unchecked_kind_claim_unread"    # a note/assert/conclude claim left undecided
    UNCHECKED_KIND_CLAIM_REFUTED = "unchecked_kind_claim_refuted"  # a note/assert/conclude claim refuted when read
    STEP_CHECK_TIMED_OUT = "step_check_timed_out"                  # a step's check ran out of its time
    STEPS_DOWNGRADED = "steps_downgraded"                          # path B moved unparseable claims into prose
    NO_CLAIM = "no_claim"                                          # no machine-readable claim was written
    STEPS_NOT_RUN = "steps_not_run"                                # claims not read (no layer, a crash, short entries)
    NO_ANCHOR = "no_anchor"                                        # no verified claim states the claimed answer


# the argument statuses under which a CORRECT verdict is also a solution-level CORRECT (rule S-A of design P2: no
# machine-readable claim is left unread or undecided). `answer_only` is allowed and labelled, not blocked: blocking it
# is undone by one line of filler (design P2 §4, g1-g5), DECISIONS §101.
_SOLUTION_LEVEL_OK = frozenset({ArgumentStatus.REACHES_ANSWER, ArgumentStatus.CLAIMS_VERIFIED,
                                ArgumentStatus.ANSWER_ONLY})


@dataclass
class LayerResult:
    layer: str                       # "certify.calculus", "equiv.sets", ...
    verdict: LayerVerdict
    confidence: float                # 0.0 - 1.0
    hard: bool                       # True => VETO power in fusion (deterministic proof)
    evidence: dict[str, Any]         # {"code": str, "output": str, "seed": int, ...}
    latency_ms: float
    cost_usd: float = 0.0
    # --- Phase-1 additions (do not break the §1 contract) ---
    primary: bool = False            # router-assigned: this certificate alone may ground CORRECT
    first_bad_step: int | None = None
    flags: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class VerificationResult:
    verdict: Verdict
    confidence: float
    first_bad_step: int | None       # only when a deterministic layer localised it
    layers: list[LayerResult]
    decision_trace: str              # human-readable rationale
    versions: dict[str, str]         # sympy/mpmath/z3/python versions written into the decision
    flags: list[str] = field(default_factory=list)
    # --- P2 additions (DECISIONS §101); `verdict` is unchanged by them ---
    argument: ArgumentStatus | None = None
    argument_gaps: list[str] = field(default_factory=list)   # ArgumentGap values

    @property
    def solution_verdict(self) -> Verdict:
        """The solution-level reading: CORRECT only when the verdict is CORRECT and no machine-readable claim was left
        unread or undecided (argument not `partly_read`); INCORRECT stays; everything else is UNKNOWN. A result with
        no argument status (built outside `verifier.fuse_layers`) is never a solution-level CORRECT (fail-closed).
        Read by the harness's solution-level metrics (`harness/metrics.py`, fail-closed against the stored record)
        and written into the run records and reports; no acceptance gate reads it (DECISIONS §103: `verdict` is
        still what every pass/fail count reads). Nothing of it goes back to a solver (D1)."""
        if self.verdict == "INCORRECT":
            return "INCORRECT"
        if self.verdict == "CORRECT" and self.argument in _SOLUTION_LEVEL_OK:
            return "CORRECT"
        return "UNKNOWN"

    def to_dict(self) -> dict[str, Any]:
        return {
            "verdict": self.verdict,
            "confidence": self.confidence,
            "first_bad_step": self.first_bad_step,
            "layers": [l.to_dict() for l in self.layers],
            "decision_trace": self.decision_trace,
            "versions": dict(self.versions),
            "flags": list(self.flags),
            "argument": self.argument.value if self.argument is not None else None,
            "argument_gaps": list(self.argument_gaps),
            "solution_verdict": self.solution_verdict,
        }
