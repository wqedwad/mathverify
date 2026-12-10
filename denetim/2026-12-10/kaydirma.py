"""Diagnostic only (DECISIONS §95, symbol decision A): how many of the recorded K4 solutions that the
verifier rejects although their final answer is proved right are rejected only because the solver gave
an IR symbol another meaning (e.g. the largest of three consecutive even numbers where the IR's `n`
is the smallest)?

    PYTHONUTF8=1 .venv/bin/python denetim/2026-12-10/kaydirma.py [--kmax 10] [--out file.json]

For every K4 record (Muse Spark 1.3, reports/arsiv/2026-09-28/solver_meta_results.json) whose verdict
is INCORRECT and whose answer label is `right`, each integer-domain IR variable v is replaced in every
step claim by (v + k), k in [-kmax, kmax] \\ {0}, and the solution is verified again. A record counts
as a symbol-meaning collision when some k turns the verdict into CORRECT. Nothing here changes a
verdict of the product; the count goes into the F3/F4 report as its own class. No LLM, no cost.
Kept out of pyflakes and pytest like the rest of denetim/.
"""
from __future__ import annotations

import argparse
import copy
import json
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
K4 = REPO / "reports" / "arsiv" / "2026-09-28" / "solver_meta_results.json"
INTEGER_DOMAINS = {"integer", "nonneg_integer", "positive_integer", "natural"}


def _shift(sol: dict, var: str, k: int) -> dict:
    out = copy.deepcopy(sol)
    pat = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(var)}(?![A-Za-z0-9_(])")
    for st in out.get("steps") or []:
        if st.get("claim"):
            st["claim"] = pat.sub(f"({var}{k:+d})", st["claim"])
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--kmax", type=int, default=10)
    ap.add_argument("--out", default=None)
    args = ap.parse_args()
    sys.path.insert(0, str(REPO / "src"))
    sys.path.insert(0, str(REPO))
    from harness.loader import split_for_verifier
    from harness.run_solver import answer_label
    from mathverify.verifier import verify

    records = json.loads(K4.read_text(encoding="utf-8"))["records"]
    items = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in (REPO / "evalset" / "items").glob("*.json")}
    rows = []
    for rec in records:
        sol = rec.get("solution")
        if not sol or rec["id"] not in items:
            continue
        ir, key_solution, labels = split_for_verifier(items[rec["id"]])
        v = verify(ir, sol)
        if v.verdict != "INCORRECT":
            continue
        gold_kind = (key_solution.get("claimed_answer") or {}).get("kind") or "value"
        label = answer_label(ir, sol, labels["gold_answer"], gold_kind)[0]
        row = {"id": rec["id"], "label": label, "first_bad_step": v.first_bad_step, "shifts": {}}
        if label == "right":
            for var in [x["name"] for x in ir.get("vars") or [] if x.get("domain") in INTEGER_DOMAINS]:
                for k in range(-args.kmax, args.kmax + 1):
                    if k:
                        verdict = verify(ir, _shift(sol, var, k)).verdict
                        if verdict != "INCORRECT":
                            row["shifts"][f"{var}{k:+d}"] = verdict
        row["collision"] = any(x == "CORRECT" for x in row["shifts"].values())
        rows.append(row)
        print(row, flush=True)
    rejected_right = [r for r in rows if r["label"] == "right"]
    n_col = sum(r["collision"] for r in rejected_right)
    print(f"K4 INCORRECT: {len(rows)}; cevabı kanıtlı doğru: {len(rejected_right)}; simge-anlamı çakışması: {n_col}")
    if args.out:
        Path(args.out).write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
