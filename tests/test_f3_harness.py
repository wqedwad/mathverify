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
    base = dict(max_cost=5.0, out=str(tmp_path), tag="t", overwrite=False)
    base.update(kw)
    return SimpleNamespace(**base)


@pytest.fixture
def anthropic_only(monkeypatch):
    import mathverify.llm as llm
    monkeypatch.setattr(llm, "available_families", lambda: ["anthropic"])
    monkeypatch.setenv("MATHVERIFY_ANTHROPIC_MODEL", "claude-opus-5-5")
    monkeypatch.setenv("MATHVERIFY_LLM_CACHE_DIR", "/tmp/f3-cache-test")


def test_preflight_passes_a_well_formed_paid_run(tmp_path, anthropic_only):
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
def test_preflight_refuses(tmp_path, anthropic_only, monkeypatch, change, needle):
    env = change.pop("env", None)
    if env:
        monkeypatch.setenv(*env)
    problems = run_f3._preflight(_args(tmp_path, **change), paid=True)
    assert any(needle in p for p in problems), problems


def test_preflight_refuses_to_overwrite_a_tag(tmp_path, anthropic_only):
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
