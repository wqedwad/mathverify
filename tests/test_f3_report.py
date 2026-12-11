"""The F3 report renderer, exercised offline.

`render_md` only runs when a sweep has credit, so a crash or a misleading line in it stays
invisible until money is being spent. Both happened: the "Yol (b)" section reported 218 items
for a path that had actually run on 34, because the other 184 had silently fallen back to the
deterministic answer-only extractor.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from harness.run_f3 import render_md  # noqa: E402
from harness.metrics import summarize  # noqa: E402


class _Args:
    no_l4 = no_l5 = no_l6 = False
    pathb = True
    include_exemplars = False


def _rec(id_, cell, verdict, *, n_steps, pb_verdict=None, flags=()):
    return {"labels": {"id": id_, "cell": cell, "level": "TYT", "topic": "problemler",
                       "solution_is_correct": cell in ("A", "B"), "first_bad_step": None},
            "verdict": verdict, "confidence": 0.99, "first_bad_step": None, "flags": [],
            "stage": "done", "ir_accepted": True, "ir_reason": "roundtrip_passed", "ir_rounds": 1,
            "judge_scores": {"anthropic": 10, "meta": 10}, "ir_task_kind": "evaluate",
            "hand_task_kind": "evaluate", "hand_verdict": verdict, "cost_usd": 0.1, "calls": 3,
            "ms": 1000.0, "layers": [], "l4": None, "l5": None, "l6": None,
            "pathb": {"verdict": pb_verdict or verdict, "confidence": 0.99, "first_bad_step": None,
                      "flags": list(flags), "answers_agree": True, "downgraded": [],
                      "n_steps": n_steps, "cost_usd": 0.02, "calls": 1}}


def test_the_path_b_section_separates_real_restructuring_from_the_fallback():
    records = [
        # genuinely restructured: steps exist, the broken one is caught
        _rec("i1", "D", "INCORRECT", n_steps=3, pb_verdict="INCORRECT"),
        # fell back to the answer-only extractor: no steps, so a D cell cannot be caught
        _rec("i2", "D", "INCORRECT", n_steps=0, pb_verdict="CORRECT",
             flags=("answer_level_only",)),
        _rec("i3", "A", "CORRECT", n_steps=0, pb_verdict="CORRECT",
             flags=("answer_level_only",)),
    ]
    md = render_md(summarize(records), records, _Args())
    assert "Gerçekten yeniden yapılandırılan" in md
    assert "Deterministik cevap-çıkarıcıya düşen: **2/3**" in md
    assert "D tespiti 1/1" in md, "the real-restructuring block must not be diluted by fallbacks"
    assert "answer_level_only`): 2/3" in md


def test_the_renderer_survives_a_sweep_with_no_path_b_records():
    records = [_rec("i1", "A", "CORRECT", n_steps=2)]
    for r in records:
        r.pop("pathb")

    class _NoPathB(_Args):
        pathb = False

    md = render_md(summarize(records), records, _NoPathB())
    assert "Yol (b)" not in md


def test_a_fatal_record_is_visible_in_the_report():
    """A sweep stopped by an empty balance must not look like a sweep that simply abstained."""
    rec = _rec("i1", "A", "UNKNOWN", n_steps=0)
    rec["fatal"] = "LLMCreditError: credit balance is too low"
    rec["flags"] = ["llm_fatal"]
    rec["ir_accepted"] = False
    rec["ir_reason"] = "llm_error: credit balance is too low"
    md = render_md(summarize([rec]), [rec], _Args())
    assert "i1" in md and "UNKNOWN" in md


def test_rates_count_measurements_only_and_the_report_says_so():
    """Measurement round 3: an UNKNOWN caused by the provider is not the verifier abstaining. It leaves the
    table's denominator, is counted in one line, and is marked in the item list."""
    from harness.run_f3 import measured_summary
    ok = _rec("i1", "A", "CORRECT", n_steps=2)
    wrong = _rec("i2", "C", "INCORRECT", n_steps=2)
    down = _rec("i3", "A", "UNKNOWN", n_steps=0)
    down.update(flags=["ir_unavailable", "ir_reason:llm_error: roundtrip_judge [meta] 503"], ir_accepted=False,
                ir_reason="llm_error: roundtrip_judge [meta] 503")
    abstain = _rec("i4", "C", "UNKNOWN", n_steps=2)
    records = [ok, wrong, down, abstain]
    s = measured_summary(records)
    assert s["solution_level_ABCD"]["n"] == 3 and s["solution_level_ABCD"]["UNKNOWN"] == 1
    assert s["not_measured"] == {"items": 1, "ids": ["i3"]}
    md = render_md(s, records, _Args())
    assert "UNKNOWN kalan **1** öğe paydada değil" in md
    assert "i3 (A): UNKNOWN (ölçüm değil)" in md
    assert "i4 (C): UNKNOWN [" in md, "a verifier abstention is not marked as a non-measurement"


def test_a_layer_that_failed_on_the_api_is_reported_beside_the_verdict():
    """An L4 / L5 / L6 call that failed on the API leaves the verdict to the other layers. The item stays a
    measurement, but the report has to say how many verdicts lack which layer and what they were."""
    from harness.run_f3 import measured_summary
    a = _rec("i1", "A", "CORRECT", n_steps=2)
    a["l4"] = {"family": "meta", "model": "m", "verdict": None, "errors": ["llm: meta API error 503"]}
    b = _rec("i2", "C", "INCORRECT", n_steps=2)
    b["l6"] = {"assessment": None, "flags": [], "outcome": None, "errors": ["no_json"], "calls": 1, "cost_usd": 0.0,
               "meta": None, "first_bad_step": None, "error_kind": None, "answer_correct_regardless": None,
               "confidence": None}
    c = _rec("i3", "B", "CORRECT", n_steps=2)
    c["l5"] = {"applicable": True, "n": 3, "failed": 0, "passed": 2, "undecided": 1, "api_errors": 1}
    records = [a, b, c]
    s = measured_summary(records)
    laf = s["layer_api_failures"]
    assert laf["l4"]["items"] == 1 and laf["l4"]["verdicts"] == {"CORRECT": 1}
    assert laf["l5"]["items"] == 1
    assert laf["l6"]["items"] == 0, "a reply without JSON is the model's answer, not an API failure"
    assert s["solution_level_ABCD"]["n"] == 3, "such an item is still a measurement"
    md = render_md(s, records, _Args())
    assert "Katmanı API hatasıyla çalışmayan ama karar alan öğe" in md and "L4 1 öğe {'CORRECT': 1}" in md
