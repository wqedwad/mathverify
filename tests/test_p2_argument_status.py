"""P2: positive coverage (DECISIONS §101). `verdict` keeps its meaning; a second axis, `argument`, says what was read
of the written argument, and `solution_verdict` is CORRECT only when no machine-readable claim was left unread or
undecided (rule S-A of the design). One verdict change: a claim written under note/assert/conclude that the step layer
refutes when it reads it (verify-only) forbids CORRECT (`unchecked_claim_refuted`, UNKNOWN)."""
from __future__ import annotations

import copy
from collections import Counter

import pytest

from harness.loader import load_items, split_for_verifier
from harness.run_eval import _corrupt_keys
from mathverify.fuse import rules
from mathverify.steps.deterministic import ACCOUNTS, UNCHECKED_CLAIM_REFUTED, step_account
from mathverify.types import ArgumentGap, ArgumentStatus, VerificationResult
from mathverify.verifier import _ARGUMENT_NOTES, argument_status, verify

from conftest import ROOT


@pytest.fixture(scope="module")
def items():
    return {it["id"]: it for it in load_items(ROOT / "evalset" / "items")}


def _run(items, iid, mutate=None):
    ir, sol, _labels = split_for_verifier(items[iid])
    sol = copy.deepcopy(sol)
    if mutate is not None:
        mutate(sol)
    return verify(ir, sol)


def _step(sid, kind, claim, frm=()):
    return {"id": sid, "kind": kind, "claim": claim, "from": list(frm), "text": ""}


def _set_claim(sid, claim):
    def go(sol):
        next(s for s in sol["steps"] if s["id"] == sid)["claim"] = claim
    return go


# ---- the four probes on tyt-prob-001 (a + b = 30, 2a + 4b = 88; a = 16) -------------------------------------------
def test_unmodified_reaches_the_answer(items):
    r = _run(items, "tyt-prob-001")
    assert (r.verdict, r.argument, r.argument_gaps, r.solution_verdict) == \
        ("CORRECT", ArgumentStatus.REACHES_ANSWER, [], "CORRECT")


def test_filler_only_is_claims_verified(items):
    def go(sol):
        sol["steps"] = [_step("f1", "compute", "1 + 3 = 4"), _step("f2", "compute", "2*2 = 4", ["f1"])]
    r = _run(items, "tyt-prob-001", go)
    assert (r.verdict, r.argument, r.argument_gaps, r.solution_verdict) == \
        ("CORRECT", ArgumentStatus.CLAIMS_VERIFIED, ["no_anchor"], "CORRECT")


@pytest.mark.parametrize("kind", ["note", "assert", "conclude"])
def test_a_wrong_claim_under_an_unchecked_kind_forbids_correct(items, kind):
    # `-2*a + 120 = (88) + 1` is refuted when read at s3's position; before P2 it was skipped and the result CORRECT
    def go(sol):
        sol["steps"].insert(3, _step("w1", kind, "-2*a + 120 = (88) + 1", ["s3"]))
    r = _run(items, "tyt-prob-001", go)
    assert r.verdict == "UNKNOWN"
    assert UNCHECKED_CLAIM_REFUTED in r.flags
    assert r.argument == ArgumentStatus.PARTLY_READ
    assert "unchecked_kind_claim_refuted" in r.argument_gaps
    assert r.solution_verdict == "UNKNOWN"
    st = next(la for la in r.layers if la.layer == "steps.refute")
    e = next(e for e in st.evidence["steps"] if e["id"] == "w1")
    # verify-only: still skipped for every count, never a refutation of its own
    assert (e["status"], e["reason"], e["read"], e["account"]) == \
        ("skipped", "kind_not_checkable", "refuted", "ASIDE_REFUTED")
    assert st.evidence["n_refuted"] == 0 and st.verdict == "unknown"


def test_a_step_made_wrong_and_turned_into_a_note_forbids_correct(items):
    def go(sol):
        s = next(s for s in sol["steps"] if s["id"] == "s3")
        s["claim"], s["kind"] = "-2*a + 120 = (88) + 1", "note"
    r = _run(items, "tyt-prob-001", go)
    assert r.verdict == "UNKNOWN" and UNCHECKED_CLAIM_REFUTED in r.flags


def test_no_steps_is_answer_only(items):
    def go(sol):
        sol["steps"] = []
    r = _run(items, "tyt-prob-001", go)
    assert (r.verdict, r.argument, r.argument_gaps, r.solution_verdict) == \
        ("CORRECT", ArgumentStatus.ANSWER_ONLY, ["no_claim"], "CORRECT")
    assert "answer_level_only" in r.flags


def test_prose_only_is_answer_only(items):
    def go(sol):
        for s in sol["steps"]:
            s["claim"], s["kind"] = "", "note"
    r = _run(items, "tyt-prob-001", go)
    assert (r.verdict, r.argument, r.solution_verdict) == ("CORRECT", ArgumentStatus.ANSWER_ONLY, "CORRECT")


def test_undefined_symbol_step_stays_unknown(items):
    def go(sol):
        sol["steps"].insert(4, _step("w1", "eq", "b = qq + 14", ["s3"]))
    r = _run(items, "tyt-prob-001", go)
    assert r.verdict == "UNKNOWN" and "step_symbols_unbound" in r.flags
    assert r.argument == ArgumentStatus.PARTLY_READ and "claim_unread_symbol" in r.argument_gaps


def test_a_true_assert_stays_correct(items):
    def go(sol):
        sol["steps"].append(_step("t1", "assert", "a > 15", ["s4"]))
    r = _run(items, "tyt-prob-001", go)
    assert (r.verdict, r.argument, r.solution_verdict) == ("CORRECT", ArgumentStatus.REACHES_ANSWER, "CORRECT")
    st = next(la for la in r.layers if la.layer == "steps.refute")
    assert next(e for e in st.evidence["steps"] if e["id"] == "t1")["account"] == "V_ASIDE"


def test_a_case_with_a_false_assumption_leaves_the_verdict(items):
    def go(sol):
        sol["steps"].insert(0, _step("c1", "case", "a = 5"))
    r = _run(items, "tyt-prob-001", go)
    assert r.verdict == _run(items, "tyt-prob-001").verdict == "CORRECT"


def test_an_aside_reading_joins_no_premise_pool(items):
    # a true note `a = 16` before s2 would make every later step a consequence if it joined the pool; the wrong eq step
    # after it must still be refuted on the problem's own premises
    def go(sol):
        sol["steps"].insert(1, _step("n1", "note", "a = 16"))
        next(s for s in sol["steps"] if s["id"] == "s3")["claim"] = "-2*a + 120 = (88) + 1"
    r = _run(items, "tyt-prob-001", go)
    assert r.verdict == "INCORRECT" and r.first_bad_step == 4
    assert r.argument == ArgumentStatus.REFUTED and r.solution_verdict == "INCORRECT"


# ---- wrong claims at positions the checker cannot decide (design P2 §4, undecided.py) -------------------------------
@pytest.mark.parametrize("iid,sid,claim", [
    ("uni-001", "s2", "Limit(2*sqrt(x)*log(x), x, 0, '+') = (0) + 1"),
    ("tyt-den-003", "s3", "x = (3) + 1"),
])
def test_a_wrong_undecided_claim_is_partly_read(items, iid, sid, claim):
    r = _run(items, iid, _set_claim(sid, claim))
    # the verdict is the frozen one (the claim is undecided, the certificate passes); the solution is not approved
    assert r.verdict == "CORRECT"
    assert r.argument == ArgumentStatus.PARTLY_READ and "claim_undecided" in r.argument_gaps
    assert r.solution_verdict == "UNKNOWN"


# ---- filler invariance -----------------------------------------------------------------------------------------------
_FILLER_IDS = ["ayt-ana-007", "ayt-ana-009", "ayt-tur-010", "tyt-den-001", "tyt-den-003", "tyt-den-004",
               "tyt-kap-016", "tyt-say-004", "uni-001", "uni-004",                      # partly_read
               "ayt-diz-003", "tyt-geo-009", "tyt-kap-019",                             # answer_only
               "ayt-int-001", "tyt-esf-002", "uni-la-004",                              # claims_verified
               "tyt-prob-001", "ayt-ana-001", "ayt-tur-003", "tyt-esf-005"]             # reaches_answer


@pytest.mark.parametrize("iid", _FILLER_IDS)
def test_verified_filler_moves_no_solution_verdict(items, iid):
    base = _run(items, iid)

    def go(sol):
        sol["steps"] = list(sol.get("steps") or []) + [_step("f1", "compute", "1 + 3 = 4"),
                                                        _step("f2", "compute", "2*2 = 4", ["f1"])]
    r = _run(items, iid, go)
    assert r.verdict == base.verdict == "CORRECT"
    assert r.solution_verdict == base.solution_verdict
    assert (r.argument == ArgumentStatus.PARTLY_READ) == (base.argument == ArgumentStatus.PARTLY_READ)


def test_known_limit_a_true_step_with_a_wrong_justification_reaches_the_answer(items):
    # tyt-prob-018 (D): `a - b = 2` is a linear combination of the givens, its defect is in the prose; no rule over the
    # structured claims sees it (design P2 §1). Pinned so that a change here is noticed.
    r = _run(items, "tyt-prob-018")
    assert (r.verdict, r.argument, r.solution_verdict) == ("CORRECT", ArgumentStatus.REACHES_ANSWER, "CORRECT")


# ---- answer key, enum, flags -----------------------------------------------------------------------------------------
_KEY_IDS = _FILLER_IDS + ["tyt-prob-018", "ayt-ana-013", "ayt-ana-019", "uni-la-018", "ayt-tur-015", "tyt-den-013"]


@pytest.mark.parametrize("iid", _KEY_IDS)
def test_key_corruption_leaves_the_argument(items, iid):
    a = verify(*split_for_verifier(items[iid])[:2])
    b = verify(*split_for_verifier(_corrupt_keys(items[iid]))[:2])
    assert (a.verdict, a.argument, a.argument_gaps, a.solution_verdict) == \
        (b.verdict, b.argument, b.argument_gaps, b.solution_verdict)


def test_argument_status_reads_no_certificate_evidence(items):
    r = _run(items, "ayt-tur-010")
    stripped = [la if la.layer == "steps.refute" else type(la)(**{**la.to_dict(), "evidence": {"truth": "__WRONG__"}})
                for la in r.layers]
    assert argument_status(stripped, r.flags) == argument_status(r.layers, r.flags)


def test_the_enums_are_closed():
    assert [s.value for s in ArgumentStatus] == ["reaches_answer", "claims_verified", "partly_read", "answer_only",
                                                  "refuted"]
    assert sorted(g.value for g in ArgumentGap) == sorted([
        "claim_undecided", "claim_unread_symbol", "unchecked_kind_claim_unread", "unchecked_kind_claim_refuted",
        "step_check_timed_out", "steps_downgraded", "no_claim", "steps_not_run", "no_anchor"])
    # every status but the two that need no line under CORRECT has its line in the trace
    assert set(_ARGUMENT_NOTES) == set(ArgumentStatus) - {ArgumentStatus.REACHES_ANSWER, ArgumentStatus.REFUTED}


@pytest.mark.parametrize("verdict", ["CORRECT", "INCORRECT", "UNKNOWN"])
@pytest.mark.parametrize("argument", list(ArgumentStatus) + [None])
def test_solution_verdict_table(verdict, argument):
    r = VerificationResult(verdict=verdict, confidence=0.0, first_bad_step=None, layers=[], decision_trace="",
                           versions={}, argument=argument)
    want = verdict if verdict != "CORRECT" else (
        "CORRECT" if argument in (ArgumentStatus.REACHES_ANSWER, ArgumentStatus.CLAIMS_VERIFIED,
                                  ArgumentStatus.ANSWER_ONLY) else "UNKNOWN")
    assert r.solution_verdict == (want if verdict != "UNKNOWN" else "UNKNOWN")
    d = r.to_dict()
    assert d["solution_verdict"] == r.solution_verdict and d["argument"] == (argument.value if argument else None)


def test_every_account_is_known():
    for e in ({"kind": "case"}, {"kind": "note"}, {"kind": "note", "read": "verified"},
              {"kind": "conclude", "read": "states_the_answer"}, {"kind": "eq", "status": "refuted", "chosen": True},
              {"kind": "eq", "status": "skipped", "evidence": {"reason": "choice_of_a_free_symbol"}},
              {"kind": "eq", "status": "skipped", "states_answer": True}):
        for cert in (None, True, False):
            assert step_account(e, cert) in ACCOUNTS


def test_the_new_flag_blocks_a_positive():
    assert UNCHECKED_CLAIM_REFUTED in rules._BLOCK_POSITIVE_FLAGS


def test_path_b_downgraded_steps_are_partly_read(items):
    r = _run(items, "tyt-prob-001")
    a, gaps = argument_status(r.layers, r.flags, ["steps_downgraded"])
    assert a == ArgumentStatus.PARTLY_READ and gaps == ["steps_downgraded"]


# ---- 280-item regression (hand IR) -----------------------------------------------------------------------------------
_S_A = ["ayt-ana-007", "ayt-ana-009", "ayt-tur-010", "tyt-den-001", "tyt-den-002", "tyt-den-003", "tyt-den-004",
        "tyt-den-008", "tyt-kap-016", "tyt-kap-017", "tyt-say-004", "tyt-say-009", "uni-001", "uni-004"]


@pytest.fixture(scope="module")
def all_results(items):
    return {iid: (it["cell"], verify(*split_for_verifier(it)[:2])) for iid, it in items.items()}


def test_regression_verdicts_are_the_frozen_ones(all_results):
    assert len(all_results) == 280
    assert Counter((c, r.verdict) for c, r in all_results.values()) == Counter({
        ("A", "CORRECT"): 83, ("A", "UNKNOWN"): 1, ("B", "CORRECT"): 67, ("B", "UNKNOWN"): 3,
        ("C", "INCORRECT"): 84, ("D", "INCORRECT"): 41, ("D", "CORRECT"): 1})
    assert not [i for i, (_c, r) in all_results.items() if UNCHECKED_CLAIM_REFUTED in r.flags]


def test_regression_reading_the_asides_moves_no_verdict(items, all_results):
    # the verdict each item had before P2 is the one with its aside claims unread: emptied, they are prose again
    with_asides = [iid for iid, it in items.items()
                   if any(s.get("kind") in ("note", "assert", "conclude") and (s.get("claim") or "").strip()
                          for s in it["solution"].get("steps") or [])]
    assert len(with_asides) == 19

    def prose(sol):
        for s in sol["steps"]:
            if s.get("kind") in ("note", "assert", "conclude"):
                s["claim"] = ""
    for iid in with_asides:
        old = _run(items, iid, prose)
        new = all_results[iid][1]
        assert (new.verdict, new.confidence, new.first_bad_step) == (old.verdict, old.confidence, old.first_bad_step)


def test_regression_argument_counts(all_results):
    correct = {iid: r for iid, (_c, r) in all_results.items() if r.verdict == "CORRECT"}
    assert len(correct) == 151
    # design P2 §6 measured 104 / 30 / 14 / 3 with the prototype; its anchor test missed uni-009 (`E` vs `exp(1)`) and
    # uni-018 (`at(-1/s**2, s, 1/2) = -4`), which the in-loop test reads from the claim as checked: 106 / 28
    assert Counter(r.argument.value for r in correct.values()) == Counter(
        {"reaches_answer": 106, "claims_verified": 28, "partly_read": 14, "answer_only": 3})
    assert sorted(i for i, r in correct.items() if r.solution_verdict != "CORRECT") == _S_A
    assert sorted(i for i, r in correct.items() if r.argument == ArgumentStatus.ANSWER_ONLY) == \
        ["ayt-diz-003", "tyt-geo-009", "tyt-kap-019"]
    # S-A costs 14 approvals at solution level (A 8, B 6) and moves no INCORRECT
    assert Counter(all_results[i][0] for i in _S_A) == Counter({"A": 8, "B": 6})
    assert all(r.solution_verdict == "INCORRECT" for _c, r in all_results.values() if r.verdict == "INCORRECT")
