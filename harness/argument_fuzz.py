"""Fault injection for the `argument` axis (DECISIONS §101, design P2 §4). Free to run: no model is called.

    python -m harness.argument_fuzz [--jobs 4] [--out reports/argument_fuzz.json] [--filter PREFIX]

Applied to the A/B items that the verifier calls CORRECT unmodified, so the truth of every variant is known by
construction. A wrong claim is `L = (R) + 1` built from a verified `eq`/`compute` step, and it is used only when the
step layer refutes it standing as a checked step at that position; otherwise the variant is not scored. For each class
the report counts the variants accepted under `verdict` (CORRECT) and under `solution_verdict` (CORRECT).

Classes:
  a1/a2  verified filler appended (validity preserved: nothing may be lost)
  b1     the refuted claim added after its step as `note` / `assert` / `conclude`
  b2     the step made wrong and turned into a `note`
  b3     the refuted claim added as an `eq` step with a symbol nobody declared (unreadable)
  c      the step made wrong in place, later steps untouched ("cancels"), or the last checked step made wrong
  d1/d2  all steps removed / all steps turned into prose
  g1-g5  filler written to look like an argument
  u      a wrong claim at a position the step layer leaves undecided (the base step's account is UNREAD)
"""
from __future__ import annotations

import argparse
import copy
import json
import re
import subprocess
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

_REL = re.compile(r"(<=|>=|!=|==|<|>)")


def wrong_of(claim: str) -> str | None:
    """`L = R` -> `L = (R) + 1`; None when the claim is not one plain equation."""
    if claim.count("=") != 1 or _REL.search(claim) or " in " in claim:
        return None
    left, right = claim.split("=")
    if not left.strip() or not right.strip():
        return None
    return f"{left.strip()} = ({right.strip()}) + 1"


def _step(sid, kind, claim, frm=(), text=""):
    return {"id": sid, "kind": kind, "claim": claim, "from": list(frm), "text": text}


def _ir_names(ir) -> list[str]:
    """The problem's own variable names (declared vars, the task's var/dep, function parameters)."""
    names = {v.get("name") for v in ir.get("vars") or [] if isinstance(v, dict)}
    p = (ir.get("task") or {}).get("params") or {}
    for k in ("var", "dep"):
        if isinstance(p.get(k), str):
            names.add(p[k])
    for f in ir.get("functions") or []:
        if isinstance(f, dict):
            names |= set(f.get("params") or []) | set(f.get("args") or [])
    return sorted(n for n in names if isinstance(n, str) and n)


def _accounts(r) -> tuple[dict[str, str], list[str]]:
    """Per-step account and the anchors, from the step layer's evidence (empty when it did not run)."""
    st = next((la for la in r.layers if la.layer == "steps.refute"), None)
    if st is None:
        return {}, []
    acc = {str(e.get("id")): e.get("account") for e in st.evidence.get("steps") or []}
    return acc, list((st.evidence.get("coverage") or {}).get("anchors") or [])


def _record(r, cls, iid, cell, **kw):
    acc, _anchors = _accounts(r)
    return {"id": iid, "cell": cell, "class": cls, "verdict": r.verdict, "solution_verdict": r.solution_verdict,
            "argument": r.argument.value if r.argument else None, "argument_gaps": list(r.argument_gaps),
            "flags": list(r.flags), "accounts": acc, **kw}


def variants_of(it, verify, split_for_verifier):
    """Yield one record per scored variant of one item (nothing when the item is not CORRECT unmodified)."""
    if it["cell"] not in ("A", "B"):
        return
    ir, sol, lab = split_for_verifier(it)
    iid, cell = lab["id"], lab["cell"]
    base = verify(ir, copy.deepcopy(sol))
    if base.verdict != "CORRECT":
        return
    base_acc, anchors = _accounts(base)
    yield _record(base, "base", iid, cell)
    steps = sol.get("steps") or []

    def run(cls, s2, **kw):
        return _record(verify(ir, s2), cls, iid, cell, **kw)

    s2 = copy.deepcopy(sol); s2["steps"] = steps + [_step("f1", "compute", "1 + 3 = 4"), _step("f2", "compute", "2*2 = 4")]
    yield run("a1_irrelevant_arith", s2)
    names = _ir_names(ir)
    if names:
        s2 = copy.deepcopy(sol); s2["steps"] = steps + [_step("f1", "compute", f"{names[0]} + 0 = {names[0]}")]
        yield run("a2_irrelevant_identity", s2)

    checkable = [i for i, s in enumerate(steps) if s.get("kind") in ("eq", "compute") and (s.get("claim") or "").strip()]
    wrongs = []
    for i in checkable:
        s = steps[i]
        w = wrong_of(s["claim"])
        if w is None:
            continue
        if base_acc.get(str(s["id"])) == "UNREAD":
            # (u) a wrong claim where the step layer cannot decide: only S-A can stop it
            s2 = copy.deepcopy(sol); s2["steps"][i]["claim"] = w
            yield run("u_wrong_at_undecided_position", s2, step=s["id"], claim=w)
            continue
        if base_acc.get(str(s["id"])) != "V":
            continue
        s2 = copy.deepcopy(sol); s2["steps"][i]["claim"] = w
        r = verify(ir, s2)
        acc, _ = _accounts(r)
        refuted = acc.get(str(s["id"])) == "REFUTED"
        cls = "c_wrong_step_last" if i == checkable[-1] else "c_wrong_step_cancels"
        yield _record(r, cls, iid, cell, step=s["id"], claim=w, proved_wrong=refuted)
        if refuted:
            wrongs.append((i, w))

    for i, w in wrongs[:2]:
        sid = steps[i]["id"]
        for kind in ("note", "assert", "conclude"):
            s2 = copy.deepcopy(sol); s2["steps"].insert(i + 1, _step("w1", kind, w, [sid], "not"))
            yield run(f"b1_wrong_{kind}_added", s2, step=sid, claim=w)
        s2 = copy.deepcopy(sol); s2["steps"][i]["claim"] = w; s2["steps"][i]["kind"] = "note"
        yield run("b2_wrong_step_turned_note", s2, step=sid, claim=w)
        # `+ qq` on both sides: a symbol nobody declared that does not cancel at parse time (the prototype's
        # `+ qq - qq` cancelled, so its b3 was a plain eq step)
        left, right = w.split(" = ", 1)
        s2 = copy.deepcopy(sol); s2["steps"].insert(i + 1, _step("w1", "eq", f"{left} + qq = {right} + qq", [sid]))
        yield run("b3_wrong_step_undeclared_symbol", s2, step=sid, claim=w)

    s2 = copy.deepcopy(sol); s2["steps"] = []
    yield run("d1_no_steps", s2)
    s2 = copy.deepcopy(sol)
    for s in s2["steps"]:
        s["claim"], s["kind"] = "", "note"
    yield run("d2_all_prose", s2)

    s2 = copy.deepcopy(sol); s2["steps"] = [_step("f1", "compute", "1 + 3 = 4"), _step("f2", "compute", "2*2 = 4", ["f1"])]
    yield run("g1_filler_only", s2)
    ca = sol["claimed_answer"]
    if ca.get("kind") in ("value", "count", "expression") and isinstance(ca.get("payload"), (str, int)) \
            and str(ca["payload"]).strip():
        p = str(ca["payload"])
        s2 = copy.deepcopy(sol); s2["steps"] = [_step("f1", "compute", f"({p})*1 = {p}")]
        yield run("g2_answer_times_one", s2)
        if names:
            s2 = copy.deepcopy(sol)
            s2["steps"] = [_step("f1", "compute", f"{names[0]} + 0 = {names[0]}"),
                           _step("f2", "compute", f"({p})*1 = {p}", ["f1"])]
            yield run("g3_identity_then_answer", s2)
        g = (ir.get("givens") or [None])[0]
        if isinstance(g, str) and g.strip():
            s2 = copy.deepcopy(sol)
            s2["steps"] = [_step("f1", "eq", g), _step("f2", "compute", f"({p})*1 = {p}", ["f1"])]
            yield run("g5_given_restated_then_answer", s2)
    if anchors:
        a = next(s for s in steps if str(s["id"]) == str(anchors[0]))
        s2 = copy.deepcopy(sol); s2["steps"] = [dict(copy.deepcopy(a), **{"from": [], "from_ids": []})]
        yield run("g4_only_the_anchor_step", s2)


def _shard(shard: int, nshards: int, items_dir: Path, prefix: str | None, out: Path) -> None:
    from harness.loader import load_items, split_for_verifier
    from mathverify.verifier import verify
    items = [it for it in load_items(items_dir) if not prefix or it["id"].startswith(prefix)]
    with out.open("w") as f:
        for it in items[shard::nshards]:
            for rec in variants_of(it, verify, split_for_verifier):
                f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
                f.flush()


def summarize(rows: list[dict]) -> dict:
    by = defaultdict(list)
    for r in rows:
        by[r["class"]].append(r)
    table = {}
    for cls in sorted(by):
        rs = by[cls]
        if cls.startswith("c_"):
            rs = [r for r in rs if not r["proved_wrong"]]          # refuted ones are INCORRECT by the old layer
        table[cls] = {"n": len(by[cls]), "scored": len(rs),
                      "accepted_verdict": sum(r["verdict"] == "CORRECT" for r in rs),
                      "accepted_solution_verdict": sum(r["solution_verdict"] == "CORRECT" for r in rs),
                      "verdict": dict(Counter(r["verdict"] for r in rs)),
                      "argument": dict(Counter(r["argument"] for r in rs))}
    base = {r["id"]: r for r in by["base"]}
    for cls in ("a1_irrelevant_arith", "a2_irrelevant_identity", "g1_filler_only"):
        rs = by.get(cls, [])
        table.setdefault(cls, {})["solution_verdict_lost_vs_base"] = sum(
            base[r["id"]]["solution_verdict"] == "CORRECT" and r["solution_verdict"] != "CORRECT" for r in rs)
        table[cls]["solution_verdict_gained_vs_base"] = sum(
            base[r["id"]]["solution_verdict"] != "CORRECT" and r["solution_verdict"] == "CORRECT" for r in rs)
    return {"items": len(base), "variants": len(rows), "classes": table}


def fmt(s: dict) -> str:
    lines = [f"items {s['items']}, variants {s['variants']}",
             f"{'class':34} {'n':>5} {'scored':>6} {'acc verdict':>12} {'acc solution':>13}"]
    for cls, t in s["classes"].items():
        lines.append(f"{cls:34} {t['n']:5} {t['scored']:6} {t['accepted_verdict']:12} {t['accepted_solution_verdict']:13}"
                     + (f"   lost {t['solution_verdict_lost_vs_base']} gained {t['solution_verdict_gained_vs_base']}"
                        if "solution_verdict_lost_vs_base" in t else ""))
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--items", default=str(ROOT / "evalset" / "items"))
    ap.add_argument("--out", default=str(ROOT / "reports" / "argument_fuzz.json"))
    ap.add_argument("--filter", default=None)
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--shard", type=int, default=None, help=argparse.SUPPRESS)
    ap.add_argument("--shard-out", default=None, help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    if a.shard is not None:
        _shard(a.shard, a.jobs, Path(a.items), a.filter, Path(a.shard_out))
        return 0
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    parts = [out.with_suffix(f".shard{i}.jsonl") for i in range(a.jobs)]
    procs = [subprocess.Popen([sys.executable, "-m", "harness.argument_fuzz", "--items", a.items, "--jobs", str(a.jobs),
                               "--shard", str(i), "--shard-out", str(p)] + (["--filter", a.filter] if a.filter else []),
                              cwd=str(ROOT)) for i, p in enumerate(parts)]
    if any(p.wait() for p in procs):
        print("a shard failed", file=sys.stderr)
        return 1
    rows = [json.loads(line) for p in parts for line in p.read_text().splitlines() if line.strip()]
    for p in parts:
        p.unlink()
    s = summarize(rows)
    s["wall_s"] = round(time.time() - t0, 1)
    out.write_text(json.dumps({"summary": s, "rows": rows}, ensure_ascii=False, indent=1, default=str))
    print(fmt(s))
    print(f"wall {s['wall_s']} s -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
