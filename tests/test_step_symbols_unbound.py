"""A step symbol no step ties to the IR's variables forbids CORRECT (DECISIONS §98)."""
import copy
import json
from pathlib import Path

from harness.loader import load_items, split_for_verifier
from harness.recheck_extracted import recheck, summary
from mathverify.verifier import verify

ROOT = Path(__file__).resolve().parent.parent
ITEMS = {it["id"]: it for it in load_items(ROOT / "evalset" / "items")}


def _renamed(ir: dict) -> dict:
    """tyt-say-016's IR as an extractor may write it: the smallest number is `x`, not `n`."""
    ir = copy.deepcopy(ir)
    ir["vars"] = [{"name": "x", "domain": "nonneg_integer"}]
    ir["givens"] = ["Mod(x, 2) = 0", "x + (x + 2) + (x + 4) = 78"]
    ir["task"] = {"kind": "evaluate", "params": {"expr": "x + 4"}}
    ir["unknown_of_interest"] = "x + 4"
    return ir


def _steps(r):
    return next(l for l in r.layers if l.layer == "steps.refute")


def test_hand_ir_still_refutes_the_wrong_step():
    ir, sol, _ = split_for_verifier(ITEMS["tyt-say-016"])
    r = verify(ir, sol)
    assert r.verdict == "INCORRECT" and "step_refuted" in r.flags
    assert "step_symbols_unbound" not in r.flags


def test_other_vocabulary_is_never_correct():
    ir, sol, _ = split_for_verifier(ITEMS["tyt-say-016"])
    r = verify(_renamed(ir), sol)
    assert r.verdict == "UNKNOWN"
    assert "step_symbols_unbound" in r.flags
    assert _steps(r).evidence["unbound_symbols"] == ["n"]


def test_symbol_tied_to_the_ir_keeps_principle_5():
    # tyt-esf-010: "-3*c = 6" is read with the later definition "c = -2", and "k = c - 3" ties c (DECISIONS §99)
    ir, sol, _ = split_for_verifier(ITEMS["tyt-esf-010"])
    r = verify(ir, sol)
    assert "step_symbols_unbound" not in r.flags
    assert r.verdict == "CORRECT"


def test_unbound_reaches_the_fused_verdict_of_a_b_item():
    ir, sol, _ = split_for_verifier(ITEMS["tyt-den-007"])
    r = verify(ir, sol)
    assert "step_symbols_unbound" in r.flags and r.verdict == "UNKNOWN"


def test_recheck_reports_an_approval_the_flag_now_blocks():
    it = ITEMS["tyt-say-016"]
    hand_ir, _, _ = split_for_verifier(it)
    ok_ir, _, _ = split_for_verifier(ITEMS["tyt-say-004"])
    records = [
        {"labels": {"id": "tyt-say-016"}, "verdict": "CORRECT", "flags": ["l4_agree"], "extracted_ir": _renamed(hand_ir),
         "layers": [{"layer": "steps.refute", "verdict": "unknown", "reason": "no_step_refuted", "flags": []}]},
        {"labels": {"id": "tyt-say-004"}, "verdict": "CORRECT", "flags": [], "extracted_ir": ok_ir,
         "layers": [{"layer": "steps.refute", "verdict": "unknown", "reason": "no_step_refuted", "flags": []}]},
        {"labels": {"id": "tyt-say-001"}, "verdict": "UNKNOWN", "flags": []},          # no extracted IR: not rechecked
    ]
    rows = recheck(records, ITEMS, repeat=2)
    by = {r["id"]: r for r in rows}
    assert set(by) == {"tyt-say-016", "tyt-say-004"}
    assert by["tyt-say-016"]["approved_now_blocked"] is True
    assert by["tyt-say-016"]["ir_vars"] == ["x"] and by["tyt-say-016"]["hand_vars"] == ["n"]
    assert by["tyt-say-004"]["approved_now_blocked"] is False
    text = "\n".join(summary(rows))
    assert "onaylanmış, şimdi CORRECT'i yasaklayan bayrak: 1" in text
    json.dumps(rows)                                                     # the report is plain JSON


def test_recheck_repeats_a_crashed_record():
    hand_ir, _, _ = split_for_verifier(ITEMS["tyt-say-004"])
    rec = {"labels": {"id": "tyt-say-004"}, "verdict": "UNKNOWN", "flags": ["step_check_crashed"], "extracted_ir": hand_ir}
    calls = []

    def fake(ir, sol):
        calls.append(1)
        return verify(ir, sol)
    rows = recheck([rec], ITEMS, repeat=3, verify=fake)
    assert len(calls) == 3 and len(rows[0]["repeats"]) == 3


def test_a_recheck_that_raises_is_reported_not_crashed_on():
    """11 Dec, owner's machine: one repeat raised and `summary` died on its missing steps_verdict."""
    hand_ir, _, _ = split_for_verifier(ITEMS["tyt-say-004"])
    rec = {"labels": {"id": "tyt-say-004"}, "verdict": "UNKNOWN", "flags": ["step_check_crashed"], "extracted_ir": hand_ir,
           "layers": [{"layer": "steps.refute", "verdict": "unknown", "reason": "step_check_crashed", "flags": []}]}

    def boom(ir, sol):
        raise RuntimeError("worker died")
    rows = recheck([rec], ITEMS, repeat=2, verify=boom)
    text = "\n".join(summary(rows))
    assert "yeniden denetimi hata veren: 1" in text and "RuntimeError: worker died" in text
    assert "adım katmanı kararı değişen: 0" in text
