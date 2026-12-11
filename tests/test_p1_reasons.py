"""The P1 run record keeps why an option stayed UNKNOWN (DECISIONS §107): each abstaining layer's reason and flags,
where a crashed layer failed, and the failed sandbox calls. The ÖSYM sample (11 Dec 2026) could not say why 14 keys
stayed UNKNOWN or what the five infrastructure failures were, because the record held only flags."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from harness import p1_metrics  # noqa: E402
from mathverify import verifier  # noqa: E402
from mathverify.certify.base import result, unknown  # noqa: E402
from mathverify.types import VerificationResult  # noqa: E402


def _res(layers):
    return VerificationResult(verdict="UNKNOWN", confidence=0.0, first_bad_step=None, layers=layers,
                              decision_trace="", versions={}, flags=[])


def test_option_record_keeps_abstention_reasons():
    rec = p1_metrics.option_record(_res([
        unknown("certify.wordproblem", "z3_unsupported: cannot translate log: log(x)", flags=["z3_unsupported"]),
        result("certify.algebra", "fail", 0.99, True, {"reason": "missing_root"}, 1.0, primary=True),
    ]), 12.0)
    assert rec["abstained"] == [{"layer": "certify.wordproblem",
                                 "reason": "z3_unsupported: cannot translate log: log(x)",
                                 "flags": ["z3_unsupported"]}]
    assert rec["decided_by"] == ["certify.algebra"]


def test_abstention_reason_is_cut():
    rec = p1_metrics.option_record(_res([unknown("certify.algebra", "x" * 1000)]), 1.0)
    assert len(rec["abstained"][0]["reason"]) == 240


def test_layer_exception_records_where():
    class Boom:
        @staticmethod
        def verify(ir, sol, ctx):
            raise ZeroDivisionError("division by zero")

    verifier.MODULES["__boom__"] = Boom
    try:
        lr = verifier._run_module("__boom__", None, None, None)
    finally:
        del verifier.MODULES["__boom__"]
    assert "layer_exception" in lr.flags
    assert lr.evidence["reason"].startswith("layer_exception: ZeroDivisionError")
    where = lr.evidence["where"]
    assert where and all(w.startswith("mathverify/") or "tests/" in w for w in where) or where == []
    rec = p1_metrics.option_record(_res([lr]), 1.0)
    assert rec["abstained"][0]["layer"] == "__boom__"
    assert "where" in rec["abstained"][0] or lr.evidence["where"] == []


def test_exception_where_keeps_package_frames_only():
    def inner():
        raise ValueError("x")
    try:
        verifier._run_module  # noqa: B018
        inner()
    except ValueError as e:
        got = verifier._exception_where(e)
    assert all(g.startswith("mathverify/") for g in got)   # the test file is outside the package


def test_exception_where_strips_the_machine_path():
    try:
        verifier._exception_where(None)  # type: ignore[arg-type]
    except AttributeError as e:
        frames = verifier._exception_where(e)
    assert all(not f.startswith(("/", "C:")) for f in frames)
