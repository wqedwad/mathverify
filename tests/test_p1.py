"""P1 real-question harness (DECISIONS §102): item schema and validator, interval method, metric definitions, the
per-thread ledger scope, and the run end to end on scripted clients. No test reaches an API: the extractor and the
judges are `conftest_llm.ScriptedClient`s, and a client that "costs" adds hand-made responses to the ledger."""
import json
import threading
from pathlib import Path

import pytest

from conftest_llm import ScriptedClient, ir_reply, judge_reply, pin, unpin
from harness import p1_items, p1_metrics, run_p1
from mathverify.llm import LLMError, LLMCreditError, set_client_override
from mathverify.llm.base import LLMResponse, SpendLedger

ROOT = Path(__file__).resolve().parents[1]

# a + b = 30 heads, 2a + 4b = 88 legs: a = 16 (option C)
IR = {"task": {"kind": "evaluate", "params": {"expr": "a"}},
      "vars": [{"name": "a", "domain": "positive_integer", "constraints": []},
               {"name": "b", "domain": "positive_integer", "constraints": []}],
      "givens": ["a + b = 30", "2*a + 4*b = 88"], "functions": [], "unknown_of_interest": "a",
      "answer_shape": "scalar", "options": {"A": "12", "B": "14", "C": "16", "D": "18", "E": "20"},
      "units": None, "sanity": ["ans > 0"], "domain_of_discourse": None, "topic": "problemler", "level": "TYT"}
QUESTION = "Bir çiftlikteki tavuk ve koyunların baş sayısı 30, ayak sayısı 88'dir. Kaç tavuk vardır?"
# distinct openings, so that the near-duplicate check (similarity >= 0.92) does not see one question transcribed twice
OPENINGS = ["Ali'nin", "Komşu köydeki", "Okulun bahçesindeki", "Dedemin", "Kasabanın kenarındaki", "Yaylada otlayan",
            "Bir öğretmenin anlattığı", "Pazardan alınan"]


def item(i=1, **kw):
    d = {"id": f"2025-tyt-{i:02d}", "exam": "TYT", "year": 2025, "section": "Temel Matematik", "number": i,
         "question_tr": f"{OPENINGS[i % len(OPENINGS)]} hayvanları: " + QUESTION, "options": dict(IR["options"]),
         "answer_key": "C", "figure": False}
    d.update(kw)
    return d


def write(folder: Path, items):
    folder.mkdir(parents=True, exist_ok=True)
    for it in items:
        (folder / f"{it['id']}.json").write_text(json.dumps(it, ensure_ascii=False), encoding="utf-8")
    return folder


def errors_of(tmp_path, items):
    folder = write(tmp_path / "items", items)
    return p1_items.validate(p1_items.load_folder(folder), folder)


# ------------------------------------------------------------------------------------------------ schema
def test_a_well_formed_folder_validates(tmp_path):
    other = item(2, exam="AYT", section="Matematik", answer_key="A",
                 question_tr="f(x) = x^2 - 4x + 7 fonksiyonunun alabileceği en küçük değer kaçtır?",
                 options={"A": "3", "B": "4", "C": "5", "D": "6", "E": "7"})
    errors, warnings = errors_of(tmp_path, [item(1), other])
    assert errors == [] and warnings == []


@pytest.mark.parametrize("change, needle", [
    (lambda d: d.pop("figure"), "missing field `figure`"),
    (lambda d: d.update(figure="hayır"), "figure must be true or false"),
    (lambda d: d["options"].pop("E"), "exactly the keys A, B, C, D, E"),
    (lambda d: d.update(answer_key="F"), "answer_key must be one of"),
    (lambda d: d.update(answer_key="c"), "answer_key must be one of"),
    (lambda d: d.update(section="Matematik"), "section of TYT"),
    (lambda d: d.update(year="2025"), "year must be an integer"),
    (lambda d: d.update(number=0), "number must be"),
    (lambda d: d.update(question_tr=QUESTION + " Cevap: C"), "seems to state the answer"),
    (lambda d: d["options"].update(C="16 ✓"), "carry a mark"),
    (lambda d: d["options"].update(D="16"), "same text"),
    (lambda d: d.update(problem_ir={}), "does not belong"),
])
def test_the_validator_refuses(tmp_path, change, needle):
    bad = item(1)
    change(bad)
    errors, _ = errors_of(tmp_path, [bad, item(2)])
    assert any(needle in e for e in errors), errors


def test_duplicates_are_caught(tmp_path):
    a, b = item(1), item(2)
    b["question_tr"], b["options"] = a["question_tr"], dict(a["options"])
    errors, _ = errors_of(tmp_path, [a, b])
    assert any("the same question and options" in e for e in errors)
    c = item(3, number=1)                                      # TYT 2025 question 1 twice
    errors, _ = errors_of(tmp_path / "2", [item(1), c])
    assert any("appears 2 times" in e for e in errors)
    d = item(4)
    d["question_tr"] = item(1)["question_tr"] + "."            # transcribed twice
    _, warnings = errors_of(tmp_path / "3", [item(1), d])
    assert any("near-identical" in w for w in warnings)


def test_a_file_must_carry_its_id_and_ids_are_unique(tmp_path):
    folder = write(tmp_path / "items", [item(1)])
    (folder / "other.json").write_text(json.dumps(item(1, number=5)), encoding="utf-8")
    errors, _ = p1_items.validate(p1_items.load_folder(folder), folder)
    assert any("`<id>.json`" in e for e in errors) and any("used by 2 files" in e for e in errors)


def test_a_folder_inside_the_public_repository_is_refused(tmp_path):
    errors, _ = p1_items.validate([dict(item(1), _file="2025-tyt-01.json")], ROOT / "evalset")
    assert any("inside the repository" in e for e in errors)


def test_validator_messages_carry_no_question_or_option_text(tmp_path, capsys):
    bad = item(1, answer_key="Z")
    bad["options"]["B"] = bad["options"]["A"]
    folder = write(tmp_path / "items", [bad, item(2)])
    assert p1_items.main([str(folder)]) == 1
    out = capsys.readouterr().out
    assert "tavuk" not in out and "Bir çiftlik" not in out


def test_the_key_never_enters_the_pipeline_input():
    it = item(1, figure=True, figure_description="iki doğru parçası")
    inp, labels = p1_items.split_item(it)
    assert set(inp) == {"question_tr", "options", "level"} and labels["answer_key"] == "C"
    assert "answer_key" not in json.dumps(inp)
    assert p1_items.question_for_pipeline(it) == it["question_tr"]
    assert p1_items.question_for_pipeline(it, True).endswith("[Şekil: iki doğru parçası]")
    assert p1_items.question_for_pipeline(dict(it, figure=False), True) == it["question_tr"]


def test_the_key_field_is_a_forbidden_ir_key():
    """An item passed as an IR by mistake is refused by the leakage guard instead of leaking its key."""
    from mathverify.ir import FORBIDDEN_KEYS
    assert "answer_key" in FORBIDDEN_KEYS


def test_the_evalset_adapter_drops_the_hand_ir_from_the_question_and_finds_one_key_per_question():
    from harness.loader import load_items
    raw = load_items(ROOT / "evalset" / "items")
    qs = p1_items.from_evalset(raw)
    assert len(qs) == 85 and len({q["id"] for q in qs}) == 85
    assert all(q["answer_key"] in "ABCDE" for q in qs)
    for q in qs:
        inp, _ = p1_items.split_item(q)
        assert "problem_ir" not in inp and "_hand_ir" not in inp


# ------------------------------------------------------------------------------------------------ intervals
def test_clopper_pearson_matches_the_closed_forms():
    lo, hi = p1_metrics.clopper_pearson(0, 10)
    assert lo == 0.0 and hi == pytest.approx(1 - 0.025 ** (1 / 10), abs=1e-6)
    lo, hi = p1_metrics.clopper_pearson(10, 10)
    assert hi == 1.0 and lo == pytest.approx(0.025 ** (1 / 10), abs=1e-6)
    lo, hi = p1_metrics.clopper_pearson(5, 10)                 # textbook value [0.1871, 0.8129]
    assert lo == pytest.approx(0.18709, abs=1e-4) and hi == pytest.approx(0.81291, abs=1e-4)
    assert p1_metrics.clopper_pearson(0, 0) is None
    assert p1_metrics.rate(0, 0)["p"] is None


# ------------------------------------------------------------------------------------------------ metric definitions
def _opts(**v):
    return {L: {"verdict": v.get(L, "UNKNOWN"), "computed": None} for L in "ABCDE"}


def test_outcome_reads_five_verdicts_against_the_key():
    o = p1_metrics.outcome(_opts(C="CORRECT", A="INCORRECT", B="INCORRECT", D="INCORRECT", E="INCORRECT"), "C")
    assert o["key_correct"] and not o["misread_proved"] and o["other_incorrect"] == 4
    o = p1_metrics.outcome(_opts(C="INCORRECT", A="CORRECT"), "C")          # computed answer is A, key says C
    assert o["key_refuted"] and o["other_correct"] == 1 and o["misread_proved"]
    o = p1_metrics.outcome(_opts(C="UNKNOWN", B="INCORRECT"), "C")           # not visible as a misreading
    assert not o["misread_proved"] and not o["key_correct"]
    assert p1_metrics.outcome(None, "C") is None


def test_two_extractions_conflict_only_on_proved_verdicts():
    a = _opts(C="CORRECT", A="INCORRECT")
    assert p1_metrics.conflict(a, _opts(C="CORRECT", A="UNKNOWN"))["proved_conflict"] is False
    c = p1_metrics.conflict(a, _opts(A="CORRECT", C="INCORRECT"))
    assert c["proved_conflict"] and c["answer_differs"] and c["n_letters_in_conflict"] == 2
    assert p1_metrics.conflict(a, None) is None


def _rec(i, status="measured", accepted=True, opts=None, key="C", figure=False, kind="evaluate", reason=None):
    r = {"id": f"q{i}", "status": status, "labels": {"id": f"q{i}", "answer_key": key, "figure": figure,
                                                       "exam": "TYT", "year": 2025},
         "cost": {"fresh_usd_a": 0.1, "fresh_usd_b": 0.0, "replayed_usd": 0.0}}
    if status == "measured":
        r["extraction"] = {"accepted": accepted, "reason_class": reason or ("roundtrip_passed" if accepted
                                                                             else "roundtrip_failed"),
                           "task_kind": kind if accepted else None, "rounds": 1, "ms": 10}
        if accepted:
            r["options"] = opts
    return r


def test_denominators_exclude_non_measurements_and_count_rejections_against_coverage():
    good = _opts(C="CORRECT", A="INCORRECT", B="INCORRECT", D="INCORRECT", E="INCORRECT")
    recs = [_rec(1, opts=good), _rec(2, opts=_opts(C="INCORRECT", A="CORRECT")), _rec(3, accepted=False),
            _rec(4, status="not_measured"), _rec(5, status="not_run")]
    s = p1_metrics.summarize(recs)
    assert (s["C"]["k"], s["C"]["n"]) == (1, 3)                 # a rejected IR is measured and not covered
    assert (s["C_given_accepted"]["k"], s["C_given_accepted"]["n"]) == (1, 2)
    assert (s["q"]["k"], s["q"]["n"]) == (1, 2)                 # q is over accepted IRs
    assert (s["FAR_items"]["k"], s["FAR_items"]["n"]) == (1, 2)
    assert (s["FAR_options"]["k"], s["FAR_options"]["n"]) == (1, 8)
    assert s["not_measured"]["ids"] == ["q4"] and s["not_run"]["ids"] == ["q5"]


def test_the_markdown_report_carries_ids_and_numbers_only():
    recs = [_rec(1, opts=_opts(C="CORRECT")), _rec(2, opts=_opts(C="INCORRECT", A="CORRECT"))]
    md = p1_metrics.render_md(p1_metrics.summarize(recs), {"title": "t", "extraction_source": "live"})
    assert "q2" in md and "answer_key" not in md and "tavuk" not in md
    assert "anahtar: C" not in md.lower() and "key=C" not in md


# ------------------------------------------------------------------------------------------------ ledger scope
def _resp(cost, cached=False):
    return LLMResponse(text="x", parsed=None, provider="anthropic", model="claude-opus-5-5", cost_usd=cost,
                       cached=cached, stop_reason="end_turn")


def test_a_ledger_scope_counts_only_its_own_threads_calls():
    led = SpendLedger()
    seen = {}
    go = threading.Barrier(2)

    def work(name, cost):
        with led.scope() as sc:
            go.wait()
            for _ in range(50):
                led.add(_resp(cost))
            led.add(_resp(7.0, cached=True))
        seen[name] = sc
    ts = [threading.Thread(target=work, args=("a", 0.01)), threading.Thread(target=work, args=("b", 0.02))]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert seen["a"].fresh_usd == pytest.approx(0.5) and seen["b"].fresh_usd == pytest.approx(1.0)
    assert seen["a"].replayed_usd == 7.0 and seen["a"].fresh_calls == 50
    assert led.fresh_usd() == pytest.approx(1.5)
    led.add(_resp(1.0))                                         # outside every scope: only the totals
    assert seen["a"].fresh_usd == pytest.approx(0.5) and led.fresh_usd() == pytest.approx(2.5)


def test_extraction_flags_are_the_pipelines_notes(monkeypatch):
    from mathverify import pipeline
    monkeypatch.setattr(pipeline, "same_vendor_pairing", lambda: False)
    one = [{"roundtrip": {"judges": {"anthropic": {"score": 10}, "meta": {"score": 10}}}}]
    assert pipeline.extraction_flags(one) == ["ir_extracted"]
    two = [{}, {"roundtrip": {"judges": {"anthropic": {"score": 9}, "meta": {"score": 10}}}}]
    assert pipeline.extraction_flags(two) == ["ir_extracted", "ir_repaired_once", "roundtrip_borderline"]
    monkeypatch.setattr(pipeline, "same_vendor_pairing", lambda: True)
    assert pipeline.extraction_flags([{}, {}, {}])[:3] == ["ir_extracted", "roundtrip_same_vendor",
                                                            "ir_repaired_twice"]


# ------------------------------------------------------------------------------------------------ the run
class CostingClient(ScriptedClient):
    """A scripted client that charges each call to the ledger, as a real client does (read at call time, so a test's
    ledger is the one charged)."""

    def __init__(self, family, script, cost):
        super().__init__(family, script, model="claude-opus-5-5")
        self.cost = cost

    def complete(self, *a, **kw):
        r = super().complete(*a, **kw)
        from mathverify.llm import base
        r.cost_usd = self.cost
        base.LEDGER.add(r, self.model)
        return r


@pytest.fixture
def fresh_ledger(monkeypatch, tmp_path):
    """A ledger of the test's own, and a private cache folder outside the repository (a real-question run refuses
    to start without one)."""
    from mathverify.llm import base
    led = SpendLedger()
    monkeypatch.setattr(base, "LEDGER", led)
    monkeypatch.setenv("MATHVERIFY_LLM_CACHE_DIR", str(tmp_path / "private_cache"))
    return led


@pytest.fixture
def paid_env(tmp_path, monkeypatch, fresh_ledger):
    monkeypatch.setenv("MATHVERIFY_LLM_CACHE", "auto")
    monkeypatch.setenv("MATHVERIFY_FAMILY_PROFILE", "cross_vendor")
    monkeypatch.setenv("MATHVERIFY_ANTHROPIC_MODEL", "claude-opus-5-5")
    monkeypatch.setenv("MATHVERIFY_META_MODEL", "muse-spark-1.3")
    cache = tmp_path / "cache"
    cache.mkdir()
    monkeypatch.setenv("MATHVERIFY_LLM_CACHE_DIR", str(cache))
    script = {"ir_extract": ir_reply(IR), "roundtrip_judge": judge_reply(10)}
    set_client_override("anthropic", CostingClient("anthropic", script, 0.05))
    set_client_override("meta", CostingClient("meta", script, 0.01))
    yield fresh_ledger
    unpin()


def _main(tmp_path, folder, *extra):
    return run_p1.main(["--items", str(folder), "--out", str(tmp_path / "out"), "--workers", "2", *extra])


def test_an_item_is_measured_end_to_end_and_its_cost_is_its_own(tmp_path, paid_env):
    folder = write(tmp_path / "items", [item(i) for i in range(1, 5)])
    s, meta = _main(tmp_path, folder, "--calibrate", "4", "--max-cost", "5", "--tag", "k")
    assert (s["C"]["k"], s["C"]["n"]) == (4, 4) and s["q"]["k"] == 0 and s["FAR_options"] == p1_metrics.rate(0, 16)
    res = json.loads((tmp_path / "out" / "k_results.json").read_text())
    for r in res["records"]:
        assert r["options"]["C"]["verdict"] == "CORRECT"
        assert {r["options"][L]["verdict"] for L in "ABDE"} == {"INCORRECT"}
        assert "answer_only" in r["options"]["C"]["argument"] and "ir_extracted" in r["options"]["C"]["flags"]
        assert r["cost"]["fresh_usd_a"] == pytest.approx(0.05 + 0.05 + 0.01)   # extractor + both judges
    cal = json.loads((tmp_path / "out" / "k_calibration.json").read_text())
    assert cal["attempted"] == 4 and cal["per_item_usd"] == pytest.approx(0.11)
    assert cal["fresh_usd"] == pytest.approx(paid_env.fresh_usd())
    # the progress file and the report carry no key letter and no question text
    prog = (tmp_path / "out" / "k_progress.jsonl").read_text()
    md = (tmp_path / "out" / "k_report.md").read_text()
    for text in (prog, md):
        assert "answer_key" not in text and "tavuk" not in text


def test_the_extractor_never_sees_the_key(tmp_path, paid_env):
    from mathverify.llm import client_override
    folder = write(tmp_path / "items", [item(1, answer_key="E", options={**IR["options"], "E": "16",
                                                                          "C": "15"})])
    _main(tmp_path, folder, "--calibrate", "1", "--max-cost", "5", "--tag", "k")
    sent = " ".join(u for _, u in client_override("anthropic").calls)
    assert "answer_key" not in sent and "cevap" not in sent.lower()


def test_a_paid_full_run_needs_a_calibration_of_its_own_configuration_under_the_cap(tmp_path, paid_env):
    folder = write(tmp_path / "items", [item(i) for i in range(1, 7)])
    with pytest.raises(SystemExit):
        _main(tmp_path, folder, "--max-cost", "5", "--tag", "full")                      # no calibration
    _main(tmp_path, folder, "--calibrate", "2", "--max-cost", "5", "--tag", "k")
    cal = str(tmp_path / "out" / "k_calibration.json")
    # 6 items x $0.11 x 1.5 = $0.99
    with pytest.raises(SystemExit):
        _main(tmp_path, folder, "--calibration", cal, "--max-cost", "0.9", "--tag", "full")
    with pytest.raises(SystemExit):
        _main(tmp_path, folder, "--calibration", cal, "--max-cost", "5", "--tag", "full", "--second-extraction")
    s, meta = _main(tmp_path, folder, "--calibration", cal, "--max-cost", "1.0", "--tag", "full")
    assert s["measured"] == 6 and meta["aborted"] is None


def test_projection_refusal_names_the_numbers(tmp_path):
    from types import SimpleNamespace
    args = SimpleNamespace(projection_margin=1.5, max_cost=10.0)
    conf = {"extraction": "live", "second_extraction": False, "second_family": None,
            "with_figure_description": False, "family_profile": "anthropic_only", "models": {}}
    cal = {"config": conf, "attempted": 5, "per_item_usd": 0.1}
    assert run_p1.check_calibration(args, cal, conf, 60) == []          # 60 x 0.1 x 1.5 = 9
    p = run_p1.check_calibration(args, cal, conf, 80)                   # 12 > 10
    assert len(p) == 1 and "$12.00" in p[0]
    p = run_p1.check_calibration(args, {**cal, "per_item_usd": 0.0}, conf, 1)
    assert any("no fresh spend" in x for x in p)


def test_a_real_question_run_keeps_its_cache_outside_the_repository(tmp_path, paid_env, monkeypatch):
    folder = write(tmp_path / "items", [item(1)])
    monkeypatch.setenv("MATHVERIFY_LLM_CACHE_DIR", str(ROOT / "olcum_cache" / "p1"))
    with pytest.raises(SystemExit):
        _main(tmp_path, folder, "--calibrate", "1", "--max-cost", "5", "--tag", "k")
    monkeypatch.setenv("MATHVERIFY_LLM_CACHE", "replay")                    # a free replay too
    with pytest.raises(SystemExit):
        _main(tmp_path, folder, "--tag", "k")


def test_an_invalid_items_folder_does_not_start(tmp_path, paid_env):
    folder = write(tmp_path / "items", [item(1, answer_key="X")])
    with pytest.raises(SystemExit):
        _main(tmp_path, folder, "--calibrate", "1", "--max-cost", "5", "--tag", "k")
    assert not (tmp_path / "out" / "k_progress.jsonl").exists()


def test_an_api_failure_is_not_a_measurement(tmp_path, fresh_ledger, monkeypatch):
    monkeypatch.setenv("MATHVERIFY_LLM_CACHE", "replay")          # free: no preflight, no calibration
    pin({"ir_extract": LLMError("anthropic API error 529: overloaded"), "roundtrip_judge": judge_reply(10)})
    try:
        folder = write(tmp_path / "items", [item(1), item(2)])
        s, _ = _main(tmp_path, folder, "--tag", "f")
    finally:
        unpin()
    assert s["measured"] == 0 and s["C"]["n"] == 0 and s["not_measured"]["n"] == 2


def test_a_rejected_extraction_is_a_measurement_and_counts_against_coverage(tmp_path, fresh_ledger, monkeypatch):
    monkeypatch.setenv("MATHVERIFY_LLM_CACHE", "replay")
    pin({"ir_extract": ir_reply(IR), "roundtrip_judge": judge_reply(3, ["reads the legs as 80"])})
    try:
        s, _ = _main(tmp_path, write(tmp_path / "items", [item(1)]), "--tag", "r")
    finally:
        unpin()
    assert (s["C"]["k"], s["C"]["n"]) == (0, 1) and s["q"]["n"] == 0
    assert s["reject_reasons"] == {"roundtrip_failed": 1}


def test_a_billing_failure_stops_the_run(tmp_path, fresh_ledger, monkeypatch):
    monkeypatch.setenv("MATHVERIFY_LLM_CACHE", "replay")
    pin({"ir_extract": LLMCreditError("credit balance too low"), "roundtrip_judge": judge_reply(10)})
    try:
        s, meta = run_p1.main(["--items", str(write(tmp_path / "items", [item(i) for i in range(1, 6)])),
                               "--out", str(tmp_path / "out"), "--tag", "b", "--workers", "1"])
    finally:
        unpin()
    assert meta["aborted"].startswith("provider billing") and s["measured"] == 0
    assert s["items"] < 5                                           # the items after the failure never started


def test_a_cache_miss_in_replay_is_not_run(tmp_path, fresh_ledger, monkeypatch):
    from mathverify.llm import CacheMiss
    monkeypatch.setenv("MATHVERIFY_LLM_CACHE", "replay")
    pin({"ir_extract": CacheMiss("no record"), "roundtrip_judge": judge_reply(10)})
    try:
        s, _ = _main(tmp_path, write(tmp_path / "items", [item(1)]), "--tag", "m")
    finally:
        unpin()
    assert s["not_run"]["ids"] == ["2025-tyt-01"] and s["measured"] == 0


def test_a_second_extraction_is_priced_apart_and_compared(tmp_path, fresh_ledger, monkeypatch):
    monkeypatch.setenv("MATHVERIFY_LLM_CACHE", "replay")
    wrong = dict(IR, givens=["a + b = 30", "2*a + 4*b = 84"])            # reads 84 legs: a = 18 (D)
    a = CostingClient("anthropic", {"ir_extract": ir_reply(IR), "roundtrip_judge": judge_reply(10)}, 0.05)
    m = CostingClient("meta", {"ir_extract": ir_reply(wrong), "roundtrip_judge": judge_reply(10)}, 0.01)
    set_client_override("anthropic", a)
    set_client_override("meta", m)
    try:
        s, _ = _main(tmp_path, write(tmp_path / "items", [item(1)]), "--tag", "two", "--second-extraction",
                     "--second-family", "meta")
    finally:
        unpin()
    res = json.loads((tmp_path / "out" / "two_results.json").read_text())["records"][0]
    assert res["cost"]["fresh_usd_a"] == pytest.approx(0.11)
    assert res["cost"]["fresh_usd_b"] == pytest.approx(0.01 + 0.05 + 0.01)
    assert res["options_b"]["D"]["verdict"] == "CORRECT" and res["options"]["C"]["verdict"] == "CORRECT"
    tw = s["second"]
    assert tw["proved_conflict"]["k"] == 1 and tw["items"] == 1


def test_hand_mode_on_the_evalset_reproduces_the_hand_ir_baseline():
    """The free dry run of the metrics code: one question (three cells) with its hand IR."""
    from harness.loader import load_items
    qs = [q for q in p1_items.from_evalset(load_items(ROOT / "evalset" / "items")) if q["id"] == "tyt-say-001"]
    from types import SimpleNamespace
    args = SimpleNamespace(extraction="hand", second_extraction=False, stop=None)
    rec = run_p1.run_item(qs[0], args)
    o = p1_metrics.outcome(rec["options"], rec["labels"]["answer_key"])
    assert rec["status"] == "measured" and o["key_correct"] and o["other_incorrect"] == 4


def test_a_billing_failure_mid_extraction_still_charges_the_item(tmp_path, fresh_ledger, monkeypatch):
    """The extractor was paid before the second judge hit the empty balance: the item's cost holds it."""
    monkeypatch.setenv("MATHVERIFY_LLM_CACHE", "replay")
    set_client_override("anthropic", CostingClient("anthropic", {"ir_extract": ir_reply(IR),
                                                                 "roundtrip_judge": judge_reply(10)}, 0.05))
    set_client_override("meta", CostingClient("meta", {"roundtrip_judge": LLMCreditError("credit balance too low")},
                                              0.01))
    try:
        s, meta = _main(tmp_path, write(tmp_path / "items", [item(1)]), "--tag", "c", "--workers", "1")
    finally:
        unpin()
    rec = json.loads((tmp_path / "out" / "c_results.json").read_text())["records"][0]
    assert rec["status"] == "not_measured" and rec["status_reason"] == "llm_fatal"
    assert rec["cost"]["fresh_usd_a"] == pytest.approx(0.1)       # extractor + first judge
    assert meta["aborted"].startswith("provider billing") and s["measured"] == 0


def test_a_failed_second_extraction_leaves_the_first_measured(tmp_path, fresh_ledger, monkeypatch):
    monkeypatch.setenv("MATHVERIFY_LLM_CACHE", "replay")
    set_client_override("anthropic", ScriptedClient("anthropic", {"ir_extract": ir_reply(IR),
                                                                  "roundtrip_judge": judge_reply(10)}))
    set_client_override("meta", ScriptedClient("meta", {"ir_extract": LLMError("meta API error 503"),
                                                        "roundtrip_judge": judge_reply(10)}))
    try:
        s, _ = _main(tmp_path, write(tmp_path / "items", [item(1)]), "--tag", "b2", "--second-extraction",
                     "--second-family", "meta")
    finally:
        unpin()
    assert s["measured"] == 1 and s["C"]["k"] == 1
    assert s["second_not_measured"] == {"extraction_api_failure": 1} and "second" not in s
