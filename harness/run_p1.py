"""P1: the real-question measurement (DECISIONS §102, docs/GERCEK_SORU_OLCUMU.md).

    python -m harness.p1_items FOLDER                                   # validate the items first (no API)
    python -m harness.run_p1 --items FOLDER --calibrate 5 --max-cost 3 --tag p1_kalib     # measured cost/item
    python -m harness.run_p1 --items FOLDER --calibration reports/p1_kalib_calibration.json \\
                             --max-cost 30 --tag p1 --resume-cache                     # the whole set

Per question (the key letter stays in the harness, D2):
  question_tr + options -> extract_ir (the pipeline's extraction: extractor + two-judge round-trip + repairs)
  -> each of the five options verified as an answer-only claim (the option's letter, no steps) against that IR
  -> verdict vector A..E, read against the key only in `harness/p1_metrics.py`.
Optional `--second-extraction`: a second, independent extraction of the same question with another prompt (the other
half of the few-shot exemplars) and, if `--second-family` names one, another model family; both vectors are kept.

Why a harness of its own and not a mode of run_f3: run_f3's unit is (question, one structured solution, cell labels)
on the evaluation set's schema; here the unit is one question, one extraction and five answer-only claims, the items
have no hand IR, no solution and no cell, and the metrics are question-level (C, q, FAR). Its spend guards are the
same code (`harness/preflight.py`, the process-wide fresh-call ledger), not a copy.

Extraction sources (`--extraction`): `live` calls the extractor (the only one that can spend; in the cache mode
`replay` a cache miss marks the item "not run", not failed); `archive` reads the extracted IRs of a finished run_f3
results file (`--archive`; free); `hand` uses the evaluation set's hand-written IR (a baseline of the metrics code and
of the verifier, not a reading measurement).

A paid run (`live`, cache mode not `replay`) passes the shared preflight (spend cap, named priced non-Haiku models,
its own cache directory, a new tag). A run that is not a calibration also needs `--calibration`: the measured fresh
cost per item of a `--calibrate N` run with the same configuration, from which the cost of the whole set is projected
(times `--projection-margin`); it refuses to start if the projection exceeds `--max-cost`. The cap itself stops the
run on the ledger either way. API failures are not measurements: such an item leaves every denominator and is listed.
"""
from __future__ import annotations

import argparse
import json
import random
import statistics
import subprocess
import sys
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from harness import p1_items, p1_metrics, preflight  # noqa: E402
from harness.p1_metrics import LETTERS  # noqa: E402

CALIBRATION_KEYS = ("extraction", "second_extraction", "second_family", "with_figure_description", "family_profile",
                    "models")


# ------------------------------------------------------------------------------------------------ configuration
def _models() -> dict[str, str]:
    import os
    return {f: (os.environ.get(env) or "").strip() for f, env in preflight.MODEL_ENV.items()}


def run_config(args) -> dict[str, Any]:
    from mathverify.llm import family_profile
    return {"extraction": args.extraction, "second_extraction": bool(args.second_extraction),
            "second_family": args.second_family if args.second_extraction else None,
            "with_figure_description": bool(args.with_figure_description),
            "family_profile": family_profile(), "models": _models(), "commit": _commit()}


def _commit() -> str | None:
    try:
        return subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"], capture_output=True,
                              text=True, timeout=10).stdout.strip() or None
    except Exception:  # noqa: BLE001
        return None


def families(args) -> list[str]:
    from mathverify.llm import judge_families
    fams = ["anthropic", *judge_families()]
    if args.second_extraction:
        fams.append(args.second_family)
    return list(dict.fromkeys(fams))


def may_spend(args) -> bool:
    return args.extraction == "live" and preflight.may_spend()


def preflight_p1(args, paid: bool) -> list[str]:
    """What stops a run before its first call. The same checks as run_f3, over every family this run calls: the
    extractor's, both judges', and the second extraction's."""
    problems = preflight.check_tag(Path(args.out), args.tag, args.overwrite)
    if not paid:
        return problems
    try:
        fams = families(args)
    except ValueError as e:
        return problems + [str(e)]
    from mathverify.llm import judge_families
    return (problems + preflight.check_cap(args.max_cost) + preflight.check_reachable(fams)
            + [p for f in fams for p in preflight.check_family(f)]
            + preflight.check_distinct_judges(list(dict.fromkeys(["anthropic", *judge_families()])))
            + preflight.check_cache(args.resume_cache))


def projection(calib: dict[str, Any], n_items: int, margin: float) -> dict[str, Any]:
    """The projected fresh cost of `n_items` from a calibration's measured cost per item (`per_item_usd`, the ledger's
    fresh spend divided by the items attempted), times `margin` (repair rounds vary from item to item)."""
    per = float(calib["per_item_usd"])
    return {"per_item_usd": per, "items": n_items, "margin": margin, "projected_usd": round(per * n_items * margin, 4),
            "worst_item_usd": calib.get("max_item_usd")}


def check_calibration(args, calib: dict[str, Any] | None, config: dict[str, Any], n_items: int) -> list[str]:
    """A paid run that is not itself a calibration needs one, made with this configuration, whose projection for the
    whole set fits under the cap."""
    if calib is None:
        return ["a paid run needs --calibration FILE (from a --calibrate N run with the same configuration): the "
                "cost of the whole set is projected from it before the first call"]
    problems = []
    for k in CALIBRATION_KEYS:
        if calib.get("config", {}).get(k) != config.get(k):
            problems.append(f"the calibration was made with {k}={calib.get('config', {}).get(k)!r}, this run has "
                            f"{config.get(k)!r}: calibrate this configuration")
    if not calib.get("attempted") or float(calib.get("per_item_usd") or 0) <= 0:
        problems.append("the calibration measured no fresh spend (every call came from a cache?): it is not a "
                        "calibration")
    if problems:
        return problems
    pj = projection(calib, n_items, args.projection_margin)
    if pj["projected_usd"] > args.max_cost:
        problems.append(f"projected cost ${pj['projected_usd']:.2f} (= {n_items} items x ${pj['per_item_usd']:.4f} x "
                        f"{args.projection_margin}) exceeds --max-cost ${args.max_cost:.2f}")
    return problems


# ------------------------------------------------------------------------------------------------ items
def load(args) -> tuple[list[dict[str, Any]], str, list[str]]:
    """(items, kind, problems). kind 'p1' for a real-question folder (validated, refused on any error) or 'evalset'
    for the synthetic set read through `p1_items.from_evalset`."""
    folder = Path(args.items)
    raw = p1_items.load_folder(folder)
    if p1_items.is_evalset_folder(raw):
        items = p1_items.from_evalset(raw)
        if not args.include_exemplars:
            from harness.run_f3 import exemplar_questions, _question_key
            exq = exemplar_questions(raw)
            items = [it for it in items if _question_key(it["question_tr"]) not in exq]
        return items, "evalset", []
    errors, _ = p1_items.validate(raw, folder)
    if errors:
        return [], "p1", ["the items folder does not validate (python -m harness.p1_items FOLDER): "
                          + "; ".join(errors[:5]) + (f" … (+{len(errors) - 5})" if len(errors) > 5 else "")]
    if args.extraction != "live":
        return [], "p1", [f"--extraction {args.extraction} is for the evaluation set only"]
    return raw, "p1", private_cache_problems()


def private_cache_problems() -> list[str]:
    """The LLM cache of a real-question run holds the questions verbatim (every prompt is a cache key and a record):
    it must live outside the public repository, like the items folder, also when it is a gitignored folder there
    (`olcum_cache/` is kept out only "until the owner decides to publish")."""
    import os
    d = (os.environ.get("MATHVERIFY_LLM_CACHE_DIR") or "").strip()
    if not d:
        return ["MATHVERIFY_LLM_CACHE_DIR is not set: a real-question run needs its own cache folder outside the "
                "repository (it holds the question texts)"]
    if p1_items.inside_repo(Path(d)):
        return ["MATHVERIFY_LLM_CACHE_DIR is inside the repository: the cache of a real-question run holds the "
                "question texts; put it in the private folder, outside the repository"]
    return []


def calibration_sample(items, n: int, seed: int) -> list[dict[str, Any]]:
    """n items, the (exam, figure) groups in turn, each group's order fixed by `seed`: a calibration of five sees
    TYT and AYT and, when there are any, figure items (run_f3.stratified_sample, by group instead of cell)."""
    rng = random.Random(seed)
    groups: dict[tuple, list] = {}
    for it in sorted(items, key=lambda i: i["id"]):
        groups.setdefault((str(it.get("exam")), bool(it.get("figure"))), []).append(it)
    for g in groups.values():
        rng.shuffle(g)
    out, keys = [], sorted(groups)
    while len(out) < n and any(groups.values()):
        for k in keys:
            if groups[k] and len(out) < n:
                out.append(groups[k].pop())
    return out


def load_archive(path: Path, evalset_items: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """The extracted IRs of a finished run_f3 results file, keyed by question text. The cells of one question were
    extracted separately; the one kept is the lowest item id whose extraction is a measurement (not an API failure),
    so the choice does not look at the outcome (preferring an accepted one would inflate acceptance)."""
    from harness.run_f3 import _question_key
    by_id = {it["id"]: it for it in evalset_items}
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    out: dict[str, dict[str, Any]] = {}

    def rank(r):
        return (1 if str(r.get("ir_reason") or "").startswith("llm_error") else 0, r["labels"]["id"])
    for r in data.get("records", []):
        it = by_id.get(r.get("labels", {}).get("id"))
        if it is None:
            continue
        k = _question_key(it["question_tr"])
        if k not in out or rank(r) < rank(out[k]):
            out[k] = r
    return out


# ------------------------------------------------------------------------------------------------ one item
def _reason_class(reason: str | None) -> str:
    return str(reason or "").split(":", 1)[0].strip() or "unknown"


def extraction_summary(ex: dict[str, Any], ms: float) -> dict[str, Any]:
    ir = ex.get("ir") if ex.get("accepted") else None
    rounds = ex.get("rounds") or []
    last = (rounds[-1].get("roundtrip") or {}) if rounds else {}
    return {"accepted": bool(ex.get("accepted")) and ir is not None, "reason": ex.get("reason"),
            "reason_class": _reason_class(ex.get("reason")), "rounds": len(rounds),
            "judge_scores": {f: j.get("score") for f, j in (last.get("judges") or {}).items()},
            "task_kind": ((ir or {}).get("task") or {}).get("kind"), "answer_shape": (ir or {}).get("answer_shape"),
            "ir_options": sorted(((ir or {}).get("options") or {}).keys()), "cost_usd": round(ex.get("cost_usd", 0.0), 4),
            "calls": ex.get("calls", 0), "ms": round(ms), "ir": ir}


def verify_options(ir: dict[str, Any], note_flags: list[str]) -> tuple[dict[str, dict[str, Any]], float]:
    """Each option as an answer-only claim: the letter alone, as a solver that answers "C" gives it. The verifier fills
    the claim from the IR's own option (`verifier._from_letter`), so a misread option is part of the reading. An
    option the IR does not have is not verified (UNKNOWN)."""
    from mathverify.verifier import verify_layers, fuse_layers
    out: dict[str, dict[str, Any]] = {}
    t_all = time.perf_counter()
    for L in LETTERS:
        t0 = time.perf_counter()
        if L not in (ir.get("options") or {}):
            out[L] = {"verdict": "UNKNOWN", "flags": ["option_missing_in_ir"], "argument": None, "decided_by": [],
                      "computed": None, "ms": 0}
            continue
        sol = {"claimed_answer": {"kind": "value", "option": L}, "steps": []}
        layers, flags = verify_layers(json.loads(json.dumps(ir)), sol)
        res = fuse_layers(layers, extra_flags=flags + list(note_flags), started=t0)
        out[L] = p1_metrics.option_record(res, (time.perf_counter() - t0) * 1000)
    return out, (time.perf_counter() - t_all) * 1000


def _archive_extraction(rec: dict[str, Any] | None) -> tuple[dict[str, Any], list[str]] | None:
    if rec is None:
        return None
    scores = rec.get("judge_scores") or {}
    rounds = [{} for _ in range(max(0, int(rec.get("ir_rounds") or 1) - 1))] + \
        [{"roundtrip": {"judges": {f: {"score": s} for f, s in scores.items()}}}]
    ex = {"ir": rec.get("extracted_ir"), "accepted": bool(rec.get("ir_accepted")), "reason": rec.get("ir_reason"),
          "rounds": rounds, "cost_usd": 0.0, "calls": 0}
    from mathverify.pipeline import extraction_flags
    return ex, (extraction_flags(rounds) if ex["accepted"] else [])


def _extract(item: dict[str, Any], args, variant: str) -> tuple[dict[str, Any], list[str]] | None:
    """One extraction of the item's question: (ExtractResult as a dict, note flags), or None when the source has no
    extraction for it (archive)."""
    inp, _ = p1_items.split_item(item)
    if args.extraction == "hand":
        return ({"ir": item["_hand_ir"], "accepted": True, "reason": "hand_ir", "rounds": [], "cost_usd": 0.0,
                 "calls": 0}, [])
    if args.extraction == "archive":
        from harness.run_f3 import _question_key
        return _archive_extraction(args.archive_map.get(_question_key(item["question_tr"])))
    from mathverify.extract import extract_ir, EXEMPLAR_IDS
    from mathverify.pipeline import extraction_flags
    q = p1_items.question_for_pipeline(item, args.with_figure_description)
    exclude = list(item.get("_item_ids") or [])          # an evalset question never sees its own hand IR
    if variant == "a":
        ex = extract_ir(q, inp["options"], inp["level"], exclude_ids=exclude or None, effort="max")
    else:
        from mathverify.llm import get_client
        ids = [i for i in EXEMPLAR_IDS[1::2] if i not in set(exclude)]
        ex = extract_ir(q, inp["options"], inp["level"], client=get_client(args.second_family),
                        exemplar_ids=ids, effort="max")
    d = ex.to_dict()
    return d, (extraction_flags(ex.rounds) if ex.accepted else [])


def _scoped_extract(item, args, variant: str, rec: dict[str, Any]):
    """One extraction inside its own ledger scope. Its cost goes on the record even when the extraction raises (a
    billing failure on the second judge still paid for the extractor)."""
    from mathverify.llm import base as llm_base
    with llm_base.LEDGER.scope() as sc:
        te = time.perf_counter()
        try:
            got = _extract(item, args, variant)
        finally:
            rec["cost"][f"fresh_usd_{variant}"] = round(rec["cost"][f"fresh_usd_{variant}"] + sc.fresh_usd, 6)
            rec["cost"]["replayed_usd"] = round(rec["cost"]["replayed_usd"] + sc.replayed_usd, 6)
    return got, (time.perf_counter() - te) * 1000


def run_item(item: dict[str, Any], args) -> dict[str, Any]:
    """One question: extraction A, its five verdicts, optionally extraction B and its five. Status `measured` (A gave
    a result, accepted or not), `not_measured` (A failed on the API or the harness; listed, in no denominator) or
    `not_run` (no extraction in the source: a replay cache miss, no archived record). B never changes A's status: a B
    that failed on the API or missed the cache is dropped and noted, and the item stays a measurement of A."""
    stop = getattr(args, "stop", None)
    _, labels = p1_items.split_item(item)
    rec: dict[str, Any] = {"id": item["id"], "labels": labels}
    if stop is not None and stop.is_set():
        rec.update(status="skipped", status_reason="run_stopped")
        return rec
    from mathverify.llm import LLMFatalError, CacheMiss
    t0 = time.perf_counter()
    rec["cost"] = {"fresh_usd_a": 0.0, "fresh_usd_b": 0.0, "replayed_usd": 0.0}
    try:
        got, ems = _scoped_extract(item, args, "a", rec)
        if got is None:
            rec.update(status="not_run", status_reason="no_extraction_in_source")
            return rec
        ex, notes = got
        rec["extraction"] = extraction_summary(ex, ems)
        if rec["extraction"]["reason_class"] == "llm_error":
            rec.update(status="not_measured", status_reason="extraction_api_failure")
            return rec
        if rec["extraction"]["accepted"]:
            rec["options"], vms = verify_options(rec["extraction"]["ir"], notes)
            rec["verify_ms"] = round(vms)
        rec["status"] = "measured"
    except CacheMiss:
        rec.update(status="not_run", status_reason="cache_miss")
        rec.pop("extraction", None)
        return rec
    except LLMFatalError as e:
        rec.update(status="not_measured", status_reason="llm_fatal", fatal=f"{type(e).__name__}: {e}")
        return rec
    except Exception as e:  # noqa: BLE001
        rec.update(status="not_measured", status_reason=f"harness_exception: {type(e).__name__}",
                   error=f"{type(e).__name__}: {e}", tb=traceback.format_exc()[-800:])
        rec.pop("options", None)
        return rec
    finally:
        rec["ms"] = round((time.perf_counter() - t0) * 1000)
    if args.second_extraction and not (stop is not None and stop.is_set()):
        try:
            got_b, ems_b = _scoped_extract(item, args, "b", rec)
            if got_b is not None:
                ex_b, notes_b = got_b
                b = extraction_summary(ex_b, ems_b)
                if b["reason_class"] == "llm_error":
                    rec["second_not_measured"] = "extraction_api_failure"
                else:
                    rec["extraction_b"] = b
                    if b["accepted"]:
                        rec["options_b"], _ = verify_options(b["ir"], notes_b)
        except CacheMiss:
            rec["second_not_measured"] = "cache_miss"
        except LLMFatalError as e:
            rec["second_not_measured"] = "llm_fatal"
            rec["fatal"] = f"{type(e).__name__}: {e}"          # stops the run; A stays measured
        except Exception as e:  # noqa: BLE001
            rec["second_not_measured"] = f"harness_exception: {type(e).__name__}"
            rec["error_b"] = f"{type(e).__name__}: {e}"
        if rec.get("second_not_measured"):
            rec.pop("extraction_b", None)
            rec.pop("options_b", None)
        rec["ms"] = round((time.perf_counter() - t0) * 1000)
    return rec


def _account(args, rec) -> None:
    """Stop new items once the ledger of fresh calls reaches the cap or a billing failure is seen (run_f3._account)."""
    from mathverify.llm import base as llm_base
    with args.lock:
        if rec.get("fatal") or (args.max_cost and llm_base.LEDGER.fresh_usd() - args.ledger_start >= args.max_cost):
            args.stop.set()


def progress_line(rec: dict[str, Any]) -> dict[str, Any]:
    """What the progress file keeps of a record: ids, statuses and counts; no text, no IR, no key letter."""
    o = p1_metrics.outcome(rec.get("options"), rec["labels"]["answer_key"]) or {}
    ex = rec.get("extraction") or {}
    return {"id": rec["id"], "status": rec.get("status"), "status_reason": rec.get("status_reason"),
            "accepted": ex.get("accepted"), "reason_class": ex.get("reason_class"), "task_kind": ex.get("task_kind"),
            "rounds": ex.get("rounds"), "key_verdict": o.get("key_verdict"), "other_correct": o.get("other_correct"),
            "fresh_usd_a": (rec.get("cost") or {}).get("fresh_usd_a"),
            "fresh_usd_b": (rec.get("cost") or {}).get("fresh_usd_b"), "ms": rec.get("ms")}


# ------------------------------------------------------------------------------------------------ main
def main(argv=None):
    ap = argparse.ArgumentParser(description="P1: real exam questions, five answer-only claims per extracted IR")
    ap.add_argument("--items", required=True, help="items folder (P1 schema, outside the repository) or evalset/items")
    ap.add_argument("--out", default=str(ROOT / "reports"))
    ap.add_argument("--tag", default="p1")
    ap.add_argument("--extraction", choices=["live", "archive", "hand"], default="live")
    ap.add_argument("--archive", default=None, help="run_f3 results JSON whose extracted IRs --extraction archive reads")
    ap.add_argument("--max-cost", type=float, default=None, help="fresh spend cap in USD (required when paid)")
    ap.add_argument("--calibrate", type=int, default=None, help="run N items and write the measured cost per item")
    ap.add_argument("--calibration", default=None, help="calibration JSON of this configuration (paid full run)")
    ap.add_argument("--projection-margin", type=float, default=1.5)
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--ids", default=None)
    ap.add_argument("--seed", type=int, default=20261211)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--second-extraction", action="store_true",
                    help="a second, independent extraction (other exemplars; --second-family) — about doubles cost")
    ap.add_argument("--second-family", choices=["anthropic", "anthropic_b", "meta"], default="anthropic")
    ap.add_argument("--with-figure-description", action="store_true",
                    help="append figure_description to the question of figure items (default: the question as printed)")
    ap.add_argument("--include-exemplars", action="store_true", help="evalset only: keep the few-shot questions")
    ap.add_argument("--overwrite", action="store_true")
    ap.add_argument("--resume-cache", action="store_true",
                    help="continue this measurement's own MATHVERIFY_LLM_CACHE_DIR (e.g. the calibration's)")
    args = ap.parse_args(argv)
    if args.projection_margin < 1.0:
        raise SystemExit("--projection-margin must be at least 1")
    if args.extraction == "archive" and not args.archive:
        raise SystemExit("--extraction archive needs --archive RESULTS_JSON")
    from mathverify.llm import base as llm_base
    paid = may_spend(args)
    problems = preflight_p1(args, paid)
    items, kind, load_problems = load(args)
    problems += load_problems
    if args.extraction == "hand" and kind != "evalset":
        problems.append("--extraction hand needs the evaluation set (it has no hand IR otherwise)")
    n_folder = len(items)
    if args.ids:
        want = set(args.ids.split(","))
        items = [it for it in items if it["id"] in want]
    if args.calibrate:
        items = calibration_sample(items, args.calibrate, args.seed)
    elif args.limit:
        items = items[:args.limit]
    config = run_config(args)
    calib = None
    if paid and not args.calibrate and not problems:
        calib = json.loads(Path(args.calibration).read_text(encoding="utf-8")) if args.calibration else None
        problems += check_calibration(args, calib, config, len(items))
    if problems:
        for p in problems:
            print("!! ÖN KONTROL: " + p, flush=True)
        raise SystemExit(2)
    if calib is not None:
        pj = projection(calib, len(items), args.projection_margin)
        print(f"öngörü: {len(items)} öğe × ${pj['per_item_usd']:.4f} × {args.projection_margin} = "
              f"${pj['projected_usd']:.2f} ≤ sınır ${args.max_cost:.2f}", flush=True)
    if args.extraction == "archive":
        args.archive_map = load_archive(Path(args.archive), p1_items.load_folder(Path(args.items)))
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    progress = out / f"{args.tag}_progress.jsonl"
    progress.write_text("", encoding="utf-8")
    args.stop, args.lock = threading.Event(), threading.Lock()
    args.ledger_start, replay_start = llm_base.LEDGER.fresh_usd(), llm_base.LEDGER.replayed_usd()
    records: list[dict[str, Any]] = []
    aborted = None
    t_all = time.perf_counter()
    print(f"P1: {len(items)} öğe ({kind}), çıkarım {args.extraction}, ücretli={paid}", flush=True)
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futs = {pool.submit(run_item, it, args): it for it in items}
        for k, fut in enumerate(as_completed(futs), start=1):
            rec = fut.result()
            _account(args, rec)
            if rec.get("status") == "skipped":
                continue
            records.append(rec)
            with progress.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(progress_line(rec), ensure_ascii=False) + "\n")
            spent = llm_base.LEDGER.fresh_usd() - args.ledger_start
            if rec.get("fatal") and not aborted:
                aborted = "provider billing/auth failure: " + rec["fatal"][:200]
                print("\n!! DURDURULDU: " + aborted + "\n", flush=True)
            elif args.max_cost and spent >= args.max_cost and not aborted:
                aborted = f"spend cap reached: ${spent:.2f} >= ${args.max_cost:.2f}"
                print("\n!! DURDURULDU: harcama sınırı — " + aborted + "\n", flush=True)
            pl = progress_line(rec)
            print(f"[{k}/{len(items)}] {rec['id']:<22} {pl['status']:<12} ir={pl['accepted']}/{pl['reason_class']} "
                  f"tür={pl['task_kind']} anahtar={pl['key_verdict']} öteki_CORRECT={pl['other_correct']} "
                  f"${pl['fresh_usd_a'] or 0:.3f}+${pl['fresh_usd_b'] or 0:.3f} (toplam ${spent:.2f}) "
                  f"{(rec.get('ms') or 0) / 1000:.0f}s" + (f" ERR {rec['error']}" if rec.get("error") else ""),
                  flush=True)
    records.sort(key=lambda r: r["id"])
    summary = p1_metrics.summarize(records)
    from mathverify.llm import same_vendor_pairing
    meta = {"title": args.tag, "extraction_source": args.extraction + (f" ({Path(args.archive).name})"
                                                                       if args.archive else ""),
            "items_kind": kind, "config": config, "aborted": aborted, "planned": len(items),
            "roundtrip_same_vendor": args.extraction == "live" and same_vendor_pairing(),
            "total_ms": round((time.perf_counter() - t_all) * 1000),
            "ledger": {"fresh_usd": round(llm_base.LEDGER.fresh_usd() - args.ledger_start, 4),
                       "replayed_usd": round(llm_base.LEDGER.replayed_usd() - replay_start, 4),
                       "served_models": llm_base.LEDGER.served_models(),
                       "served_mismatches": llm_base.LEDGER.served_mismatches()}}
    if args.calibrate:
        attempted = [r for r in records if r.get("status") in ("measured", "not_measured")]
        per = [(r.get("cost") or {}).get("fresh_usd_a", 0.0) + (r.get("cost") or {}).get("fresh_usd_b", 0.0)
               for r in attempted]
        cal = {"config": config, "attempted": len(attempted), "fresh_usd": meta["ledger"]["fresh_usd"],
               "per_item_usd": round(meta["ledger"]["fresh_usd"] / len(attempted), 6) if attempted else 0.0,
               "per_item_a_usd": round(statistics.mean([(r.get("cost") or {}).get("fresh_usd_a", 0.0)
                                                        for r in attempted]), 6) if attempted else 0.0,
               "per_item_b_usd": round(statistics.mean([(r.get("cost") or {}).get("fresh_usd_b", 0.0)
                                                        for r in attempted]), 6) if attempted else 0.0,
               "max_item_usd": round(max(per), 6) if per else 0.0, "ids": [r["id"] for r in attempted],
               "items_in_folder": n_folder, "ms_per_item": round(statistics.mean(
                   [r.get("ms") or 0 for r in attempted])) if attempted else None}
        if attempted:
            pj = projection(cal, n_folder, args.projection_margin)
            cal["projection"] = pj
            print(f"\nKALİBRASYON: {len(attempted)} öğe, taze harcama ${cal['fresh_usd']:.4f}, öğe başına "
                  f"${cal['per_item_usd']:.4f} (birinci çıkarım ${cal['per_item_a_usd']:.4f}, ikinci "
                  f"${cal['per_item_b_usd']:.4f}), en pahalı öğe ${cal['max_item_usd']:.4f}; bütün küme "
                  f"({n_folder} öğe) için öngörü ${pj['projected_usd']:.2f} (pay ×{args.projection_margin})",
                  flush=True)
        (out / f"{args.tag}_calibration.json").write_text(json.dumps(cal, ensure_ascii=False, indent=1),
                                                          encoding="utf-8")
        meta["calibration"] = cal
    (out / f"{args.tag}_results.json").write_text(
        json.dumps({"summary": summary, "meta": meta, "records": records}, ensure_ascii=False, indent=1, default=str),
        encoding="utf-8")
    md = p1_metrics.render_md(summary, meta)
    (out / f"{args.tag}_report.md").write_text(md, encoding="utf-8")
    print(md)
    return summary, meta


if __name__ == "__main__":
    main()
