"""One stage of the F3/F4 measurement under the Anthropic-only configuration (DECISIONS §96), with its fixed flags.

    python -m harness.run_stage 0        # smoke: 1 item, cap 1 USD
    python -m harness.run_stage 1        # calibration: 20 items (balanced, seed 20261210), cap 5 USD
    python -m harness.run_stage 2        # F3: the 139 leak-free items, cap 16 USD (DECISIONS §97)

The stage's flags, cap, tag and cache directory come from `STAGES`, so a run cannot drift from the decision by a
mistyped flag. The model environment is set here unless already set to the same value; a different value already in
the environment stops the run (the decision names the models, a stale shell variable must not replace them). The
API key is never read or printed here: it comes from the project-root `.env` or the environment, as for every run.

After the run the stage's own pass check is printed (stage 0: both judges returned a score, the served models are the
two requested ids, no served-model mismatch, no item outside the measurement). Stage 2 starts only on a clean
tracked tree (the measured commit is printed first) and with the committed scope labels up to date
(`harness.scope_labels --check`); afterwards it prints the false approvals by the labels and the steps whose check did
not finish. Stages 3-4 are added after the stage 2 report.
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
    "2": {"tag": "f3_olcum", "cache": "s123", "resume": True,
          "argv": ["--workers", "3", "--pathb", "--no-l6", "--max-cost", "16"]},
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


def frozen_commit(root: Path = ROOT) -> tuple[str | None, list[str]]:
    """(HEAD, changed tracked files). Plan §2.1: the measured code is one commit; untracked files (reports, caches)
    do not count."""
    import subprocess
    try:
        head = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True,
                              check=True).stdout.strip()
        dirty = subprocess.run(["git", "-C", str(root), "status", "--porcelain", "--untracked-files=no"],
                               capture_output=True, text=True, check=True).stdout.splitlines()
    except (OSError, subprocess.CalledProcessError) as e:
        return None, [f"git: {e}"]
    return head, dirty


def stage2_check(records: list[dict], labels: dict) -> list[str]:
    """The lines stage 2 prints after the run: false approvals counted by the committed labels (plan §2.6: a label
    is never changed after the run), and the items where a step's check did not finish (DECISIONS §97)."""
    lab = labels["labels"]
    lines = []
    missing = [r["labels"]["id"] for r in records if r["labels"]["id"] not in lab]
    if missing:
        lines.append(f"etiketsiz öğe: {missing}")
    neg = [r for r in records if r["labels"].get("solution_is_correct") is False]
    fa = [r for r in neg if r.get("verdict") == "CORRECT"]
    fa_in = [r for r in fa if lab.get(r["labels"]["id"], {}).get("in_scope")]
    lines.append(f"yanlış onay (öğe): {len(fa)}/{len(neg)}; kapsam içi {len(fa_in)}")
    for r in fa:
        i = r["labels"]["id"]
        lines.append(f"- {i} ({r['labels'].get('cell')}, el IR'ıyla adım denetimi: "
                     f"{lab.get(i, {}).get('deterministic_step', '-')})")
    for flag in ("step_check_crashed", "step_check_timed_out"):
        hit = [r["labels"]["id"] for r in records if flag in (r.get("flags") or [])]
        lines.append(f"{flag}: {len(hit)}" + (f" {hit}" if hit else ""))
    return lines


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
    labels = None
    if stage == "2":
        head, dirty = frozen_commit()
        if head is None or dirty:
            print("!! izlenen dosyalarda değişiklik var ya da git okunamadı; ölçülen kod tek commit olmalı (plan §2.1):\n"
                  + "\n".join(dirty), flush=True)
            return 2
        print(f"ölçülen commit: {head}", flush=True)
        from harness import scope_labels
        if scope_labels.main(["--check"]) != 0:
            print("!! kapsam etiketleri güncel değil (plan §2.6); koşu başlamaz", flush=True)
            return 2
        labels = json.loads(scope_labels.LABELS_PATH.read_text(encoding="utf-8"))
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
    if labels is not None:
        print("\n".join(stage2_check(res["records"], labels)), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
