"""A solver's own symbol is read through its explicit definition, and never excuses an unread step (DECISIONS §99).

Two ways past `step_symbols_unbound` were measured on the branch (design review of 11 Dec 2026): a step that
names the symbol next to an IR variable without being read (`c = n + 4`) counted as a tie, and the restructurer
turned every claim with an undeclared symbol into a note, so path B never reached the flag.
"""
import copy

import pytest

from harness.loader import load_items, split_for_verifier
from mathverify.extract.restructure_llm import _sanitize_steps
from mathverify.normalize.parse import build_namespace
from mathverify.intake.structured import load_problem_ir
from mathverify.verifier import verify
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ITEMS = {it["id"]: it for it in load_items(ROOT / "evalset" / "items")}


def _say016_abc(ir: dict) -> dict:
    """tyt-say-016 as an extractor wrote it in stage 2: three named numbers, no `n`."""
    ir = copy.deepcopy(ir)
    ir["vars"] = [{"name": v, "domain": "nonneg_integer"} for v in ("a", "b", "c")]
    ir["givens"] = ["Mod(a, 2) = 0", "b = a + 2", "c = a + 4", "a + b + c = 78"]
    ir["task"] = {"kind": "evaluate", "params": {"expr": "c"}}
    ir["unknown_of_interest"] = "c"
    return ir


def _with_steps(sol: dict, *claims: str, at: int | None = None) -> dict:
    sol = copy.deepcopy(sol)
    new = [{"id": f"t{i}", "kind": "eq", "claim": c, "text": "", "from": []} for i, c in enumerate(claims, 1)]
    if at is None:
        sol["steps"] = sol["steps"] + new
    else:
        sol["steps"] = sol["steps"][:at] + new + sol["steps"][at:]
    return sol


def _steps(r):
    return next(l for l in r.layers if l.layer == "steps.refute")


def test_a_step_that_names_the_symbol_but_is_not_read_ties_nothing():
    # hole 1: `c = n + 4` once counted as the tie, every step stayed unread and the wrong `3*n = 74` was approved
    ir, sol, _ = split_for_verifier(ITEMS["tyt-say-016"])
    r = verify(_say016_abc(ir), _with_steps(sol, "c = n + 4", at=0))
    assert r.verdict != "CORRECT"
    assert "step_symbols_unbound" in r.flags


def test_a_constant_definition_reads_the_steps_after_it():
    # "n = 24" defines n; the later wrong "3*n = 74" is read as 72 = 74 and refuted
    ir, sol, _ = split_for_verifier(ITEMS["tyt-say-016"])
    s = copy.deepcopy(sol)
    s["steps"] = [{"id": "s1", "kind": "eq", "claim": "n = 24", "text": "", "from": []},
                  {"id": "s2", "kind": "eq", "claim": "3*n = 74", "text": "", "from": []},
                  {"id": "s3", "kind": "eq", "claim": "c = 28", "text": "", "from": []}]
    r = verify(_say016_abc(ir), s)
    assert r.verdict == "INCORRECT" and "step_refuted" in r.flags
    assert _steps(r).evidence["steps"][1]["read_with"] == "solver_definitions"


def test_a_definition_over_the_ir_ties_the_symbol_and_its_steps_are_checked():
    # "n = a" states n in the problem's words: the hand steps are read and the wrong one refuted
    ir, sol, _ = split_for_verifier(ITEMS["tyt-say-016"])
    r = verify(_say016_abc(ir), _with_steps(sol, "n = a", at=0))
    assert r.verdict == "INCORRECT" and "step_refuted" in r.flags
    assert "step_symbols_unbound" not in r.flags


def test_a_correct_solution_through_a_tied_definition_is_correct():
    ir, sol, _ = split_for_verifier(ITEMS["tyt-say-016"])
    s = copy.deepcopy(sol)
    s["steps"] = [{"id": "s0", "kind": "eq", "claim": "n = a", "text": "", "from": []},
                  {"id": "s1", "kind": "eq", "claim": "3*n + 6 = 78", "text": "", "from": []},
                  {"id": "s2", "kind": "eq", "claim": "3*n = 72", "text": "", "from": []},
                  {"id": "s3", "kind": "eq", "claim": "n = 24", "text": "", "from": []},
                  {"id": "s4", "kind": "eq", "claim": "c = n + 4", "text": "", "from": []}]
    r = verify(_say016_abc(ir), s)
    assert "step_symbols_unbound" not in r.flags and "step_refuted" not in r.flags


def test_a_constant_definition_alone_does_not_tie_the_symbol():
    # tyt-den-007's u is defined only in a note: "u = 3" reads u but says nothing of x
    ir, sol, _ = split_for_verifier(ITEMS["tyt-den-007"])
    r = verify(ir, sol)
    assert r.verdict == "UNKNOWN" and "step_symbols_unbound" in r.flags


def test_a_wrong_step_before_a_constant_definition_is_never_correct():
    # hole 2's companion: den-007 with the wrong "u = u**2 - 7"; the later "u = 3" does not excuse it
    ir, sol, _ = split_for_verifier(ITEMS["tyt-den-007"])
    s = copy.deepcopy(sol)
    for st in s["steps"]:
        if st.get("claim") == "u = u**2 - 6":
            st["claim"] = "u = u**2 - 7"
    s["steps"] = [{"id": "s0", "kind": "eq", "claim": "u = x - 2", "text": "", "from": []}] + s["steps"]
    r = verify(ir, s)
    assert r.verdict != "CORRECT"


def test_a_step_read_with_a_later_definition_is_verified_only_when_it_holds():
    # tyt-esf-010: "-3*c = 6" comes before "c = -2"; read with it, 6 = 6 holds, and "k = c - 3" ties c
    ir, sol, _ = split_for_verifier(ITEMS["tyt-esf-010"])
    r = verify(ir, sol)
    assert r.verdict == "CORRECT" and "step_symbols_unbound" not in r.flags
    st = {e["id"]: e for e in _steps(r).evidence["steps"]}
    assert st["s3"]["status"] == "verified" and st["s4"]["reason"] == "solver_definition"


def test_a_refuted_redefinition_is_withdrawn_not_refuted():
    # a symbol used twice for two things: "t = 2" then "t = 3" is no refutation of the solution
    ir, sol, _ = split_for_verifier(ITEMS["tyt-say-016"])
    s = copy.deepcopy(sol)
    s["steps"] = [{"id": "s1", "kind": "eq", "claim": "n = a", "text": "", "from": []},
                  {"id": "s2", "kind": "eq", "claim": "t = 2", "text": "", "from": []},
                  {"id": "s3", "kind": "eq", "claim": "t = 3", "text": "", "from": []},
                  {"id": "s4", "kind": "eq", "claim": "c = 28", "text": "", "from": []}]
    r = verify(_say016_abc(ir), s)
    assert "step_refuted" not in r.flags and r.verdict != "CORRECT"
    assert _steps(r).evidence["steps"][2]["reason"] == "redefinition_of_a_solver_symbol"


def test_restructuring_keeps_a_claim_with_an_undeclared_symbol():
    # hole 2: path B turned "3*n = 74" into a note, so the flag never saw it
    ir, sol, _ = split_for_verifier(ITEMS["tyt-say-016"])
    ns = build_namespace(load_problem_ir(_say016_abc(ir)))
    out, notes = _sanitize_steps(copy.deepcopy(sol), ns)
    assert [s["kind"] for s in out["steps"]] == [s["kind"] for s in sol["steps"]]
    assert all(s["claim"] for s in out["steps"])
    assert notes == []


def test_restructuring_still_downgrades_a_malformed_claim():
    ir, sol, _ = split_for_verifier(ITEMS["tyt-say-016"])
    ns = build_namespace(load_problem_ir(ir))
    s = _with_steps(sol, "3*n = = 74")
    out, notes = _sanitize_steps(s, ns)
    assert out["steps"][-1]["kind"] == "note" and len(notes) == 1


def test_a_sanitized_path_b_solution_with_another_vocabulary_is_not_correct():
    ir, sol, _ = split_for_verifier(ITEMS["tyt-say-016"])
    abc = _say016_abc(ir)
    out, _ = _sanitize_steps(copy.deepcopy(sol), build_namespace(load_problem_ir(abc)))
    assert verify(abc, out).verdict != "CORRECT"


def _diz008(claim: str):
    ir, sol, _ = split_for_verifier(ITEMS["ayt-diz-008"])
    s = copy.deepcopy(sol)
    s["steps"][0]["claim"] = claim
    return verify(ir, s)


def test_the_general_term_of_the_task_sequence_is_read():
    # ayt-diz-008: "a(n) = 3*n + 2" names the problem's own sequence; it is proved by induction, not left unread
    r = _diz008("a(n) = 3*n + 2")
    assert r.verdict == "CORRECT" and "step_symbols_unbound" not in r.flags
    assert _steps(r).evidence["steps"][0]["status"] == "verified"


def test_a_wrong_general_term_is_refuted_at_an_index():
    r = _diz008("a(n) = 3*n + 1")
    assert r.verdict == "INCORRECT" and "step_refuted" in r.flags


# The task's own sequence name is no solver symbol (DECISIONS §99.7). Before §99 a step relating terms at a
# symbolic index was "tied" because it also named the IR's variable `n`; §99 dropped that tie and left the
# task's recurrence restated by the solver unread, so a correct solution lost its CORRECT.
_SEQ_IR = {"task": {"kind": "recurrence_term", "params": {"recurrence": "a(n) = a(n-1) + 2*a(n-2)",
                                                          "initial": {"1": "1", "2": "3"}, "index": 6, "var": "n"}},
           "vars": [{"name": "n", "domain": "positive_integer"}], "givens": [], "answer_shape": "scalar"}


@pytest.mark.parametrize("claim,step_status,verdict", [
    ("a(n) = a(n-1) + 2*a(n-2)", "verified", "CORRECT"),     # the recurrence itself
    ("a(n+2) = a(n+1) + 2*a(n)", "verified", "CORRECT"),     # shifted
    ("a(n) - a(n-1) = 2*a(n-2)", "verified", "CORRECT"),     # rearranged
    ("a(n) = a(n-1) + 3*a(n-2)", "refuted", "INCORRECT"),    # fails at n = 3: 5 != 3 + 3
    ("a(n) = 2*a(n-1) + 1", "refuted", "INCORRECT"),         # holds at n = 2, fails at n = 3
])
def test_a_relation_among_terms_of_the_task_sequence_is_read(claim, step_status, verdict):
    sol = {"claimed_answer": {"kind": "value", "payload": "43"}, "steps": [{"id": "s1", "kind": "eq", "claim": claim}]}
    r = verify(_SEQ_IR, sol)
    assert _steps(r).evidence["steps"][0]["status"] == step_status
    assert r.verdict == verdict
    assert "step_symbols_unbound" not in r.flags
