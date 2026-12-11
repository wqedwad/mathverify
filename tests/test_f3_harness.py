"""F3/F4 measurement harness guards (DECISIONS §95, milestone panel of 10 Dec 2026).

Measurement panel F1 (exemplar leakage by question text), F5 (fail-open spend cap), F10
(unrepresentative calibration) and F11 (cache contamination), architecture panel F9 (model
lock). None of these tests calls an API: the ledger and the cache rule are exercised on
hand-made responses, the preflight on a fake argument object."""
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.loader import load_items
from harness import run_f3
from mathverify.extract import EXEMPLAR_IDS
from mathverify.llm.base import LLMResponse, SpendLedger, cacheable, cost_usd

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def items():
    return load_items(ROOT / "evalset" / "items")


def _out_of_sample(items):
    exq = run_f3.exemplar_questions(items)
    return [it for it in items if it["id"] not in EXEMPLAR_IDS
            and run_f3._question_key(it.get("question_tr")) not in exq]


def test_exemplar_leakage_is_removed_by_question_text(items):
    """An item that shares its question with a few-shot exemplar is in sample, whatever its id."""
    non_exemplar = [it for it in items if it["id"] not in EXEMPLAR_IDS]
    clean = _out_of_sample(items)
    exq = run_f3.exemplar_questions(items)
    assert len(exq) == len(EXEMPLAR_IDS) == 42
    assert len(non_exemplar) == 238
    assert len(clean) == 139
    assert len({run_f3._question_key(it["question_tr"]) for it in clean}) == 44
    negatives = [it for it in clean if not it["solution_is_correct"]]
    assert len(negatives) == 62
    assert not any(run_f3._question_key(it["question_tr"]) in exq for it in clean)


def test_stratified_sample_is_seeded_and_sees_every_cell(items):
    clean = _out_of_sample(items)
    a = run_f3.stratified_sample(clean, 20, seed=20261210)
    b = run_f3.stratified_sample(clean, 20, seed=20261210)
    c = run_f3.stratified_sample(clean, 20, seed=1)
    assert [i["id"] for i in a] == [i["id"] for i in b]
    assert [i["id"] for i in a] != [i["id"] for i in c]
    assert len(a) == 20 and len({i["id"] for i in a}) == 20
    assert {i["cell"] for i in a} == {"A", "B", "C", "D"}
    first_ids = [i["id"] for i in sorted(clean, key=lambda i: i["id"])[:20]]
    assert [i["id"] for i in a] != first_ids


def _args(tmp_path, **kw):
    base = dict(max_cost=5.0, out=str(tmp_path), tag="t", overwrite=False, resume_cache=False)
    base.update(kw)
    return SimpleNamespace(**base)


@pytest.fixture
def paid_env(monkeypatch):
    """Both judge families reachable and named (a run needs each: `preflight.check_reachable`)."""
    import mathverify.llm as llm
    monkeypatch.setattr(llm, "available_families", lambda: ["anthropic", "meta"])
    monkeypatch.setenv("MATHVERIFY_ANTHROPIC_MODEL", "claude-opus-5-5")
    monkeypatch.setenv("MATHVERIFY_META_MODEL", "muse-spark-1.3")
    monkeypatch.setenv("MATHVERIFY_LLM_CACHE_DIR", "/tmp/f3-cache-test")


def test_preflight_passes_a_well_formed_paid_run(tmp_path, paid_env):
    assert run_f3._preflight(_args(tmp_path), paid=True) == []
    assert run_f3._preflight(_args(tmp_path, max_cost=None), paid=False) == []


@pytest.mark.parametrize("change, needle", [
    (dict(max_cost=None), "--max-cost"),
    (dict(max_cost=0.0), "--max-cost"),
    (dict(env=("MATHVERIFY_ANTHROPIC_MODEL", "")), "not set"),
    (dict(env=("MATHVERIFY_ANTHROPIC_MODEL", "claude-unknown-9")), "no price"),
    (dict(env=("MATHVERIFY_ANTHROPIC_MODEL", "claude-haiku-5-5")), "Haiku"),
    (dict(env=("MATHVERIFY_LLM_CACHE_DIR", "")), "MATHVERIFY_LLM_CACHE_DIR"),
])
def test_preflight_refuses(tmp_path, paid_env, monkeypatch, change, needle):
    env = change.pop("env", None)
    if env:
        monkeypatch.setenv(*env)
    problems = run_f3._preflight(_args(tmp_path, **change), paid=True)
    assert any(needle in p for p in problems), problems


def test_preflight_refuses_to_overwrite_a_tag(tmp_path, paid_env):
    (tmp_path / "t_results.json").write_text("{}")
    assert any("--tag" in p for p in run_f3._preflight(_args(tmp_path), paid=True))
    assert run_f3._preflight(_args(tmp_path, overwrite=True), paid=True) == []


def _resp(model="claude-opus-5-5", stop="end_turn", cost=1.0, cached=False):
    return LLMResponse(text="x", parsed=None, provider="anthropic", model=model, cost_usd=cost,
                       cached=cached, stop_reason=stop)


def test_ledger_counts_fresh_and_replayed_apart():
    led = SpendLedger()
    led.add(_resp(cost=0.5), "claude-opus-5-5")
    led.add(_resp(cost=2.0, cached=True))
    led.add(_resp(model="claude-opus-5", cost=0.25), "claude-opus-5-5")
    assert led.fresh_usd() == pytest.approx(0.75)
    assert led.replayed_usd() == pytest.approx(2.0)
    assert led.served_models() == {"claude-opus-5-5": 1, "claude-opus-5": 1}
    assert led.served_mismatches() == 1


def test_ledger_is_thread_safe():
    led = SpendLedger()

    def work():
        for _ in range(2000):
            led.add(_resp(cost=0.001), "claude-opus-5-5")
    ts = [threading.Thread(target=work) for _ in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert led.fresh_usd() == pytest.approx(16.0)
    assert led.served_models() == {"claude-opus-5-5": 16000}


@pytest.mark.parametrize("resp, ok", [
    (_resp(), True),
    (_resp(stop="refusal"), False),
    (_resp(stop="max_tokens"), False),
    (_resp(model="claude-opus-5"), False),
])
def test_cache_keeps_only_complete_answers_of_the_requested_model(resp, ok):
    assert cacheable(resp, "claude-opus-5-5") is ok


def test_unknown_model_is_charged_at_the_highest_rate():
    assert cost_usd("claude-unknown-9", 1_000_000, 0) >= cost_usd("claude-fable-5-2", 1_000_000, 0)


def test_cap_stops_new_items_but_not_the_ledger(monkeypatch):
    """`_account` sets the stop once the fresh ledger reaches the cap; `run_item` then starts no new item."""
    from mathverify.llm import base
    led = SpendLedger()
    monkeypatch.setattr(base, "LEDGER", led)
    args = SimpleNamespace(stop=threading.Event(), lock=threading.Lock(), ledger_start=0.0, max_cost=1.0)
    led.add(_resp(cost=0.6), "claude-opus-5-5")
    run_f3._account(args, {})
    assert not args.stop.is_set()
    led.add(_resp(cost=0.6), "claude-opus-5-5")
    run_f3._account(args, {})
    assert args.stop.is_set()
    called = []
    monkeypatch.setattr(run_f3, "_run_item", lambda it, a: called.append(it) or {})
    it = {"id": "x", "cell": "A"}
    monkeypatch.setattr(run_f3, "split_for_verifier", lambda it: (None, None, {"id": "x"}))
    rec = run_f3.run_item(it, args)
    assert rec.get("skipped") and called == []


def test_a_fatal_record_stops_the_run():
    args = SimpleNamespace(stop=threading.Event(), lock=threading.Lock(), ledger_start=0.0, max_cost=100.0)
    run_f3._account(args, {"fatal": "credit"})
    assert args.stop.is_set()


# --- confirmation round of 10 Dec 2026 (measurement defects 1-5, 7; panel F3, F8; architecture F9) ---

@pytest.mark.parametrize("mode, spends", [(None, True), ("auto", True), ("off", True), ("replay", False),
                                          ("REPLAY", False)])
def test_any_mode_but_replay_may_spend(monkeypatch, mode, spends):
    """A key in the environment is not the test: the SDK also signs in from a profile on disk."""
    if mode is None:
        monkeypatch.delenv("MATHVERIFY_LLM_CACHE", raising=False)
    else:
        monkeypatch.setenv("MATHVERIFY_LLM_CACHE", mode)
    assert run_f3._may_spend() is spends


def test_preflight_names_the_anthropic_model_even_without_a_key(tmp_path, monkeypatch):
    import mathverify.llm as llm
    monkeypatch.setattr(llm, "available_families", lambda: [])
    monkeypatch.delenv("MATHVERIFY_ANTHROPIC_MODEL", raising=False)
    monkeypatch.setenv("MATHVERIFY_LLM_CACHE_DIR", str(tmp_path / "cache"))
    problems = run_f3._preflight(_args(tmp_path), paid=True)
    assert any("MATHVERIFY_ANTHROPIC_MODEL is not set" in p for p in problems), problems


def test_measurement_models_hold_no_haiku_and_refuse_an_unlisted_priced_model(tmp_path, paid_env, monkeypatch):
    from mathverify.llm.base import MEASUREMENT_MODELS, PRICING
    assert not any("haiku" in m for m in MEASUREMENT_MODELS)
    assert MEASUREMENT_MODELS <= set(PRICING)
    monkeypatch.setenv("MATHVERIFY_ANTHROPIC_MODEL", "claude-opus-4-8")      # priced, not listed
    assert any("MEASUREMENT_MODELS" in p for p in run_f3._preflight(_args(tmp_path), paid=True))


def test_preflight_refuses_the_shared_cache_and_a_used_one(tmp_path, paid_env, monkeypatch):
    monkeypatch.setenv("MATHVERIFY_LLM_CACHE_DIR", str(ROOT / "llm_cache"))
    assert any("shared llm_cache" in p for p in run_f3._preflight(_args(tmp_path), paid=True))
    used = tmp_path / "cache"
    used.mkdir()
    (used / "x.json").write_text("{}")
    monkeypatch.setenv("MATHVERIFY_LLM_CACHE_DIR", str(used))
    assert any("not empty" in p for p in run_f3._preflight(_args(tmp_path), paid=True))
    # Overwriting a tag does not open a used cache: the two guards are separate (measurement confirmation 2).
    assert any("not empty" in p for p in run_f3._preflight(_args(tmp_path, overwrite=True), paid=True))
    assert run_f3._preflight(_args(tmp_path, resume_cache=True), paid=True) == []


def test_tag_protection_holds_for_an_offline_run_too(tmp_path):
    (tmp_path / "t_progress.jsonl").write_text("{}\n")
    assert any("--tag" in p for p in run_f3._preflight(_args(tmp_path, max_cost=None), paid=False))


def test_question_level_counts_questions_and_leaves_non_measurements_out():
    def rec(q, ok, verdict, flags=(), ir_reason=None):
        return {"labels": {"id": f"{q}-{verdict}-{ok}", "solution_is_correct": ok}, "question_key": q,
                "verdict": verdict, "flags": list(flags), "ir_reason": ir_reason}
    # The shape the pipeline really writes for an extraction that failed on the API (pipeline.py, ir_extract.py).
    api_down = dict(flags=["ir_unavailable", "ir_reason:llm_error: APITimeoutError"],
                    ir_reason="llm_error: APITimeoutError")
    recs = [rec("q1", False, "CORRECT"), rec("q1", False, "INCORRECT"),      # q1 falsely approved once
            rec("q2", False, "UNKNOWN"), rec("q2", True, "CORRECT"),
            rec("q3", False, "UNKNOWN", **api_down),                          # not a measurement
            rec("q4", False, "UNKNOWN", ["harness_exception"]),               # not a measurement
            rec("q5", False, "CORRECT", **api_down)]                          # a verdict: counted
    ql = run_f3.question_level(recs)
    assert ql == {"excluded_not_measured": 2, "negative_items": 4, "false_approved_items": 2,
                  "negative_questions": 3, "false_approved_questions": 2}


def test_a_stopped_run_writes_every_paid_record_and_marks_the_report(tmp_path, monkeypatch):
    """End to end on a fake item runner: the cap stops the run, records are on disk, the report says partial."""
    import json as _json
    from mathverify.llm import base
    led = SpendLedger()
    monkeypatch.setattr(base, "LEDGER", led)
    monkeypatch.setenv("MATHVERIFY_LLM_CACHE", "auto")
    monkeypatch.setenv("MATHVERIFY_ANTHROPIC_MODEL", "claude-opus-5-5")
    monkeypatch.setenv("MATHVERIFY_LLM_CACHE_DIR", str(tmp_path / "cache"))
    import mathverify.llm as llm
    monkeypatch.setattr(llm, "available_families", lambda: ["anthropic", "meta"])
    monkeypatch.setenv("MATHVERIFY_META_MODEL", "muse-spark-1.3")

    def fake(it, args):
        led.add(_resp(cost=0.6), "claude-opus-5-5")
        _, _, labels = run_f3.split_for_verifier(it)
        return {"labels": labels, "question_key": run_f3._question_key(it.get("question_tr")),
                "verdict": "UNKNOWN", "flags": [], "cost_usd": 0.6, "calls": 1, "ms": 1}
    monkeypatch.setattr(run_f3, "_run_item", fake)
    s = run_f3.main(["--out", str(tmp_path), "--tag", "t", "--sample", "8", "--seed", "1", "--workers", "1",
                     "--max-cost", "1.0", "--no-l4", "--no-l5", "--no-l6"])
    assert s["aborted"].startswith("spend cap reached")
    assert s["planned"] == 8 and s["skipped"] >= 1 and s["skipped"] + 2 <= 8
    lines = (tmp_path / "t_progress.jsonl").read_text().splitlines()
    assert len(lines) == 8 - s["skipped"]
    assert all("labels" in _json.loads(x) for x in lines)
    md = (tmp_path / "t_report.md").read_text()
    assert "KISMİ SONUÇ" in md and "atlandı" in md
    assert s["served_mismatches"] == 0 and s["question_level"]["excluded_not_measured"] == 0


def test_a_roundtrip_judge_api_failure_leaves_the_denominator_end_to_end():
    """Measurement round 3, K1: a judge that failed on the API used to surface as 'roundtrip_failed', i.e. as a
    verifier UNKNOWN inside the denominator. Through the real pipeline it must now be a non-measurement."""
    from conftest_llm import pin, unpin, ir_reply, judge_reply
    from mathverify.llm import LLMError
    from mathverify.pipeline import run_pipeline
    ir = {"task": {"kind": "evaluate", "params": {"expr": "a"}},
          "vars": [{"name": "a", "domain": "positive_integer", "constraints": []},
                   {"name": "b", "domain": "positive_integer", "constraints": []}],
          "givens": ["a + b = 30", "2*a + 4*b = 88"], "functions": [], "unknown_of_interest": "a",
          "answer_shape": "scalar", "options": {"A": "12", "B": "14", "C": "16", "D": "18", "E": "20"},
          "units": None, "sanity": ["ans > 0"], "domain_of_discourse": None, "topic": "problemler", "level": "TYT"}
    pin({"ir_extract": ir_reply(ir), "roundtrip_judge": judge_reply(10)},
        {"roundtrip_judge": LLMError("meta API error 503: overloaded")})
    try:
        pr = run_pipeline("Tavuk ve koyunların baş sayısı 30, ayak sayısı 88. Kaç tavuk vardır?", ir["options"],
                          "TYT", solution_text="16", use_l4=False, use_l5=False, use_l6=False)
    finally:
        unpin()
    rec = {"verdict": pr.result.verdict, "flags": pr.result.flags,
           "ir_reason": (pr.extraction or {}).get("reason")}
    assert rec["verdict"] == "UNKNOWN"
    assert run_f3._not_measured(rec)


def test_a_paid_run_without_the_second_judge_family_does_not_start(tmp_path, paid_env, monkeypatch):
    """Without a Meta key every round-trip fails on the Meta judge; such a failure is not a measurement, so the whole
    run would spend money and measure nothing. The preflight refuses it (found while preparing stage 0, 11 Dec)."""
    import mathverify.llm as llm
    monkeypatch.setattr(llm, "available_families", lambda: ["anthropic"])
    problems = run_f3._preflight(_args(tmp_path), paid=True)
    assert any("META_MODEL_API_KEY" in p for p in problems), problems
    monkeypatch.delenv("MATHVERIFY_META_MODEL")
    monkeypatch.setattr(llm, "available_families", lambda: ["anthropic", "meta"])
    assert any("MATHVERIFY_META_MODEL is not set" in p for p in run_f3._preflight(_args(tmp_path), paid=True))
