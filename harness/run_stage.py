"""One stage of the F3/F4 measurement under the Anthropic-only configuration (DECISIONS §96), with its fixed flags.

    python -m harness.run_stage 0        # smoke: 1 item, cap 1 USD
    python -m harness.run_stage 1        # calibration: 20 items (balanced, seed 20261210), cap 5 USD

The stage's flags, cap, tag and cache directory come from `STAGES`, so a run cannot drift from the decision by a
mistyped flag. The model environment is set here unless already set to the same value; a different value already in
the environment stops the run (the decision names the models, a stale shell variable must not replace them). The
API key is never read or printed here: it comes from the project-root `.env` or the environment, as for every run.

After the run the stage's own pass check is printed (stage 0: both judges returned a score, the served models are the
two requested ids, no served-model mismatch, no item outside the measurement). Stages 2-4 are decided after the
calibration report (§96 item 5) and are added then.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

ENV = {
    "MATHVERIFY_FAMILY_PROFILE": "anthropic_only",
    "MATHVERIFY_ANTHROPIC_MODEL": "claude-opus-5-5",
    "MATHVERIFY_ANTHROPIC_B_MODEL": "claude-fable-5-2",
}
CACHE_ROOT = ROOT / "olcum_cache"
STAGES = {
    "0": {"tag": "f3_duman", "cache": "s0", "resume": False,
          "argv": ["--limit", "1", "--workers", "1", "--max-cost", "1"]},
    "1": {"tag": "f3_kalib", "cache": "s123", "resume": False,
          "argv": ["--sample", "20", "--seed", "20261210", "--workers", "3", "--pathb", "--no-l6", "--max-cost", "5"]},
}


def set_env(environ=os.environ) -> list[str]:
    """Set the decision's model environment. Returns the conflicts (a variable already set to another value)."""
    conflicts = []
    for k, v in ENV.items():
        cur = (environ.get(k) or "").strip()
        if cur and cur != v:
            conflicts.append(f"{k}={cur} is set, the decision (DECISIONS §96) says {v}: unset it or run by hand")
        else:
            environ[k] = v
    return conflicts


def stage_argv(stage: str, out: Path) -> tuple[list[str], Path]:
    st = STAGES[stage]
    cache = CACHE_ROOT / st["cache"]
    argv = [*st["argv"], "--tag", st["tag"], "--out", str(out)]
    if st["resume"]:
        argv.append("--resume-cache")
    return argv, cache


def stage0_check(summary: dict, records: list[dict]) -> list[str]:
    """What stage 0 must show before stage 1 is run (§96 item 5)."""
    problems = []
    served = set(summary.get("served_models") or {})
    want = {ENV["MATHVERIFY_ANTHROPIC_MODEL"], ENV["MATHVERIFY_ANTHROPIC_B_MODEL"]}
    if summary.get("served_mismatches"):
        problems.append(f"served-model mismatches: {summary['served_mismatches']}")
    from mathverify.llm.base import canonical_model
    if not want <= {canonical_model(m) for m in served}:
        problems.append(f"served models {sorted(served)} do not include both requested ids {sorted(want)}")
    if not records:
        problems.append("no item ran")
    for r in records:
        sc = r.get("judge_scores") or {}
        if set(sc) != {"anthropic", "anthropic_b"} or any(v is None for v in sc.values()):
            problems.append(f"{r['labels']['id']}: judge scores {sc} (both judges must score)")
        if r.get("error") or r.get("fatal"):
            problems.append(f"{r['labels']['id']}: {r.get('error') or r.get('fatal')}")
    if summary.get("aborted"):
        problems.append(f"stopped: {summary['aborted']}")
    return problems


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 1 or args[0] not in STAGES:
        print(f"usage: python -m harness.run_stage {{{','.join(STAGES)}}}", file=sys.stderr)
        return 2
    stage = args[0]
    conflicts = set_env()
    if conflicts:
        for c in conflicts:
            print("!! " + c, flush=True)
        return 2
    out = ROOT / "reports"
    run_argv, cache = stage_argv(stage, out)
    cache.mkdir(parents=True, exist_ok=True)
    os.environ["MATHVERIFY_LLM_CACHE_DIR"] = str(cache)
    print(f"aşama {stage}: run_f3 {' '.join(run_argv)}  (önbellek {cache})", flush=True)
    from harness import run_f3
    try:
        run_f3.main(run_argv)
    except SystemExit as e:
        if e.code not in (0, None):
            return int(e.code) if isinstance(e.code, int) else 1
    res = json.loads((out / f"{STAGES[stage]['tag']}_results.json").read_text(encoding="utf-8"))
    if stage == "0":
        problems = stage0_check(res["summary"], res["records"])
        print("\nAŞAMA 0 " + ("GEÇTİ" if not problems else "GEÇMEDİ:\n- " + "\n- ".join(problems)), flush=True)
        return 0 if not problems else 1
    print(f"\nAşama {stage} bitti: defter ${res['summary'].get('spent_usd')}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
