"""The anthropic_only family profile (DECISIONS §96): with no Meta access, the second round-trip judge and every
other_family pairing use a second Anthropic model in a family slot of its own (`anthropic_b`). These tests pin the
tables, the client, the preflight in both directions, the round-trip and L6 under the profile, and the report's
label. Offline: scripted clients only, no network, no keys, no cost."""
from types import SimpleNamespace

import pytest

import mathverify.llm as llm
from conftest_llm import ScriptedClient, ir_reply, judge_reply, meta_reply, unpin
from mathverify.extract import extract_ir
from mathverify.llm import (LLMError, family_profile, get_client, judge_families, other_family, role_family,
                            same_vendor_pairing, set_client_override, vendor_of)
from harness import preflight, run_f3
from test_f3_extract import IR_OK, OPTS, Q


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.delenv("MATHVERIFY_FAMILY_PROFILE", raising=False)
    monkeypatch.delenv("MATHVERIFY_ANTHROPIC_B_MODEL", raising=False)
    llm._CLIENTS.clear()
    yield
    unpin()
    llm._CLIENTS.clear()


@pytest.fixture
def only_anthropic(monkeypatch):
    monkeypatch.setenv("MATHVERIFY_FAMILY_PROFILE", "anthropic_only")


class Raising(ScriptedClient):
    """A Meta client that must never be called under anthropic_only."""

    def complete(self, *a, **k):  # noqa: ARG002
        raise AssertionError("the meta family was called under the anthropic_only profile")


# ------------------------------------------------------------------ tables
def test_the_default_profile_is_unchanged():
    assert family_profile() == "cross_vendor"
    assert judge_families() == ("anthropic", "meta")
    assert other_family("anthropic") == "meta" and other_family("meta") == "anthropic"
    assert not same_vendor_pairing()
    with pytest.raises(ValueError):
        other_family("anthropic_b")


def test_anthropic_only_pairs_two_distinct_slots_and_refuses_meta(only_anthropic):
    assert judge_families() == ("anthropic", "anthropic_b")
    assert other_family("anthropic") == "anthropic_b" and other_family("anthropic_b") == "anthropic"
    assert other_family(other_family("anthropic")) == "anthropic"
    assert role_family("extractor") == "anthropic" and role_family("judge_b") == "anthropic_b"
    assert same_vendor_pairing() and vendor_of("anthropic_b") == "anthropic"
    with pytest.raises(ValueError):
        other_family("meta")


def test_an_unknown_profile_raises_not_falls_back(monkeypatch):
    monkeypatch.setenv("MATHVERIFY_FAMILY_PROFILE", "anthropic-only")       # a typo
    with pytest.raises(ValueError):
        judge_families()


# ------------------------------------------------------------------ client
def test_the_b_slot_has_no_default_model(only_anthropic):
    with pytest.raises(ValueError, match="MATHVERIFY_ANTHROPIC_B_MODEL"):
        get_client("anthropic_b")


def test_the_b_slot_is_its_own_client_with_its_own_cache_key(only_anthropic, monkeypatch):
    pytest.importorskip("anthropic")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-not-a-key")
    monkeypatch.setenv("MATHVERIFY_ANTHROPIC_MODEL", "claude-opus-5-5")
    monkeypatch.setenv("MATHVERIFY_ANTHROPIC_B_MODEL", "claude-fable-5-2")
    a, b = get_client("anthropic"), get_client("anthropic_b")
    assert a is not b
    assert (a.family, a.model) == ("anthropic", "claude-opus-5-5")
    assert (b.family, b.provider, b.model) == ("anthropic_b", "anthropic", "claude-fable-5-2")
    req = {"x": 1}
    assert a.cache.key(a.provider, a.model, req) != b.cache.key(b.provider, b.model, req)


# ------------------------------------------------------------------ preflight
def _args(tmp_path, **kw):
    base = dict(max_cost=5.0, out=str(tmp_path), tag="t", overwrite=False, resume_cache=False)
    base.update(kw)
    return SimpleNamespace(**base)


@pytest.fixture
def anthropic_only_env(only_anthropic, monkeypatch, tmp_path):
    monkeypatch.setattr(llm, "available_families", lambda: ["anthropic", "anthropic_b"])
    monkeypatch.setenv("MATHVERIFY_ANTHROPIC_MODEL", "claude-opus-5-5")
    monkeypatch.setenv("MATHVERIFY_ANTHROPIC_B_MODEL", "claude-fable-5-2")
    monkeypatch.setenv("MATHVERIFY_LLM_CACHE_DIR", str(tmp_path / "cache"))


def test_preflight_passes_anthropic_only_with_two_named_distinct_models(tmp_path, anthropic_only_env):
    assert run_f3._preflight(_args(tmp_path), paid=True) == []


def test_preflight_passes_anthropic_only_with_profile_sign_in_and_no_key(tmp_path, anthropic_only_env, monkeypatch):
    monkeypatch.setattr(llm, "available_families", lambda: [])     # credentials from an `ant` profile on disk
    assert run_f3._preflight(_args(tmp_path), paid=True) == []


@pytest.mark.parametrize("b_model, needle", [
    ("claude-opus-5-5", "must be different models"),
    ("", "MATHVERIFY_ANTHROPIC_B_MODEL is not set"),
    ("claude-haiku-5-5", "Haiku"),
])
def test_preflight_refuses_a_b_judge_that_is_the_same_unset_or_haiku(tmp_path, anthropic_only_env, monkeypatch,
                                                                     b_model, needle):
    monkeypatch.setenv("MATHVERIFY_ANTHROPIC_B_MODEL", b_model)
    problems = run_f3._preflight(_args(tmp_path), paid=True)
    assert any(needle in p for p in problems), problems


def test_preflight_still_refuses_cross_vendor_without_meta(tmp_path, monkeypatch):
    monkeypatch.setattr(llm, "available_families", lambda: ["anthropic"])
    monkeypatch.setenv("MATHVERIFY_ANTHROPIC_MODEL", "claude-opus-5-5")
    monkeypatch.setenv("MATHVERIFY_META_MODEL", "muse-spark-1.3")
    monkeypatch.setenv("MATHVERIFY_LLM_CACHE_DIR", str(tmp_path / "cache"))
    assert any("META_MODEL_API_KEY" in p for p in run_f3._preflight(_args(tmp_path), paid=True))


def test_preflight_names_an_unknown_profile(tmp_path, anthropic_only_env, monkeypatch):
    monkeypatch.setenv("MATHVERIFY_FAMILY_PROFILE", "both")
    assert any("MATHVERIFY_FAMILY_PROFILE" in p for p in run_f3._preflight(_args(tmp_path), paid=True))


def test_distinct_judges_compares_pinned_models_too(anthropic_only_env):
    set_client_override("anthropic", ScriptedClient("anthropic", {}, model="claude-opus-5-5"))
    set_client_override("anthropic_b", ScriptedClient("anthropic_b", {}, model="claude-opus-5-5"))
    assert preflight.check_distinct_judges(["anthropic", "anthropic_b"])


# ------------------------------------------------------------------ round-trip and L6 under the profile
def _pin_profile(a_script, b_script):
    a = ScriptedClient("anthropic", a_script, model="claude-opus-5-5")
    b = ScriptedClient("anthropic_b", b_script, model="claude-fable-5-2")
    m = Raising("meta", {})
    for c in (a, b, m):
        set_client_override(c.family, c)
    return a, b


def test_the_b_judge_decides_with_the_same_threshold(only_anthropic):
    a, b = _pin_profile({"ir_extract": ir_reply(IR_OK), "roundtrip_judge": judge_reply(10)},
                        {"roundtrip_judge": judge_reply(8, ["units dropped"])})
    res = extract_ir(Q, OPTS, "TYT", max_repairs=0)
    assert not res.accepted and res.reason == "roundtrip_failed"
    assert set(res.rounds[-1]["roundtrip"]["judges"]) == {"anthropic", "anthropic_b"}
    assert b.count("roundtrip_judge") == 1


def test_both_judges_at_nine_accept_and_the_result_is_labelled(only_anthropic):
    from mathverify.pipeline import run_pipeline
    _pin_profile({"ir_extract": ir_reply(IR_OK), "roundtrip_judge": judge_reply(9)},
                 {"roundtrip_judge": judge_reply(10)})
    pr = run_pipeline(Q, OPTS, "TYT", solution={"claimed_answer": {"kind": "value", "payload": "16"}}, use_l4=False, use_l5=False, use_l6=False)
    assert pr.extraction["accepted"]
    assert "roundtrip_same_vendor" in pr.result.flags
    assert pr.result.versions.get("llm.family_profile") == "anthropic_only"


def test_a_b_judge_api_error_is_not_an_acceptance(only_anthropic):
    _pin_profile({"ir_extract": ir_reply(IR_OK), "roundtrip_judge": judge_reply(10)},
                 {"roundtrip_judge": LLMError("anthropic API error 529: overloaded")})
    res = extract_ir(Q, OPTS, "TYT", max_repairs=1)
    assert not res.accepted and res.reason.startswith("llm_error")
    assert res.rounds[-1]["roundtrip"]["judges"]["anthropic_b"].get("llm_error") is True


def test_l6_critic_and_meta_verifier_are_different_slots_and_meta_is_never_called(only_anthropic):
    from mathverify.critic.critique import critique_solution, meta_verify
    _, b = _pin_profile({"critic": {"assessment": "all_steps_valid"}}, {"meta_verify": meta_reply(False)})
    sol = {"claimed_answer": {"kind": "value", "payload": "16"}, "steps": [{"id": "s1", "claim": "a = 16"}]}
    crit = critique_solution(Q, OPTS, IR_OK, sol, None)
    mv = meta_verify(Q, OPTS, IR_OK, sol, {"first_bad_step": "s1"}, crit["family"])
    assert (crit["family"], mv["family"]) == ("anthropic", "anthropic_b")
    assert b.count("meta_verify") == 1 and not mv["errors"]


# ------------------------------------------------------------------ report
def _rec(scores, verdict="CORRECT", hand="CORRECT", id_="i"):
    return {"labels": {"id": id_, "cell": "A", "level": "TYT", "topic": "problemler", "solution_is_correct": True,
                       "first_bad_step": None},
            "confidence": 0.99, "first_bad_step": None, "flags": [], "stage": "done", "ir_reason": "roundtrip_passed",
            "ir_task_kind": "evaluate", "hand_task_kind": "evaluate", "cost_usd": 0.1, "calls": 3, "ms": 1.0,
            "layers": [], "l4": None, "l5": None, "l6": None, "ir_accepted": True, "judge_scores": scores, "verdict": verdict,
            "hand_verdict": hand, "ir_rounds": 1, "roundtrip_same_vendor": True}


def test_judge_split_counts_only_items_with_both_scores():
    recs = [_rec({"anthropic": 10, "anthropic_b": 8}), _rec({"anthropic": 9, "anthropic_b": 10}),
            _rec({"anthropic": 10, "anthropic_b": None}), _rec({"anthropic": 7})]
    assert run_f3.judge_split(recs) == {"both_scored": 2, "split": 1}


def test_the_report_says_the_round_trip_was_single_vendor():
    recs = [_rec({"anthropic": 10, "anthropic_b": 8}, verdict="INCORRECT", id_="i1"),
            _rec({"anthropic": 9, "anthropic_b": 10}, id_="i2")]
    s = run_f3.measured_summary(recs)
    s.update({"roundtrip_same_vendor": True,
              "judge_models": {"anthropic": "claude-opus-5-5", "anthropic_b": "claude-fable-5-2"}})
    args = SimpleNamespace(include_exemplars=False, no_l4=True, no_l5=True, no_l6=True, pathb=False)
    md = run_f3.render_md(s, recs, args)
    assert "Tek sağlayıcı (Anthropic)" in md and "claude-fable-5-2" in md and "çapraz aile değil" in md
    assert "Kabul edilen ama kararı elle IR'dan ayrılan öğe: **1**" in md
    assert "Hakemlerin ayrıştığı öğe" in md and "**1/2**" in md


# ------------------------------------------------------------------ one extraction per question
def test_items_of_one_question_are_interleaved_and_run_one_at_a_time():
    import threading
    import time
    items = [{"id": f"q{q}-{c}", "question_tr": f"Soru {q}"} for q in (1, 2) for c in "ABD"]
    order = run_f3.question_order(items)
    assert [it["question_tr"] for it in order[:2]] == ["Soru 1", "Soru 2"]
    assert sorted(i["id"] for i in order) == sorted(i["id"] for i in items)

    args = SimpleNamespace(stop=threading.Event(), question_locks={}, question_locks_guard=threading.Lock())
    active: dict[str, int] = {}
    peak: dict[str, int] = {}
    guard = threading.Lock()

    def fake(it, _args):
        k = it["question_tr"]
        with guard:
            active[k] = active.get(k, 0) + 1
            peak[k] = max(peak.get(k, 0), active[k])
        time.sleep(0.02)
        with guard:
            active[k] -= 1
        return {"labels": {"id": it["id"]}}

    from concurrent.futures import ThreadPoolExecutor
    orig = run_f3._run_item, run_f3._account
    run_f3._run_item, run_f3._account = fake, (lambda *a: None)
    try:
        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(lambda it: run_f3.run_item(it, args), order))
    finally:
        run_f3._run_item, run_f3._account = orig
    assert peak == {"Soru 1": 1, "Soru 2": 1}
