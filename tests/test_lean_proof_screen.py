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


# --- DECISIONS §106 (review M5 residuals): the screen reads Lean tokens, not regex matches over raw text ---

# Each of these got past the §103 screen. Lean's lexer reads `0sorry` as a number then `sorry`, `h.2sorry` as a
# projection then `sorry`, `sorryᵀ` as one identifier, and a keyword after `..` or mid-line as a keyword.
BYPASSES_106 = [
    ('  exact (fun (_ : Nat) (h : False) => h) 0sorry', 'sorry'),
    ('  exact h.2sorry', 'sorry'),
    ('  exact sorryᵀ', 'sorry'),
    ('  exact sorryᶜ', 'sorry'),
    ('  exact 1admit', 'admit'),
    ('  exact foo ..def x := 1', 'def'),
    ('  exact rfl ..macro "a" : term => `(1)', 'macro'),
    ('  exact rfl ..instance : Foo := ⟨⟩', 'instance'),
    ('  exact foo ..theorem x : False := by simp', 'theorem'),
    ('  exact foo 5.theorem x : False := by simp', 'theorem'),
    ('  exact h.1.def', 'def'),
    ('  simp universe u', 'universe'),
    ('  rfl export Lean (reduceBool)', 'export'),
    ('  trivial variable (h : False)', 'variable'),
    ('  simp <;> export Lean (reduceBool)', 'export'),
    ('  (universe u)', 'universe'),
    ('  exact by universe u', 'universe'),
    ('  simp /- -/ universe u', 'universe'),
    ('  simp\n/- x -/ universe u', 'universe'),
    ('  decide (config := { native /- -/ := true })', 'native'),
    ('  decide (config := { native\n := true })', 'native'),
    ('  decide (config := ⟨false, true, true, false⟩)', 'config'),
    ('  exact (sorryAx _ : _) -- "', 'sorryAx'),
    ('  exact "sorry".length', 'string'),
    ('  exact eval% 1', 'eval%'),
    ('  exact lcProof', 'lcProof'),
    ('  exact reduceBool foo', 'reduceBool'),
    ('  simp\n  # eval 1', '#'),
    ('  exact _root_.sorryAx _', 'sorryAx'),
    ('  exact Lean.Elab.foo', 'Lean.'),
    ('  openᵀ Lean in simp', 'open'),
    ('  set_optionᵀ pp.all true in simp', 'set_option'),
    ('  simp #sample Nat', '#sample'),
    ('  simp\n  # test foo', '#'),
]

# Proofs the old and the new screen must both pass (the §103 review corpus): keywords as parts of dotted
# names or longer identifiers, `#s` card notation, `in` inside terms, comments.
PLAIN_CORPUS = [
    'simp [Nat.def]',
    'exact h.partial',
    'exact Function.Injective.section h',
    'simp [h.macro]',
    'open Real in\nsimp [Real.sqrt_eq_iff]',
    'open scoped BigOperators Real in simp',
    'open Real\n  Nat in\n  simp',
    'norm_num',
    'nlinarith [sq_nonneg (x - 1), sq_nonneg (x + 1)]',
    'rcases h with ⟨x, hx⟩\n· simp [hx]\n· exact absurd hx (by decide)',
    'calc a = b := by ring\n  _ = c := by simp',
    'simp [Finset.card_range]\nshow #s = 3\nrfl',
    'have := fun x => x\nsimp at this',
    'intro x hx\nexact hx',
    'exact h.end',
    'simp [intersection_comm]',
    'simp [local_foo, universe_bar]',
    'simp [Finset.sum_congr rfl fun x hx => by simp at hx; omega]',
    'intro x hx\n  simp at hx',
    'unfold f\nsimp [definition]',
    'haveI := inferInstanceAs (Fintype (Fin 3))\nsimp',
    'exact mod_cast h',
    '-- reduce to the linear case\nlinarith',
    'set_option maxHeartbeats 400000 in\nnlinarith [h]',
    'decide',
    'field_simp\nring',
    'simp [h.where]',
    'exact h.stop',
    'simp [nonstop]',
    'classical\nexact foo',
    'simp [intervalIntegral.integral_const]',
    'exact localVar',
    'intro endpoint\nsimp',
    'open Classical in\nexact foo',
    'exact (by simp : x ∈ s)',
    'refine fun i _ => ?_\nsimp',
    'ext x\nsimp [Set.mem_def]',
    '    simp\n    ring',
    'simp\n',
    'simp\r\nring',
    'exact (let y := 1; y + x = x + 1 ▸ by ring)',
    'obtain ⟨x, hx⟩ := h\nexact ⟨x, hx⟩',
    'simp [h.private]',
    'rw [Set.image_univ] at h ⊢',
    'simp only [Finset.mem_range] at hx ⊢\nomega',
    'simp [Finset.sum_range_succ]\n  -- ∑ i in range n\n  ring',
    'have : ∑ i in Finset.range 3, i = 3 := by decide\nsimpa using this',
    'have : ∑ i ∈ Finset.range 3, i = 3 := by decide\nsimpa using this',
    'simp [include_foo]',
    'exact h.omit',
    'exact variableChange h',
    'have h : (2 : ℝ) > 0 := by norm_num\npositivity',
    'rw [Real.sqrt_eq_iff_mul_self_eq] <;> norm_num',
    'exact main_theorem h',
    'exact Foo.lemma h',
    'simp [counterexample]',
    'exact Foo.instance',
    'simp [important]',
    'exact h.structure',
    'exact Module.class',
    'simp [infix_foo]',
    'simp [h.native]',
    'constructor\n· simp\n· intro h\n  simp [h]',
    'set y := x + 1 with hy\nomega',
    'conv in x + 1 => rw [add_comm]',
    'simp at h\nexact h',
    'rw [foo] at h',
    'simp [external]',
    'exact le_of_lt (lt_of_le_of_lt h.1 h.2)',
    'simp [show #(Finset.range 3) = 3 from rfl]',
]


@pytest.mark.parametrize("proof,needle", BYPASSES_106, ids=[f"{i}" for i in range(len(BYPASSES_106))])
def test_the_106_bypasses_are_refused(proof, needle):
    screened, why = P.screen_model_proof(proof)
    assert screened is None and why, proof
    # the same proof without its leading indentation is refused too (the screen indents a column-0 proof itself)
    assert P.screen_model_proof(proof.lstrip(" "))[0] is None


@pytest.mark.parametrize("proof", PLAIN_CORPUS)
def test_the_plain_corpus_passes_the_token_screen(proof):
    screened, why = P.screen_model_proof(proof)
    assert why is None and screened is not None, (proof, why)


def test_every_ladder_tactic_passes_the_screen():
    ladders = [P.TACTIC_LADDER, P.IFF_LADDER, P.EQUATION_OF_LADDER, P.INEQ_LADDER, P.MATRIX_LADDER, P.COUNT_LADDER,
               P.SUM_LADDER, P.INTEGRAL_LADDER, P.EXTREMUM_LADDER]
    refused = [(t, P.screen_model_proof(t)[1]) for lad in ladders for t in lad if P.screen_model_proof(t)[1]]
    assert refused == []


@pytest.mark.parametrize("text", ["/- never closed", "/- a /- nested -/", "exact \"open"])
def test_an_unterminated_comment_or_string_is_refused(text):
    assert P.screen_model_proof("  " + text)[0] is None
