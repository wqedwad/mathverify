"""Metrics of the real-question measurement (P1, DECISIONS §102). Pure functions over the run's records; no API.

A record is one question: its labels (key letter, figure, exam, year), its status, the extraction(s) and, for an
accepted extraction, the verdict of each of the five options verified as an answer-only claim. The key letter is
read here and nowhere in the pipeline.

Definitions (each rate with an exact Clopper-Pearson 95% interval; denominators are stated in the report):

- C, coverage: items whose key option gets CORRECT / measured items (an extraction the round-trip rejected is a
  measured item whose five options were not verified: it counts against C).
- q, proved misreading: items where the extracted IR provably states another problem than the key's: the key option
  gets INCORRECT (a certificate computed the IR's answer and proved it differs from the key) or a non-key option gets
  CORRECT. Over items with an accepted IR (primary) and over all measured items. Under the verifier's soundness this
  is a reading error of the extraction (or a key or transcription error, which the report cannot tell apart). A
  misreading that leaves every option UNKNOWN is invisible to it, so q is a lower bound of the misreading rate.
- FAR, false acceptance of distractors: non-key options given CORRECT / non-key options verified (four per item with
  an accepted IR). The four options of one item share one IR, so they are not independent: the item-level rate
  (items with any non-key CORRECT) is given beside it and is the one to quote with an interval.
- Two extractions (optional): on items where both IRs were accepted, a proved conflict is an option one IR certifies
  CORRECT and the other refutes (INCORRECT); it needs no key.
- Computed value ("truth-like" field): the value a certificate computed from the IR, read from the evidence fields
  listed in `TRUTH_FIELDS` (checked on the 85 hand-IR questions of the evaluation set; mc.consistency's own 'truth' is
  the option's value and is not one). Reported per task kind as present or absent; the verdict, not this field,
  decides q.

Nothing here prints question text, option text or a key letter: `render_md` writes ids and numbers only.
"""
from __future__ import annotations

import statistics
from collections import Counter, defaultdict
from typing import Any

LETTERS = ("A", "B", "C", "D", "E")

# Evidence fields that hold the value a certificate computed from the IR (not the claim, not the expression asked
# for). ("compare", "truth") is the nested comparison record of `equiv.answers_equivalent(claimed, truth)`.
TRUTH_FIELDS: dict[str, tuple[tuple[str, ...], ...]] = {
    "*": (("compare", "truth"), ("truth",)),
    "certify.algebra": (("target",),),
    "certify.calculus": (("value",), ("derivative",)),
    "certify.combinatorics": (("probability",), ("count",)),
    "certify.geometry_numeric": (("value",),),
    "certify.linalg": (("eigenvalues",),),
    "certify.series": (("value",), ("sum",)),
    "certify.trig": (("true_window",),),
}
_NOT_A_CERTIFICATE = ("mc.consistency", "sanity", "intake.", "ir.")

# The synthetic baseline the report prints beside FAR. The roadmap's figure is not in this repository and was not
# re-measured in its form (277 items x 4 wrong options, the cells of one question counted apart); the second one was
# measured on the evaluation set's own hand-written IRs, one item per question (`python -m harness.run_p1 --items
# evalset/items --extraction hand --include-exemplars`; DECISIONS §102).
SYNTHETIC_BASELINE = {
    "roadmap": {"false_accepts": 0, "wrong_options": 1108, "items": 277, "note": "yol haritası; yeniden ölçülmedi"},
    "hand_ir": {"false_accepts": 0, "wrong_options": 340, "items": 85, "key_correct": 82,
                "note": "el IR'ı, soru başına bir öğe, 11 Aralık 2026"},
}


# ------------------------------------------------------------------------------------------------ intervals
def _binom_cdf(k: int, n: int, p) -> Any:
    import mpmath as mp
    if k < 0:
        return mp.mpf(0)
    if k >= n:
        return mp.mpf(1)
    # P(X <= k) = I_{1-p}(n-k, k+1)
    return mp.betainc(n - k, k + 1, 0, 1 - p, regularized=True)


def clopper_pearson(k: int, n: int, level: float = 0.95) -> tuple[float, float] | None:
    """Exact (Clopper-Pearson) two-sided interval for k successes in n trials, by bisection on the binomial tail
    (mpmath at 30 digits; no scipy in the lock). None for n = 0."""
    if n <= 0:
        return None
    if not 0 <= k <= n:
        raise ValueError(f"k={k} outside 0..{n}")
    import mpmath as mp
    with mp.workdps(30):           # local precision: the process-wide mp.dps of other callers is left alone (C7)
        return _clopper_pearson(k, n, level, mp)


def _clopper_pearson(k: int, n: int, level: float, mp) -> tuple[float, float]:
    a = (1 - level) / 2

    def solve(f, lo=mp.mpf(0), hi=mp.mpf(1)):
        for _ in range(200):          # f is monotone increasing in p
            mid = (lo + hi) / 2
            if f(mid) < 0:
                lo = mid
            else:
                hi = mid
        return float((lo + hi) / 2)

    lower = 0.0 if k == 0 else solve(lambda p: (1 - _binom_cdf(k - 1, n, p)) - a)   # P(X >= k | p) = a
    upper = 1.0 if k == n else solve(lambda p: a - _binom_cdf(k, n, p))           # P(X <= k | p) = a
    return lower, upper


def rate(k: int, n: int) -> dict[str, Any]:
    ci = clopper_pearson(k, n)
    return {"k": k, "n": n, "p": (k / n if n else None), "ci95": ci}


def fmt_rate(r: dict[str, Any]) -> str:
    if not r["n"]:
        return f"{r['k']}/0 (—)"
    lo, hi = r["ci95"]
    return f"{r['k']}/{r['n']} = {r['p']:.3f} [{lo:.3f}, {hi:.3f}]"


# ------------------------------------------------------------------------------------------------ evidence
def computed_value(layers: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The first value a certificate computed from the IR, from a layer that decided (pass/fail), else from any
    certificate layer. {"layer", "field", "value", "decided"} or None."""
    def look(layer):
        ev = layer.get("evidence") or {}
        for path in TRUTH_FIELDS.get(layer.get("layer"), ()) + TRUTH_FIELDS["*"]:
            cur: Any = ev
            for k in path:
                cur = cur.get(k) if isinstance(cur, dict) else None
                if cur is None:
                    break
            if cur is not None and str(cur).strip():
                return {"layer": layer.get("layer"), "field": ".".join(path), "value": str(cur)[:400]}
        return None
    certs = [l for l in layers if not str(l.get("layer", "")).startswith(_NOT_A_CERTIFICATE)]
    for decided in (True, False):
        for l in certs:
            if (l.get("verdict") in ("pass", "fail")) == decided:
                hit = look(l)
                if hit:
                    return {**hit, "decided": decided}
    return None


def option_record(result, ms: float) -> dict[str, Any]:
    """What a run keeps of one option's VerificationResult: verdict, flags, the deciding layers, the computed value."""
    layers = [{"layer": l.layer, "verdict": l.verdict, "evidence": l.evidence or {}} for l in result.layers]
    return {"verdict": result.verdict, "flags": list(result.flags),
            "argument": result.argument.value if getattr(result, "argument", None) is not None else None,
            "decided_by": [l["layer"] for l in layers if l["verdict"] in ("pass", "fail")
                           and not l["layer"].startswith(_NOT_A_CERTIFICATE)],
            "computed": computed_value(layers), "ms": round(ms),
            # why each layer that decided nothing abstained (its reason and, for a crash, where): the per-item cause
            # of an UNKNOWN; the results file is private (it holds the IR), the report never prints these
            "abstained": [{"layer": l.layer, "reason": str((l.evidence or {}).get("reason", ""))[:240],
                           "flags": list(l.flags or []),
                           **({"where": l.evidence["where"]} if (l.evidence or {}).get("where") else {})}
                          for l in result.layers if l.verdict == "unknown"]}


# ------------------------------------------------------------------------------------------------ per item
def outcome(options: dict[str, dict[str, Any]] | None, key: str) -> dict[str, Any] | None:
    """The item-level reading of five option verdicts against the key letter (None when nothing was verified)."""
    if not options:
        return None
    v = {L: (options.get(L) or {}).get("verdict", "UNKNOWN") for L in LETTERS}
    others = [L for L in LETTERS if L != key]
    other_correct = sum(1 for L in others if v[L] == "CORRECT")
    return {"key_verdict": v.get(key, "UNKNOWN"),
            "key_correct": v.get(key) == "CORRECT",
            "key_refuted": v.get(key) == "INCORRECT",
            "other_correct": other_correct,
            "other_incorrect": sum(1 for L in others if v[L] == "INCORRECT"),
            "other_unknown": sum(1 for L in others if v[L] == "UNKNOWN"),
            "n_correct": sum(1 for L in LETTERS if v[L] == "CORRECT"),
            "misread_proved": v.get(key) == "INCORRECT" or other_correct > 0,
            "has_computed": any((options.get(L) or {}).get("computed") for L in LETTERS)}


def _computed_values(opts: dict[str, dict[str, Any]]) -> set[str]:
    return {str(((opts.get(L) or {}).get("computed") or {}).get("value") or "") for L in LETTERS} - {""}


def conflict(a: dict[str, dict[str, Any]] | None, b: dict[str, dict[str, Any]] | None) -> dict[str, Any] | None:
    """Two extractions' option verdicts compared, key-free. None unless both were verified."""
    if not a or not b:
        return None
    va = {L: (a.get(L) or {}).get("verdict") for L in LETTERS}
    vb = {L: (b.get(L) or {}).get("verdict") for L in LETTERS}
    proved = [L for L in LETTERS if {va[L], vb[L]} == {"CORRECT", "INCORRECT"}]
    ca = [L for L in LETTERS if va[L] == "CORRECT"]
    cb = [L for L in LETTERS if vb[L] == "CORRECT"]
    vals_a, vals_b = _computed_values(a), _computed_values(b)
    return {"proved_conflict": bool(proved), "n_letters_in_conflict": len(proved),
            "answer_differs": len(ca) == 1 and len(cb) == 1 and ca != cb,
            "vector_differs": va != vb,
            "computed_text_differs": bool(vals_a and vals_b and vals_a != vals_b)}


def _note_flag(f: str) -> bool:
    """The extraction's note flags (`pipeline.extraction_flags`), on every verdict of an IR: not a reason."""
    return f.startswith(("ir_", "roundtrip_"))


def is_measured(r: dict[str, Any]) -> bool:
    return r.get("status") == "measured"


def accepted(r: dict[str, Any], which: str = "extraction") -> bool:
    return bool((r.get(which) or {}).get("accepted")) and bool(r.get("options" if which == "extraction" else "options_b"))


# ------------------------------------------------------------------------------------------------ summary
def _q(xs, p):
    xs = sorted(xs)
    if not xs:
        return None
    i = min(len(xs) - 1, max(0, round(p * (len(xs) - 1))))
    return round(xs[i])


def _split(records, keyfn) -> dict[str, dict[str, Any]]:
    groups: dict[str, list] = defaultdict(list)
    for r in records:
        groups[keyfn(r)].append(r)
    return {k: rate(sum(1 for r in rs if (r.get("outcome") or {}).get("key_correct")), len(rs))
            for k, rs in sorted(groups.items(), key=lambda kv: str(kv[0]))}


def summarize(records: list[dict[str, Any]]) -> dict[str, Any]:
    measured = [r for r in records if is_measured(r)]
    acc = [r for r in measured if accepted(r)]
    for r in records:
        r["outcome"] = outcome(r.get("options"), r["labels"]["answer_key"]) if is_measured(r) else None
        r["outcome_b"] = outcome(r.get("options_b"), r["labels"]["answer_key"]) if is_measured(r) else None
        r["conflict"] = conflict(r.get("options"), r.get("options_b")) if is_measured(r) else None
    o = lambda r: r.get("outcome") or {}                      # noqa: E731
    s: dict[str, Any] = {
        "items": len(records),
        "measured": len(measured),
        "not_measured": {"n": sum(1 for r in records if r.get("status") == "not_measured"),
                         "ids": [r["id"] for r in records if r.get("status") == "not_measured"],
                         "reasons": dict(Counter(r.get("status_reason") for r in records
                                                 if r.get("status") == "not_measured"))},
        "not_run": {"n": sum(1 for r in records if r.get("status") == "not_run"),
                    "ids": [r["id"] for r in records if r.get("status") == "not_run"],
                    "reasons": dict(Counter(r.get("status_reason") for r in records if r.get("status") == "not_run"))},
        "accepted": rate(len(acc), len(measured)),
        "reject_reasons": dict(Counter((r.get("extraction") or {}).get("reason_class") for r in measured
                                       if not accepted(r))),
    }
    # verifier infrastructure (C4): not a measurement, listed with its flags, and C as it would read had they counted
    infra = [r for r in records if r.get("status") == "not_measured" and r.get("status_reason") == "verifier_infrastructure"]
    infra_correct = sum(1 for r in infra if (outcome(r.get("options"), r["labels"]["answer_key"]) or {}).get("key_correct"))
    s["infra_excluded"] = {"n": len(infra), "ids": [r["id"] for r in infra],
                           "flags": dict(Counter(f for r in infra for fl in (r.get("infra") or {}).values() for f in fl)),
                           "C_if_counted": rate(sum(1 for r in measured if o(r).get("key_correct")) + infra_correct,
                                                len(measured) + len(infra))}
    # an optional attempt that ran out of time (DECISIONS §112): measured, the verdict is the needed route's; listed
    # because the same item may be decided on a faster machine (coverage that depends on the machine, never a verdict)
    ot = [r for r in measured if any((op or {}).get("optional_timeouts") for op in (r.get("options") or {}).values())]
    s["optional_timeouts"] = {"n": len(ot), "ids": [r["id"] for r in ot],
                              "key_unknown": [r["id"] for r in ot if o(r).get("key_verdict") == "UNKNOWN"]}
    s["budget_stopped"] = [r["id"] for r in records if r.get("status_reason") == "budget_stop"]
    s["C"] = rate(sum(1 for r in measured if o(r).get("key_correct")), len(measured))
    s["C_given_accepted"] = rate(sum(1 for r in acc if o(r).get("key_correct")), len(acc))
    s["C_by_figure"] = _split(measured, lambda r: "şekilli" if r["labels"].get("figure") else "şekilsiz")
    s["C_by_exam"] = _split(measured, lambda r: r["labels"].get("exam") or "?")
    s["C_by_year"] = _split(measured, lambda r: str(r["labels"].get("year")))
    s["C_by_task_kind"] = _split(measured, lambda r: (r.get("extraction") or {}).get("task_kind")
                                 if accepted(r) else "(IR reddedildi)")
    s["key_verdicts"] = dict(Counter(o(r).get("key_verdict") for r in acc))
    # why the key option stayed UNKNOWN: its flags (the extraction's note flags aside), counted per item
    unk = [r for r in acc if o(r).get("key_verdict") == "UNKNOWN"]
    s["key_unknown_flags"] = dict(Counter(f for r in unk for f in sorted(set(
        ((r.get("options") or {}).get(r["labels"]["answer_key"]) or {}).get("flags") or [])) if not _note_flag(f))
        .most_common())
    s["key_unknown_no_flag"] = sum(1 for r in unk if not [f for f in (((r.get("options") or {}).get(
        r["labels"]["answer_key"]) or {}).get("flags") or []) if not _note_flag(f)])
    s["q"] = rate(sum(1 for r in acc if o(r).get("misread_proved")), len(acc))
    s["q_all_measured"] = rate(sum(1 for r in measured if o(r).get("misread_proved")), len(measured))
    s["q_key_refuted"] = rate(sum(1 for r in acc if o(r).get("key_refuted")), len(acc))
    s["q_other_correct"] = rate(sum(1 for r in acc if o(r).get("other_correct")), len(acc))
    s["q_by_figure"] = {k: rate(sum(1 for r in acc if o(r).get("misread_proved")
                                    and bool(r["labels"].get("figure")) == (k == "şekilli")),
                                sum(1 for r in acc if bool(r["labels"].get("figure")) == (k == "şekilli")))
                        for k in ("şekilli", "şekilsiz")}
    s["multiple_correct_items"] = [r["id"] for r in acc if o(r).get("n_correct", 0) > 1]
    s["FAR_options"] = rate(sum(o(r).get("other_correct", 0) for r in acc), 4 * len(acc))
    s["FAR_items"] = rate(sum(1 for r in acc if o(r).get("other_correct")), len(acc))
    s["wrong_option_verdicts"] = {"CORRECT": sum(o(r).get("other_correct", 0) for r in acc),
                                  "INCORRECT": sum(o(r).get("other_incorrect", 0) for r in acc),
                                  "UNKNOWN": sum(o(r).get("other_unknown", 0) for r in acc)}
    s["synthetic_baseline"] = SYNTHETIC_BASELINE
    # computed-value presence per task kind (metric 5)
    by_kind: dict[str, list] = defaultdict(list)
    for r in acc:
        by_kind[(r.get("extraction") or {}).get("task_kind") or "?"].append(r)
    s["truth_field_by_kind"] = {
        k: {"items": len(rs), "with_computed": sum(1 for r in rs if o(r).get("has_computed")),
            "fields": dict(Counter(f"{c['layer']}:{c['field']}" for r in rs for L in LETTERS
                                   for c in [((r.get("options") or {}).get(L) or {}).get("computed")] if c))}
        for k, rs in sorted(by_kind.items())}
    s["key_refuted_with_computed"] = sum(1 for r in acc if o(r).get("key_refuted") and o(r).get("has_computed"))
    s["key_unknown_with_computed"] = sum(1 for r in acc if o(r).get("key_verdict") == "UNKNOWN"
                                         and o(r).get("has_computed"))
    # second extraction (a B that failed on the API or missed the cache is listed, not compared)
    both = [r for r in measured if r.get("extraction_b") is not None]
    s["second_not_measured"] = dict(Counter(r["second_not_measured"] for r in measured if r.get("second_not_measured")))
    if both:
        acc_b = [r for r in both if accepted(r, "extraction_b")]
        pair = [r for r in both if r.get("conflict") is not None]
        ob = lambda r: r.get("outcome_b") or {}                # noqa: E731
        s["second"] = {
            "items": len(both),
            "accepted_b": rate(len(acc_b), len(both)),
            "both_accepted": len(pair),
            "accept_discordant": sum(1 for r in both if accepted(r) != accepted(r, "extraction_b")),
            "proved_conflict": rate(sum(1 for r in pair if r["conflict"]["proved_conflict"]), len(pair)),
            "answer_differs": sum(1 for r in pair if r["conflict"]["answer_differs"]),
            "vector_differs": sum(1 for r in pair if r["conflict"]["vector_differs"]),
            "computed_text_differs": sum(1 for r in pair if r["conflict"]["computed_text_differs"]),
            "task_kind_differs": sum(1 for r in pair if (r.get("extraction") or {}).get("task_kind")
                                     != (r.get("extraction_b") or {}).get("task_kind")),
            "C_b": rate(sum(1 for r in both if ob(r).get("key_correct")), len(both)),
            "q_b": rate(sum(1 for r in acc_b if ob(r).get("misread_proved")), len(acc_b)),
            # a design option, not the product: CORRECT only when both IRs certify the option
            "C_both_agree": rate(sum(1 for r in both if o(r).get("key_correct") and ob(r).get("key_correct")),
                                 len(both)),
            "FAR_items_both_agree": rate(sum(1 for r in pair if any(
                ((r["options"].get(L) or {}).get("verdict") == "CORRECT"
                 and (r["options_b"].get(L) or {}).get("verdict") == "CORRECT")
                for L in LETTERS if L != r["labels"]["answer_key"])), len(pair)),
            "conflict_ids": [r["id"] for r in pair if r["conflict"]["proved_conflict"]],
        }
    # cost and latency
    # every item that called the API is in the cost, a non-measurement too (its calls were paid for)
    attempted = [r for r in records if r.get("status") in ("measured", "not_measured")]
    fresh = [(r.get("cost") or {}).get("fresh_usd_a", 0.0) for r in attempted]
    fresh_b = [(r.get("cost") or {}).get("fresh_usd_b", 0.0) for r in attempted]
    ext_ms = [(r.get("extraction") or {}).get("ms") or 0 for r in measured]
    ver_ms = [r.get("verify_ms") or 0 for r in acc]
    s["cost"] = {"fresh_usd_a_total": round(sum(fresh), 4),
                 "fresh_usd_a_per_item": round(statistics.mean(fresh), 4) if fresh else None,
                 "fresh_usd_a_max": round(max(fresh), 4) if fresh else None,
                 "fresh_usd_b_total": round(sum(fresh_b), 4),
                 "fresh_usd_b_per_item": round(statistics.mean(fresh_b), 4) if both else None,
                 "rounds": dict(Counter((r.get("extraction") or {}).get("rounds") for r in measured))}
    s["latency_ms"] = {"extraction_median": _q(ext_ms, 0.5), "extraction_p90": _q(ext_ms, 0.9),
                       "verify5_median": _q(ver_ms, 0.5), "verify5_p90": _q(ver_ms, 0.9)}
    # the item lists the report prints: ids only
    s["ids"] = {"key_refuted": [r["id"] for r in acc if o(r).get("key_refuted")],
                "other_correct": [r["id"] for r in acc if o(r).get("other_correct")],
                "key_unknown": [r["id"] for r in acc if o(r).get("key_verdict") == "UNKNOWN"],
                "rejected": [r["id"] for r in measured if not accepted(r)]}
    return s


# ------------------------------------------------------------------------------------------------ report
def _tbl(d: dict[str, dict[str, Any]]) -> str:
    out = "| Grup | Kapsama C (CP %95) |\n|---|---|\n"
    for k, r in d.items():
        out += f"| {k} | {fmt_rate(r)} |\n"
    return out


def _ids(xs, n=60) -> str:
    xs = list(xs)
    return (", ".join(f"`{x}`" for x in xs[:n]) + (f" … (+{len(xs) - n})" if len(xs) > n else "")) if xs else "yok"


def render_md(s: dict[str, Any], meta: dict[str, Any]) -> str:
    """The run's summary in Turkish: ids and numbers only (no question text, no option text, no key letters)."""
    md = f"# P1 — gerçek soru ölçümü ({meta.get('title', '')})\n\n"
    if meta.get("invalid"):
        md += ("> **GEÇERSİZ KOŞU:** " + "; ".join(meta["invalid"]) + ". Bu sayılar ölçüm diye alıntılanmaz.\n\n")
    if meta.get("aborted"):
        md += (f"> **KISMİ SONUÇ: koşu durduruldu** ({meta['aborted']}). Sıra katmanlı olduğundan koşulan öğeler "
               "planın katmanlı bir alt örneğidir; hangi katmanların kapsandığı aşağıdaki tabloda.\n\n")
    if meta.get("roundtrip_same_vendor"):
        md += ("> **Tek sağlayıcı:** gidiş-dönüş hakemleri aynı şirketin iki modeli (DECISIONS §96); kabul oranı "
               "çapraz aile koşusundan zayıf okunur.\n\n")
    md += (f"Çıkarım kaynağı: **{meta.get('extraction_source')}** · öğe {s['items']} · ölçülen {s['measured']} · "
           f"ölçüm değil (API/düzenek) {s['not_measured']['n']} · koşmadı {s['not_run']['n']}\n\n")
    cfg = meta.get("config") or {}
    if cfg:
        models = ", ".join(f"{k}={v}" for k, v in sorted((cfg.get("models") or {}).items()) if v) or "—"
        md += (f"Yapılandırma: profil {cfg.get('family_profile')} · modeller {models} · ikinci çıkarım "
               f"{cfg.get('second_family') or 'yok'} · şekil açıklaması {'gönderildi' if cfg.get('with_figure_description') else 'gönderilmedi'}"
               f" · commit {cfg.get('commit')}\n\n")
    md += ("Aralıklar Clopper–Pearson (kesin, iki yanlı %95). Tanımlar `harness/p1_metrics.py` ve DECISIONS §102, "
           "§104; rapor yalnız kimlik ve sayı taşır.\n\n")
    order = meta.get("order") or {}
    if meta.get("strata"):
        md += (f"Sıra: {order.get('kind')} (tohum {order.get('seed')}, örneklem {order.get('sample') or 'hepsi'}; "
               f"katman {order.get('strata')}). Planlanan {meta.get('planned')}.\n\n")
        md += "| Katman | Klasörde | Planlanan | Ölçülen | Ölçüm değil | Koşmadı |\n|---|---|---|---|---|---|\n"
        for k, v in meta["strata"].items():
            md += (f"| {k} | {v['folder']} | {v['planned']} | {v['measured']} | {v['not_measured']} | "
                   f"{v['not_run']} |\n")
        md += "\n"
    md += "## 1. Kapsama (anahtar şık CORRECT)\n\n"
    md += f"- **C = {fmt_rate(s['C'])}** (payda: ölçülen öğe; reddedilen IR C'ye karşı sayılır)\n"
    md += f"- C | IR kabul: {fmt_rate(s['C_given_accepted'])}\n"
    md += f"- Anahtar şıkkın kararları (IR kabul edilenlerde): {s['key_verdicts']}\n"
    md += (f"- Anahtar şık UNKNOWN kaldığında bayrakları (öğe sayısı; çıkarımın not bayrakları hariç): "
           f"{s['key_unknown_flags'] or 'yok'}; bayraksız {s['key_unknown_no_flag']}\n")
    ie = s["infra_excluded"]
    md += (f"- Doğrulayıcı altyapı hatası yüzünden ölçüm dışı (UNKNOWN şık + {', '.join(ie['flags']) or 'bayrak yok'}): "
           f"{ie['n']} öğe; sayılsalardı C {fmt_rate(ie['C_if_counted'])}\n")
    ot = s.get("optional_timeouts") or {"n": 0, "key_unknown": []}
    md += (f"- İsteğe bağlı bir sertifika denemesi süresini aştı (ölçüldü, karar zorunlu yolunki; daha hızlı makinede "
           f"karar verilebilir): {ot['n']} öğe, anahtarı UNKNOWN kalan {len(ot['key_unknown'])}\n\n")
    md += _tbl(s["C_by_figure"]) + "\n" + _tbl(s["C_by_exam"]) + "\n"
    if any(k != "None" for k in s["C_by_year"]):
        md += _tbl(s["C_by_year"]) + "\n"
    md += "Görev türüne göre (çıkarılan IR'ın türü):\n\n" + _tbl(s["C_by_task_kind"]) + "\n"
    md += "## 2. Okuma sadakati q (kanıtlı yanlış okuma)\n\n"
    md += (f"- **q = {fmt_rate(s['q'])}** (payda: IR'ı kabul edilen öğe; anahtar INCORRECT ya da anahtar dışı bir şık "
           f"CORRECT). Tüm ölçülenler paydada: {fmt_rate(s['q_all_measured'])}\n")
    md += f"- Anahtar şık çürütüldü (sertifikanın hesapladığı cevap anahtardan farklı): {fmt_rate(s['q_key_refuted'])}\n"
    md += f"- Anahtar dışı bir şık CORRECT: {fmt_rate(s['q_other_correct'])}\n"
    md += "- Şekle göre q: " + "; ".join(f"{k} {fmt_rate(v)}" for k, v in s["q_by_figure"].items()) + "\n"
    md += f"- Birden çok şıkkı CORRECT olan öğe: {_ids(s['multiple_correct_items'])}\n"
    md += ("- q bir alt sınırdır: bütün şıkları UNKNOWN bırakan yanlış okuma görünmez. Anahtar/dizgi hatası ile okuma "
           "hatası bu sayıdan ayrılamaz; listedeki öğeler elle bakılır.\n\n")
    md += "## 3. Çeldiricide yanlış onay\n\n"
    md += (f"- **Şık düzeyinde: {fmt_rate(s['FAR_options'])}** (payda: IR'ı kabul edilen öğelerin dört yanlış şıkkı; "
           f"şıklar aynı IR'ı paylaştığından bağımsız değil, aralık iyimserdir)\n")
    md += f"- **Öğe düzeyinde (en az bir yanlış şık CORRECT): {fmt_rate(s['FAR_items'])}** — alıntılanacak aralık bu\n"
    md += f"- Yanlış şıkların kararları: {s['wrong_option_verdicts']}\n"
    b = s["synthetic_baseline"]
    md += (f"- Sentetik taban: yol haritası {b['roadmap']['false_accepts']}/{b['roadmap']['wrong_options']} "
           f"({b['roadmap']['items']} öğe; {b['roadmap']['note']}); el IR'ıyla {b['hand_ir']['false_accepts']}/"
           f"{b['hand_ir']['wrong_options']} ({b['hand_ir']['items']} soru; {b['hand_ir']['note']})\n\n")
    sec = s.get("second")
    md += "## 4. İki bağımsız çıkarım\n\n"
    if sec:
        md += (f"- İkinci çıkarım kabul: {fmt_rate(sec['accepted_b'])} · ikisi de kabul: {sec['both_accepted']} · "
               f"kabulde ayrışan: {sec['accept_discordant']}\n")
        md += (f"- **Kanıtlı çelişki (bir IR'ın CORRECT dediği şıkkı öteki INCORRECT dedi): "
               f"{fmt_rate(sec['proved_conflict'])}** · tek CORRECT harfi farklı: {sec['answer_differs']} · "
               f"karar vektörü farklı: {sec['vector_differs']} · hesaplanan değer metni farklı (eşitlik sınanmadı, üst "
               f"sınır): {sec['computed_text_differs']} · görev türü farklı: {sec['task_kind_differs']}\n")
        md += f"- İkinci çıkarımla C: {fmt_rate(sec['C_b'])} · q: {fmt_rate(sec['q_b'])}\n"
        md += (f"- Tasarım seçeneği (ürün değil): iki IR'ın da onayladığı şık CORRECT sayılsaydı C "
               f"{fmt_rate(sec['C_both_agree'])}, öğe düzeyinde yanlış onay {fmt_rate(sec['FAR_items_both_agree'])}\n")
        md += f"- Çelişen öğeler: {_ids(sec['conflict_ids'])}\n"
        md += f"- İkinci çıkarımı ölçüm olmayan öğe (karşılaştırmada yok): {s['second_not_measured'] or 'yok'}\n\n"
    else:
        md += "- Koşulmadı (`--second-extraction` verilmedi).\n\n"
    md += "## 5. Kanıtta hesaplanan değer alanı (görev türüne göre)\n\n| Tür | Öğe | Alanı olan | Alanlar |\n|---|---|---|---|\n"
    for k, v in s["truth_field_by_kind"].items():
        md += f"| {k} | {v['items']} | {v['with_computed']} | {', '.join(sorted(v['fields'])) or '—'} |\n"
    md += (f"\n- Anahtarı çürütülen ve hesaplanan değeri kayıtta olan öğe: {s['key_refuted_with_computed']}; anahtarı "
           f"UNKNOWN kalıp yine de hesaplanan değeri olan öğe: {s['key_unknown_with_computed']} (JSON'da)\n\n")
    md += "## 6. Çıkarım, maliyet, süre\n\n"
    md += f"- IR kabul: {fmt_rate(s['accepted'])} · ret nedenleri: {s['reject_reasons'] or 'yok'}\n"
    c = s["cost"]
    md += (f"- Defterden taze harcama (önbellekten gelenler hariç): birinci çıkarım toplam ${c['fresh_usd_a_total']:.2f}, "
           f"öğe başına {('$%.4f' % c['fresh_usd_a_per_item']) if c['fresh_usd_a_per_item'] is not None else '—'}, "
           f"en çok {('$%.4f' % c['fresh_usd_a_max']) if c['fresh_usd_a_max'] is not None else '—'}; ikinci çıkarım "
           f"toplam ${c['fresh_usd_b_total']:.2f}"
           f"{(', öğe başına $%.4f' % c['fresh_usd_b_per_item']) if c['fresh_usd_b_per_item'] is not None else ''}\n")
    if meta.get("ledger"):
        md += (f"- Süreç defteri: taze ${meta['ledger']['fresh_usd']:.2f}, önbellekten ${meta['ledger']['replayed_usd']:.2f}"
               f", hizmet veren modeller {meta['ledger'].get('served_models')}\n")
    md += f"- Tur sayısı dağılımı: {c['rounds']}\n"
    sp = meta.get("spend")
    if sp:
        g = sp["guard"]
        md += (f"- Harcama koruması: bu koşunun sınırı ${sp['cap_usd']:.2f} (= min(--max-cost ${sp['max_cost_usd']:.2f}, "
               f"--budget-total ${sp['budget_total_usd']:.2f} − önceki koşular ${sp['prior_usd']:.2f})); koruma "
               f"${g['spent_usd']:.4f} saydı (kesin olmayan ${g['uncertain_usd']:.4f}, {g['uncertain_calls']} çağrı), "
               f"{g['calls']} çağrı, en büyük çağrı sınırı ${g['max_call_bound_usd']:.4f}, reddedilen {g['refused']}, "
               f"sınırını aşan çağrı {len(g['violations'])}; durma: {g['stopped'] or 'yok'}\n")
        md += (f"- Önbellek: okunan {g['cache_read_tokens']} token, yazılan {g['cache_write_tokens']} token "
               f"(yazım primi ${g['cache_write_premium_usd']:.4f})\n")
    lt = s["latency_ms"]
    md += (f"- Süre (ms): çıkarım medyan {lt['extraction_median']}, p90 {lt['extraction_p90']}; beş şıkkın doğrulanması "
           f"medyan {lt['verify5_median']}, p90 {lt['verify5_p90']}\n\n")
    md += "## 7. Öğe listeleri (yalnız kimlik)\n\n"
    md += f"- Anahtarı çürütülen: {_ids(s['ids']['key_refuted'])}\n"
    md += f"- Anahtar dışı şıkkı CORRECT: {_ids(s['ids']['other_correct'])}\n"
    md += f"- IR kabul, anahtar UNKNOWN: {_ids(s['ids']['key_unknown'])}\n"
    md += f"- IR reddedildi: {_ids(s['ids']['rejected'])}\n"
    md += (f"- Ölçüm değil (API/düzenek hatası; paydalarda yok): {_ids(s['not_measured']['ids'])} "
           f"{s['not_measured']['reasons'] or ''}\n")
    md += f"- Koşmadı: {_ids(s['not_run']['ids'])} {s['not_run']['reasons'] or ''}\n"
    md += f"- Doğrulayıcı altyapısı (ölçüm dışı): {_ids(s['infra_excluded']['ids'])}\n"
    md += f"- Harcama koruması çağrıyı reddetti (ölçüm dışı): {_ids(s['budget_stopped'])}\n"
    return md
