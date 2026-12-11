"""harness/run_stage.py: the stage runner of DECISIONS §96 (offline; run_f3 is replaced, nothing is called)."""
import json

from harness import run_stage


def test_the_decisions_models_are_set_and_a_different_value_stops():
    env = {}
    assert run_stage.set_env(env) == []
    assert env["MATHVERIFY_FAMILY_PROFILE"] == "anthropic_only"
    assert env["MATHVERIFY_ANTHROPIC_B_MODEL"] == "claude-fable-5-2"
    env = {"MATHVERIFY_ANTHROPIC_MODEL": "claude-opus-5"}
    assert any("MATHVERIFY_ANTHROPIC_MODEL" in c for c in run_stage.set_env(env))


def test_stage_flags_follow_the_decision(tmp_path):
    argv, cache = run_stage.stage_argv("0", tmp_path)
    assert argv[argv.index("--max-cost") + 1] == "1" and argv[argv.index("--limit") + 1] == "1"
    argv, cache1 = run_stage.stage_argv("1", tmp_path)
    assert argv[argv.index("--max-cost") + 1] == "5" and "--pathb" in argv and "--no-l6" in argv
    assert argv[argv.index("--seed") + 1] == "20261210" and argv[argv.index("--sample") + 1] == "20"
    assert cache != cache1


def _summary(**kw):
    s = {"served_models": {"claude-opus-5-5": 3, "claude-fable-5-2": 1}, "served_mismatches": 0, "aborted": None}
    s.update(kw)
    return s


def _r(scores, **kw):
    r = {"labels": {"id": "i1"}, "judge_scores": scores}
    r.update(kw)
    return r


def test_stage0_passes_only_when_both_judges_scored_on_the_requested_models():
    ok = [_r({"anthropic": 10, "anthropic_b": 9})]
    assert run_stage.stage0_check(_summary(), ok) == []
    assert run_stage.stage0_check(_summary(), [_r({"anthropic": 10, "anthropic_b": None})])
    assert run_stage.stage0_check(_summary(served_models={"claude-opus-5-5": 4}), ok)
    assert run_stage.stage0_check(_summary(served_mismatches=1), ok)
    assert run_stage.stage0_check(_summary(), [])
    assert run_stage.stage0_check(_summary(), [_r({"anthropic": 10, "anthropic_b": 9}, error="LLMError: x")])


def test_main_runs_the_stage_and_reports_the_check(monkeypatch, tmp_path, capsys):
    # set then delete, so monkeypatch restores each one: main writes them into os.environ, and a profile left set
    # would change every later test's families
    for k in [*run_stage.ENV, "MATHVERIFY_LLM_CACHE_DIR"]:
        monkeypatch.setenv(k, "placeholder")
        monkeypatch.delenv(k)
    monkeypatch.setattr(run_stage, "ROOT", tmp_path)
    monkeypatch.setattr(run_stage, "CACHE_ROOT", tmp_path / "olcum_cache")
    seen = {}

    def fake_main(argv):
        seen["argv"] = argv
        out = tmp_path / "reports"
        out.mkdir(exist_ok=True)
        (out / "f3_duman_results.json").write_text(json.dumps(
            {"summary": _summary(), "records": [_r({"anthropic": 10, "anthropic_b": 10})]}), encoding="utf-8")

    import harness.run_f3 as rf
    monkeypatch.setattr(rf, "main", fake_main)
    assert run_stage.main(["0"]) == 0
    assert "GEÇTİ" in capsys.readouterr().out
    assert seen["argv"][seen["argv"].index("--tag") + 1] == "f3_duman"


def test_an_unknown_stage_is_refused():
    assert run_stage.main(["5"]) == 2


def test_stage2_is_the_whole_leak_free_set_on_the_shared_cache(tmp_path):
    argv, cache = run_stage.stage_argv("2", tmp_path)
    _, cache1 = run_stage.stage_argv("1", tmp_path)
    assert cache == cache1 and "--resume-cache" in argv
    assert argv[argv.index("--max-cost") + 1] == "16" and argv[argv.index("--workers") + 1] == "3"
    assert "--pathb" in argv and "--no-l6" in argv and "--sample" not in argv and "--solver-family" not in argv


def test_stage2_counts_false_approvals_by_the_committed_labels():
    labels = {"labels": {"d1": {"cell": "D", "in_scope": True, "deterministic_step": "step_refuted"},
                         "c1": {"cell": "C", "in_scope": True}, "a1": {"cell": "A", "in_scope": True}}}
    recs = [{"labels": {"id": "d1", "cell": "D", "solution_is_correct": False}, "verdict": "CORRECT",
             "flags": ["step_check_timed_out"]},
            {"labels": {"id": "c1", "cell": "C", "solution_is_correct": False}, "verdict": "INCORRECT", "flags": []},
            {"labels": {"id": "a1", "cell": "A", "solution_is_correct": True}, "verdict": "CORRECT", "flags": []},
            {"labels": {"id": "x9", "cell": "A", "solution_is_correct": True}, "verdict": "UNKNOWN", "flags": []}]
    out = "\n".join(run_stage.stage2_check(recs, labels))
    assert "yanlış onay (öğe): 1/2; kapsam içi 1" in out and "d1 (D" in out and "step_refuted" in out
    assert "step_check_timed_out: 1 ['d1']" in out and "step_check_crashed: 0" in out and "x9" in out


def test_stage2_does_not_start_on_a_changed_tree(monkeypatch, capsys):
    for k in [*run_stage.ENV, "MATHVERIFY_LLM_CACHE_DIR"]:
        monkeypatch.setenv(k, "placeholder")
        monkeypatch.delenv(k)
    monkeypatch.setattr(run_stage, "frozen_commit", lambda root=None: ("abc", [" M src/x.py"]))
    import harness.run_f3 as rf
    monkeypatch.setattr(rf, "main", lambda argv: (_ for _ in ()).throw(AssertionError("must not run")))
    assert run_stage.main(["2"]) == 2
    assert "tek commit" in capsys.readouterr().out
