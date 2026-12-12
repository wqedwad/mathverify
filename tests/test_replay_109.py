"""§110: a replay of a paid run must reproduce it call for call, or say exactly which call it could not.

The real AnthropicClient and LLMCache run here; only the SDK's network stream is replaced by a fake whose reply is a
pure function of the request (so two runs with identical model answers differ only through the code that builds the
requests). No API, no key, no cost. The questions are synthetic.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from mathverify.extract import ir_extract, roundtrip
from mathverify.extract.ir_extract import extract_ir
from mathverify.llm import CacheMiss, clear_client_overrides, set_client_override
from mathverify.llm.anthropic_client import AnthropicClient
from mathverify.llm.cache import LLMCache, request_parts
from mathverify.llm.schemas import ir_to_llm

ROOT = Path(__file__).resolve().parents[1]

IR = {"task": {"kind": "evaluate", "params": {"expr": "a"}},
      "vars": [{"name": "a", "domain": "positive_integer", "constraints": []},
               {"name": "b", "domain": "positive_integer", "constraints": []}],
      "givens": ["a + b = 30", "2*a + 4*b = 88"], "functions": [], "unknown_of_interest": "a",
      "answer_shape": "scalar", "options": {"A": "12", "B": "14", "C": "16", "D": "18", "E": "20"},
      "units": None, "sanity": ["ans > 0"], "domain_of_discourse": None, "topic": "problemler", "level": "TYT"}
QUESTION = "Sentetik soru: a + b = 30 ve 2a + 4b = 88 ise a kaçtır?"
OPTIONS = dict(IR["options"])


def _good() -> dict:
    d = ir_to_llm(IR, question_en="q", topic="problemler", level="TYT")
    d.update(confidence=9, assumptions=[])
    return d


def _bad() -> dict:
    """An IR the deterministic validator refuses (an undeclared symbol): round 0 fails, round 1 repairs it."""
    bad = json.loads(json.dumps(IR))
    bad["givens"] = bad["givens"] + ["zz + 1 = 2"]
    d = ir_to_llm(bad, question_en="q", topic="problemler", level="TYT")
    d.update(confidence=8, assumptions=[])
    return d


class FakeModel:
    """The model: a reply per request. `mode` 'repair' (invalid, then valid), 'cut' (every extraction cut at
    max_tokens), 'judge_rejects' (judges reject round 0). Counts the calls that reached it (= the API calls)."""

    def __init__(self, mode: str = "repair", served: str | None = None):
        self.mode, self.served, self.calls = mode, served, 0

    def reply(self, req: dict):
        self.calls += 1
        user = req["messages"][0]["content"]
        extraction = "## Exemplars" in json.dumps(req["system"])
        if extraction:
            repair = "### Previous attempt" in user
            if self.mode == "cut":
                return json.dumps(_good())[:150], "max_tokens", 20000
            if self.mode == "repair" and not repair:
                return json.dumps(_bad()), "end_turn", 800
            if self.mode == "judge_rejects" and not repair:
                alt = _good()
                alt["sanity"] = list(alt.get("sanity") or []) + ["ans > -1000"]
                return json.dumps(alt), "end_turn", 800
            return json.dumps(_good()), "end_turn", 800
        ok = "ans > -1000" not in user
        return json.dumps({"faithful": ok, "score": 10 if ok else 7, "notes": "",
                           "discrepancies": [] if ok else ["an extra sanity condition"]}), "end_turn", 100


def _sdk(model: FakeModel):
    class Stream:
        def __init__(self, req):
            self.req = req

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get_final_message(self):
            text, stop, out = model.reply(self.req)
            return SimpleNamespace(content=[SimpleNamespace(type="text", text=text)], stop_reason=stop,
                                   usage=SimpleNamespace(input_tokens=100, output_tokens=out,
                                                         cache_read_input_tokens=0, cache_creation_input_tokens=0),
                                   model=model.served or self.req["model"], stop_details=None, _request_id="r")
    return SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(stream=lambda **req: Stream(req))))


@pytest.fixture
def env(monkeypatch, tmp_path):
    from mathverify.llm import base
    monkeypatch.setattr(base, "LEDGER", base.SpendLedger())
    monkeypatch.setenv("MATHVERIFY_FAMILY_PROFILE", "anthropic_only")
    monkeypatch.setenv("MATHVERIFY_ANTHROPIC_MODEL", "claude-opus-5-5")
    monkeypatch.setenv("MATHVERIFY_ANTHROPIC_B_MODEL", "claude-fable-5-2")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-used")
    yield tmp_path / "cache"
    clear_client_overrides()


def _pin(cache_dir: Path, mode: str, model: FakeModel) -> LLMCache:
    cache = LLMCache(cache_dir, mode)
    for fam, name in (("anthropic", "claude-opus-5-5"), ("anthropic_b", "claude-fable-5-2")):
        c = AnthropicClient(model=name, cache=cache, family=fam)
        c._client = _sdk(model)
        set_client_override(fam, c)
    return cache


def _run():
    return extract_ir(QUESTION, OPTIONS, "TYT", effort="max")


def _keys(res) -> list[tuple]:
    out = []
    for r in res.rounds:
        out.append((r["round"], "extract", r.get("cache_key")))
        for fam, j in (r.get("roundtrip") or {}).get("judges", {}).items():
            out.append((r["round"], fam, j.get("cache_key")))
    return out


@pytest.mark.parametrize("mode", ["repair", "judge_rejects"])
def test_a_multi_round_item_replays_with_zero_misses(env, mode):
    m = FakeModel(mode)
    _pin(env, "auto", m)
    first = _run()
    assert first.accepted and len(first.rounds) == 2 and m.calls == 1 + 1 + 2 + (2 if mode == "judge_rejects" else 0)
    m2 = FakeModel(mode)
    _pin(env, "replay", m2)
    again = _run()
    assert m2.calls == 0                                         # nothing reached the "API"
    assert (again.accepted, again.reason, again.ir) == (first.accepted, first.reason, first.ir)
    assert _keys(again) == _keys(first) and all(k for _, _, k in _keys(first))
    assert {r.get("cache") for r in again.rounds} == {"hit"}
    assert {r.get("cache") for r in first.rounds} == {"recorded"}


def test_the_repair_prompt_is_the_same_under_another_hash_seed(env, tmp_path):
    """Set and dict orders change with PYTHONHASHSEED: the keys of a repair flow must not."""
    script = (
        "import json, os, sys\n"
        f"sys.path[:0] = [{str(ROOT / 'src')!r}, {str(ROOT)!r}, {str(ROOT / 'tests')!r}]\n"
        "import test_replay_109 as t\n"
        "from mathverify.llm import set_client_override\n"
        "os.environ.update(MATHVERIFY_FAMILY_PROFILE='anthropic_only', MATHVERIFY_ANTHROPIC_MODEL='claude-opus-5-5',"
        " MATHVERIFY_ANTHROPIC_B_MODEL='claude-fable-5-2', ANTHROPIC_API_KEY='sk-test-not-used')\n"
        "t._pin(__import__('pathlib').Path(sys.argv[1]), 'auto', t.FakeModel('repair'))\n"
        "print(json.dumps(t._keys(t._run())))\n")
    outs = []
    for seed in ("1", "4242"):
        envv = dict(os.environ, PYTHONHASHSEED=seed)
        p = subprocess.run([sys.executable, "-c", script, str(tmp_path / f"c{seed}")], capture_output=True, text=True,
                           env=envv, timeout=300)
        assert p.returncode == 0, p.stderr[-2000:]
        outs.append(json.loads(p.stdout.strip().splitlines()[-1]))
    assert outs[0] == outs[1] and len(outs[0]) == 4


def test_a_changed_repair_prompt_is_a_miss_reported_with_its_round(env, monkeypatch):
    _pin(env, "auto", FakeModel("repair"))
    first = _run()
    # the parser now words its message otherwise (another SymPy / Python, another commit): round 1 asks anew
    real = ir_extract.validate_ir
    monkeypatch.setattr(ir_extract, "validate_ir",
                        lambda ir: [e.replace("does not parse", "is not read") for e in real(ir)])
    m = FakeModel("repair")
    _pin(env, "replay", m)
    with pytest.raises(CacheMiss) as ei:
        _run()
    info = ei.value.report()
    assert m.calls == 0
    assert (info["round"], info["stage"], info["tag"], info["family"]) == (1, "extract", "ir_extract", "anthropic")
    assert info["rounds_before"][0]["cache"] == "hit" and info["rounds_before"][0]["validation_errors"] == 1
    near = info["nearest"]
    assert near["differs_in"] == ["user"] and near["key"] == first.rounds[1]["cache_key"]
    assert near["user"]["section"] == "Findings to fix:"
    assert "zz" not in json.dumps(info) and "Sentetik" not in json.dumps(info)   # no prompt text in the report


def test_a_changed_judge_request_is_a_miss_naming_the_judge(env, monkeypatch):
    _pin(env, "auto", FakeModel("repair"))
    _run()
    monkeypatch.setattr(roundtrip, "JUDGE_SYSTEM", roundtrip.JUDGE_SYSTEM + " ")
    _pin(env, "replay", FakeModel("repair"))
    with pytest.raises(CacheMiss) as ei:
        _run()
    info = ei.value.report()
    assert (info["round"], info["stage"], info["family"], info["judges_before"]) == (1, "roundtrip_judge",
                                                                                      "anthropic", [])
    assert info["nearest"]["differs_in"] == ["system"]


def test_a_cut_response_replays_as_the_same_rejection(env):
    """The three items of the 12 Dec run: every extraction round stopped at max_tokens, so nothing was cached and the
    replay lost them (`not_run`). A terminal record reproduces the rejection; auto still asks the API again."""
    m = FakeModel("cut")
    _pin(env, "auto", m)
    first = _run()
    assert not first.accepted and first.reason == "extraction_failed" and len(first.rounds) == 3
    assert [r["stop"] for r in first.rounds] == ["max_tokens"] * 3
    assert {r["cache"] for r in first.rounds} == {"terminal_recorded"}
    assert not [p for p in env.rglob("*.json") if not p.name.endswith(".terminal.json")]   # no normal record
    # rounds 1 and 2 send the same request (same feedback, no previous IR): one terminal record serves both
    assert first.rounds[1]["cache_key"] == first.rounds[2]["cache_key"] != first.rounds[0]["cache_key"]
    m2 = FakeModel("cut")
    _pin(env, "replay", m2)
    again = _run()
    assert m2.calls == 0 and {r["cache"] for r in again.rounds} == {"terminal"}
    assert (again.accepted, again.reason, [r["stop"] for r in again.rounds], [r.get("error") for r in again.rounds]) \
        == (first.accepted, first.reason, [r["stop"] for r in first.rounds], [r.get("error") for r in first.rounds])
    # auto never replays a terminal record: a new run asks again (and may get a whole answer)
    m3 = FakeModel("repair")
    _pin(env, "auto", m3)
    third = _run()
    assert m3.calls >= 1 and third.rounds[0]["cache"] == "recorded" and third.accepted
    # once a whole answer is recorded, replay prefers it to the terminal record of the same request
    _pin(env, "replay", FakeModel("cut"))
    assert _run().rounds[0]["cache"] == "hit"


def test_a_response_from_another_model_is_terminal_not_a_normal_record(env):
    m = FakeModel("repair", served="claude-sonnet-5-5")
    _pin(env, "auto", m)
    first = _run()
    assert {r["cache"] for r in first.rounds} == {"terminal_recorded"}
    rec = json.loads(next(env.rglob("*.terminal.json")).read_text(encoding="utf-8"))
    assert rec["terminal"] is True and rec["terminal_reason"] == "served_model_mismatch"
    _pin(env, "replay", FakeModel("repair"))
    again = _run()
    assert {r["cache"] for r in again.rounds} == {"terminal"} and again.reason == first.reason


def test_an_unreadable_record_is_a_miss_in_replay_never_an_api_call(env):
    _pin(env, "auto", FakeModel("repair"))
    first = _run()
    k = first.rounds[0]["cache_key"]
    (env / k[:2] / f"{k}.json").write_text("{ truncated", encoding="utf-8")
    m = FakeModel("repair")
    _pin(env, "replay", m)
    with pytest.raises(CacheMiss) as ei:
        _run()
    assert m.calls == 0 and ei.value.report()["unreadable_record"] is True and ei.value.report()["round"] == 0


def test_request_parts_name_the_part_that_differs():
    a = {"model": "m", "max_tokens": 10, "system": [{"type": "text", "text": "s"}],
         "messages": [{"role": "user", "content": "u"}]}
    b = dict(a, max_tokens=11)
    pa, pb = request_parts(a), request_parts(b)
    assert sorted(k for k in pa if pa[k] != pb[k]) == ["max_tokens"]
    meta_like = {"model": "m", "messages": [{"role": "developer", "content": "s"}, {"role": "user", "content": "u"}]}
    assert set(request_parts(meta_like)) == {"model", "user", "messages_other"}


def test_run_item_reports_the_missed_round_and_progress_names_it(env, monkeypatch):
    from harness import p1_items, run_p1
    _pin(env, "auto", FakeModel("repair"))
    item = {"id": "2025-tyt-01", "exam": "TYT", "year": 2025, "section": "Temel Matematik", "number": 1,
            "question_tr": QUESTION, "options": OPTIONS, "answer_key": "C", "figure": False}
    args = SimpleNamespace(extraction="live", second_extraction=False, stop=None, with_figure_description=False)
    first = run_p1.run_item(item, args)
    assert first["status"] == "measured"
    calls = first["extraction"]["cache_calls"]
    assert [(c["round"], c["stage"], c.get("family"), c["cache"]) for c in calls] == [
        (0, "extract", None, "recorded"), (1, "extract", None, "recorded"),
        (1, "roundtrip_judge", "anthropic", "recorded"), (1, "roundtrip_judge", "anthropic_b", "recorded")]
    assert first["extraction"]["round_stops"] == ["end_turn", "end_turn"]
    real = ir_extract.validate_ir
    monkeypatch.setattr(ir_extract, "validate_ir", lambda ir: [e + "." for e in real(ir)])
    _pin(env, "replay", FakeModel("repair"))
    rec = run_p1.run_item(item, args)
    assert (rec["status"], rec["status_reason"]) == ("not_run", "cache_miss")
    assert (rec["cache_miss"]["round"], rec["cache_miss"]["stage"]) == (1, "extract")
    assert rec["cache_miss"]["nearest"]["key"] == calls[1]["key"]
    line = run_p1.progress_line(rec)["cache_miss"]
    assert line.startswith("round 1 extract [anthropic]: nearest record differs in user") and "Findings to fix:" in line
    assert p1_items  # imported for the item format only
