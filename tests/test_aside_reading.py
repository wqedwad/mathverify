"""Aside reading (DECISIONS §101.9): domain reminders, conclusion lines that restate the answer, and calculus asides.

A reminder (`assert x > 0`, `x != 2`) is *verified* only when the region the task declares for its variable (domain,
written conditions, task interval) entails it; it is a *restriction* (account RESTRICT: neither verified nor unread,
never an anchor) only when it bounds an operator-bound variable and excludes nothing but points where the operand is
undefined, or, for a limit, points away from the limit point. A conclusion line counts as `states_the_answer` only
when it restates the claimed answer exactly (same set, same value, degree marks only on angle targets). None of these
readings joins the premise pool; a refuted aside still means `unchecked_claim_refuted` -> UNKNOWN."""
from __future__ import annotations

import copy

import pytest

from harness.loader import load_items, split_for_verifier
from harness.run_eval import _corrupt_keys
from mathverify.steps.deterministic import ACCOUNTS, RESTRICTION, UNCHECKED_CLAIM_REFUTED, step_account
from mathverify.types import ArgumentStatus
from mathverify.verifier import verify

from conftest import ROOT


@pytest.fixture(scope="module")
def items():
    return {it["id"]: it for it in load_items(ROOT / "evalset" / "items")}


def _step(sid, kind, claim, frm=()):
    return {"id": sid, "kind": kind, "claim": claim, "from": list(frm), "text": ""}


def _run(items, iid, add=(), at=None, ir_edit=None, sol_edit=None):
    ir, sol, _labels = split_for_verifier(items[iid])
    ir, sol = copy.deepcopy(ir), copy.deepcopy(sol)
    if ir_edit is not None:
        ir_edit(ir)
    if sol_edit is not None:
        sol_edit(sol)
    for k, st in enumerate(add):
        if at is None:
            sol["steps"].append(st)
        else:
            sol["steps"].insert(at + k, st)
    return verify(ir, sol)


def _entry(r, sid):
    la = next(la for la in r.layers if la.layer == "steps.refute")
    return next(e for e in la.evidence["steps"] if e["id"] == sid)


def _summary(r, sid):
    e = _entry(r, sid)
    return r.verdict, r.argument, r.solution_verdict, e.get("account"), e.get("read")


# ---- domain reminders: verified (entailed by the declared region) ------------------------------------------------------
def test_a_reminder_entailed_by_the_declared_domain_is_verified(items):
    # tyt-prob-007: x is a positive real; `x > 0` is the declared domain itself
    r = _run(items, "tyt-prob-007", [_step("r1", "assert", "x > 0")], at=0)
    assert _summary(r, "r1") == ("CORRECT", ArgumentStatus.REACHES_ANSWER, "CORRECT", "V_ASIDE", "verified")


def test_a_reminder_on_a_positive_integer_is_entailed_only_down_to_one(items):
    ok = _run(items, "tyt-say-002", [_step("r1", "assert", "y >= 1")], at=0)
    assert _entry(ok, "r1")["account"] == "V_ASIDE"
    # `y >= 2` excludes y = 1, which the domain allows: not entailed, not a restriction (no operator binds y)
    bad = _run(items, "tyt-say-002", [_step("r1", "assert", "y >= 2")], at=0)
    assert _entry(bad, "r1")["account"] in ("ASIDE_UNREAD", "ASIDE_REFUTED")
    assert bad.solution_verdict != "CORRECT"


# ---- domain reminders: restriction (operator-bound variable) -----------------------------------------------------------
def test_a_reminder_that_only_removes_the_limit_point_is_a_restriction(items):
    r = _run(items, "ayt-lim-001", [_step("r1", "assert", "x != 2")], at=0)
    assert _summary(r, "r1") == ("CORRECT", ArgumentStatus.REACHES_ANSWER, "CORRECT", "RESTRICT", RESTRICTION)


def test_a_one_sided_reminder_on_a_two_sided_limit_is_unread_wherever_it_stands(items):
    # `x > 2` throws away the left half of a two-sided limit at 2: not implied by the problem, but it may be the case
    # the solver splits on (the right-hand limit). DECISIONS §106 (review of §103): it was unread first and refuted
    # last (the `eq` reading, after an identity step on x); it is unread at both places
    for at in (0, None):
        r = _run(items, "ayt-lim-001", [_step("r1", "assert", "x > 2")], at=at)
        assert r.verdict == "CORRECT"
        assert _entry(r, "r1")["account"] == "ASIDE_UNREAD"
        assert (r.argument, r.solution_verdict) == (ArgumentStatus.PARTLY_READ, "UNKNOWN")


def test_a_one_sided_reminder_on_its_own_side_is_a_restriction(items):
    r = _run(items, "ayt-lim-006", [_step("r1", "assert", "x > 0")], at=0)
    assert _summary(r, "r1")[3:] == ("RESTRICT", RESTRICTION)
    assert r.solution_verdict == "CORRECT"
    wrong_side = _run(items, "ayt-lim-006", [_step("r1", "assert", "x < 0")], at=0)
    assert _entry(wrong_side, "r1")["account"] != "RESTRICT"
    assert wrong_side.solution_verdict != "CORRECT"


def test_a_reminder_implied_by_the_operand_domain_is_a_restriction(items):
    base = _run(items, "ayt-int-001")
    r = _run(items, "ayt-int-001", [_step("r1", "assert", "x > 0")], at=0)
    assert _summary(r, "r1") == ("CORRECT", base.argument, "CORRECT", "RESTRICT", RESTRICTION)


def test_a_case_restriction_the_operand_does_not_imply_is_unread(items):
    # the antiderivative of x**2 lives on all reals: `x > 0` is a case restriction the problem does not imply
    def ir_edit(ir):
        ir["task"]["params"]["integrand"] = "x**2"
        ir.pop("options", None)

    def sol_edit(sol):
        sol["claimed_answer"] = {"kind": "expression", "payload": "x**3/3 + C"}
        sol["steps"] = [_step("s1", "compute", "Integral(x**2, x) = x**3/3")]
    r = _run(items, "ayt-int-001", [_step("r1", "assert", "x > 0")], at=0, ir_edit=ir_edit, sol_edit=sol_edit)
    assert r.verdict == "CORRECT"
    assert _entry(r, "r1")["account"] == "ASIDE_UNREAD"
    assert (r.argument, r.solution_verdict) == (ArgumentStatus.PARTLY_READ, "UNKNOWN")


def test_a_false_domain_reminder_is_never_accepted(items):
    # the answer is a = 16; `a > 17` is false there: read, refuted, UNKNOWN
    r = _run(items, "tyt-prob-001", [_step("r1", "assert", "a > 17", ["s4"])])
    assert r.verdict == "UNKNOWN" and UNCHECKED_CLAIM_REFUTED in r.flags
    assert _entry(r, "r1")["account"] == "ASIDE_REFUTED"
    # on a limit variable a reminder far from the limit point is neither verified nor a restriction
    r = _run(items, "ayt-lim-001", [_step("r1", "assert", "x > 5")], at=0)
    assert _entry(r, "r1")["account"] in ("ASIDE_UNREAD", "ASIDE_REFUTED")
    assert r.solution_verdict != "CORRECT"


def test_a_reminder_in_an_undeclared_symbol_stays_unread(items):
    r = _run(items, "tyt-prob-001", [_step("r1", "assert", "q > 0")])
    assert _entry(r, "r1")["account"] == "ASIDE_UNREAD"
    assert (r.argument, r.solution_verdict) == (ArgumentStatus.PARTLY_READ, "UNKNOWN")


def test_a_restriction_is_no_anchor(items):
    # with every other step removed the restriction alone does not reach the answer
    def sol_edit(sol):
        sol["steps"] = []
    r = _run(items, "ayt-lim-001", [_step("r1", "assert", "x != 2")], sol_edit=sol_edit)
    assert _entry(r, "r1")["account"] == "RESTRICT"
    assert r.argument not in (ArgumentStatus.REACHES_ANSWER, ArgumentStatus.CLAIMS_VERIFIED)


# ---- conclusion lines that restate the answer --------------------------------------------------------------------------
@pytest.mark.parametrize("claim", ["x in Interval.open(-2, 7)", "(-2 < x) & (x < 7)", "Contains(x, Interval.open(-2, 7))"])
def test_a_set_answer_restated_as_a_condition_states_the_answer(items, claim):
    r = _run(items, "tyt-esf-001", [_step("c1", "conclude", claim, ["s2"])])
    assert _summary(r, "c1") == ("CORRECT", ArgumentStatus.REACHES_ANSWER, "CORRECT", "STATES_ANSWER",
                                 "states_the_answer")


@pytest.mark.parametrize("claim", ["x in Interval.open(-2, 8)", "x in Interval(-2, 7)", "(x > -2) & (x < 70)"])
def test_a_wrong_set_restated_does_not_state_the_answer(items, claim):
    r = _run(items, "tyt-esf-001", [_step("c1", "conclude", claim, ["s2"])])
    assert _entry(r, "c1")["read"] != "states_the_answer"
    assert r.solution_verdict != "CORRECT"


def test_a_value_restated_on_the_task_object_states_the_answer(items):
    r = _run(items, "tyt-prob-001", [_step("c1", "conclude", "a = 16", ["s4"])])
    assert _entry(r, "c1")["account"] in ("STATES_ANSWER", "V_ASIDE")
    assert r.solution_verdict == "CORRECT"


def test_a_wrong_value_restated_is_refuted(items):
    r = _run(items, "tyt-prob-001", [_step("c1", "conclude", "a = 17", ["s4"])])
    assert r.verdict == "UNKNOWN" and r.solution_verdict == "UNKNOWN"
    assert _entry(r, "c1")["read"] != "states_the_answer"


@pytest.mark.parametrize("name", ["S", "C", "Answer"])
def test_a_value_restated_under_an_undeclared_name_states_the_answer(items, name):
    r = _run(items, "tyt-prob-001", [_step("c1", "conclude", f"{name} = 16", ["s4"])])
    assert _summary(r, "c1") == ("CORRECT", ArgumentStatus.REACHES_ANSWER, "CORRECT", "STATES_ANSWER",
                                 "states_the_answer")
    wrong = _run(items, "tyt-prob-001", [_step("c1", "conclude", f"{name} = 25", ["s4"])])
    assert _entry(wrong, "c1")["read"] != "states_the_answer" and wrong.solution_verdict != "CORRECT"


def test_a_conclusion_binding_a_fresh_name_restates_or_contradicts(items):
    # tyt-geo-001 asks for a length, 10: `AC = 10` binds a name with no value and was a definition; it now states the
    # answer, and `AC = 11` beside the answer 10 is left unread instead of passing as a definition
    r = _run(items, "tyt-geo-001", [_step("c1", "conclude", "AC = 10", ["s2"])])
    assert _summary(r, "c1")[2:] == ("CORRECT", "STATES_ANSWER", "states_the_answer")
    r = _run(items, "tyt-geo-001", [_step("c1", "conclude", "AC = 11", ["s2"])])
    assert _entry(r, "c1")["account"] == "ASIDE_UNREAD"
    assert _entry(r, "c1")["read_reason"] == "conclusion_contradicts_the_answer"
    assert (r.verdict, r.solution_verdict) == ("CORRECT", "UNKNOWN")


def test_a_declared_variable_that_is_not_the_task_object_does_not_state_the_answer(items):
    # tyt-say-002 asks for x + y = 9; `x = 9` names the wrong object
    r = _run(items, "tyt-say-002", [_step("c1", "conclude", "x = 9", ["s5"])])
    assert _entry(r, "c1")["read"] != "states_the_answer"
    assert r.solution_verdict != "CORRECT"


def test_degree_marks_restate_an_angle_target_only(items):
    r = _run(items, "tyt-geo-006", [_step("c1", "conclude", "C = 70°", ["s1"])])
    assert _summary(r, "c1")[3:] == ("STATES_ANSWER", "states_the_answer")
    assert r.solution_verdict == "CORRECT"
    for claim in ("C = 71°", "C = 7*pi/18"):     # a wrong angle; the right angle in radians against a degree answer
        r = _run(items, "tyt-geo-006", [_step("c1", "conclude", claim, ["s1"])])
        assert _entry(r, "c1")["read"] != "states_the_answer", claim
        assert r.solution_verdict != "CORRECT", claim


def test_degree_marks_on_a_non_angle_target_are_not_read(items):
    # tyt-geo-001 asks for a length (10); `AC = 10°` is not a restatement of it
    r = _run(items, "tyt-geo-001", [_step("c1", "conclude", "S = 10°", ["s2"])])
    assert _entry(r, "c1")["read"] != "states_the_answer"
    assert r.solution_verdict != "CORRECT"
    r = _run(items, "tyt-prob-001", [_step("c1", "conclude", "S = 16°", ["s4"])])
    assert _entry(r, "c1")["read"] != "states_the_answer"


def test_a_restatement_does_not_state_an_uncertified_answer(items):
    # a wrong claimed answer restated by its own conclusion: never CORRECT
    def sol_edit(sol):
        sol["claimed_answer"]["payload"] = "17"
    r = _run(items, "tyt-prob-001", [_step("c1", "conclude", "S = 17", ["s4"])], sol_edit=sol_edit)
    assert r.verdict != "CORRECT" and r.solution_verdict != "CORRECT"


# ---- calculus asides read as a computation -----------------------------------------------------------------------------
def test_a_true_calculus_conclusion_is_verified(items):
    r = _run(items, "ayt-int-001", [_step("c1", "conclude", "Integral(log(x), x) = x*log(x) - x", ["s2"])])
    assert _summary(r, "c1")[2:] == ("CORRECT", "V_ASIDE", "verified")


def test_a_wrong_calculus_conclusion_is_refuted(items):
    r = _run(items, "ayt-int-001", [_step("c1", "conclude", "Integral(log(x), x) = x*log(x)", ["s2"])])
    assert r.verdict == "UNKNOWN" and UNCHECKED_CLAIM_REFUTED in r.flags
    assert _entry(r, "c1")["account"] == "ASIDE_REFUTED"


# ---- invariants --------------------------------------------------------------------------------------------------------
def test_the_restriction_account_is_known():
    assert "RESTRICT" in ACCOUNTS
    for kind in ("note", "assert", "conclude"):
        for cert in (None, True, False):
            assert step_account({"kind": kind, "read": RESTRICTION}, cert) == "RESTRICT"


@pytest.mark.parametrize("iid,add", [
    ("tyt-esf-001", _step("c1", "conclude", "x in Interval.open(-2, 7)", ["s2"])),
    ("tyt-geo-006", _step("c1", "conclude", "C = 70°", ["s1"])),
    ("ayt-lim-001", _step("r1", "assert", "x != 2")),
    ("ayt-int-001", _step("r1", "assert", "x > 0")),
])
def test_key_corruption_leaves_the_aside_reading(items, iid, add):
    it = copy.deepcopy(items[iid])
    it["solution"]["steps"].append(add)
    a = verify(*split_for_verifier(it)[:2])
    b = verify(*split_for_verifier(_corrupt_keys(it))[:2])
    assert (a.verdict, a.argument, a.argument_gaps, a.solution_verdict) == \
        (b.verdict, b.argument, b.argument_gaps, b.solution_verdict)
    assert a.solution_verdict == "CORRECT"


def test_an_aside_reading_joins_no_premise_pool(items):
    # a restriction / restatement before a wrong eq step must not make it a consequence
    def sol_edit(sol):
        next(s for s in sol["steps"] if s["id"] == "s3")["claim"] = "-2*a + 120 = (88) + 1"
    r = _run(items, "tyt-prob-001", [_step("n1", "conclude", "S = 16"), _step("n2", "assert", "a > 0")], at=1,
             sol_edit=sol_edit)
    assert r.verdict == "INCORRECT"
