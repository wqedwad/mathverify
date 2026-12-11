"""harness.align: matching the hand IR's variables to an extracted IR's, with no step consulted (§99.5).

A measurement that re-verifies the hand-structured steps against an IR the extractor wrote lost three
approvals only because the two IRs named the same quantity differently (prob-007, say-004, say-009).
The aligner accepts a renaming only when the problems themselves force it; the steps never vote.
"""
import copy

from harness.align import align, rename_solution


def _ir(vars_, givens, expr, kind="evaluate", domain="nonneg_integer", **extra):
    d = {"task": {"kind": kind, "params": {"expr": expr}},
         "vars": [{"name": v, "domain": domain} for v in vars_],
         "givens": list(givens), "unknown_of_interest": expr, "answer_shape": "scalar"}
    d.update(extra)
    return d


SAY016_HAND = _ir(["n"], ["Mod(n, 2) = 0", "n + (n + 2) + (n + 4) = 78"], "n + 4")


def test_three_names_for_one_number_align_to_the_smallest():
    x = _ir(["a", "b", "c"], ["Mod(a, 2) = 0", "b = a + 2", "c = a + 4", "a + b + c = 78"], "c")
    r = align(SAY016_HAND, x)
    assert r["status"] == "unique", r
    assert r["map"] == {"n": "a"}


def test_same_letter_for_another_quantity_is_not_aligned():
    # the extractor's n is the largest of the three, the hand IR's n the smallest
    x = _ir(["n"], ["Mod(n, 2) = 0", "(n - 4) + (n - 2) + n = 78"], "n")
    r = align(SAY016_HAND, x)
    assert r["status"] == "none", r
    assert r["identity"] == "fails"


def test_symmetric_problem_is_ambiguous():
    h = _ir(["x", "y"], ["x + y = 10", "x*y = 21"], "x**2 + y**2", domain="real")
    x = _ir(["p", "q"], ["p + q = 10", "p*q = 21"], "p**2 + q**2", domain="real")
    r = align(h, x)
    assert r["status"] == "ambiguous", r
    assert sorted(map(lambda m: tuple(sorted(m.items())), r["candidates"])) == [
        (("x", "p"), ("y", "q")), (("x", "q"), ("y", "p"))]


def test_unsatisfiable_extraction_is_rejected():
    x = _ir(["a"], ["a + 1 = 5", "a = 7"], "a")
    r = align(SAY016_HAND, x)
    assert r["status"] == "rejected"
    assert r["reason"] == "no_model"


def test_underdetermined_extraction_is_rejected():
    x = _ir(["a", "b"], ["a + b = 78"], "a")
    r = align(SAY016_HAND, x)
    assert r["status"] == "rejected"
    assert r["reason"] == "models_not_finite"


def test_limit_with_no_givens_aligns_through_the_task():
    h = {"task": {"kind": "limit", "params": {"expr": "sin(x)/x", "var": "x", "point": "0"}},
         "vars": [{"name": "x", "domain": "real"}], "givens": [], "answer_shape": "scalar"}
    x = copy.deepcopy(h)
    x["task"]["params"] = {"expr": "sin(t)/t", "var": "t", "point": "0"}
    x["vars"] = [{"name": "t", "domain": "real"}]
    r = align(h, x)
    assert r["status"] == "unique", r
    assert r["map"] == {"x": "t"}


def test_task_that_differs_is_not_aligned():
    x = _ir(["a", "b", "c"], ["Mod(a, 2) = 0", "b = a + 2", "c = a + 4", "a + b + c = 78"], "a")
    r = align(SAY016_HAND, x)       # asks for the smallest, the hand IR for the largest
    assert r["status"] == "none", r


def test_task_kind_must_match():
    x = _ir(["a"], ["Mod(a, 2) = 0", "3*a + 6 = 78"], "a + 4", kind="solve")
    r = align(SAY016_HAND, x)
    assert r["status"] == "none"
    assert r["reason"] == "task_kind_differs"


def test_identity_is_checked_for_same_names():
    r = align(SAY016_HAND, copy.deepcopy(SAY016_HAND))
    assert r["status"] == "unique" and r["map"] == {"n": "n"}
    assert r["identity"] == "holds"


def test_rename_is_simultaneous_and_word_bounded():
    sol = {"claimed_answer": {"kind": "value", "payload": "28"},
           "steps": [{"id": "s1", "claim": "x + y = 10"}, {"id": "s2", "claim": "exp(x) = xy + y"}]}
    out = rename_solution(sol, {"x": "y", "y": "x"})
    assert [s["claim"] for s in out["steps"]] == ["y + x = 10", "exp(y) = xy + x"]
    assert sol["steps"][0]["claim"] == "x + y = 10"      # the input is not changed


def test_recheck_verifies_the_renamed_solution_next_to_the_raw_one():
    import pathlib
    from harness.loader import load_items
    from harness.recheck_extracted import recheck
    root = pathlib.Path(__file__).resolve().parent.parent
    items = {it["id"]: it for it in load_items(root / "evalset" / "items") if it["id"] in ("tyt-say-004", "tyt-say-016")}
    abc = _ir(["a", "b", "c"], ["Mod(a, 2) = 0", "b = a + 2", "c = a + 4", "a + b + c = 78"], "c",
              options={"A": "24", "B": "26", "C": "28", "D": "30", "E": "32"})
    recs = [{"labels": {"id": i}, "extracted_ir": abc, "verdict": "UNKNOWN", "flags": []} for i in items]
    rows = {r["id"]: r for r in recheck(recs, items, repeat=1)}
    good, bad = rows["tyt-say-004"], rows["tyt-say-016"]
    for r in (good, bad):
        assert r["align"]["status"] == "unique" and r["align"]["map"] == {"n": "a"}
        assert r["now"]["verdict"] != "CORRECT"           # read raw, the steps name nothing
    assert good["aligned"]["verdict"] == "CORRECT"
    assert bad["aligned"]["verdict"] == "INCORRECT"       # 3*a = 74 is refuted once it is read
