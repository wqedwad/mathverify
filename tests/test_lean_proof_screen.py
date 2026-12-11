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
    # review M5 (DECISIONS §103): ways around the first screen
    ("  exact sorryAx _ false", "sorryAx"),
    ("  exact (sorryAx _ : _)", "sorryAx"),
    ("  exact h.sorry", "sorry"),                                   # a dotted name does not hide these
    ("  exact Lean.ofReduceBool", "ofReduceBool"),
    ("  decide (native := true)", "native :="),
    ("  decide (config := { native := true })", "native :="),
    ("  decide (config := {native:=true})", "native:="),
    ("  exact by_elab do return .const ``True.intro []", "by_elab"),
    ("  stop\n  simp", "stop"),
    ("  plausible", "plausible"),
    ("  slim_check", "slim_check"),
    ("open\n  Lean in simp", "open Lean in"),
    ("  open Std in simp", "open Std in"),
    ("  open Qq in simp", "open Qq in"),
    ("  open Mathlib.Tactic in simp", "open Mathlib.Tactic in"),
    ("  open Real\n  simp", "open Real"),                           # no `in`: open for the rest of the file
    ("  open Real hiding sqrt in simp", "open Real hiding"),
    ("  open Nat (succ) in simp", "open Nat (succ)"),
    ("  norm_num\n  universe u", "universe"),
    ("  norm_num\n  @[simp] theorem_x : True := trivial", "@["),
    ("  norm_num\n  variable (h : False)", "variable"),
    ("  norm_num\n  local notation3 \"x\" => 1", "notation3"),
    ("  norm_num\n  end Foo", "end"),
    ("  unseal Nat.fib in\n  decide", "unseal"),
    ("  norm_num\n  alias foo := bar", "alias"),
    ("  norm_num\n  export Nat (succ)", "export"),
    ("  norm_num\n  noncomputable irreducible_def x : Nat := 1", "noncomputable"),
    ("  norm_num\n  proof_wanted foo : False", "proof_wanted"),
    ("  norm_num\n  add_decl_doc foo", "add_decl_doc"),
    ("  norm_num; include h", "include"),
    ("  norm_num\n  compile_inductive% Foo", "compile_inductive"),
    ("  norm_num\n  assert_not_exists Foo", "assert_not_exists"),
    ("  norm_num\n  sudo set_option trace.x true", "sudo"),
    ("  norm_num\n  #align foo bar", "#align"),
    ("  norm_num\n  #adaptation_note /-- x -/", "#adaptation_note"),
    ("  exact foo\n  where foo : False := by simp", "where"),
    ("  norm_num\n  termination_by x => x", "termination_by"),
    ("  norm_num\n  decreasing_by simp_wf", "decreasing_by"),
    ("  exact s\u200borry", "U+200B"),                              # a zero-width space splits the word
    ("  exact L\u200cean.ofReduceBool", "U+200C"),
    ("\tnorm_num\nlinarith", "U+0009"),
    ("  norm_num\r  linarith", "U+000D"),                          # a lone CR: a line break to the screen only
    ("    norm_num\n  linarith", "less indented"),                 # the second line would end the block
    ("  norm_num\n variable (h : False)", "variable"),
]

ACCEPTED = [
    "  norm_num",
    "  nlinarith [Real.sqrt_nonneg x]",
    "  rw [Nat.choose_def]\n  norm_num",
    "  simp [Finset.card_range] at *\n  exact (#s).le",          # `#s` is Finset.card notation
    "  set_option maxHeartbeats 400000 in\n  nlinarith [sq_nonneg (x - 1)]",
    "  constructor <;> intro h\n  · linarith\n  · nlinarith",
    "  exact inferInstance",
    # keywords as components of dotted names are lemma names, not keywords (review M5)
    "  simp [Nat.def]",
    "  norm_num [h.partial]",
    "  apply Function.Injective.section",
    "  simp [h.macro]",
    "  exact h.instance",
    "  exact partialSum_eq",
    "  simp [sectionLemma]",
    "  classical\n  simp",
    "  exact h.elim",
    "  open Real in\n  simp [sqrt_eq_iff]",
    "  open Real Nat in norm_num",
    "  open scoped BigOperators in\n  simp",
    "  open\n    Finset in simp [card_range]",
    "  open Classical in\n  simp",
    "  decide +kernel",
    "  nlinarith [sq_nonneg (x - 1), sq_nonneg (x + 1)]\n",
    "  constructor\n  · intro h\n    linarith\n  · intro h\n    nlinarith",
]


@pytest.mark.parametrize("proof,needle", REFUSED, ids=[f"{i}-{r[1]}" for i, r in enumerate(REFUSED)])
def test_screen_refuses(proof, needle):
    screened, why = P.screen_model_proof(proof)
    assert screened is None and why
    assert needle.strip("#«") in why or needle in why or why.startswith("set_option")


@pytest.mark.parametrize("word", P._ALWAYS_WORDS + P._FORBIDDEN_WORDS)
def test_every_banned_word_is_refused_as_a_word(word):
    # the invariant behind the lists: each word is refused standing alone, and none is refused inside a longer
    # identifier; a keyword is not refused as a component of a dotted name, an evaluator word is
    assert P.screen_model_proof(f"  exact {word} h")[0] is None
    assert P.screen_model_proof(f"  exact {word}_lemma h")[0] is not None
    assert P.screen_model_proof(f"  exact my{word} h")[0] is not None
    dotted = P.screen_model_proof(f"  exact Foo.{word} h")[0]
    assert (dotted is None) == (word in P._ALWAYS_WORDS)


@pytest.mark.parametrize("word", P._COMMAND_WORDS)
@pytest.mark.parametrize("lead", ["  norm_num\n  ", "  norm_num\n    ", "  norm_num; ", "  · ",
                                  "  set_option maxHeartbeats 1 in\n  "])
def test_every_command_word_is_refused_at_a_statement_start(word, lead):
    assert P.screen_model_proof(f"{lead}{word} foo")[0] is None
    assert P.screen_model_proof(f"  exact Foo.{word}")[0] is not None


@pytest.mark.parametrize("ns", sorted(P._OPEN_OK))
def test_open_takes_only_the_listed_namespaces(ns):
    for form in (f"  open {ns} in simp", f"  open {ns}\n    in simp", f"  open scoped {ns} in simp"):
        assert P.screen_model_proof(form)[0] is not None, form
    assert P.screen_model_proof(f"  open {ns} Lean in simp")[0] is None
    assert P.screen_model_proof(f"  open {ns}\n  simp")[0] is None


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
