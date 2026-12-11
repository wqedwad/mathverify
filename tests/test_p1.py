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


def keys_of(folder: Path) -> Path:
    return folder.parent / f"{folder.name}_keys.json"


def write(folder: Path, items, key_in_file=False):
    """The question files (no key) and, beside the folder, the key file (id -> letter) the harness merges (C5)."""
    folder.mkdir(parents=True, exist_ok=True)
    keys = {}
    for it in items:
        q = dict(it)
        if "answer_key" in q:
            keys[q["id"]] = q["answer_key"]
            if not key_in_file:
                q.pop("answer_key")
        (folder / f"{it['id']}.json").write_text(json.dumps(q, ensure_ascii=False), encoding="utf-8")
    keys_of(folder).write_text(json.dumps(keys), encoding="utf-8")
    return folder


def errors_of(tmp_path, items, **kw):
    folder = write(tmp_path / "items", items, **kw)
    keys, key_errors = p1_items.load_keys(keys_of(folder))
    return p1_items.validate(p1_items.load_folder(folder), folder, keys, key_errors)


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
    (lambda d: d.update(answer_key="F"), "must be one of A, B, C, D, E"),
    (lambda d: d.update(answer_key="c"), "must be one of A, B, C, D, E"),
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
    other = item(1, number=5)
    other.pop("answer_key")
    (folder / "other.json").write_text(json.dumps(other), encoding="utf-8")
    errors, _ = p1_items.validate(p1_items.load_folder(folder), folder)
    assert any("`<id>.json`" in e for e in errors) and any("used by 2 files" in e for e in errors)


def test_a_folder_inside_the_public_repository_is_refused(tmp_path):
    q = dict(item(1), _file="2025-tyt-01.json")
    q.pop("answer_key")
    errors, _ = p1_items.validate([q], ROOT / "evalset")
    assert any("inside the repository" in e for e in errors)


def test_validator_messages_carry_no_question_or_option_text(tmp_path, capsys):
    bad = item(1, answer_key="Z")
    bad["options"]["B"] = bad["options"]["A"]
    folder = write(tmp_path / "items", [bad, item(2)])
    assert p1_items.main([str(folder), "--keys", str(keys_of(folder))]) == 1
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
    keys = ["--keys", str(keys_of(folder))] if keys_of(folder).exists() else []
    return run_p1.main(["--items", str(folder), "--out", str(tmp_path / "out"), "--workers", "2", *keys, *extra])


PAID = ("--budget-total", "50")


def test_an_item_is_measured_end_to_end_and_its_cost_is_its_own(tmp_path, paid_env):
    folder = write(tmp_path / "items", [item(i) for i in range(1, 5)])
    s, meta = _main(tmp_path, folder, "--calibrate", "4", "--max-cost", "5", "--tag", "k", *PAID)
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
    _main(tmp_path, folder, "--calibrate", "1", "--max-cost", "5", "--tag", "k", *PAID)
    sent = " ".join(u for _, u in client_override("anthropic").calls)
    assert "answer_key" not in sent and "cevap" not in sent.lower()


def test_a_paid_full_run_needs_a_calibration_of_its_own_configuration_under_the_cap(tmp_path, paid_env):
    folder = write(tmp_path / "items", [item(i) for i in range(1, 7)])
    with pytest.raises(SystemExit):
        _main(tmp_path, folder, "--max-cost", "5", "--tag", "full", *PAID)                # no calibration
    _main(tmp_path, folder, "--calibrate", "2", "--max-cost", "5", "--tag", "k", *PAID)
    cal_path = tmp_path / "out" / "k_calibration.json"
    cal = json.loads(cal_path.read_text())
    assert cal["valid"] and cal["workers"] == 1 and cal["max_call_bound_usd"] > 0
    need = run_p1.projection(cal, 6, 1.5, 2)["needed_usd"]
    assert need == pytest.approx(6 * 0.11 * 1.5 + 2 * 2 * 0.11 + 2 * cal["max_call_bound_usd"], abs=1e-3)
    with pytest.raises(SystemExit):
        _main(tmp_path, folder, "--calibration", str(cal_path), "--max-cost", f"{need - 0.01:.4f}", "--tag", "full",
              *PAID)
    with pytest.raises(SystemExit):
        _main(tmp_path, folder, "--calibration", str(cal_path), "--max-cost", "50", "--tag", "full",
              "--second-extraction", *PAID)
    s, meta = _main(tmp_path, folder, "--calibration", str(cal_path), "--max-cost", f"{need + 0.01:.4f}", "--tag",
                    "full", *PAID)
    assert s["measured"] == 6 and meta["aborted"] is None and meta["spend"]["guard"]["violations"] == []


def test_projection_refusal_names_the_numbers(tmp_path):
    from types import SimpleNamespace
    args = SimpleNamespace(projection_margin=1.5, max_cost=10.0)
    conf = {"extraction": "live", "second_extraction": False, "second_family": None,
            "with_figure_description": False, "family_profile": "anthropic_only", "models": {},
            "folder_fingerprint": "f"}
    cal = {"config": conf, "valid": True, "attempted": 5, "per_item_usd": 0.1, "cache_write_premium_usd": 0.11,
           "max_item_usd": 0.2, "max_call_bound_usd": 1.5}
    assert run_p1.check_calibration(args, cal, conf) == []
    pj = run_p1.projection(cal, 60, 1.5, 2)              # 60 x 0.1 x 1.5 + 2 x 0.11; reserve 2 x 2 x 0.2 + 2 x 1.5
    assert pj["projected_usd"] == pytest.approx(9.22) and pj["needed_usd"] == pytest.approx(9.22 + 0.8 + 3.0)
    assert run_p1.auto_sample_size(cal, 200, 1.5, 2, 16.0) == 79           # 0.15 n + 4.02 <= 16
    assert run_p1.auto_sample_size(cal, 50, 1.5, 2, 16.0) == 50            # the whole folder fits
    p = run_p1.check_calibration(args, {**cal, "per_item_usd": 0.0}, conf)
    assert any("no fresh spend" in x for x in p)
    p = run_p1.check_calibration(args, {**cal, "valid": False, "invalid_reasons": ["2 API failure(s)"]}, conf)
    assert any("not valid" in x and "API failure" in x for x in p)
    p = run_p1.check_calibration(args, cal, {**conf, "folder_fingerprint": "g"})
    assert any("folder_fingerprint" in x for x in p)


def test_a_real_question_run_keeps_its_cache_outside_the_repository(tmp_path, paid_env, monkeypatch):
    folder = write(tmp_path / "items", [item(1)])
    monkeypatch.setenv("MATHVERIFY_LLM_CACHE_DIR", str(ROOT / "olcum_cache" / "p1"))
    with pytest.raises(SystemExit):
        _main(tmp_path, folder, "--calibrate", "1", "--max-cost", "5", "--tag", "k", *PAID)
    monkeypatch.setenv("MATHVERIFY_LLM_CACHE", "replay")                    # a free replay too
    with pytest.raises(SystemExit):
        _main(tmp_path, folder, "--tag", "k")


def test_an_invalid_items_folder_does_not_start(tmp_path, paid_env):
    folder = write(tmp_path / "items", [item(1, answer_key="X")])
    with pytest.raises(SystemExit):
        _main(tmp_path, folder, "--calibrate", "1", "--max-cost", "5", "--tag", "k", *PAID)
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
        folder = write(tmp_path / "items", [item(i) for i in range(1, 6)])
        s, meta = run_p1.main(["--items", str(folder), "--keys", str(keys_of(folder)),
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


# ================================================================================================ review of e132f67
# C5: the key lives in a key file of its own; the validator looks for key-like text in the question files
@pytest.mark.parametrize("field, text", [
    ("question_tr", QUESTION + " Cevap: 16"),
    ("question_tr", QUESTION + " CEVAP ANAHTARI: C"),
    ("question_tr", QUESTION + " (C)"),
    ("option", "16 *"),
    ("option", "16 (cevap)"),
    ("option", "16 ✓"),
    ("question_tr", QUESTION + " Doğru cevap 16'dır."),
    ("option", "(C) 16"),
])
def test_the_reviewers_key_like_patterns_are_refused(tmp_path, field, text):
    bad = item(1)
    if field == "option":
        bad["options"]["C"] = text
    else:
        bad["question_tr"] = text
    errors, _ = errors_of(tmp_path, [bad, item(2)])
    assert any("2025-tyt-01" in e and ("answer" in e or "key" in e) for e in errors), errors
    assert not any("tavuk" in e or text in e for e in errors)                 # messages name fields, not text


@pytest.mark.parametrize("text", ["f(x) = x^2 + 2 olduğuna göre f(a) + f(c) kaçtır?",
                                  "Buna göre cevabı kaçtır?", "x'in yanıtı a + b biçimindedir.",
                                  "5 anahtar ile 3 kilit eşleştiriliyor. Kaç farklı eşleme vardır?",
                                  "y = 2x doğrusu ile parabol kaç noktada kesişir?"])
def test_ordinary_question_text_is_not_taken_for_a_key(tmp_path, text):
    errors, _ = errors_of(tmp_path, [item(1, question_tr=text), item(2)])
    assert errors == [], errors


def test_a_question_file_with_a_key_and_a_folder_without_its_keys_are_refused(tmp_path):
    errors, _ = errors_of(tmp_path, [item(1), item(2)], key_in_file=True)
    assert sum("carries `answer_key`" in e for e in errors) == 2
    folder = write(tmp_path / "k2", [item(1), item(2)])
    keys, kerr = p1_items.load_keys(keys_of(folder))
    del keys["2025-tyt-02"]
    keys["2025-tyt-09"] = "A"
    errors, warnings = p1_items.validate(p1_items.load_folder(folder), folder, keys, kerr)
    assert any("2025-tyt-02" in e and "no key" in e for e in errors)
    assert any("no question file" in w for w in warnings)
    _, kerr = p1_items.load_keys(ROOT / "evalset" / "keys.json")
    assert any("inside the repository" in e for e in kerr)


def test_a_real_folder_runs_only_with_its_key_file_and_the_keys_reach_only_the_metrics(tmp_path, fresh_ledger,
                                                                                       monkeypatch):
    monkeypatch.setenv("MATHVERIFY_LLM_CACHE", "replay")
    folder = write(tmp_path / "items", [item(1), item(2)])
    with pytest.raises(SystemExit):
        run_p1.main(["--items", str(folder), "--out", str(tmp_path / "out"), "--tag", "nk"])
    pin({"ir_extract": ir_reply(IR), "roundtrip_judge": judge_reply(10)})
    try:
        s, _ = _main(tmp_path, folder, "--tag", "wk")
    finally:
        unpin()
    assert s["C"]["k"] == 2


# C2: a seeded order stratified by exam year x exam x figure; --sample N is its prefix
def _strat_items():
    out = []
    for i in range(1, 41):
        exam = "TYT" if i % 3 else "AYT"
        out.append({"id": f"s{i:02d}", "exam": exam, "year": 2025 if i % 2 else 2026, "figure": i % 5 == 0})
    return out


def test_every_prefix_of_the_stratified_order_is_proportional():
    its = _strat_items()
    order = run_p1.stratified_order(its, 7)
    assert sorted(i["id"] for i in order) == sorted(i["id"] for i in its)
    assert [i["id"] for i in order] == [i["id"] for i in run_p1.stratified_order(list(reversed(its)), 7)]
    assert [i["id"] for i in order] != [i["id"] for i in run_p1.stratified_order(its, 8)]
    from collections import Counter
    total = Counter(run_p1.stratum(i) for i in its)
    for k in range(1, len(order) + 1):
        got = Counter(run_p1.stratum(i) for i in order[:k])
        for st, n in total.items():
            assert abs(got[st] - k * n / len(its)) < 1.0 + 1e-9, (k, st)
    # a stratum of one item enters by the time its share reaches one: here within the whole run, at the latest
    assert len({run_p1.stratum(i) for i in order[:20]}) >= 6


def test_a_sample_is_the_stratified_prefix_and_the_report_lists_the_strata(tmp_path, fresh_ledger, monkeypatch):
    monkeypatch.setenv("MATHVERIFY_LLM_CACHE", "replay")
    its = [item(i, exam="AYT" if i % 2 else "TYT", section="Matematik" if i % 2 else "Temel Matematik",
                year=2025 if i <= 4 else 2026, number=i) for i in range(1, 9)]
    folder = write(tmp_path / "items", its)
    pin({"ir_extract": ir_reply(IR), "roundtrip_judge": judge_reply(10)})
    try:
        with pytest.raises(SystemExit):
            _main(tmp_path, folder, "--tag", "lim", "--limit", "3")
        s, meta = _main(tmp_path, folder, "--tag", "smp", "--sample", "4", "--seed", "3")
    finally:
        unpin()
    want = [i["id"] for i in run_p1.stratified_order(p1_items.attach_keys(p1_items.load_folder(folder), {}), 3)[:4]]
    assert sorted(r["id"] for r in json.loads((tmp_path / "out" / "smp_results.json").read_text())["records"]) \
        == sorted(want)
    assert set(meta["strata"]) == {"2025 AYT şekilsiz", "2025 TYT şekilsiz", "2026 AYT şekilsiz", "2026 TYT şekilsiz"}
    assert all(v["planned"] == 1 and v["measured"] == 1 for v in meta["strata"].values())
    md = (tmp_path / "out" / "smp_report.md").read_text()
    assert "| 2026 TYT şekilsiz | 2 | 1 | 1 | 0 | 0 |" in md


# C1: the spend guard
class BoundCharging:
    """A provider stand-in that charges each call `factor` x the guard's bound for it, after a short random pause so
    that workers interleave; it records the ledger after every charge."""

    def __init__(self, factor, seed):
        import random
        self.model = "claude-opus-5-5"
        self.factor = factor
        self.rng = random.Random(seed)
        self.peak = 0.0
        self.mu = threading.Lock()

    def complete(self, system, user, *, schema=None, effort="high", max_tokens=16000, tag=""):
        import time
        from mathverify.llm import base
        b = run_p1.call_bound_usd(self.model, system, user, schema, max_tokens)
        time.sleep(self.rng.random() * 0.004)
        r = LLMResponse(text="{}", parsed={}, provider="anthropic", model=self.model, cost_usd=b * self.factor,
                        cached=False, stop_reason="end_turn")
        base.LEDGER.add(r, self.model)
        with self.mu:
            self.peak = max(self.peak, base.LEDGER.fresh_usd())
        return r


def _hammer(guard, client, workers, seed):
    """`workers` threads run items of 1-4 calls of varied size through the guard until it stops them."""
    import random
    from mathverify.llm.base import LLMFatalError

    def work(w):
        rng = random.Random(seed * 100 + w)
        while guard.admit_item():
            spent0 = guard.spent()
            try:
                for _ in range(rng.randint(1, 4)):
                    client.complete("s" * rng.randint(100, 40000), "u" * rng.randint(10, 2000),
                                    max_tokens=rng.choice([1000, 4000, 20000]))
            except LLMFatalError:
                return
            finally:
                guard.item_done(guard.spent() - spent0)
    ts = [threading.Thread(target=work, args=(w,)) for w in range(workers)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()


@pytest.mark.parametrize("workers", [1, 4, 8])
def test_the_ledger_never_passes_the_cap_while_calls_stay_within_their_bounds(fresh_ledger, workers):
    cap = 200.0
    inner = BoundCharging(1.0, workers)
    guard = run_p1.SpendGuard(cap, workers)
    _hammer(guard, run_p1.GuardedClient(inner, guard), workers, workers)
    rep = guard.report()
    assert rep["calls"] > 10 and rep["stopped"] and rep["violations"] == []
    assert inner.peak <= cap + 1e-9 and fresh_ledger.fresh_usd() <= cap + 1e-9
    # it spent until the guard turned it away: a call refused at the cap, or no room left to admit an item
    assert fresh_ledger.fresh_usd() > 0 and ("would cross the cap" in rep["stopped"] or "no room" in rep["stopped"])


@pytest.mark.parametrize("workers", [1, 4, 8])
def test_a_call_above_its_bound_stops_the_run_and_the_overrun_is_at_most_one_excess_per_worker(fresh_ledger,
                                                                                               workers):
    cap = 200.0
    inner = BoundCharging(2.0, workers)                              # every call costs twice its bound
    guard = run_p1.SpendGuard(cap, workers)
    _hammer(guard, run_p1.GuardedClient(inner, guard), workers, workers)
    rep = guard.report()
    assert rep["violations"] and "above its bound" in rep["stopped"]
    # after the first violation no call starts: the calls in flight then, one per worker, are the whole overrun,
    # each at most (charge - bound) = bound <= the largest bound
    assert fresh_ledger.fresh_usd() - cap <= workers * rep["max_call_bound_usd"] + 1e-9
    assert len(rep["violations"]) <= workers


def test_a_call_that_would_cross_the_cap_is_refused_before_it_is_made(fresh_ledger):
    inner = BoundCharging(1.0, 0)
    guard = run_p1.SpendGuard(1.0, 1)
    client = run_p1.GuardedClient(inner, guard)
    b = run_p1.call_bound_usd("claude-opus-5-5", "s" * 40000, "u", None, 20000)
    assert b > 0.5                                                   # ~$0.79 per attempt, two attempts
    with pytest.raises(run_p1.BudgetExhausted):
        client.complete("s" * 40000, "u", max_tokens=20000)
    assert fresh_ledger.fresh_usd() == 0 and inner.peak == 0
    assert isinstance(run_p1.BudgetExhausted("x"), LLMCreditError.__mro__[1])   # an LLMFatalError: not swallowed


def test_the_call_bound_covers_the_dearest_fallback_and_an_unpriced_model():
    from mathverify.llm.base import PRICING
    one = run_p1.attempt_bound_usd("claude-opus-5-5", "x" * 1000, "", None, 1000)
    assert one == pytest.approx(((1000 + 1024) * 5.0 * 1.25 + 1000 * 25.0) / 1e6)   # priced as claude-opus-5
    assert run_p1.call_bound_usd("claude-opus-5-5", "x" * 1000, "", None, 1000) == pytest.approx(2 * one)
    top_in = max(v[0] for v in PRICING.values())
    assert run_p1.attempt_bound_usd("no-such-model", "", "", None, 0) == pytest.approx(1024 * top_in * 1.25 / 1e6)
    assert run_p1.attempts_of("muse-spark-1.3") == 1
    # bytes bound tokens: Turkish letters take two bytes, so the bound grows with them
    assert run_p1.input_bytes("ğ" * 10, "", None) == 20


def test_a_failed_call_or_a_fallback_counts_at_its_bound_when_the_ledger_cannot_see_the_bill(fresh_ledger):
    class Raising:
        model = "claude-opus-5-5"

        def __init__(self, exc):
            self.exc = exc

        def complete(self, *a, **kw):
            raise self.exc
    guard = run_p1.SpendGuard(100.0, 1)
    for exc, counted in ((LLMError("anthropic connection error: reset"), True),
                         (LLMError("rate limited: 429"), False), (LLMError("anthropic API error 400: bad"), False)):
        before = guard.spent()
        with pytest.raises(LLMError):
            run_p1.GuardedClient(Raising(exc), guard).complete("s", "u", max_tokens=1000)
        assert (guard.spent() > before) is counted
    # a fallback model answered: the refused first attempt is on the bill, not on the ledger
    inner = BoundCharging(0.0, 1)
    inner.model = "claude-opus-5-5"
    orig = inner.complete

    def served_by_fallback(*a, **kw):
        r = orig(*a, **kw)
        r.model = "claude-opus-4-8"
        return r
    inner.complete = served_by_fallback
    before = guard.spent()
    run_p1.GuardedClient(inner, guard).complete("s", "u", max_tokens=1000)
    assert guard.spent() - before == pytest.approx(run_p1.attempt_bound_usd("claude-opus-5-5", "s", "u", None, 1000))


def test_the_cache_write_premium_is_measured_from_the_responses(fresh_ledger):
    from mathverify.llm.base import cost_usd
    guard = run_p1.SpendGuard(100.0, 1)
    r = LLMResponse(text="", parsed=None, provider="anthropic", model="claude-opus-5-5", cost_usd=0.1, cached=False,
                    stop_reason="end_turn", meta={"cache_write": 20000, "cache_read": 0})
    guard.settle(1, "claude-opus-5-5", 1.0, 0.1, r)
    r2 = LLMResponse(text="", parsed=None, provider="anthropic", model="claude-opus-5-5", cost_usd=0.01, cached=False,
                     stop_reason="end_turn", meta={"cache_write": 0, "cache_read": 20000})
    guard.settle(2, "claude-opus-5-5", 1.0, 0.01, r2)
    rep = guard.report()
    assert rep["cache_write_tokens"] == 20000 and rep["cache_read_tokens"] == 20000
    assert rep["cache_write_premium_usd"] == pytest.approx(cost_usd("claude-opus-5-5", 20000, 0) * 1.15)


# C1: the spend file, across runs
def test_the_spend_file_counts_open_reservations_refuses_a_broken_line_and_holds_one_run(tmp_path):
    f = run_p1.SpendFile(tmp_path / "spend.jsonl")
    assert f.acquire("a") is None
    assert "locked" in run_p1.SpendFile(tmp_path / "spend.jsonl").acquire("b")
    f.append({"ev": "reserve", "run": "r1", "call": 1, "usd": 0.8})
    f.append({"ev": "settle", "run": "r1", "call": 1, "usd": 0.05})
    f.append({"ev": "reserve", "run": "r1", "call": 2, "usd": 0.3})           # the process died here
    t = f.total()
    assert t["settled_usd"] == pytest.approx(0.05) and t["open_usd"] == pytest.approx(0.3)
    assert t["total_usd"] == pytest.approx(0.35)
    f.release()
    assert run_p1.SpendFile(tmp_path / "spend.jsonl").acquire("b") is None
    with (tmp_path / "spend.jsonl").open("a") as fh:
        fh.write("{not json\n")
    with pytest.raises(ValueError):
        f.total()


def test_runs_add_up_in_the_spend_file_and_the_budget_total_stops_the_next_one(tmp_path, paid_env):
    folder = write(tmp_path / "items", [item(i) for i in range(1, 4)])
    _main(tmp_path, folder, "--calibrate", "2", "--max-cost", "5", "--tag", "k1", *PAID)
    ledger_file = tmp_path / "mathverify_spend_ledger.jsonl"                    # next to the cache folder
    first = run_p1.SpendFile(ledger_file).total()
    assert first["total_usd"] == pytest.approx(paid_env.fresh_usd()) and first["open_usd"] == 0
    assert not ledger_file.with_name(ledger_file.name + ".lock").exists()
    _main(tmp_path, folder, "--calibrate", "1", "--max-cost", "5", "--tag", "k2", *PAID)
    assert run_p1.SpendFile(ledger_file).total()["total_usd"] == pytest.approx(paid_env.fresh_usd())
    spent = paid_env.fresh_usd()
    with pytest.raises(SystemExit):                                         # nothing left of the ceiling
        _main(tmp_path, folder, "--calibrate", "1", "--max-cost", "5", "--tag", "k3", "--budget-total",
              f"{spent:.6f}")
    with pytest.raises(SystemExit):                                         # a paid run names its ceiling
        _main(tmp_path, folder, "--calibrate", "1", "--max-cost", "5", "--tag", "k4")
    # the ceiling, not --max-cost, caps the run: a ceiling just above the spend leaves less than one call bound
    s, meta = _main(tmp_path, folder, "--calibrate", "1", "--max-cost", "5", "--tag", "k5", "--budget-total",
                    f"{spent + 0.5:.6f}")
    assert meta["spend"]["cap_usd"] == pytest.approx(0.5, abs=1e-5) and s["measured"] == 0
    assert meta["aborted"].startswith("spend guard") and paid_env.fresh_usd() == pytest.approx(spent)
    assert not meta["calibration"]["valid"]
    assert run_p1.SpendFile(ledger_file).total()["total_usd"] <= spent + 0.5


def test_a_paid_run_stops_at_the_cap_with_four_workers_end_to_end(tmp_path, paid_env):
    """The guard wired into the run: calls cost their bound, the cap is hit mid-run, the ledger and the spend file
    stay under it, and the cut items are listed as budget stops or never started."""
    folder = write(tmp_path / "items", [item(i, number=i) for i in range(1, 9)] +
                   [item(i, number=i, exam="AYT", section="Matematik",
                         question_tr=f"Kümesi {i} olan " + item(i)["question_tr"]) for i in range(9, 17)])
    _main(tmp_path, folder, "--calibrate", "2", "--max-cost", "5", "--tag", "k", *PAID)
    spent0 = paid_env.fresh_usd()

    class Dear(CostingClient):
        def complete(self, system, user, *, schema=None, effort="high", max_tokens=16000, tag=""):
            self.cost = run_p1.call_bound_usd(self.model, system, user, schema, max_tokens)
            return super().complete(system, user, schema=schema, effort=effort, max_tokens=max_tokens, tag=tag)
    script = {"ir_extract": ir_reply(IR), "roundtrip_judge": judge_reply(10)}
    set_client_override("anthropic", Dear("anthropic", script, 0))
    set_client_override("meta", Dear("meta", script, 0))
    cap = 12.0
    s, meta = run_p1.main(["--items", str(folder), "--keys", str(keys_of(folder)), "--out", str(tmp_path / "out"),
                           "--workers", "4", "--tag", "full", "--calibration",
                           str(tmp_path / "out" / "k_calibration.json"), "--max-cost", f"{cap}", *PAID])
    g = meta["spend"]["guard"]
    assert meta["aborted"] and meta["aborted"].startswith("spend guard")
    assert paid_env.fresh_usd() - spent0 <= cap + 1e-9 and g["violations"] == []
    assert s["measured"] < 16 and run_p1.SpendFile(tmp_path / "mathverify_spend_ledger.jsonl").total()["total_usd"] \
        == pytest.approx(paid_env.fresh_usd())
    assert "KISMİ SONUÇ" in (tmp_path / "out" / "full_report.md").read_text()


# C3: calibration
def test_a_calibration_runs_on_one_worker_and_names_its_folder(tmp_path, paid_env):
    folder = write(tmp_path / "items", [item(i) for i in range(1, 5)])
    _, meta = _main(tmp_path, folder, "--calibrate", "2", "--max-cost", "5", "--tag", "k", "--workers", "4", *PAID)
    cal = json.loads((tmp_path / "out" / "k_calibration.json").read_text())
    assert cal["workers"] == 1 and meta["workers"] == 1 and cal["valid"]
    assert cal["config"]["folder_fingerprint"] == p1_items.folder_fingerprint(p1_items.load_folder(folder))
    # an edited folder is another folder: the calibration does not carry over
    q = json.loads((folder / "2025-tyt-03.json").read_text())
    q["options"]["E"] = "22"
    (folder / "2025-tyt-03.json").write_text(json.dumps(q, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(SystemExit):
        _main(tmp_path, folder, "--calibration", str(tmp_path / "out" / "k_calibration.json"), "--max-cost", "50",
              "--tag", "full", *PAID)


def test_a_calibration_with_an_api_failure_is_invalid_and_stops(tmp_path, paid_env):
    """The reviewer's case: every judge answers 429. The calibration stops at the first failure and is not valid,
    and a run that names it does not start."""
    script = {"ir_extract": ir_reply(IR), "roundtrip_judge": LLMError("rate limited: 429")}
    set_client_override("anthropic", CostingClient("anthropic", script, 0.05))
    set_client_override("meta", CostingClient("meta", script, 0.01))
    folder = write(tmp_path / "items", [item(i) for i in range(1, 6)])
    s, meta = _main(tmp_path, folder, "--calibrate", "5", "--max-cost", "5", "--tag", "k", *PAID)
    cal = json.loads((tmp_path / "out" / "k_calibration.json").read_text())
    assert not cal["valid"] and any("API failure" in r for r in cal["invalid_reasons"])
    assert s["items"] == 1 and meta["aborted"].startswith("API failure during calibration")
    assert meta["invalid"] and "GEÇERSİZ" in (tmp_path / "out" / "k_report.md").read_text()
    set_client_override("anthropic", CostingClient("anthropic", {"ir_extract": ir_reply(IR),
                                                                 "roundtrip_judge": judge_reply(10)}, 0.05))
    with pytest.raises(SystemExit):
        _main(tmp_path, folder, "--calibration", str(tmp_path / "out" / "k_calibration.json"), "--max-cost", "50",
              "--tag", "full", *PAID)


def test_too_many_api_failures_stop_a_run_and_mark_it_invalid(tmp_path, fresh_ledger, monkeypatch):
    monkeypatch.setenv("MATHVERIFY_LLM_CACHE", "replay")
    pin({"ir_extract": LLMError("anthropic API error 529: overloaded"), "roundtrip_judge": judge_reply(10)})
    try:
        s, meta = _main(tmp_path, write(tmp_path / "items", [item(i) for i in range(1, 9)]), "--tag", "e",
                        "--workers", "1")
    finally:
        unpin()
    assert s["not_measured"]["n"] == 3 and s["items"] == 3
    assert meta["invalid"] and "API failure rate 3/3" in meta["invalid"][0]
    assert "GEÇERSİZ KOŞU" in (tmp_path / "out" / "e_report.md").read_text()


# C4: verifier infrastructure is not a measurement
@pytest.mark.parametrize("flag", ["sandbox_unavailable", "cas_timeout", "layer_exception"])
def test_an_infrastructure_failure_is_excluded_with_a_count(tmp_path, fresh_ledger, monkeypatch, flag):
    from mathverify import verifier
    from mathverify.sandbox import pool
    monkeypatch.setenv("MATHVERIFY_LLM_CACHE", "replay")
    real = verifier.verify_layers

    def broken(ir, sol):
        if sol["claimed_answer"]["option"] != "C":
            return real(ir, sol)
        if flag == "layer_exception":
            return [verifier.unknown("certify.algebra", "layer_exception: boom", flags=["layer_exception"])], []
        pool._noted(pool.CasResult(False, None, "worker did not become ready", flag == "cas_timeout", 0.0, "f",
                                   ["cas_error", "sandbox_unavailable"] if flag != "cas_timeout" else ["cas_timeout"]))
        return [verifier.unknown("certify.algebra", "no answer from the sandbox", flags=[])], []
    monkeypatch.setattr(verifier, "verify_layers", broken)
    pin({"ir_extract": ir_reply(IR), "roundtrip_judge": judge_reply(10)})
    try:
        s, _ = _main(tmp_path, write(tmp_path / "items", [item(1), item(2)]), "--tag", "inf")
    finally:
        unpin()
    assert s["measured"] == 0 and s["C"]["n"] == 0
    ie = s["infra_excluded"]
    assert ie["n"] == 2 and flag in ie["flags"] and ie["C_if_counted"]["n"] == 2 and ie["C_if_counted"]["k"] == 0
    rec = json.loads((tmp_path / "out" / "inf_results.json").read_text())["records"][0]
    assert rec["status_reason"] == "verifier_infrastructure" and rec["infra"] == {"C": [flag]}
    assert "altyapı" in (tmp_path / "out" / "inf_report.md").read_text()


def test_key_option_unknowns_are_broken_down_by_flag():
    o = _opts(A="INCORRECT", B="INCORRECT", D="INCORRECT", E="INCORRECT")
    o["C"]["flags"] = ["parse_error", "ir_extracted", "roundtrip_same_vendor"]
    o2 = _opts()
    o2["C"]["flags"] = ["ir_extracted"]
    s = p1_metrics.summarize([_rec(1, opts=o), _rec(2, opts=o2)])
    assert s["key_unknown_flags"] == {"parse_error": 1} and s["key_unknown_no_flag"] == 1


# C6, C7
def test_an_out_folder_git_would_track_is_refused(tmp_path, fresh_ledger, monkeypatch):
    assert run_p1.check_out(ROOT / "reports" / "p1", "p1")                   # reports/p1/*.json is not ignored
    assert run_p1.check_out(ROOT / "reports", "p1") == []                    # reports/*.json is
    assert run_p1.check_out(tmp_path, "p1") == []
    monkeypatch.setenv("MATHVERIFY_LLM_CACHE", "replay")
    with pytest.raises(SystemExit):
        run_p1.main(["--items", "evalset/items", "--extraction", "hand", "--out", str(ROOT / "reports" / "p1"),
                     "--tag", "x"])


def test_the_interval_leaves_the_process_precision_alone():
    import mpmath as mp
    old = mp.mp.dps
    try:
        mp.mp.dps = 15
        p1_metrics.clopper_pearson(3, 10)
        assert mp.mp.dps == 15
    finally:
        mp.mp.dps = old
