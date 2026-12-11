"""Metrics (handoff §9): accuracy alone is forbidden. Reported:
positive precision, negative precision, coverage, per-cell/level/topic breakdown,
B-cell false rejection, D-cell detection, step-localisation accuracy.

Two label views are reported:
  * answer-level  (A+B+C): is the CLAIMED ANSWER right?  (D excluded: its answer is right)
  * solution-level (all cells): is the SOLUTION valid?   (D counts as invalid)

P2 (DECISIONS §101): the solution-level reading of the verifier is `solution_verdict` (CORRECT only when no
machine-readable claim was left unread or undecided). Every existing key keeps reading `verdict`, unchanged; the new
keys (`solution_level_strict`, `B_coverage_solution`, `D_false_accept_solution`, `argument_by_cell`) read
`solution_verdict` and `argument`, fail-closed: a solution-level CORRECT needs `verdict`, `argument` and the stored
`solution_verdict` to agree (`solution_verdict` below); a record without them (a run before P2) has none.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any


def _prec(tp: int, fp: int) -> float | None:
    return None if tp + fp == 0 else tp / (tp + fp)


def solution_verdict(r: dict[str, Any]) -> str:
    """The record's solution-level verdict (`VerificationResult.solution_verdict`), fail-closed: CORRECT only when the
    record's `verdict` is CORRECT, its `argument` is one under which a CORRECT is a solution-level one and its stored
    `solution_verdict` says CORRECT too (the minimum of the stored value and the recomputed one). A stored CORRECT next
    to `verdict` UNKNOWN was counted CORRECT (review A6, DECISIONS §103). INCORRECT stays INCORRECT, as in the result;
    a record written before P2 (no `argument`, no `solution_verdict`) has no solution-level CORRECT.

    The recompute also reads `argument_gaps` (review, DECISIONS §106): under a solution-level status the only gaps
    `verifier.argument_status` writes are `no_claim` (answer_only) and `no_anchor` (claims_verified), so a record
    whose gaps hold anything else (`steps_not_run`, an unread claim, ...) or are not a list is inconsistent and has no
    solution-level CORRECT, whatever its stored `argument` and `solution_verdict` say."""
    from mathverify.types import _SOLUTION_LEVEL_OK, ArgumentGap
    verdict = r.get("verdict")
    if verdict == "INCORRECT":
        return "INCORRECT"
    if verdict != "CORRECT":
        return "UNKNOWN"
    ok = {a.value for a in _SOLUTION_LEVEL_OK}
    gaps = r.get("argument_gaps")
    if not isinstance(gaps, list) or not set(gaps) <= {ArgumentGap.NO_CLAIM.value, ArgumentGap.NO_ANCHOR.value}:
        return "UNKNOWN"
    return "CORRECT" if r.get("argument") in ok and r.get("solution_verdict") == "CORRECT" else "UNKNOWN"


def summarize(records: list[dict[str, Any]]) -> dict[str, Any]:
    """records: {"labels": {...}, "verdict": str, "confidence": float, "first_bad_step": int|None}"""
    out: dict[str, Any] = {"n": len(records)}

    def block(rs: list[dict[str, Any]], label_fn, read=lambda r: r["verdict"]) -> dict[str, Any]:
        tp = fp = tn = fn = unk = 0
        for r in rs:
            truth = label_fn(r)
            v = read(r)
            if v == "UNKNOWN":
                unk += 1
            elif v == "CORRECT":
                if truth:
                    tp += 1
                else:
                    fp += 1
            else:
                if truth:
                    fn += 1
                else:
                    tn += 1
        n = len(rs)
        return {"n": n, "CORRECT_tp": tp, "CORRECT_fp": fp, "INCORRECT_tn": tn, "INCORRECT_fn": fn, "UNKNOWN": unk,
                "pos_precision": _prec(tp, fp), "neg_precision": _prec(tn, fn),
                "coverage": (n - unk) / n if n else None,
                "false_positives": [r["labels"]["id"] for r in rs if read(r) == "CORRECT" and not label_fn(r)],
                "false_negatives": [r["labels"]["id"] for r in rs if read(r) == "INCORRECT" and label_fn(r)]}

    answer_ok = lambda r: r["labels"]["cell"] in ("A", "B", "D")      # noqa: E731
    solution_ok = lambda r: bool(r["labels"]["solution_is_correct"])  # noqa: E731

    abc = [r for r in records if r["labels"]["cell"] in ("A", "B", "C")]
    out["answer_level_ABC"] = block(abc, answer_ok)
    out["solution_level_ABCD"] = block(records, solution_ok)

    by = {"cell": defaultdict(list), "level": defaultdict(list), "topic": defaultdict(list)}
    for r in records:
        for k in by:
            by[k][r["labels"][k]].append(r)
    out["by_cell"] = {c: block(rs, solution_ok) for c, rs in sorted(by["cell"].items())}
    out["by_level"] = {c: block(rs, solution_ok) for c, rs in sorted(by["level"].items())}
    out["by_topic"] = {c: block(rs, solution_ok) for c, rs in sorted(by["topic"].items())}

    b = by["cell"].get("B", [])
    d = by["cell"].get("D", [])
    out["B_false_rejection"] = (sum(1 for r in b if r["verdict"] == "INCORRECT") / len(b)) if b else None
    out["B_coverage"] = (sum(1 for r in b if r["verdict"] != "UNKNOWN") / len(b)) if b else None
    out["D_detection"] = (sum(1 for r in d if r["verdict"] == "INCORRECT") / len(d)) if d else None
    out["D_false_accept"] = (sum(1 for r in d if r["verdict"] == "CORRECT") / len(d)) if d else None
    # P2: the solution-level reading (`solution_verdict`) next to the unchanged keys above
    out["solution_level_strict"] = block(records, solution_ok, solution_verdict)
    out["B_coverage_solution"] = (sum(1 for r in b if solution_verdict(r) != "UNKNOWN") / len(b)) if b else None
    out["D_false_accept_solution"] = (sum(1 for r in d if solution_verdict(r) == "CORRECT") / len(d)) if d else None
    out["argument_by_cell"] = {c: dict(sorted(Counter(str(r.get("argument")) for r in rs).items()))
                               for c, rs in sorted(by["cell"].items())}
    loc = [r for r in records if r["labels"].get("first_bad_step") and r["first_bad_step"] is not None]
    out["step_localisation"] = {
        "n_localised": len(loc),
        "exact": (sum(1 for r in loc if r["first_bad_step"] == r["labels"]["first_bad_step"]) / len(loc)) if loc else None,
        "n_labelled": sum(1 for r in records if r["labels"].get("first_bad_step")),
    }
    # level x scope subsets used by the F1 gates
    def subset(level, topics):
        rs = [r for r in records if r["labels"]["level"] == level and r["labels"]["topic"] in topics]
        return block(rs, solution_ok) if rs else None
    out["gate_F1_TYT"] = subset("TYT", {"problemler", "sayılar", "denklem", "eşitsizlik", "fonksiyonlar", "polinom", "kümeler"})
    out["gate_F1_AYT"] = subset("AYT", {"limit", "türev", "integral", "trigonometri", "analitik geometri"})
    out["gate_F2_TYT_geometri"] = subset("TYT", {"geometri"})
    f2 = [r for r in records if r["labels"]["topic"] in {"geometri", "olasılık", "diziler", "lineer cebir"}]
    out["gate_F2_all"] = block(f2, solution_ok) if f2 else None
    return out


def fmt(x, digits=3):
    if x is None:
        return "n/a"
    if isinstance(x, float):
        return f"{x:.{digits}f}"
    return str(x)
