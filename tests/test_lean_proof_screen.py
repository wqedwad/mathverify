"""The screen that a model-written Lean proof passes before Lean sees it (formal/prove.py).

The proof is pasted after `:= by` as raw text. The old screen only looked for
sorry/admit/native_decide/axiom, so a line at column 0 could end the tactic block and run another
command (`#eval` with IO), and metaprogramming inside the block (`run_tac`, `Lean.`/`Elab.` calls,
`set_option debug.skipKernelTC`) or native evaluation (`decide +native`) reached Lean untouched.
These tests need no toolchain: the screen is pure text, and the loop test fakes Lean and the model.
"""
from __future__ import annotations

import pytest

from mathverify.formal import build_statement
from mathverify.formal import prove as P
from mathverify.formal.lean_client import LeanResult

REFUSED = [
    ("  sorry", "sorry"),
    ("  exact «sorry»", "«"),
    ("  native_decide", "native_decide"),
    ("  decide +native", "+native"),
    ("  bv_decide", "bv_decide"),
    ("  run_tac Lean.Elab.logInfo m!\"x\"", "run_tac"),
    ("  run_cmd pure ()", "run_cmd"),
    ("  exact (Lean.ofReduceBool _ _ rfl)", "ofReduceBool"),
    ("norm_num\n#eval IO.Process.run {cmd := \"ls\"}", "IO."),
    ("  norm_num\n#exit", "#exit"),
    ("  #print axioms foo", "#print"),
    ("  set_option debug.skipKernelTC true in\n  rfl", "skipKernelTC"),
    ("  set_option pp.all true in\n  rfl", "set_option"),
    ("open Lean Elab in\n  rfl", "open Lean"),
    ("  norm_num\ntheorem other : True := trivial", "theorem"),
    ("  norm_num\naxiom cheat : False", "axiom"),
    ("  exact Meta.mkFreshExprMVar", "Meta."),
    ("  attribute [simp] foo", "attribute"),
    ("  elab \"x\" : tactic => pure ()", "elab"),
]

ACCEPTED = [
    "  norm_num",
    "  nlinarith [Real.sqrt_nonneg x]",
    "  rw [Nat.choose_def]\n  norm_num",
    "  simp [Finset.card_range] at *\n  exact (#s).le",          # `#s` is Finset.card notation
    "  set_option maxHeartbeats 400000 in\n  nlinarith [sq_nonneg (x - 1)]",
    "  constructor <;> intro h\n  · linarith\n  · nlinarith",
    "  exact inferInstance",
]


@pytest.mark.parametrize("proof,needle", REFUSED, ids=[r[1] for r in REFUSED])
def test_screen_refuses(proof, needle):
    screened, why = P.screen_model_proof(proof)
    assert screened is None and why
    assert needle.strip("#«") in why or needle in why or why.startswith("set_option")


@pytest.mark.parametrize("proof", ACCEPTED)
def test_screen_keeps_plain_tactic_blocks_unchanged(proof):
    assert P.screen_model_proof(proof) == (proof, None)


def test_a_column_zero_proof_is_indented_as_a_whole():
    """Relative indentation is what Lean reads, so the whole block moves; blank lines stay blank."""
    screened, why = P.screen_model_proof("constructor\n· norm_num\n\n  · linarith")
    assert why is None
    assert screened == "  constructor\n  · norm_num\n\n    · linarith"
    assert all(not ln or ln[0].isspace() for ln in screened.splitlines())


def _stmt():
    st = build_statement({"task": {"kind": "evaluate", "params": {"expr": "x"}}, "vars": [{"name": "x"}],
                          "givens": ["x - 2 = 0"], "answer_shape": "scalar"},
                         {"kind": "value", "payload": "2"})
    assert st is not None
    return st


class _Lean:
    """Every theorem fails except the one whose proof is `good`; probes and `#print axioms` pass."""

    def __init__(self, name, good):
        self.name, self.good, self.codes = name, good, []

    def run(self, code, timeout=120.0, env=-1):
        self.codes.append(code)
        if code.startswith("#print axioms"):
            return LeanResult(ok=True, infos=[f"'{self.name}' depends on axioms: [propext]"])
        if "_vacuity " in code or "_nohyp " in code or "_sat " in code:
            return LeanResult(ok=False, errors=["unsolved goals"])
        if code.endswith(":= by\n" + self.good):
            return LeanResult(ok=True, env=3)
        return LeanResult(ok=False, errors=["linarith failed"])


def test_a_refused_proof_never_reaches_lean_and_its_reason_goes_back_to_the_model(monkeypatch):
    from mathverify.llm.base import LLMResponse
    answers = iter(["norm_num\n#eval IO.Process.run {cmd := \"ls\"}", "nlinarith [sq_nonneg (x - 7)]"])
    seen_errors = []

    class _Model:
        def complete(self, system, user, **kw):
            seen_errors.append(user)
            return LLMResponse(text="", parsed={"proof": next(answers)}, provider="f", model="f")

    monkeypatch.setattr(P, "get_client", lambda family, model=None: _Model())
    st = _stmt()
    lean = _Lean(st.name, good="  nlinarith [sq_nonneg (x - 7)]")                 # the column-0 answer, indented
    r = P.prove_statement(st, use_model=True, model_attempts=2, lean=lean, tactic_timeout=45)
    assert not any("#eval" in c or "IO." in c for c in lean.codes)
    model_attempts = [a for a in r["attempts"] if a["source"] == "model"]
    assert model_attempts[0]["ok"] is False and "refused before Lean" in model_attempts[0]["errors"][0]
    assert "refused" in seen_errors[1] and "IO." in seen_errors[1]
    assert r["proved"] and r["proof"] == "  nlinarith [sq_nonneg (x - 7)]" and r["source"].startswith("model:")
