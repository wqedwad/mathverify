"""Re-run the deterministic layers of a finished F3 run on its own extracted IRs, with no API call.

    .venv/Scripts/python.exe -m harness.recheck_extracted [reports/f3_olcum_results.json] [--repeat 3]

A run's record keeps the IR the extractor wrote (`extracted_ir`) next to the hand-structured solution
that path A verified against it. This script verifies the same pair again with the code checked out
now: deterministic layers only (certificates, step refuter, fusion), so it costs nothing and needs no
key. It answers two questions a finished run leaves open (DECISIONS §98):

1. What a change to the deterministic layers does to that run: for every record, the step layer's
   outcome then and now, and whether a flag that forbids CORRECT now fires on an item the run
   approved. The final verdict of the run also had L4/L5, which this script does not repeat: a
   record whose recorded verdict was CORRECT and that now carries a blocking flag would be UNKNOWN.
2. Whether a step check that did not finish (`step_check_crashed`, `step_check_timed_out`) does so
   again: those records are checked `--repeat` times and every unknown step's reason is printed.
3. Whether a lost approval is the measurement's own: the hand steps name the hand IR's variables, which
   the extractor may have named otherwise. `harness.align` looks for the one renaming the two problems
   force (never the steps, §99.5); when there is one, the renamed solution is verified as well and both
   results are kept side by side (`now` raw, `aligned` renamed).

Writes `reports/recheck_extracted.json` (not committed, like every `reports/*.json`) and a summary.
"""
from __future__ import annotations

import argparse
import collections
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BLOCKING = ("step_symbols_unbound", "step_check_crashed")
WATCH = BLOCKING + ("step_check_timed_out", "step_refuted")


def _steps_layer(layers):
    for l in layers:
        name = l["layer"] if isinstance(l, dict) else l.layer
        if name == "steps.refute":
            return l
    return None


def _var_names(ir: dict) -> list[str]:
    return [v.get("name") for v in (ir or {}).get("vars") or [] if isinstance(v, dict)]


def _summarize(r) -> dict:
    st = _steps_layer(r.layers)
    ev = (st.evidence if st is not None else {}) or {}
    return {
        "verdict": r.verdict, "flags": sorted(f for f in r.flags if f in WATCH),
        "steps_verdict": st.verdict if st is not None else None,
        "unbound_symbols": ev.get("unbound_symbols", []),
        "unknown_steps": [{"id": s.get("id"), "reason": (s.get("evidence") or {}).get("reason") or s.get("reason")}
                          for s in ev.get("steps", []) if s.get("status") in ("unknown", "skipped")],
    }


def recheck(records, items, repeat: int = 3, verify=None):
    """One row per record with an extracted IR. `verify(ir, solution)` defaults to the verifier's own."""
    if verify is None:
        from mathverify.verifier import verify as _v

        def verify(ir, sol):
            return _v(ir, sol, run_steps=True)
    from harness.align import align, rename_solution
    from harness.loader import split_for_verifier
    rows = []
    for rec in records:
        ir_x = rec.get("extracted_ir")
        rid = rec.get("id") or (rec.get("labels") or {}).get("id")  # run_f3 records keep it under labels
        it = items.get(rid)
        if not ir_x or it is None:
            continue
        hand_ir, sol, _ = split_for_verifier(it)
        n = repeat if any(f in (rec.get("flags") or []) for f in ("step_check_crashed", "step_check_timed_out")) else 1
        runs = []
        for _ in range(n):
            try:
                r = verify(json.loads(json.dumps(ir_x)), json.loads(json.dumps(sol)))
            except Exception as e:  # noqa: BLE001 - reported, the sweep goes on
                runs.append({"verdict": "ERROR", "flags": [], "error": f"{type(e).__name__}: {e}"[:300]})
                continue
            runs.append(_summarize(r))
        old_st = _steps_layer(rec.get("layers") or [])
        now = runs[-1]
        al = align(hand_ir, ir_x)
        aligned = None
        if al["status"] == "unique" and any(h != x for h, x in al["map"].items()):
            try:
                aligned = _summarize(verify(json.loads(json.dumps(ir_x)), rename_solution(sol, al["map"])))
            except Exception as e:  # noqa: BLE001 - reported, the sweep goes on
                aligned = {"verdict": "ERROR", "flags": [], "error": f"{type(e).__name__}: {e}"[:300]}
        rows.append({
            "id": rid, "cell": it.get("cell"), "recorded_verdict": rec.get("verdict"),
            "recorded_flags": sorted(f for f in (rec.get("flags") or []) if f in WATCH),
            "recorded_steps": {"verdict": old_st.get("verdict"), "reason": old_st.get("reason")} if old_st else None,
            "ir_vars": _var_names(ir_x), "hand_vars": _var_names(hand_ir),
            "now": now, "repeats": runs if n > 1 else None,
            "align": {k: al.get(k) for k in ("status", "map", "reason", "identity")}
                     | {"n_candidates": len(al["candidates"])},
            "aligned": aligned,
            "approved_now_blocked": rec.get("verdict") == "CORRECT" and any(f in now["flags"] for f in BLOCKING),
        })
    return rows


def summary(rows) -> list[str]:
    out = [f"kayıt: {len(rows)}"]
    names_differ = [r["id"] for r in rows if sorted(r["ir_vars"]) != sorted(r["hand_vars"])]
    out.append(f"değişken adları el IR'ından farklı: {len(names_differ)}")
    st = collections.Counter(r["align"]["status"] for r in rows)
    out.append("ad eşleştirmesi (§99.5): " + ", ".join(f"{k}={v}" for k, v in sorted(st.items(), key=str)))
    for r in rows:
        a = r["align"]
        if r["id"] in names_differ or a["identity"] == "fails":
            got = r["aligned"]
            tail = f" -> eşleştirilmiş {got['verdict']} {got['flags']}" if got else ""
            out.append(f"- {r['id']} ({r['cell']}): {a['status']} {a['map'] or a['reason']}"
                       f" kimlik={a['identity']}; ham {r['now']['verdict']} {r['now']['flags']}{tail}")
    c = collections.Counter((r["cell"], r["recorded_verdict"]) for r in rows if "step_symbols_unbound" in r["now"]["flags"])
    out.append("step_symbols_unbound (hücre, kayıtlı karar): " + ", ".join(f"{k[0]}/{k[1]}={v}" for k, v in sorted(c.items())))
    blocked = [r for r in rows if r["approved_now_blocked"]]
    out.append(f"onaylanmış, şimdi CORRECT'i yasaklayan bayrak: {len(blocked)}")
    for r in blocked:
        out.append(f"- {r['id']} ({r['cell']}): {r['now']['flags']} {r['now'].get('unbound_symbols', [])}")
    for r in rows:
        if r["repeats"]:
            seen = [x["verdict"] + ("+" + ",".join(x["flags"]) if x["flags"] else "") for x in r["repeats"]]
            out.append(f"tekrar {r['id']} (kayıtlı {r['recorded_flags']}): {seen}")
            for x in r["repeats"]:
                for s in x.get("unknown_steps", []):
                    out.append(f"    {s['id']}: {s['reason']}")
    errors = [r for r in rows if r["now"]["verdict"] == "ERROR"]
    out.append(f"yeniden denetimi hata veren: {len(errors)}")
    for r in errors:
        out.append(f"- {r['id']}: {r['now'].get('error')}")
    changed = [r for r in rows if r["now"]["verdict"] != "ERROR"
               and (r["recorded_steps"] or {}).get("verdict") != r["now"].get("steps_verdict")]
    out.append(f"adım katmanı kararı değişen: {len(changed)} {[r['id'] for r in changed][:20]}")
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("results", nargs="?", default=str(ROOT / "reports" / "f3_olcum_results.json"))
    ap.add_argument("--repeat", type=int, default=3)
    ap.add_argument("--out", default=str(ROOT / "reports" / "recheck_extracted.json"))
    a = ap.parse_args(argv)
    sys.path[:0] = [str(ROOT), str(ROOT / "src")]
    from harness.loader import load_items
    data = json.loads(Path(a.results).read_text(encoding="utf-8"))
    records = data.get("records", data) if isinstance(data, dict) else data
    items = {it["id"]: it for it in load_items(ROOT / "evalset" / "items")}
    rows = recheck(records, items, repeat=a.repeat)
    Path(a.out).write_text(json.dumps(rows, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    for line in summary(rows):
        print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
