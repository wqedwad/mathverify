"""Confirmation round of the milestone panel (10 Dec 2026, DECISIONS §95 item 14). Each reviewer re-read only the
conditions it had set, on the diff 588c930..1586b79; what it found still open or new is pinned here.

* Math reviewer, doubt (still CORRECT on the branch and on 588c930): '5 büyük olasılık', '5 çok büyük olasılık',
  '5 az çok' are doubts; '5 en fazla', '5 en az', '5 en çok' may state a bound ("at most 5"), so they are not read.
* Math reviewer, coverage the branch lost (CORRECT -> UNKNOWN, the safe direction): the frame of a count, '5 farklı
  durum vardır', '5 durum', is read again, where the IR asks for a count only.
* Math reviewer, prefix: in a task in t, 'T = ∅' was read as the variable t; the variable is matched with its case.
* Architecture reviewer: a dated snapshot id the API may report for an alias ('claude-opus-5-5-20260401') was
  charged at the highest rate and never cached; it is the same model.
* Second confirmation round (math reviewer): low degree words before 'olasılık' and the bare words 'fazla', 'az',
  'çok' after a value (tests at the end of this file).
"""
import pytest

from mathverify.llm.base import LLMResponse, SpendLedger, cacheable, canonical_model, cost_usd, same_model
from mathverify.verifier import verify

X = {"name": "x", "domain": "real"}


def _ir(kind, params, shape="scalar", options=None, var=X):
    d = {"task": {"kind": kind, "params": params}, "vars": [var], "givens": [], "answer_shape": shape}
    if options is not None:
        d["options"] = options
    return d


def _sol(payload, kind="value", option=None):
    ca = {"kind": kind, "payload": payload}
    if option is not None:
        ca["option"] = option
    return {"claimed_answer": ca, "steps": []}


SUM = _ir("evaluate", {"expr": "2 + 3"})
WRONG = _ir("evaluate", {"expr": "2 + 4"})


@pytest.mark.parametrize("p", ["5 büyük olasılık", "5 çok büyük olasılık", "5 yüksek olasılık", "5 büyük olasılıktır",
                               "5 az çok", "5, az çok"])
def test_doubt_phrases_left_by_the_first_round(p):
    assert verify(SUM, _sol(p)).verdict == "UNKNOWN", p


@pytest.mark.parametrize("p", ["5 en fazla", "5 en az", "5 en çok", "5 (en fazla)"])
def test_a_bound_after_the_value_is_not_read(p):
    assert verify(SUM, _sol(p)).verdict == "UNKNOWN", p
    assert verify(WRONG, _sol(p)).verdict == "UNKNOWN", p


@pytest.mark.parametrize("p", ["5 olasılık", "5 en büyük değerdir", "5 alabileceği en büyük değerdir", "5 cevaptır"])
def test_control_neutral_and_range_words_are_still_read(p):
    assert verify(SUM, _sol(p)).verdict == "CORRECT", p
    assert verify(WRONG, _sol(p)).verdict == "INCORRECT", p


COUNT = _ir("count_roots", {"expr": "x**3 - x", "var": "x"}, shape="count")


@pytest.mark.parametrize("p", ["3 farklı durum vardır", "3 durum vardır", "3 farklı durum", "3 durum", "3 durumdur"])
def test_the_count_frame_is_read_in_a_count_task(p):
    assert verify(COUNT, _sol(p)).verdict == "CORRECT", p
    assert verify(COUNT, _sol(p.replace("3", "2", 1))).verdict == "INCORRECT", p


@pytest.mark.parametrize("p", ["5 durum", "5 farklı durum vardır", "5 durumunda", "3 muhtemel durum", "3 olası durum"])
def test_the_count_frame_is_unread_elsewhere_and_doubt_stays_doubt(p):
    q = COUNT if p.startswith("3") else SUM
    assert verify(q, _sol(p)).verdict == "UNKNOWN", p


T = {"name": "t", "domain": "real"}


def test_a_capital_letter_is_not_the_lower_case_variable():
    q = _ir("solve_equation", {"var": "t", "equation": "t**2 + 4 = 0"}, shape="set", var=T,
            options={"A": "{-2, 2}", "B": "{2}", "C": "{-2}", "D": "{0}", "E": "T = ∅"})
    assert verify(q, _sol(None, "set", option="E")).verdict != "CORRECT"


def test_control_the_variable_as_written_still_names_the_solution_set():
    q = _ir("solve_equation", {"var": "t", "equation": "t**2 + 4 = 0"}, shape="set", var=T,
            options={"A": "{-2, 2}", "B": "{2}", "C": "{-2}", "D": "{0}", "E": "t = ∅"})
    assert verify(q, _sol(None, "set", option="E")).verdict == "CORRECT"


def _resp(model, cost=1.0):
    return LLMResponse(text="x", parsed=None, provider="anthropic", model=model, cost_usd=cost, cached=False,
                       stop_reason="end_turn")


def test_a_dated_snapshot_id_is_the_same_model():
    dated = "claude-opus-5-5-20260401"
    assert canonical_model(dated) == "claude-opus-5-5"
    assert same_model(dated, "claude-opus-5-5")
    assert cacheable(_resp(dated), "claude-opus-5-5")
    assert cost_usd(dated, 1_000_000, 1_000_000) == cost_usd("claude-opus-5-5", 1_000_000, 1_000_000)
    led = SpendLedger()
    led.add(_resp(dated), "claude-opus-5-5")
    assert led.served_mismatches() == 0


@pytest.mark.parametrize("served", ["claude-opus-5", "claude-opus-5-5-2026", "claude-opus-5-5x-20260401",
                                    "claude-unknown-9-20260401"])
def test_control_another_model_is_still_another_model(served):
    assert not same_model(served, "claude-opus-5-5")
    assert not cacheable(_resp(served), "claude-opus-5-5")


# --- Second confirmation round (math reviewer, item 2 still partly open) ---
# The degree words that still let a doubt or a bound through: low degrees before 'olasılık' and the bare words
# 'fazla', 'az', 'çok' after a value. The count frame added in the first round must not carry them either.

@pytest.mark.parametrize("p", ["5 küçük olasılık", "5 az olasılık", "5 çok az olasılık", "5 çok olasılık",
                               "5 ufak bir olasılık", "5 hafif olasılık", "5 fazla", "5 az", "5 çok", "5 çok az",
                               "5 fazla değer"])
def test_sister_doubts_and_bare_bounds_are_not_read(p):
    assert verify(SUM, _sol(p)).verdict == "UNKNOWN", p
    assert verify(WRONG, _sol(p)).verdict == "UNKNOWN", p


@pytest.mark.parametrize("p", ["3 durum fazla", "3 durum az", "3 durum çok", "3 durum küçük olasılık"])
def test_the_count_frame_does_not_carry_a_bound_or_a_doubt(p):
    assert verify(COUNT, _sol(p)).verdict == "UNKNOWN", p


# --- Full suite after the confirmation rounds: continuity is relative to the task variable ---
# The one allow list (`continuity.py`) read every symbol of an exponent as variable, so log(x**n) with a declared
# parameter n lost its derivative certificate (test_d4_d4e_gorev, test_d4_d4e_tur5). A jump in the variable itself
# (0**(x**2) at 0) is still refused.

def test_continuity_is_read_in_the_variable_and_a_variable_exponent_still_abstains():
    import sympy as sp
    from mathverify.continuity import continuous_where_real
    x, n = sp.symbols("x n")
    assert continuous_where_real(x ** n, var=x) is True
    assert continuous_where_real(x ** n) is False                   # no variable named: the safe reading
    assert continuous_where_real(sp.Integer(0) ** (x ** 2), var=x) is False
    assert continuous_where_real(x ** x, var=x) is False
    assert continuous_where_real(2 ** x, var=x) is True
