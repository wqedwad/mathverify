"""A comma list of relations is their conjunction (tyt-kap-020, stage 2; DECISIONS §98.8)."""
import copy
from pathlib import Path

import sympy as sp

from harness.loader import load_items, split_for_verifier
from mathverify.normalize.parse import _SAFE_NAMES, parse_relation
from mathverify.verifier import verify

ROOT = Path(__file__).resolve().parent.parent
ITEMS = {it["id"]: it for it in load_items(ROOT / "evalset" / "items")}


def _with_given(item_id, given):
    ir, sol, _ = split_for_verifier(ITEMS[item_id])
    ir = copy.deepcopy(ir)
    ir["givens"].append(given)
    return ir, sol


def test_the_comma_given_no_longer_crashes_the_wrong_step_is_refuted():
    ir, sol = _with_given("tyt-kap-020", "x >= 0, y >= 0")
    r = verify(ir, sol, run_steps=True)
    assert r.verdict == "INCORRECT" and "step_refuted" in r.flags, r.flags


def test_the_correct_sibling_stays_correct():
    ir, sol = _with_given("tyt-kap-019", "x >= 0, y >= 0")
    assert verify(ir, sol, run_steps=True).verdict == "CORRECT"


def _ns():
    x, y = sp.symbols("x y", real=True)
    return dict(_SAFE_NAMES, x=x, y=y)


def test_a_list_of_relations_is_their_conjunction():
    x, y = _ns()["x"], _ns()["y"]
    got = parse_relation("x >= 0, y >= 0", _ns())
    assert isinstance(got, sp.And) and len(got.args) == 2
    assert got.subs({x: 1, y: 2}) == sp.true and got.subs({x: 1, y: -2}) == sp.false


def test_commas_inside_calls_and_non_relation_lists_are_not_split():
    assert not isinstance(parse_relation("Mod(x, 2) = 0", _ns()), sp.And)
    for s in ("x, y > 0", "x = 1, 2"):
        try:
            got = parse_relation(s, _ns())
        except Exception:  # noqa: BLE001 - unread is the expected outcome
            continue
        assert not isinstance(got, sp.And), (s, got)
