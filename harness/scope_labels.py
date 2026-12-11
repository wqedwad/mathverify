"""Pre-registered scope labels for the F3/F4 measurement (plan §2.6, panel F2).

    python -m harness.scope_labels            # write evalset/scope_labels.json
    python -m harness.scope_labels --check    # exit 1 if the committed file differs from a fresh computation

The label of an item is fixed BEFORE the paid run and committed, so a false approval cannot be moved to "out of
scope" after the result is known. The rule is mechanical and uses only the offline verifier on the hand-written IR
(no LLM, no result of the paid run):

* A question is in scope when the deterministic verifier, given the question's hand-written IR, decides the answer
  level of every one of its A/B/C items as labelled (A, B -> CORRECT; C -> INCORRECT). That is plan §1's "task type and
  answer form within the scope": the certifiers cover the task kind and the answer shape.
* Every item of an in-scope question is in scope, D included. An out-of-scope item that receives CORRECT is still a
  false approval (plan §1); the label only fixes the denominator of the in-scope endpoint.
* A D item additionally records what the deterministic step layer does with the hand-written IR: `step_refuted`
  (the bad step is refuted without any LLM) or `answer_only` (it is not; detecting it is left to L4/L5/path b/L6).
  A CORRECT on an `answer_only` D item is a false approval like any other; the note only says it was foreseeable.
* `tyt-prob-018` (plan §2.6) is not in the leak-free sample; if it is run it counts as a known false approval.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT, ROOT / "src"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

LABELS_PATH = ROOT / "evalset" / "scope_labels.json"
EXPECTED = {"A": "CORRECT", "B": "CORRECT", "C": "INCORRECT"}


def leak_free(items: list[dict]) -> list[dict]:
    """The items `run_f3` measures by default (no exemplar, no item sharing an exemplar's question)."""
    from mathverify.extract import EXEMPLAR_IDS
    from harness.run_f3 import _question_key, exemplar_questions
    exq = exemplar_questions(items)
    return [it for it in items
            if it["id"] not in EXEMPLAR_IDS and _question_key(it.get("question_tr")) not in exq]


def compute(items: list[dict], verdict_of=None) -> dict:
    """The label document for `leak_free(items)`. `verdict_of(item) -> (verdict, flags)` defaults to the offline
    verifier on the item's hand-written IR (tests inject a stub)."""
    from harness.run_f3 import _question_key
    if verdict_of is None:
        from harness.loader import split_for_verifier
        from harness.run_eval import run_one

        def verdict_of(it):
            ir, sol, _ = split_for_verifier(it)
            r = run_one(ir, sol)
            return r["verdict"], list(r.get("flags") or [])

    sample = sorted(leak_free(items), key=lambda it: it["id"])
    by_q: dict[str, list[dict]] = defaultdict(list)
    seen = {}
    for it in sample:
        q = _question_key(it.get("question_tr"))
        v, flags = verdict_of(it)
        seen[it["id"]] = (v, flags)
        by_q[q].append(it)
    labels = {}
    for q, group in by_q.items():
        misses = [f"{it['id']}:{seen[it['id']][0]}" for it in group
                  if it["cell"] in EXPECTED and seen[it["id"]][0] != EXPECTED[it["cell"]]]
        has_abc = any(it["cell"] in EXPECTED for it in group)
        in_scope = has_abc and not misses
        reason = ("hand IR decides every A/B/C item as labelled" if in_scope else
                  "no A/B/C item in the sample" if not has_abc else "hand IR: " + ", ".join(misses))
        for it in group:
            lab = {"cell": it["cell"], "in_scope": in_scope, "reason": reason}
            if it["cell"] == "D":
                v, flags = seen[it["id"]]
                lab["deterministic_step"] = ("step_refuted" if v == "INCORRECT" and "step_refuted" in flags
                                             else "answer_only")
            labels[it["id"]] = lab
    n_in = sum(1 for x in labels.values() if x["in_scope"])
    d = [x for x in labels.values() if x["cell"] == "D"]
    return {
        "rule": "harness/scope_labels.py docstring (plan §2.6, panel F2)",
        "items": len(labels), "questions": len(by_q), "in_scope": n_in,
        "d_items": len(d), "d_step_refuted": sum(1 for x in d if x["deterministic_step"] == "step_refuted"),
        "labels": dict(sorted(labels.items())),
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args(argv)
    from harness.loader import load_items
    doc = compute(load_items(ROOT / "evalset" / "items"))
    text = json.dumps(doc, ensure_ascii=False, indent=1) + "\n"
    if args.check:
        ok = LABELS_PATH.exists() and LABELS_PATH.read_text(encoding="utf-8") == text
        print("kapsam etiketleri " + ("güncel" if ok else "GÜNCEL DEĞİL"))
        return 0 if ok else 1
    LABELS_PATH.write_text(text, encoding="utf-8")
    print(f"{LABELS_PATH.relative_to(ROOT)}: {doc['items']} öğe, {doc['questions']} soru, kapsam içi {doc['in_scope']}; "
          f"D {doc['d_items']} (deterministik adım çürütmesi {doc['d_step_refuted']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
