"""F3 evaluation: the fully automatic pipeline on raw questions.

    python -m harness.run_f3 --max-cost USD --tag NAME [--limit N] [--ids a,b] [--filter PREFIX]
                             [--sample N --seed S] [--workers 6] [--no-l4] [--no-l5] [--no-l6] [--pathb]
                             [--include-exemplars] [--out reports]

Per item (labels stay in the harness, D2):
  auto   question_tr + options -> extract_ir (two-family round-trip) -> verify the item's
         STRUCTURED solution against the extracted IR (+ L4/L5) -> verdict
         compared with (a) the label and (b) the verdict obtained with the hand-written IR
  pathb  hand IR + solution_text -> LLM restructuring -> verify -> verdict vs label (fidelity
         of path b; D detection through restructured steps)
Metrics: extraction accept rate, round-trip scores, verdict agreement, precision/coverage of
the automatic pipeline, L4/L5 flag effects, cost and latency. Exemplar items (few-shot) are
excluded from the metrics unless --include-exemplars, and so is every other item of an exemplar's
QUESTION: the four cells of one question share its text, and the extractor saw that text with its
hand-written IR in the prompt (review panel of 10 Dec 2026, measurement F1).

A paid run (an API key in the environment) is refused before its first call unless it can be
accounted for (`_preflight`; panel findings F4, F5, F11 and architecture F9): a spend cap, a model
named for each family, priced and not a Haiku model, a cache directory of its own, and a tag whose
results do not exist yet. The cap reads the process-wide ledger of FRESH calls (`llm.LEDGER`), so the
cost of path b, of retries and of an item that later raised is counted, and a call replayed from the
cache is not; workers check the stop before each item, and a call already running when the cap is
reached is still paid for and reported.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import random
import re
import sys
import threading
import time
import traceback
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from harness.loader import load_items, split_for_verifier  # noqa: E402
from harness.metrics import summarize, fmt  # noqa: E402
from harness import preflight  # noqa: E402


def _expected_ok(labels, verdict):
    if verdict == "UNKNOWN":
        return None
    return (verdict == "CORRECT") == bool(labels["solution_is_correct"])


def _l6_record(pr):
    """What the F4 critic said, and what happened to it afterwards. The layer's own flag is the
    interesting part: an error report that a certificate overruled is a different outcome from
    one the meta-verifier confirmed, and only the per-item record can tell them apart."""
    rep = pr.critic.get("report") or {}
    layer = next((l for l in pr.result.layers if l.layer == "critic.steps"), None)
    return {"assessment": rep.get("assessment"),
            "first_bad_step": rep.get("first_bad_step") or None,
            "error_kind": rep.get("error_kind") or None,
            "answer_correct_regardless": rep.get("answer_correct_regardless"),
            "confidence": rep.get("confidence"),
            "meta": pr.critic.get("meta"),
            "outcome": (layer.evidence.get("reason") if layer else None),
            "flags": list(layer.flags) if layer else [],
            "errors": pr.critic.get("errors"),
            "cost_usd": round(pr.critic.get("cost_usd", 0.0), 4),
            "calls": pr.critic.get("calls", 0)}


def _question_key(text) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip().lower()


def exemplar_questions(items) -> set[str]:
    """The question texts of the few-shot exemplars (`EXEMPLAR_IDS`): an item that shares one is not out of sample,
    whatever its id (measurement F1: 99 of the 238 F3 items, 64 of the 126 negatives)."""
    from mathverify.extract import EXEMPLAR_IDS
    return {_question_key(it.get("question_tr")) for it in items if it["id"] in EXEMPLAR_IDS}


def stratified_sample(items, n: int, seed: int):
    """n items, the cells in turn (A, B, C, D), each cell's items in an order fixed by `seed`: a calibration run sees
    every cell, not the first ids of the sorted list (measurement F10)."""
    rng = random.Random(seed)
    by_cell: dict[str, list] = {}
    for it in sorted(items, key=lambda i: i["id"]):
        by_cell.setdefault(it.get("cell", "?"), []).append(it)
    for v in by_cell.values():
        rng.shuffle(v)
    out, cells = [], sorted(by_cell)
    while len(out) < n and any(by_cell.values()):
        for c in cells:
            if by_cell[c] and len(out) < n:
                out.append(by_cell[c].pop())
    return out


def judge_split(records, threshold: int = 9) -> dict:
    """Items whose last round-trip round had a score from every judge and the judges fell on opposite sides of the
    threshold. A judge that failed on the API or gave no score is not counted on either side."""
    both = split = 0
    for r in records:
        sc = [v for v in (r.get("judge_scores") or {}).values()]
        if len(sc) < 2 or any(v is None for v in sc):
            continue
        both += 1
        if len({v >= threshold for v in sc}) > 1:
            split += 1
    return {"both_scored": both, "split": split}


def _may_spend() -> bool:
    return preflight.may_spend()


def _preflight(args, paid: bool) -> list[str]:
    """What stops a run before its first call (an empty list: none; `harness/preflight.py`). The tag check holds
    for every run, so an offline rerun cannot wipe a paid run's progress file; the rest holds when the run may
    spend. Anthropic is checked even without a key in the environment (profile sign-in)."""
    problems = preflight.check_tag(Path(args.out), args.tag, args.overwrite)
    if not paid:
        return problems
    try:
        from mathverify.llm import judge_families
        fams = list(dict.fromkeys(["anthropic", *judge_families()]))
    except ValueError as e:                       # an unknown MATHVERIFY_FAMILY_PROFILE
        return problems + [str(e)]
    # Every family the run calls: the extractor's and both judges' (the round-trip needs each of them; the L6
    # meta-verifier's family is the judges' second one). A family missing here used to be skipped, which let a run
    # without a Meta key start and fail every extraction.
    return (problems + preflight.check_cap(args.max_cost) + preflight.check_reachable(fams)
            + [p for f in fams for p in preflight.check_family(f)] + preflight.check_distinct_judges(fams)
            + preflight.check_cache(getattr(args, "resume_cache", False)))


_NOT_A_MEASUREMENT = ("llm_error", "harness_exception", "llm_fatal")


def _not_measured(r) -> bool:
    """An UNKNOWN that a provider or harness failure caused, not the verifier (panel F8). The pipeline records an
    extraction that failed on the API as `ir_reason` 'llm_error: …' and the flag 'ir_reason:llm_error: …'
    (pipeline.py, ir_extract.py), not as a bare flag. Only an UNKNOWN leaves the denominator: a CORRECT with such
    a flag is a verdict and stays counted (measurement confirmation 2)."""
    if r.get("verdict") != "UNKNOWN":
        return False
    flags = r.get("flags") or []
    return (bool(set(flags) & set(_NOT_A_MEASUREMENT))
            or any(str(f).startswith("ir_reason:llm_error") for f in flags)
            or str(r.get("ir_reason") or "").startswith("llm_error"))


def _api_failed(errors) -> bool:
    """A layer's call failed on the API (the layers record it as 'llm: …'; a reply without JSON is not this)."""
    return any(str(e).startswith("llm:") for e in (errors or []))


def layer_api_failures(records) -> dict:
    """Items where L4, L5 or L6 failed on the API but the item still got a verdict (measurement round 3). Such a
    failure does not make the verdict UNKNOWN: the layer simply did not check, so the verdict rests on the layers
    that ran. It is a measurement and stays in the denominator, but the report has to say how many verdicts lack a
    layer and what those verdicts were, or a CORRECT without its cross-check reads like one with it."""
    out: dict[str, dict] = {}
    for layer, failed in (("l4", lambda r: _api_failed((r.get("l4") or {}).get("errors"))),
                          ("l5", lambda r: bool((r.get("l5") or {}).get("api_errors"))),
                          ("l6", lambda r: _api_failed((r.get("l6") or {}).get("errors")))):
        hit = [r for r in records if not _not_measured(r) and failed(r)]
        out[layer] = {"items": len(hit), "verdicts": dict(Counter(r.get("verdict") for r in hit)),
                      "ids": [r["labels"]["id"] for r in hit][:20]}
    return out


def measured_summary(records) -> dict:
    """The run's rates over measurements only (panel, measurement round 3): an UNKNOWN that a provider or harness
    failure caused is counted apart, not as the verifier abstaining; layers that failed on the API but left a
    verdict are listed apart (`layer_api_failures`)."""
    measured = [r for r in records if not _not_measured(r)]
    out = summarize(measured)
    out["not_measured"] = {"items": len(records) - len(measured),
                           "ids": [r["labels"]["id"] for r in records if _not_measured(r)][:50]}
    out["layer_api_failures"] = layer_api_failures(records)
    return out


def question_level(records) -> dict:
    """Question-level false approvals (plan §1, panel F3, F8). Items that are not a measurement (`_not_measured`)
    leave the denominator and are counted apart. A question counts as falsely approved when any of its wrong
    solutions got CORRECT; the denominator is the number of questions with at least one measured wrong solution."""
    measured = [r for r in records if not _not_measured(r)]
    neg = [r for r in measured if r["labels"].get("solution_is_correct") is False]
    by_q: dict[str, list] = {}
    for r in neg:
        by_q.setdefault(r.get("question_key") or r["labels"]["id"], []).append(r)
    fa_q = sorted(q for q, rs in by_q.items() if any(x.get("verdict") == "CORRECT" for x in rs))
    return {"excluded_not_measured": len(records) - len(measured),
            "negative_items": len(neg),
            "false_approved_items": sum(1 for r in neg if r.get("verdict") == "CORRECT"),
            "negative_questions": len(by_q), "false_approved_questions": len(fa_q)}


def _account(args, rec) -> None:
    """Stop the run, in the worker itself, once the ledger of fresh calls reaches the cap or a billing failure
    is seen, so no worker starts another paid item (measurement F5)."""
    lock = getattr(args, "lock", None)
    if lock is None:
        return
    from mathverify.llm.base import LEDGER
    with lock:
        if rec.get("fatal") or (args.max_cost and LEDGER.fresh_usd() - args.ledger_start >= args.max_cost):
            args.stop.set()


def question_order(items) -> list:
    """Items interleaved by question (round-robin over question texts, first appearance order): the cells of one
    question share its extraction, so placing them apart lets the per-question lock below serialise them without
    idling the workers."""
    groups: dict[str, list] = {}
    for it in items:
        groups.setdefault(_question_key(it.get("question_tr")), []).append(it)
    out, queues = [], [list(g) for g in groups.values()]
    while any(queues):
        for q in queues:
            if q:
                out.append(q.pop(0))
    return out


def _question_lock(args, it):
    locks = getattr(args, "question_locks", None)
    if locks is None:
        return contextlib.nullcontext()
    with args.question_locks_guard:
        return locks.setdefault(_question_key(it.get("question_tr")), threading.Lock())


def run_item(it, args):
    """One item. Items of one question run one after another (DECISIONS §96 f): the LLM cache has no single-flight,
    so two workers extracting the same question at once would both pay for it, and the calibration's per-question
    cost would be counted twice."""
    stop = getattr(args, "stop", None)
    if stop is not None and stop.is_set():       # the run was stopped: no new paid call
        return {"labels": split_for_verifier(it)[2], "skipped": True}
    with _question_lock(args, it):
        if stop is not None and stop.is_set():   # stopped while waiting for the question's other cell
            return {"labels": split_for_verifier(it)[2], "skipped": True}
        rec = _run_item(it, args)
    _account(args, rec)
    return rec


def _run_item(it, args):
    from mathverify.pipeline import run_pipeline
    from mathverify.verifier import verify
    from mathverify.extract import EXEMPLAR_IDS
    from mathverify.llm import LLMFatalError
    ir_hand, sol, labels = split_for_verifier(it)
    from mathverify.llm import same_vendor_pairing
    rec = {"labels": labels, "exemplar": it["id"] in EXEMPLAR_IDS, "question_key": _question_key(it.get("question_tr")),
           "roundtrip_same_vendor": same_vendor_pairing()}
    t0 = time.perf_counter()
    try:
        v_hand = verify(ir_hand, sol)
        rec["hand_verdict"] = v_hand.verdict
        pr = run_pipeline(it["question_tr"], it.get("options"), it["level"], solution=sol,
                          solver_family=getattr(args, "solver_family", None),
                          use_l4=not args.no_l4, use_l5=not args.no_l5, use_l6=not args.no_l6,
                          exclude_exemplar_ids=[it["id"]] if it["id"] in EXEMPLAR_IDS else None)
        r = pr.result
        ex = pr.extraction or {}
        last_rt = (ex.get("rounds") or [{}])[-1].get("roundtrip", {}) if ex else {}
        rec.update({
            "verdict": r.verdict, "confidence": r.confidence, "first_bad_step": r.first_bad_step, "flags": r.flags,
            # P2: the argument status and the solution-level reading; read by the metrics, never sent to a solver
            "argument": r.argument.value if r.argument is not None else None,
            "argument_gaps": list(r.argument_gaps), "solution_verdict": r.solution_verdict,
            "stage": pr.stage, "ir_accepted": bool(ex.get("accepted")), "ir_reason": ex.get("reason"),
            "ir_rounds": len(ex.get("rounds") or []),
            "judge_scores": {f: j.get("score") for f, j in last_rt.get("judges", {}).items()},
            "ir_task_kind": (pr.ir or {}).get("task", {}).get("kind"), "hand_task_kind": ir_hand["task"]["kind"],
            "l4": {k: pr.resolve.get(k) for k in ("family", "model", "verdict", "errors")} if pr.resolve else None,
            "l5": ({**{k: pr.metamorphic.get(k) for k in ("applicable", "n", "failed", "passed", "undecided")},
                    "api_errors": sum(1 for v in pr.metamorphic.get("variants") or []
                                      if str(v.get("error") or "").startswith("llm:"))}
                   if pr.metamorphic else None),
            "l6": _l6_record(pr) if pr.critic else None,
            "cost_usd": round(pr.cost_usd, 4), "calls": pr.calls, "ms": pr.latency_ms,
            "layers": [{"layer": l.layer, "verdict": l.verdict, "reason": l.evidence.get("reason"), "flags": l.flags} for l in r.layers],
            "extracted_ir": pr.ir,
        })
        if args.pathb and it.get("solution_text"):
            pb = run_pipeline(it["question_tr"], it.get("options"), it["level"], ir=ir_hand,
                              solver_family=getattr(args, "solver_family", None),
                              solution_text=it["solution_text"], use_l4=False, use_l5=False)
            rec["pathb"] = {"verdict": pb.result.verdict, "confidence": pb.result.confidence,
                            "first_bad_step": pb.result.first_bad_step, "flags": pb.result.flags,
                            "argument": pb.result.argument.value if pb.result.argument is not None else None,
                            "argument_gaps": list(pb.result.argument_gaps),
                            "solution_verdict": pb.result.solution_verdict,
                            "answers_agree": (pb.restructure or {}).get("answers_agree"),
                            "downgraded": (pb.restructure or {}).get("downgraded_steps"),
                            "n_steps": len((pb.solution or {}).get("steps") or []),
                            "cost_usd": round(pb.cost_usd, 4), "calls": pb.calls}
    except LLMFatalError as e:
        # Credit or auth: not a measurement. Marked structurally (not by grepping a message
        # that truncation can mangle) so `main` stops the sweep on the FIRST one, from any
        # layer — IR extraction, L4, L5, the critic or the Lean prover.
        rec.update({"verdict": "UNKNOWN", "confidence": 0.0, "first_bad_step": None,
                    "flags": ["llm_fatal"], "fatal": f"{type(e).__name__}: {e}",
                    "error": f"{type(e).__name__}: {e}", "cost_usd": 0.0, "calls": 0,
                    "ms": (time.perf_counter() - t0) * 1000})
    except Exception as e:  # noqa: BLE001
        rec.update({"verdict": "UNKNOWN", "confidence": 0.0, "first_bad_step": None, "flags": ["harness_exception"],
                    "error": f"{type(e).__name__}: {e}", "tb": traceback.format_exc()[-800:], "cost_usd": 0.0,
                    "calls": 0, "ms": (time.perf_counter() - t0) * 1000})
    return rec


def render_md(s, records, args):
    n = len(records)
    md = "# F3 raporu — tam otomatik hat (soru metni → IR → sertifikalar → L4/L5)\n\n"
    if s.get("aborted"):
        md += (f"> **KISMİ SONUÇ: koşu durduruldu** ({s['aborted']}). Planlanan {s.get('planned')} öğeden {n} öğe "
               f"koştu, {s.get('skipped', 0)} öğe atlandı; oranlar planlanan örneklemi temsil etmez. Durduğu anda "
               f"defter ${s.get('spent_at_stop_usd') or 0:.2f}, son hâli ${s.get('spent_usd') or 0:.2f} (durduktan "
               f"sonra biten çağrılar dahil).\n\n")
    if s.get("served_mismatches"):
        md += (f"> **Model uyuşmazlığı:** {s['served_mismatches']} çağrıda hizmet veren model istenen modelden farklı "
               f"({s.get('served_models')}); bu çağrılar önbelleğe yazılmadı.\n\n")
    if s.get("roundtrip_same_vendor"):
        jm = s.get("judge_models") or {}
        md += ("> **Tek sağlayıcı (Anthropic): gidiş-dönüş iki Anthropic modeliyle, çapraz aile değil** "
               f"({', '.join(f'{f}: `{m}`' for f, m in jm.items())}). İki hakem aynı şirketin modelleri olduğundan "
               "hataları birlikte yapma olasılıkları daha yüksektir; bu yüzden kabul oranı ve karar uyumu çapraz aile "
               "koşusundan daha zayıf okunur ve önceki çapraz aile koşularıyla (18 Eylül, K4) kıyaslanmaz. Eşik "
               "gevşetilmedi (iki hakem de ≥ 9). DECISIONS §96.\n\n")
    md += f"Öğe: **{n}** (örnekler {'dahil' if args.include_exemplars else 'hariç'}) · L4 {'kapalı' if args.no_l4 else 'açık'} · L5 {'kapalı' if args.no_l5 else 'açık'}\n\n"
    acc = [r for r in records if r.get("ir_accepted")]
    md += "## IR çıkarımı (L0/L1)\n\n"
    md += f"- Kabul (round-trip iki aile ≥ 9): **{len(acc)}/{n} = {fmt(len(acc)/n if n else None)}**\n"
    reasons = Counter(r.get("ir_reason") for r in records if not r.get("ir_accepted"))
    md += f"- Reddedilme nedenleri: {dict(reasons) if reasons else 'yok'}\n"
    rounds = Counter(r.get("ir_rounds") for r in records)
    md += f"- Tur sayısı dağılımı (1 = onarım yok): {dict(sorted(rounds.items()))}\n"
    sc = {}
    for r in acc:
        for f, v in (r.get("judge_scores") or {}).items():
            sc.setdefault(f, []).append(v)
    md += "- Ortalama round-trip puanı: " + ", ".join(f"{f}: {sum(x for x in v if x is not None)/max(1,len([x for x in v if x is not None])):.2f}" for f, v in sc.items()) + "\n"
    same_kind = sum(1 for r in acc if r.get("ir_task_kind") == r.get("hand_task_kind"))
    md += f"- Görev türü elle yazılanla aynı: {same_kind}/{len(acc)}\n"
    agree = sum(1 for r in acc if r.get("verdict") == r.get("hand_verdict"))
    md += f"- **Karar uyumu (çıkarılan IR vs elle IR, kabul edilenlerde): {agree}/{len(acc)} = {fmt(agree/len(acc) if acc else None)}**\n"
    # Two rows that test the round-trip audit with no extra call: an accepted IR whose verdict differs from the hand
    # IR's is a formalisation the judges let through, and a split between the judges shows how independent they are.
    md += f"- Kabul edilen ama kararı elle IR'dan ayrılan öğe: **{len(acc) - agree}**\n"
    split = judge_split(records)
    md += (f"- Hakemlerin ayrıştığı öğe (biri ≥ 9, öteki < 9; son turda, iki puan da varken): **{split['split']}"
           f"/{split['both_scored']}**\n")
    nm = (s.get("not_measured") or {}).get("items", 0)
    md += "\n## Otomatik hattın kararları (etiketlere karşı)\n\n"
    md += (f"Tablo yalnız ölçümleri sayar: sağlayıcı ya da düzenek hatasıyla UNKNOWN kalan **{nm}** öğe paydada "
           f"değil (aşağıdaki listede `ölçüm değil` diye işaretli).\n\n")
    md += "| Görünüm | n | Pozitif precision | Negatif precision | Kapsama | Sayımlar |\n|---|---|---|---|---|---|\n"
    from harness.run_eval import _blk
    md += _blk("Cevap düzeyi (A+B+C)", s["answer_level_ABC"])
    md += _blk("Çözüm düzeyi (A+B+C+D)", s["solution_level_ABCD"])
    md += f"\n- B hücresi false rejection: {fmt(s['B_false_rejection'])} · D tespit: {fmt(s['D_detection'])}\n"
    unk = Counter()
    for r in records:
        if r.get("verdict") == "UNKNOWN":
            unk[r.get("stage") or "?"] += 1
    md += f"- UNKNOWN kaynakları: {dict(unk) if unk else 'yok'}\n"
    md += "\n## L4 / L5 sinyalleri\n\n"
    fl = Counter()
    for r in records:
        for f in r.get("flags", []):
            if f.startswith(("l4_", "l5_", "ir_", "roundtrip")):
                fl[f] += 1
    md += "- Bayraklar: " + ", ".join(f"{k}: {v}" for k, v in sorted(fl.items())) + "\n"
    l4v = Counter((r.get("l4") or {}).get("verdict") for r in records if r.get("l4"))
    md += f"- L4 yeniden çözücünün kendi çözümünün deterministik kararı: {dict(l4v)}\n"
    laf = s.get("layer_api_failures") or {}
    if any(v["items"] for v in laf.values()):
        md += ("- **Katmanı API hatasıyla çalışmayan ama karar alan öğe** (karar kalan katmanlara dayanır): "
               + "; ".join(f"{k.upper()} {v['items']} öğe {v['verdicts']}" for k, v in laf.items() if v["items"])
               + "\n")
    l5 = [r["l5"] for r in records if r.get("l5") and r["l5"].get("applicable")]
    if l5:
        md += f"- L5 uygulanabilen öğe: {len(l5)}; başarısız yöntem (≥2/3): {sum(1 for x in l5 if x['failed'] >= 2)}; D hücresinde yakalanan: " \
              f"{sum(1 for r in records if r['labels']['cell']=='D' and 'l5_method_failed' in r.get('flags', []))}/{sum(1 for r in records if r['labels']['cell']=='D' and r.get('l5') and r['l5'].get('applicable'))}\n"
    l6 = [r["l6"] for r in records if r.get("l6")]
    if l6:
        md += "\n## L6 kritik + meta-doğrulama (F4)\n\n"
        md += f"- Kritik çalışan öğe: {len(l6)} · LLM çağrısı: {sum(x['calls'] for x in l6)} · " \
              f"maliyet: ${sum(x['cost_usd'] for x in l6):.2f}\n"
        md += f"- Değerlendirme: {dict(Counter(x['assessment'] for x in l6))}\n"
        md += f"- Sonuç: {dict(Counter(x['outcome'] for x in l6))}\n"
        md += f"- Meta-doğrulayıcı: {dict(Counter(str(x['meta']) for x in l6 if x['assessment'] == 'error_found'))}\n"
        # the number that decides whether F4 earns its place: does it catch the D cell without
        # refusing correct solutions?
        dcell = [r for r in records if r["labels"]["cell"] == "D" and r.get("l6")]
        caught = [r for r in dcell if "critic_error_confirmed" in r["l6"]["flags"]]
        right = [r for r in records if r["labels"]["solution_is_correct"] and r.get("l6")]
        wrongly = [r for r in right if "critic_error_confirmed" in r["l6"]["flags"]]
        md += f"- **D hücresi tespiti: {len(caught)}/{len(dcell)}**\n"
        md += f"- **Doğru çözümde yanlış suçlama: {len(wrongly)}/{len(right)}** (hedef 0)\n"
        overruled = [x for x in l6 if "critic_overruled_by_certificate" in x["flags"]]
        if overruled:
            md += f"- Sertifikanın iptal ettiği kritik raporu: {len(overruled)} " \
                  f"(adım kimlikleri: {[x['first_bad_step'] for x in overruled][:8]})\n"
    elif not args.no_l6:
        md += "\n## L6 kritik + meta-doğrulama (F4)\n\n- Hiçbir öğede çalışmadı.\n"

    if args.pathb:
        pb = [r for r in records if r.get("pathb")]
        md += "\n## Yol (b): serbest metin → LLM yeniden yapılandırma (elle IR ile)\n\n"

        def _block(rows, title):
            okb = sum(1 for r in rows if _expected_ok(r["labels"], r["pathb"]["verdict"]) is True)
            unkb = sum(1 for r in rows if r["pathb"]["verdict"] == "UNKNOWN")
            badb = sum(1 for r in rows if _expected_ok(r["labels"], r["pathb"]["verdict"]) is False)
            dd = [r for r in rows if r["labels"]["cell"] == "D"]
            det = sum(1 for r in dd if r["pathb"]["verdict"] == "INCORRECT")
            out = (f"- **{title}:** öğe {len(rows)} · doğru karar {okb} · UNKNOWN {unkb} · "
                   f"yanlış karar {badb} · D tespiti {det}/{len(dd)}\n")
            return out

        # An item whose LLM restructuring did not run fell back to the deterministic
        # answer-only extractor, which produces NO steps — so it cannot detect a D cell by
        # construction. Mixing those into one rate is how the first sweep reported "218 items,
        # 37 wrong decisions, D detection 3/39" for a path that had actually run on 34 items.
        real = [r for r in pb if r["pathb"]["n_steps"] > 0]
        fell_back = [r for r in pb if r["pathb"]["n_steps"] == 0]
        md += _block(pb, "Tümü (karışık)")
        md += _block(real, "Gerçekten yeniden yapılandırılan (adım üretildi)")
        if fell_back:
            md += (f"- Deterministik cevap-çıkarıcıya düşen: **{len(fell_back)}/{len(pb)}** — bunlarda adım "
                   f"yoktur, dolayısıyla D hücresi yapısal olarak yakalanamaz; yukarıdaki 'karışık' satır "
                   f"yol (b)'nin değil bu geri-düşmenin ölçümüdür.\n")
        md += f"- Cevap çapraz kontrolü uyuşmazlığı: {sum(1 for r in pb if r['pathb'].get('answers_agree') is False)}\n"
        md += f"- Nota indirgenen adımı olan öğe: {sum(1 for r in pb if r['pathb'].get('downgraded'))}\n"
        scope = sum(1 for r in pb if "answer_level_only" in (r["pathb"].get("flags") or []))
        md += (f"- Yalnız cevap düzeyinde doğrulanan (adım yok, `answer_level_only`): {scope}/{len(pb)}\n")
    cost = sum(r.get("cost_usd", 0) for r in records) + sum((r.get("pathb") or {}).get("cost_usd", 0) for r in records)
    ms = [r.get("ms", 0) for r in records]
    md += f"\n## Maliyet / süre\n\n- Toplam maliyet: **${cost:.2f}** · öğe başına ${cost/n:.3f}\n" if n else ""
    md += f"- Ortalama süre/öğe: {sum(ms)/n/1000:.1f} s · toplam LLM çağrısı: {sum(r.get('calls', 0) for r in records)}\n" if n else ""
    if s.get("spent_usd") is not None:
        md += (f"- Defter (yalnız önbellekten gelmeyen çağrılar, sınır bunu okur): **${s['spent_usd']:.2f}** · "
               f"önbellekten tekrar: ${s.get('replayed_usd', 0):.2f} · hizmet veren modeller: {s.get('served_models')}\n")
    ql = s.get("question_level")
    if ql:
        md += (f"- **Soru düzeyinde yanlış onay (birincil, plan §1): {ql['false_approved_questions']}/"
               f"{ql['negative_questions']} soru** · öğe düzeyinde {ql['false_approved_items']}/{ql['negative_items']} · "
               f"ölçüm sayılmayıp paydadan çıkan öğe: {ql['excluded_not_measured']}\n")
    if s.get("excluded_by_question"):
        md += f"- Örnek bir soruyu paylaştığı için dışarıda bırakılan öğe: {s['excluded_by_question']}\n"
    if s.get("sample"):
        md += f"- Örneklem: {s['sample']['n']} öğe, hücrelere dengeli, tohum {s['sample']['seed']}\n"
    md += "\n## Hatalı / UNKNOWN öğeler\n\n"
    for r in records:
        ok = _expected_ok(r["labels"], r.get("verdict"))
        if ok is not True:
            md += (f"- {r['labels']['id']} ({r['labels']['cell']}): {r.get('verdict')}"
                   f"{' (ölçüm değil)' if _not_measured(r) else ''} [hand={r.get('hand_verdict')}] "
                   f"ir={r.get('ir_accepted')}/{r.get('ir_reason')} kind={r.get('ir_task_kind')} vs {r.get('hand_task_kind')} "
                   f"flags={r.get('flags')} {('ERR ' + r['error']) if r.get('error') else ''}\n")
    return md


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--items", default=str(ROOT / "evalset" / "items"))
    ap.add_argument("--out", default=str(ROOT / "reports"))
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--ids", default=None)
    ap.add_argument("--filter", default=None)
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--no-l4", action="store_true")
    ap.add_argument("--no-l5", action="store_true")
    ap.add_argument("--no-l6", action="store_true", help="F4 kritik + meta-doğrulama katmanını kapat")
    ap.add_argument("--solver-family", choices=["anthropic", "meta", "anthropic_b"], default=None,
                    help="çözümleri üreten aile (DECISIONS §17). Verilmezse yargılayan katmanlar "
                         "varsayılana düşer ve her kayda `solver_family_unknown` bayrağı konur; "
                         "gerçek bir AI çözücünün çıktıları ölçülürken BU BAYRAK VERİLMELİDİR.")
    ap.add_argument("--max-cost", type=float, default=None,
                    help="önbellekten gelmeyen çağrıların toplamı bu dolar değerine ulaşınca taramayı durdur "
                         "(ücretli koşuda zorunlu)")
    ap.add_argument("--sample", type=int, default=None, help="hücrelere dengeli, tohumlu örneklem büyüklüğü")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--overwrite", action="store_true", help="aynı etiketin sonuçlarının üzerine yaz")
    ap.add_argument("--resume-cache", action="store_true",
                    help="dolu MATHVERIFY_LLM_CACHE_DIR ile bilerek devam et (yalnız bu ölçümün kendi önbelleği)")
    ap.add_argument("--pathb", action="store_true")
    ap.add_argument("--include-exemplars", action="store_true")
    ap.add_argument("--tag", default="f3")
    args = ap.parse_args(argv)
    from mathverify.extract import EXEMPLAR_IDS
    from mathverify.llm.base import LEDGER
    problems = _preflight(args, paid=_may_spend())
    if problems:
        for pr_ in problems:
            print("!! ÖN KONTROL: " + pr_, flush=True)
        raise SystemExit(2)
    all_items = load_items(Path(args.items))
    items = list(all_items)
    if args.ids:
        want = set(args.ids.split(","))
        items = [it for it in items if it["id"] in want]
    if args.filter:
        items = [it for it in items if it["id"].startswith(args.filter)]
    excluded_by_question = 0
    if not args.include_exemplars:
        exq = exemplar_questions(all_items)
        n0 = len(items)
        items = [it for it in items if it["id"] not in EXEMPLAR_IDS]
        n1 = len(items)
        items = [it for it in items if _question_key(it.get("question_tr")) not in exq]
        excluded_by_question = n1 - len(items)
        print(f"örnek dışı bırakılan: {n0 - n1} örnek öğe, aynı soruyu paylaşan {excluded_by_question} öğe", flush=True)
    if args.sample:
        items = stratified_sample(items, args.sample, args.seed)
    if args.limit:
        items = items[:args.limit]
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    progress = out / f"{args.tag}_progress.jsonl"
    progress.write_text("", encoding="utf-8")
    records = []
    t_all = time.perf_counter()
    aborted = None
    spent_at_stop = None
    skipped = 0
    spent = 0.0
    args.stop, args.lock, args.ledger_start = threading.Event(), threading.Lock(), LEDGER.fresh_usd()
    replay_start = LEDGER.replayed_usd()
    args.question_locks, args.question_locks_guard = {}, threading.Lock()
    items = question_order(items)
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futs = {pool.submit(run_item, it, args): it for it in items}
        # After a stop the loop keeps collecting: a call already running when the run stopped is paid for, so its
        # record and cost belong in the report. Nothing new starts (run_item checks the stop first).
        for k, fut in enumerate(as_completed(futs), start=1):
            if fut.cancelled():
                skipped += 1
                continue
            rec = fut.result()
            if rec.get("skipped"):
                skipped += 1
                continue
            records.append(rec)
            # every record that ran is written, also one that finished after a stop: it was paid for
            with progress.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({k_: v for k_, v in rec.items() if k_ not in ("extracted_ir", "tb")}, ensure_ascii=False, default=str) + "\n")
            if aborted:
                continue
            # A billing/auth failure is not a measurement: stop instead of burning the rest.
            # Primary signal is structural (`fatal`, set from LLMFatalError in run_item). The
            # substring scan is only a backstop for a provider wording the client has not
            # learned to classify yet, and it now reads the WHOLE reason: truncating it is how
            # the 18 Sep run burned 151 items without stopping (the substring guard of 828fb95,
            # replayed on that run's own records, fires on 0 of 218).
            blob = (rec.get("ir_reason") or "") + " " + (rec.get("error") or "")
            fatal = rec.get("fatal") or (blob if any(
                w in blob.lower() for w in ("credit", "billing", "balance", "quota", "insufficient_quota")) else None)
            if fatal:
                aborted = str(fatal)[:300]
                spent_at_stop = LEDGER.fresh_usd() - args.ledger_start
                print(f"\n!! DURDURULDU: sağlayıcı faturalama/kimlik hatası — {aborted}\n", flush=True)
                args.stop.set()
                for f in futs:
                    f.cancel()
                continue
            # the cap reads the ledger of fresh calls: path b, retries and an item that raised after paying are in
            # it, a replay from the cache is not (measurement F5). A spend cap is not an optimisation: an
            # unattended sweep that loops or picks an unexpectedly expensive effort can drain a balance.
            spent = LEDGER.fresh_usd() - args.ledger_start
            if args.max_cost and spent >= args.max_cost:
                aborted = f"spend cap reached: ${spent:.2f} >= ${args.max_cost:.2f}"
                spent_at_stop = spent
                print("\n!! DURDURULDU: harcama sınırı — " + aborted + "\n", flush=True)
                args.stop.set()
                for f in futs:
                    f.cancel()
            lab = rec["labels"]
            line = (f"[{k}/{len(items)}] {lab['id']:<18} {lab['cell']} -> {rec.get('verdict'):<9} "
                    f"arg={rec.get('argument')} hand={rec.get('hand_verdict')} "
                    f"ir={rec.get('ir_accepted')} rounds={rec.get('ir_rounds')} scores={rec.get('judge_scores')} "
                    f"kind={rec.get('ir_task_kind')} flags={[f for f in rec.get('flags', []) if f.startswith(('l4','l5','ir_','round'))]} "
                    f"${rec.get('cost_usd', 0):.2f} (toplam ${spent:.2f}) {rec.get('ms', 0)/1000:.0f}s"
                    + (f" ERR {rec['error']}" if rec.get("error") else ""))
            print(line, flush=True)
    records.sort(key=lambda r: r["labels"]["id"])
    summary = measured_summary(records)
    summary["total_ms"] = (time.perf_counter() - t_all) * 1000
    summary["aborted"] = aborted
    summary["spent_usd"] = round(LEDGER.fresh_usd() - args.ledger_start, 4)
    summary["replayed_usd"] = round(LEDGER.replayed_usd() - replay_start, 4)
    summary["spent_at_stop_usd"] = None if spent_at_stop is None else round(spent_at_stop, 4)
    summary["planned"] = len(items)
    summary["skipped"] = skipped
    summary["served_models"] = LEDGER.served_models()
    summary["served_mismatches"] = LEDGER.served_mismatches()
    from mathverify.llm import family_profile, judge_families, same_vendor_pairing, llm_versions
    summary["family_profile"] = family_profile()
    summary["roundtrip_same_vendor"] = same_vendor_pairing()
    _vers = llm_versions()
    summary["judge_models"] = {f: _vers.get(f"llm.{f}") for f in judge_families()}
    summary["question_level"] = question_level(records)
    summary["excluded_by_question"] = excluded_by_question
    summary["sample"] = {"n": args.sample, "seed": args.seed} if args.sample else None
    (out / f"{args.tag}_results.json").write_text(json.dumps({"summary": summary, "records": records}, ensure_ascii=False,
                                                              indent=1, default=str), encoding="utf-8")
    md = render_md(summary, records, args)
    (out / f"{args.tag}_report.md").write_text(md, encoding="utf-8")
    print(md)
    return summary


if __name__ == "__main__":
    main()
