"""A step whose check did not finish is said on the result (DECISIONS §97): a crash abstains, a timeout is noted.

Measured before the fix: when the sandbox could not start its worker, every step of the D item ayt-ana-017 (right
answer, wrong step) was left unknown and the item was CORRECT with no flag at all."""
from pathlib import Path

import pytest

from harness.loader import load_items, split_for_verifier
from mathverify.sandbox.pool import CasResult
from mathverify.steps import deterministic as det
from mathverify.verifier import verify

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def d_item():
    its = {it["id"]: it for it in load_items(ROOT / "evalset" / "items")}
    ir, sol, labels = split_for_verifier(its["ayt-ana-017"])
    assert labels["cell"] == "D"
    return ir, sol


def test_reasons_are_classified():
    f = det._check_not_run
    gone = CasResult(False, None, "worker did not become ready", False, 0.0, "f", ["cas_error", "sandbox_unavailable"])
    died = CasResult(False, None, "worker died during f", False, 0.0, "f", ["cas_error", "cas_worker_died"])
    timed = CasResult(False, None, "f exceeded 5s", True, 0.0, "f", ["cas_timeout"])
    raised = CasResult(False, None, "NotImplementedError: x", False, 0.0, "f", ["cas_error"])
    assert f("unknown", {"reason": "checker_exception: RuntimeError: x"}) == det.STEP_CHECK_CRASHED
    assert f("unknown", {"reason": "step_time_budget_exceeded"}) == det.STEP_CHECK_TIMED_OUT
    assert f("unknown", {"reason": "solution_time_budget_exceeded"}) == det.STEP_CHECK_TIMED_OUT
    assert f("unknown", {"reason": "doit_failed: x"}, [gone]) == det.STEP_CHECK_CRASHED
    assert f("unknown", {}, [timed, gone]) == det.STEP_CHECK_CRASHED
    assert f("unknown", {}, [died]) == det.STEP_CHECK_TIMED_OUT and f("unknown", {}, [timed]) == det.STEP_CHECK_TIMED_OUT
    # a call that ran and raised is SymPy's answer; a decided step is decided
    assert f("unknown", {"reason": "doit_failed: x"}, [raised]) is None
    assert f("refuted", {}, [gone]) is None and f("verified", {}, [gone]) is None
    assert f("unknown", {"reason": "sample_agreement_is_no_proof_here"}) is None
    assert f("unknown", None) is None


def test_the_pool_tells_a_call_that_did_not_run(monkeypatch):
    from mathverify.sandbox import pool

    def not_ready(self, *a, **k):
        raise pool.SandboxError("worker did not become ready")
    monkeypatch.setattr(pool.Sandbox, "call", not_ready)
    with pool.failures() as seen:
        r = pool.Sandbox(mode="process").run("math:sqrt", 4.0)
    assert not r.ok and "sandbox_unavailable" in r.flags and seen == [r]
    r2 = pool.Sandbox(mode="process").run("math:sqrt", 4.0)  # outside the block nothing is collected
    assert seen == [r] and "sandbox_unavailable" in r2.flags


def test_the_wrong_step_is_refuted_when_the_checks_run(d_item):
    r = verify(*d_item, run_steps=True)
    assert r.verdict == "INCORRECT" and "step_refuted" in r.flags


def _failing_sandbox(timed_out):
    from mathverify.sandbox import pool

    def run(fn_path, *a, timeout=5.0, **k):
        flags = ["cas_timeout"] if timed_out else ["cas_error", "sandbox_unavailable"]
        msg = "timeout" if timed_out else "worker did not become ready"
        return pool._noted(CasResult(False, None, msg, timed_out, 0.0, fn_path, flags))
    return run


def test_a_crashed_comparison_is_never_correct(monkeypatch, d_item):
    monkeypatch.setattr(det, "sb_run", _failing_sandbox(False))
    r = verify(*d_item, run_steps=True)
    assert r.verdict == "UNKNOWN" and det.STEP_CHECK_CRASHED in r.flags


def test_a_checker_exception_is_never_correct(monkeypatch, d_item):
    def boom(*a, **k):
        raise RuntimeError("could not start a new process")
    monkeypatch.setattr(det, "_compute_status", boom)
    r = verify(*d_item, run_steps=True)
    assert r.verdict == "UNKNOWN" and det.STEP_CHECK_CRASHED in r.flags


def test_a_timed_out_comparison_is_said_and_the_certificate_stands(monkeypatch, d_item):
    monkeypatch.setattr(det, "sb_run", _failing_sandbox(True))
    r = verify(*d_item, run_steps=True)
    assert det.STEP_CHECK_TIMED_OUT in r.flags
    assert r.verdict == "CORRECT"  # the answer is right; the wrong step was not checked, and the result says so
