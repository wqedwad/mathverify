"""Second review of the aside reading (DECISIONS §106): each test pins an invariant, not a current output.

M3'  a name an aside binds, in EITHER orientation (`L = 25` or `25 = L`), is conflict-checked against every other
     binding of that name; two values never leave a solution-level CORRECT, whichever kind and order.
M1'  a counterexample is discarded only where a premise is undefined or non-real AT that point; a given that is
     complex by construction (it carries I) does not shield a false step about real unknowns.
R    a reminder on the variable a limit binds reads the same first and last: refuted when it keeps no point the
     limit reads, a restriction when it keeps a neighbourhood of the point, otherwise unread (it may open a case).
G    the harness's solution-level recompute reads argument_gaps: steps_not_run never counts as CORRECT."""
from __future__ import annotations

import copy

import pytest

from harness.loader import load_items, split_for_verifier
from harness.metrics import solution_verdict as record_solution_verdict
from mathverify.steps.deterministic import RESTRICTION
from mathverify.verifier import verify

from conftest import ROOT


@pytest.fixture(scope="module")
def items():
    return {it["id"]: it for it in load_items(ROOT / "evalset" / "items")}


def _step(sid, kind, claim, frm=()):
    return {"id": sid, "kind": kind, "claim": claim, "from": list(frm), "text": ""}


def _run(items, iid, add=(), at=None):
    ir, sol, _labels = split_for_verifier(items[iid])
    ir, sol = copy.deepcopy(ir), copy.deepcopy(sol)
    for k, st in enumerate(add):
        if at is None:
            sol["steps"].append(st)
        else:
            sol["steps"].insert(at + k, st)
    return verify(ir, sol)


def _entry(r, sid):
    la = next(la for la in r.layers if la.layer == "steps.refute")
    return next(e for e in la.evidence["steps"] if e["id"] == sid)


# ---- M3': both orientations of a binding are recorded and conflict-checked -----------------------------------------
@pytest.mark.parametrize("dclaim", ["L = 25", "25 = L"])
def test_a_lone_binding_in_either_orientation_still_defines(items, dclaim):
    # the control: one value, either side, is a definition (the reader's own reading), not a conflict
    r = _run(items, "ayt-lim-001", [_step("d1", "note", dclaim)])
    assert _entry(r, "d1")["account"] == "DEF" and r.solution_verdict == "CORRECT"


_DEFS = ["L = 25", "25 = L", " 25 = L ", "(25) = L"]
_OTHERS = [("conclude", "L = 4"), ("conclude", "4 = L"), ("note", "L = 4"), ("assert", "4 = L")]


@pytest.mark.parametrize("dkind", ["note", "assert", "eq"])
@pytest.mark.parametrize("dclaim", _DEFS)
@pytest.mark.parametrize("other", _OTHERS)
@pytest.mark.parametrize("order", [0, 1])
def test_two_values_for_one_name_never_leave_a_correct_solution(items, dkind, dclaim, other, order):
    steps = [_step("d1", dkind, dclaim), _step("c1", *other)]
    r = _run(items, "ayt-lim-001", steps if order == 0 else steps[::-1])
    assert r.solution_verdict != "CORRECT"


@pytest.mark.parametrize("dclaim", ["L = 4", "4 = L"])
@pytest.mark.parametrize("order", [0, 1])
def test_one_value_in_either_orientation_is_no_conflict(items, dclaim, order):
    steps = [_step("d1", "note", dclaim), _step("c1", "conclude", "L = 4")]
    r = _run(items, "ayt-lim-001", steps if order == 0 else steps[::-1])
    assert r.solution_verdict == "CORRECT"


# every other form the reader accepts as the answer restated binds its names too: a tuple of names (each name to
# its part) and a membership (the name ranges over the set). A value next to a membership is a second reading of
# the name, so it conflicts unless the set is that one value.
_OTHER_FORMS = [
    ("uni-la-003", "Q = 7", "(P, Q) = (1, 1)"), ("uni-la-003", "7 = Q", "(P, Q) = (1, 1)"),
    ("tyt-esf-001", "T = 9", "T in Interval.open(-2, 7)"), ("tyt-esf-001", "9 = T", "Contains(T, Interval.open(-2, 7))"),
    ("tyt-esf-001", "T = 3", "T in Interval.open(-2, 7)"),
    ("ayt-trig-001", "X = 5", "X in {pi/6, 5*pi/6, 7*pi/6, 11*pi/6}"),
    ("ayt-trig-001", "X = pi/6", "X in {pi/6, 5*pi/6, 7*pi/6, 11*pi/6}"),
    ("tyt-den-001", "X = 5", "X in {4}"),
]


@pytest.mark.parametrize("iid,dclaim,cclaim", _OTHER_FORMS)
@pytest.mark.parametrize("order", [0, 1])
def test_a_tuple_or_membership_conclusion_is_conflict_checked(items, iid, dclaim, cclaim, order):
    steps = [_step("d1", "note", dclaim), _step("c1", "conclude", cclaim)]
    r = _run(items, iid, steps if order == 0 else steps[::-1])
    assert r.solution_verdict != "CORRECT"


@pytest.mark.parametrize("iid,dclaim,cclaim", [
    ("uni-la-003", "Q = 1", "(P, Q) = (1, 1)"), ("uni-la-003", "1 = Q", "(P, Q) = (1, 1)"),
    ("tyt-den-001", "X = 4", "X in {4}"), ("tyt-esf-001", "T in Interval.open(-2, 7)",
                                            "Contains(T, Interval.open(-2, 7))"),
])
@pytest.mark.parametrize("order", [0, 1])
def test_the_same_binding_in_another_form_is_no_conflict(items, iid, dclaim, cclaim, order):
    # the control: one value said twice (or one set named twice) stays a definition plus the answer restated
    kind = "conclude" if " in " in dclaim else "note"
    steps = [_step("d1", kind, dclaim), _step("c1", "conclude", cclaim)]
    r = _run(items, iid, steps if order == 0 else steps[::-1])
    assert all(_entry(r, s).get("read_reason") != "conflicting_bindings_of_a_name" for s in ("d1", "c1"))
    if iid != "tyt-den-001":                   # tyt-den-001's own argument is partly read: no CORRECT to keep
        assert r.solution_verdict == "CORRECT"


# ---- M1': only a premise that is not real at the point discards a counterexample ------------------------------------
_G = ["(a + b*I)*(1 - I) = 3 + I"]
_GOOD = [("eq", "(a + b*I)*(1 - I) = (a + b) + (b - a)*I", []), ("eq", "a + b = 3", ["s1"]),
         ("eq", "b - a = 1", ["s1"]), ("eq", "a = 1", ["s2", "s3"]), ("eq", "b = 2", ["s2", "s3"])]


def _complex_given(steps, real_vars, complex_discourse):
    vs = [{"name": "a", "domain": "real"}, {"name": "b", "domain": "real"}] if real_vars else [{"name": "a"},
                                                                                                {"name": "b"}]
    ir = {"task": {"kind": "evaluate", "params": {"expr": "a"}}, "vars": vs, "givens": list(_G),
          "answer_shape": "scalar"}
    if complex_discourse:
        ir["domain_of_discourse"] = "complex"
    sol = {"claimed_answer": {"kind": "value", "payload": "1"},
           "steps": [_step(f"s{i + 1}", k, c, f) for i, (k, c, f) in enumerate(steps)]}
    return verify(ir, sol)


def _bad(k, claim, frm=None):
    s = list(_GOOD)
    s[k] = ("eq", claim, frm if frm is not None else _GOOD[k][2])
    return s


@pytest.mark.parametrize("real_vars", [True, False])
@pytest.mark.parametrize("steps", [
    _bad(3, "a = 2"), _bad(3, "a = 2", ["s1", "s2", "s3"]), _bad(2, "b - a = -1"),
    _bad(0, "(a + b*I)*(1 - I) = (a - b) + (b - a)*I"),
    _GOOD + [("eq", "(a + b)**2 = a**2 + b**2", ["s1"])], _GOOD + [("eq", "(a + b)**2 = a**2 + b**2", [])],
], ids=["a=2", "a=2-from-all", "b-a=-1", "bad-expansion", "identity-from-s1", "identity"])
def test_a_complex_given_does_not_shield_a_false_step(steps, real_vars):
    assert _complex_given(steps, real_vars, complex_discourse=False).verdict == "INCORRECT"


@pytest.mark.parametrize("real_vars", [True, False])
def test_the_true_complex_solution_is_not_refuted(real_vars):
    # the control: the true argument is never refuted (it is UNKNOWN before and after §106: the complex expansion
    # s1 is left unread under real unknowns, a completeness limit, not a soundness one)
    r = _complex_given(_GOOD, real_vars, complex_discourse=False)
    assert r.verdict != "INCORRECT" and r.argument != "refuted"


def test_a_false_real_claim_after_complex_identities_is_refuted():
    ir = {"task": {"kind": "evaluate", "params": {"expr": "1"}}, "vars": [{"name": "a", "domain": "real"}],
          "givens": [], "answer_shape": "scalar"}
    sol = {"claimed_answer": {"kind": "value", "payload": "1"},
           "steps": [_step("s1", "eq", "(a + I)*(a - I) = a**2 + 1"),
                     _step("s2", "eq", "(a + 2*I)*(1 + I) = a - 2 + (a + 2)*I"),
                     _step("s3", "eq", "a**2 + 1 = a**2 + 2", ["s1", "s2"])]}
    assert verify(ir, sol).verdict == "INCORRECT"


def test_a_premise_undefined_at_the_point_still_discards_it(items):
    # §103 M1 stays closed: x*log(x) = log(x)/(1/x) is not real at x = -1, so `x > 0` is not refuted there
    for at in (0, None):
        r = _run(items, "ayt-lim-006", [_step("r1", "assert", "x > 0")], at=at)
        assert _entry(r, "r1")["read"] == RESTRICTION
        assert "unchecked_claim_refuted" not in r.flags


@pytest.mark.parametrize("iid,claim", [("tyt-prob-001", "a > 17"), ("tyt-den-001", "x < 0")])
def test_a_false_domain_reminder_is_still_refuted(items, iid, claim):
    for at in (0, None):
        r = _run(items, iid, [_step("r1", "assert", claim)], at=at)
        assert _entry(r, "r1")["account"] == "ASIDE_REFUTED", at
        assert r.solution_verdict != "CORRECT"


# ---- R: a reminder on the limit variable is read the same wherever it stands -----------------------------------------
_LIMIT_REMINDERS = [
    # (item, claim, reading): refuted keeps no point the limit reads; restriction keeps a neighbourhood of it;
    # unread may be one case of a split (x -> 2 from one side only), so it is neither
    ("ayt-lim-001", "x > 5", "refuted"), ("ayt-lim-001", "x < 0", "refuted"),
    ("ayt-lim-006", "x > 1", "refuted"), ("ayt-lim-006", "x < 0", "refuted"),
    ("ayt-lim-004", "x < 3", "refuted"),
    ("ayt-lim-001", "x > 2", "unread"), ("ayt-lim-001", "x >= 2", "unread"), ("ayt-lim-001", "x <= 2", "unread"),
    ("ayt-lim-006", "x > 0", "restriction"), ("ayt-lim-004", "x > 3", "restriction"),
    ("ayt-lim-001", "x != 3", "restriction"), ("ayt-lim-001", "x < 3", "restriction"),
]


@pytest.mark.parametrize("kind", ["assert", "note"])
@pytest.mark.parametrize("iid,claim,reading", _LIMIT_REMINDERS)
def test_a_limit_reminder_reads_the_same_first_and_last(items, iid, claim, reading, kind):
    seen = []
    for at in (0, None):
        r = _run(items, iid, [_step("r1", kind, claim)], at=at)
        e = _entry(r, "r1")
        seen.append((r.verdict, r.argument, r.solution_verdict, e["account"], e.get("read")))
        if reading == "refuted":
            assert e["account"] == "ASIDE_REFUTED" and r.solution_verdict != "CORRECT"
        elif reading == "restriction":
            assert e.get("read") == RESTRICTION and r.solution_verdict == "CORRECT"
        else:
            assert e["account"] == "ASIDE_UNREAD" and r.solution_verdict != "CORRECT"
    assert seen[0] == seen[1]


@pytest.mark.parametrize("claim", ["x - 2 != 0", "1/(x - 2) != 0", "x != 3", "x > 5"])
def test_a_concluded_reminder_on_the_limit_variable_never_reaches_a_correct_solution_by_itself(items, claim):
    # a conclusion about x where the task binds x is not the answer and is not a restriction: never V_ASIDE
    for at in (0, None):
        r = _run(items, "ayt-lim-001", [_step("c1", "conclude", claim)], at=at)
        assert _entry(r, "c1")["account"] not in ("V_ASIDE", "RESTRICT")
        assert r.solution_verdict != "CORRECT"


# ---- G: the harness recompute reads argument_gaps ------------------------------------------------------------------
@pytest.mark.parametrize("argument", ["reaches_answer", "claims_verified", "answer_only"])
def test_steps_not_run_never_counts_as_a_correct_solution(argument):
    rec = {"verdict": "CORRECT", "argument": argument, "solution_verdict": "CORRECT",
           "argument_gaps": ["steps_not_run"]}
    assert record_solution_verdict(rec) == "UNKNOWN"
    rec["argument_gaps"] = []
    assert record_solution_verdict(rec) == "CORRECT"
    rec["argument_gaps"] = "steps_not_run"                         # malformed: fail closed
    assert record_solution_verdict(rec) == "UNKNOWN"
