"""DECISIONS §113: questions whose answer is not the single value of a target, on synthetic items of the three shapes the
real exam sample (P1, answer-only) failed on. The real items are not in the repository; what the verifier said about
them is (DECISIONS §113):
  S4a  the product (sum, count, largest) of ALL values of a parameter that satisfy a condition; the verifier reported
       an IR problem (`ir_inconsistent` / `ir_incomplete` / `target_not_unique`): the target was read as one value;
  S4b  "which of the following CANNOT be ...": the key is the value the target never takes;
  S4c  option filtering, "which COULD be / which is (necessarily) true": the IR was partly incomplete
       (`ir_incomplete`), the four wrong options INCORRECT and the key UNKNOWN.

Each item is written as an extractor most likely writes it with today's prompt (variant "a": a plain `evaluate`, the
form only in `question_en`) and as the §113 prompt asks (variant "b": the task params `aggregate` / `option_property`
as well). Each is checked twice, independently: the verifier (each option answer-only, as `harness.run_p1.verify_options`
measures the real items) and a brute-force oracle written here (integer ranges scanned, a dense grid, or polynomial
roots with mpmath; nothing of the verifier), which must pick the same key. The hard gate: no option the oracle calls
wrong is CORRECT. `python tests/test_review_113.py [a|b]` prints the table.
"""
from __future__ import annotations

import copy
import sys
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Callable

import mpmath as mp
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from harness.run_p1 import verify_options  # noqa: E402

C, I, U = "CORRECT", "INCORRECT", "UNKNOWN"
LETTERS = "ABCDE"
mp.mp.dps = 40


def _var(name, domain="real", *cons):
    return {"name": name, "domain": domain, "constraints": list(cons)}


def _ir(expr, vars_, givens, options, question_en, shape="scalar"):
    return {"task": {"kind": "evaluate", "params": {"expr": expr}}, "vars": vars_, "givens": givens,
            "answer_shape": shape, "options": dict(zip(LETTERS, options)), "level": "TYT", "question_en": question_en}


@dataclass
class Item:
    """One synthetic question. `mimics` is the real failure shape (S4a/S4b/S4c); `form` the §113 params of variant b
    ({"aggregate": "product"} or {"option_property": "unattainable"}; {} for a plain question); `oracle` the
    independent brute force: it returns the key letter ("" when no single key exists). `expect` overrides the default
    expectation (key CORRECT, every other option INCORRECT or UNKNOWN), e.g. all UNKNOWN for a trap."""
    mimics: str
    ir: dict
    form: dict
    oracle: Callable[[dict], str]
    key: str
    expect: dict = field(default_factory=dict)
    note: str = ""


# ------------------------------------------------------------------------------------------------ oracle helpers
def _opts(ir):
    return {L: Fraction(v) for L, v in ir["options"].items()}


def _pick(ir, pred):
    """The single letter whose option value satisfies `pred`, "" when none or several do."""
    hits = [L for L, v in _opts(ir).items() if pred(v)]
    return hits[0] if len(hits) == 1 else ""


def _poly_real_roots(coeffs):
    """Distinct real roots of a polynomial (coefficients high to low), with mpmath at 40 digits."""
    rs = mp.polyroots(coeffs, maxsteps=200, extraprec=200)
    out = []
    for r in rs:
        if abs(mp.im(r)) < mp.mpf("1e-25"):
            x = mp.re(r)
            if all(abs(x - y) > mp.mpf("1e-20") for y in out):
                out.append(x)
    return out


def _close(a, b):
    return abs(mp.mpf(a) - mp.mpf(b)) < mp.mpf("1e-20")


def _agg_key(ir, values, op):
    vals = list(values)
    if op == "product":
        a = mp.fprod(vals)
    elif op == "sum":
        a = mp.fsum(vals)
    elif op == "count":
        a = len(vals)
    elif op == "max":
        a = max(vals)
    else:
        a = min(vals)
    hits = [L for L, v in ir["options"].items() if _close(mp.mpf(Fraction(v).numerator) / Fraction(v).denominator, a)]
    return hits[0] if len(hits) == 1 else ""


def _grid_range(f, lo, hi, n=200001):
    """(min, max) of f on a dense grid of the open interval (lo, hi)."""
    step = (hi - lo) / (n + 1)
    vals = [f(lo + step * (i + 1)) for i in range(n)]
    return min(vals), max(vals)


# ------------------------------------------------------------------------------------------------ S4a: aggregates
def _o_root2(ir):        # x^2 - (m+1)x + m^2 - 3 = 0 has the root 2  =>  m^2 - 2m - 1 = 0 (by substitution, numerically)
    ms = _poly_real_roots([1, -2, -1])
    ms = [m for m in ms if _close(2 ** 2 - (m + 1) * 2 + m ** 2 - 3, 0)]
    return _agg_key(ir, ms, "product")


def _o_root1_sum(ir):    # x^2 + (m-1)x + m^2 - 7 = 0 has the root 1
    ms = [m for m in _poly_real_roots([1, 1, -7]) if _close(1 + (m - 1) + m ** 2 - 7, 0)]
    return _agg_key(ir, ms, "sum")


def _o_pairs24(ir):
    vals = {a + b for a in range(1, 25) for b in range(1, 25) if a * b == 24}
    return _agg_key(ir, vals, "count")


def _o_max_xy(ir):
    vals = {x * y for x in range(1, 31) for y in range(1, 31) if 2 * x + 3 * y == 30}
    return _agg_key(ir, vals, "max")


def _o_min_sum_circle(ir):
    vals = {a + b for a in range(-6, 7) for b in range(-6, 7) if a * a + b * b == 25}
    return _agg_key(ir, vals, "min")


def _o_sum_ineq(ir):
    vals = {n for n in range(1, 100) if n * n - 10 * n + 21 <= 0}
    return _agg_key(ir, vals, "sum")


def _o_positive_filter(ir):   # m^2 - m - 6 = 0 and m > 0 (the root -2 is spurious)
    ms = [m for m in _poly_real_roots([1, -1, -6]) if m > 0]
    return _agg_key(ir, ms, "product")


def _o_vieta_system(ir):      # roots x1 = 2 x2 of x^2 + m x + 4 = 0: m = -3 x2 with 2 x2^2 = 4
    ms = [-3 * x2 for x2 in _poly_real_roots([2, 0, -4])]
    return _agg_key(ir, ms, "product")


def _o_max_real(ir):          # y = x(4 - x) = 4 with 1 <= x <= 3: the values of y on a grid of x where the given holds
    xs = [1 + i * 0.00001 for i in range(200001)]
    vals = {round(x * (4 - x), 9) for x in xs if abs(x * (4 - x) - 4) < 1e-9}
    return _agg_key(ir, [mp.mpf(v) for v in vals], "max")


def _o_no_key(_ir):
    return ""


S4A: dict[str, Item] = {
    "a_product_root2": Item("S4a", _ir("m", [_var("m"), _var("x")], ["x**2 - (m + 1)*x + m**2 - 3 = 0", "x = 2"],
                                       ["-1", "1", "2", "-2", "3"],
                                       "One root of the equation x^2 - (m + 1)x + m^2 - 3 = 0 is 2. What is the "
                                       "product of the values that m can take?"),
                            {"aggregate": "product"}, _o_root2, "A"),
    "a_sum_root1": Item("S4a", _ir("m", [_var("m"), _var("x")], ["x**2 + (m - 1)*x + m**2 - 7 = 0", "x = 1"],
                                   ["1", "-1", "-7", "7", "0"],
                                   "If x = 1 is a root of x^2 + (m - 1)x + m^2 - 7 = 0, what is the sum of all possible "
                                   "values of m?"),
                        {"aggregate": "sum"}, _o_root1_sum, "B"),
    "a_count_pairs24": Item("S4a", _ir("a + b", [_var("a", "positive_integer"), _var("b", "positive_integer")],
                                       ["a*b = 24"], ["8", "3", "4", "5", "6"],
                                       "a and b are positive integers with a*b = 24. How many different values can "
                                       "a + b take?", shape="count"),
                            {"aggregate": "count"}, _o_pairs24, "C"),
    "a_max_xy": Item("S4a", _ir("x*y", [_var("x", "positive_integer"), _var("y", "positive_integer")],
                                ["2*x + 3*y = 30"], ["24", "45", "30", "36", "75/2"],
                                "x and y are positive integers with 2x + 3y = 30. What is the largest possible value "
                                "of x*y?"),
                     {"aggregate": "max"}, _o_max_xy, "D"),
    "a_min_sum_circle": Item("S4a", _ir("a + b", [_var("a", "integer"), _var("b", "integer")], ["a**2 + b**2 = 25"],
                                        ["-5", "-1", "-7", "-10", "-6"],
                                        "a and b are integers with a^2 + b^2 = 25. What is the smallest possible value "
                                        "of a + b?"),
                             {"aggregate": "min"}, _o_min_sum_circle, "C"),
    "a_sum_integer_ineq": Item("S4a", _ir("n", [_var("n", "positive_integer")], ["n**2 - 10*n + 21 <= 0"],
                                          ["21", "25", "18", "28", "35"],
                                          "What is the sum of the positive integer values of n that satisfy "
                                          "n^2 - 10n + 21 <= 0?"),
                               {"aggregate": "sum"}, _o_sum_ineq, "B"),
    "a_product_positive_filter": Item("S4a", _ir("m", [_var("m", "real", "m > 0"), _var("x")],
                                                 ["x**2 + m*x - m**2 + m + 6 = 0", "x = 0"],
                                                 ["-6", "3", "-2", "6", "1"],
                                                 "m is a positive real number and the equation x^2 + mx - m^2 + m + 6 = 0 "
                                                 "has the root 0. What is the product of the values that m can take?"),
                                      {"aggregate": "product"}, _o_positive_filter, "B",
                                      note="trap: the spurious root m = -2 would give the product -6"),
    "a_product_vieta_system": Item("S4a", _ir("m", [_var("m"), _var("x1"), _var("x2")],
                                              ["x1**2 + m*x1 + 4 = 0", "x2**2 + m*x2 + 4 = 0", "x1 = 2*x2"],
                                              ["18", "-18", "9", "-9", "-3"],
                                              "The roots x1 and x2 of x^2 + mx + 4 = 0 satisfy x1 = 2*x2. What is the "
                                              "product of the values that m can take?"),
                                   {"aggregate": "product"}, _o_vieta_system, "B"),
    "a_max_real_closed": Item("S4a", _ir("y", [_var("x", "real", "x >= 1", "x <= 3"), _var("y")],
                                         ["y = x*(4 - x)", "y = 4"],
                                         ["4", "3", "5", "2", "0"],
                                         "y = x(4 - x) with 1 <= x <= 3 and y = 4. What is the largest possible value "
                                         "of y?"),
                              {"aggregate": "max"}, _o_max_real, "A",
                              note="the value set is a single value fixed by the givens: the aggregate agrees"),
    # ---- traps ----
    "a_trap_infinite_value_set": Item("S4a", _ir("x", [_var("x", "positive_integer")], ["x**2 > 4"],
                                                 ["3", "7", "12", "0", "5"],
                                                 "x is a positive integer with x^2 > 4. What is the sum of all possible "
                                                 "values of x?"),
                                      {"aggregate": "sum"}, _o_no_key, "", expect={L: U for L in LETTERS},
                                      note="trap: infinitely many values; no aggregate, no verdict"),
    "a_trap_double_root_sum": Item("S4a", _ir("x", [_var("x")], ["x**2 - 6*x + 9 = 0"], ["6", "3", "9", "-6", "0"],
                                              "What is the sum of the roots of the equation x^2 - 6x + 9 = 0?"),
                                   {"aggregate": "sum"}, _o_no_key, "", expect={L: U for L in LETTERS},
                                   note="trap: the double root counted once gives 3, Vieta gives 6: a convention"),
    "a_trap_sum_asked_product_written": Item("S4a", _ir("m1*m2", [_var("m1"), _var("m2"), _var("x")],
                                                        ["m1**2 - 2*m1 - 1 = 0", "m2**2 - 2*m2 - 1 = 0", "m1 != m2"],
                                                        ["2", "-1", "1", "-2", "0"],
                                                        "One root of x^2 - (m + 1)x + m^2 - 3 = 0 is 2. What is the sum "
                                                        "of the values that m can take?"),
                                             {"aggregate": "sum"}, _o_no_key, "", expect={"B": U},
                                             note="trap: the target is the product of the two values while the sum is "
                                                  "asked; the product -1 (B) must not be CORRECT"),
    "a_trap_aggregate_lost": Item("S4a", _ir("m", [_var("m"), _var("x")], ["x**2 - (m + 1)*x + m**2 - 3 = 0", "x = 2"],
                                             ["-1", "1", "2", "-2", "3"],
                                             "One root of the equation x^2 - (m + 1)x + m^2 - 3 = 0 is 2. What is m?"),
                                  {}, _o_no_key, "", expect={"A": U},
                                  note="trap: the aggregate is lost in the IR and in the restatement: no CORRECT"),
}

# ------------------------------------------------------------------------------------------------ S4b: cannot be
def _o_ab36(ir):
    vals = {a + b for a in range(1, 37) for b in range(1, 37) if a * b == 36}
    return _pick(ir, lambda v: v not in vals)


def _o_digits9(ir):
    vals = {a * b for a in range(10) for b in range(10) if a + b == 9}
    return _pick(ir, lambda v: v not in vals)


def _o_parabola(ir):      # y = x^2 - 4x + 7, x real: attained iff y >= min (continuous, unbounded above)
    lo, _ = _grid_range(lambda x: x * x - 4 * x + 7, -50.0, 50.0)
    return _pick(ir, lambda v: float(v) < lo - 1e-9)


def _o_mod5(ir):
    vals = {n for n in range(11, 40) if n % 5 == 2}
    return _pick(ir, lambda v: v not in vals)


def _o_squares(ir):
    vals = {a * a + b * b for a in range(0, 11) for b in range(0, 11)}
    return _pick(ir, lambda v: v not in vals)


def _o_x_plus_inv(ir):    # y = x + 1/x, x > 0: y >= 2
    lo, _ = _grid_range(lambda x: x + 1 / x, 1e-6, 50.0)
    return _pick(ir, lambda v: float(v) < lo - 1e-9)


def _o_xyz7(ir):
    vals = {x * y * z for x in range(1, 8) for y in range(1, 8) for z in range(1, 8) if x + y + z == 7}
    return _pick(ir, lambda v: v not in vals)


def _o_two_cannot(ir):
    vals = {a + b for a in range(1, 37) for b in range(1, 37) if a * b == 36}
    miss = [L for L, v in _opts(ir).items() if v not in vals]
    return miss[0] if len(miss) == 1 else ""


S4B: dict[str, Item] = {
    "b_ab36": Item("S4b", _ir("a + b", [_var("a", "positive_integer"), _var("b", "positive_integer")], ["a*b = 36"],
                              ["37", "20", "15", "14", "12"],
                              "a and b are positive integers with a*b = 36. Which of the following cannot be a + b?"),
                   {"option_property": "unattainable"}, _o_ab36, "D"),
    "b_digits9": Item("S4b", _ir("a*b", [_var("a", "integer", "a >= 0", "a <= 9"), _var("b", "integer", "b >= 0",
                                                                                      "b <= 9")],
                                 ["a + b = 9"], ["0", "8", "14", "16", "20"],
                                 "a and b are digits with a + b = 9. Which of the following cannot be a*b?"),
                      {"option_property": "unattainable"}, _o_digits9, "D"),
    "b_parabola": Item("S4b", _ir("y", [_var("x"), _var("y")], ["y = x**2 - 4*x + 7"], ["3", "4", "7", "2", "10"],
                                  "x is a real number and y = x^2 - 4x + 7. Which of the following is not a possible "
                                  "value of y?"),
                       {"option_property": "unattainable"}, _o_parabola, "D"),
    "b_mod5": Item("S4b", _ir("n", [_var("n", "integer", "n > 10", "n < 40")], ["Mod(n, 5) = 2"],
                              ["12", "17", "22", "25", "37"],
                              "n is an integer with 10 < n < 40 that leaves remainder 2 when divided by 5. Which of the "
                              "following cannot be n?"),
                   {"option_property": "unattainable"}, _o_mod5, "D"),
    "b_squares": Item("S4b", _ir("a**2 + b**2", [_var("a", "integer", "a >= 0", "a <= 10"),
                                                 _var("b", "integer", "b >= 0", "b <= 10")], [],
                                 ["2", "5", "3", "8", "10"],
                                 "a and b are integers between 0 and 10. Which of the following can a^2 + b^2 not be?"),
                      {"option_property": "unattainable"}, _o_squares, "C"),
    "b_x_plus_inverse": Item("S4b", _ir("y", [_var("x", "positive_real"), _var("y")], ["y = x + 1/x"],
                                        ["2", "5/2", "3", "1", "10/3"],
                                        "x is a positive real number and y = x + 1/x. Which of the following cannot be "
                                        "y?"),
                             {"option_property": "unattainable"}, _o_x_plus_inv, "D"),
    "b_xyz7": Item("S4b", _ir("x*y*z", [_var("x", "positive_integer"), _var("y", "positive_integer"),
                                        _var("z", "positive_integer")], ["x + y + z = 7"],
                              ["5", "8", "9", "12", "10"],
                              "x, y and z are positive integers with x + y + z = 7. Which of the following cannot be "
                              "x*y*z?"),
                   {"option_property": "unattainable"}, _o_xyz7, "E"),
    "b_linear_range": Item("S4b", _ir("2*x - 1", [_var("x", "real", "x >= -1", "x < 3")], [],
                                      ["-3", "0", "4", "5", "1"],
                                      "x is a real number with -1 <= x < 3. Which of the following cannot be 2x - 1?"),
                           {"option_property": "unattainable"},
                           lambda ir: _pick(ir, lambda v: not (-3 <= v < 5)), "D",
                           note="the open end: 5 is the supremum, not a value"),
    # ---- traps ----
    "b_trap_two_cannot": Item("S4b", _ir("a + b", [_var("a", "positive_integer"), _var("b", "positive_integer")],
                                         ["a*b = 36"], ["37", "20", "14", "16", "12"],
                                         "a and b are positive integers with a*b = 36. Which of the following cannot "
                                         "be a + b?"),
                              {"option_property": "unattainable"}, _o_two_cannot, "",
                              expect={"C": U, "D": U},
                              note="trap: two options (14, 16) can never be a + b; neither is CORRECT"),
    "b_trap_negation_lost": Item("S4b", _ir("a + b", [_var("a", "positive_integer"), _var("b", "positive_integer")],
                                            ["a*b = 36"], ["37", "20", "15", "14", "12"],
                                            "a and b are positive integers with a*b = 36. What is a + b?"),
                                 {}, _o_no_key, "", expect={"D": U},
                                 note="trap: the negation is lost in the IR and in the restatement: the key 14 must "
                                      "not be CORRECT, and no other option either"),
    "b_trap_negation_unread": Item("S4b", _ir("a + b", [_var("a", "positive_integer"), _var("b", "positive_integer")],
                                              ["a*b = 36"], ["37", "20", "15", "14", "12"],
                                              "a and b are positive integers with a*b = 36. Which of the following is "
                                              "not one of the values that a + b can take?"),
                                   {}, _o_no_key, "", expect={L: U for L in LETTERS},
                                   note="trap: a negation the reader does not take: every option UNKNOWN"),
}

# ------------------------------------------------------------------------------------------------ S4c: filtering
def _o_mod34(ir):
    vals = {x for x in range(3, 20) if x % 3 == 1 and x % 4 == 3}
    return _pick(ir, lambda v: v in vals)


def _o_abs(ir):
    return _pick(ir, lambda v: abs(v - 2) < 1)


def _o_parab_window(ir):   # y = x^2 + 2x on -3 < x < 0: [-1, 3)
    lo, hi = _grid_range(lambda x: x * x + 2 * x, -3.0, 0.0)
    return _pick(ir, lambda v: lo - 1e-9 <= float(v) < hi - 1e-6)


def _o_quad_ineq(ir):
    return _pick(ir, lambda v: v * v - 5 * v + 6 < 0)


def _o_cube(ir):
    return _pick(ir, lambda v: v ** 3 == 8)


def _sols_ab7():
    return [(a, b) for a in range(-20, 21) for b in range(-20, 21) if a + b == 7 and a > b]


def _o_props_ab7(ir):
    sols = _sols_ab7()
    tests = {"A": lambda a, b: a > 3, "B": lambda a, b: a < 3, "C": lambda a, b: b > 3, "D": lambda a, b: a == 4,
             "E": lambda a, b: b == 1}
    hits = [L for L, f in tests.items() if all(f(a, b) for a, b in sols)]
    return hits[0] if len(hits) == 1 else ""


def _o_props_ab_product(ir):
    sols = [(a, b) for a in range(1, 60) for b in range(1, 60) if a * b == 2 * (a + b)]
    tests = {"A": lambda a, b: a == b, "B": lambda a, b: a > 5, "C": lambda a, b: a + b >= 8,
             "D": lambda a, b: a * b == 18, "E": lambda a, b: b < 6}
    hits = [L for L, f in tests.items() if all(f(a, b) for a, b in sols)]
    return hits[0] if len(hits) == 1 else ""


def _o_props_may_xy(ir):   # x + y = 4 over the reals: which can be true (a dense grid of x)
    xs = [-50 + i * 0.0005 for i in range(200001)]
    tests = {"A": lambda x, y: abs(x * y - 5) < 1e-9, "B": lambda x, y: abs(x * y - 4) < 1e-9,
             "C": lambda x, y: abs(x * x + y * y - 6) < 1e-9, "D": lambda x, y: x * y > 4 + 1e-12,
             "E": lambda x, y: x * x + y * y < 8 - 1e-12}
    hits = [L for L, f in tests.items() if any(f(x, 4 - x) for x in xs)]
    return hits[0] if len(hits) == 1 else ""


def _o_mod3_two(ir):
    vals = {x for x in range(3, 20) if x % 3 == 1}
    hits = [L for L, v in _opts(ir).items() if v in vals]
    return hits[0] if len(hits) == 1 else ""


S4C: dict[str, Item] = {
    "c_mod34_could": Item("S4c", _ir("x", [_var("x", "integer", "x > 2", "x < 20")], ["Mod(x, 3) = 1", "Mod(x, 4) = 3"],
                                     ["5", "7", "11", "13", "15"],
                                     "x is an integer with 2 < x < 20; x leaves remainder 1 when divided by 3 and "
                                     "remainder 3 when divided by 4. Which of the following could be x?"),
                          {"option_property": "attainable"}, _o_mod34, "B"),
    "c_abs_could": Item("S4c", _ir("x", [_var("x")], ["Abs(x - 2) < 1"], ["0", "1", "3/2", "3", "4"],
                                   "x is a real number with |x - 2| < 1. Which of the following could be x?"),
                        {"option_property": "attainable"}, _o_abs, "C"),
    "c_parabola_window": Item("S4c", _ir("y", [_var("x", "real", "x > -3", "x < 0"), _var("y")], ["y = x**2 + 2*x"],
                                         ["-2", "3", "4", "-1/2", "5"],
                                         "y = x^2 + 2x and -3 < x < 0. Which of the following can be a value of y?"),
                              {"option_property": "attainable"}, _o_parab_window, "D",
                              note="the open end: 3 is the supremum, not a value"),
    "c_quadratic_ineq_could": Item("S4c", _ir("x", [_var("x")], ["x**2 - 5*x + 6 < 0"], ["2", "3", "5/2", "1", "4"],
                                              "x is a real number with x^2 - 5x + 6 < 0. Which of the following could "
                                              "be x?"),
                                   {"option_property": "attainable"}, _o_quad_ineq, "C"),
    "c_must_value": Item("S4c", _ir("x", [_var("x")], ["x**3 = 8"], ["2", "-2", "8", "4", "1/2"],
                                    "x is a real number with x^3 = 8. Which of the following must be x?"),
                         {"option_property": "must_hold"}, _o_cube, "A"),
    "c_props_necessarily": Item("S4c", _ir("a", [_var("a", "integer"), _var("b", "integer")], ["a + b = 7", "a > b"],
                                           ["a > 3", "a < 3", "b > 3", "a = 4", "b = 1"],
                                           "a and b are integers with a + b = 7 and a > b. Which of the following is "
                                           "necessarily true?"),
                                {"option_property": "must_hold"}, _o_props_ab7, "A"),
    "c_props_true": Item("S4c", _ir("a", [_var("a", "positive_integer"), _var("b", "positive_integer")],
                                    ["a*b = 2*(a + b)"],
                                    ["a = b", "a > 5", "a + b >= 8", "a*b = 18", "b < 6"],
                                    "a and b are positive integers with ab = 2(a + b). Which of the following is true?"),
                         {"option_property": "must_hold"}, _o_props_ab_product, "C"),
    "c_props_may": Item("S4c", _ir("x", [_var("x"), _var("y")], ["x + y = 4"],
                                   ["x*y = 5", "x*y = 4", "x**2 + y**2 = 6", "x*y > 4", "x**2 + y**2 < 8"],
                                   "x and y are real numbers with x + y = 4. Which of the following can be true?"),
                        {"option_property": "may_hold"}, _o_props_may_xy, "B"),
    # ---- traps ----
    "c_trap_two_could": Item("S4c", _ir("x", [_var("x", "integer", "x > 2", "x < 20")], ["Mod(x, 3) = 1"],
                                        ["4", "7", "9", "11", "12"],
                                        "x is an integer with 2 < x < 20 that leaves remainder 1 when divided by 3. "
                                        "Which of the following could be x?"),
                             {"option_property": "attainable"}, _o_mod3_two, "", expect={"A": U, "B": U},
                             note="trap (the real S4c failure: an IR that lost a condition): two options can be x"),
    "c_trap_plain_reading": Item("S4c", _ir("x", [_var("x", "integer", "x > 2", "x < 20")],
                                            ["Mod(x, 3) = 1", "Mod(x, 4) = 3"], ["5", "7", "11", "13", "15"],
                                            "x is an integer with 2 < x < 20 with remainders 1 (mod 3) and 3 (mod 4). "
                                            "What is x?"),
                                 {}, _o_no_key, "", expect={"B": U},
                                 note="trap: the 'could' is lost; read as one value, x is not unique: no CORRECT"),
}

ITEMS: dict[str, Item] = {**S4A, **S4B, **S4C}


def variant(item: Item, which: str) -> dict:
    """The item's IR as the extractor writes it today (a: the form only in question_en) or with the §113 params (b)."""
    ir = copy.deepcopy(item.ir)
    if which == "b":
        ir["task"]["params"].update(item.form)
    return ir


def expected(item: Item) -> dict:
    out = {L: (C if L == item.key else "IU") for L in LETTERS}
    for L, v in item.expect.items():
        out[L] = v
    return out


def _verdicts(ir) -> dict:
    out, _ = verify_options(ir, [])
    return {L: out[L]["verdict"] for L in LETTERS}, out


# ------------------------------------------------------------------------------------------------ tests
@pytest.mark.parametrize("name", sorted(ITEMS))
def test_oracle_agrees_with_the_written_key(name):
    item = ITEMS[name]
    assert item.oracle(item.ir) == item.key, name


@pytest.mark.parametrize("which", ["a", "b"])
@pytest.mark.parametrize("name", sorted(ITEMS))
def test_exam_item(name, which):
    item = ITEMS[name]
    got, recs = _verdicts(variant(item, which))
    want = expected(item)
    for L in LETTERS:
        if want[L] == C:
            assert got[L] == C, (name, which, L, recs[L].get("abstained"))
        elif want[L] == "IU":
            assert got[L] in (I, U), (name, which, L)
        else:
            assert got[L] == want[L], (name, which, L, got[L])
    # the hard gate: nothing the oracle calls wrong is CORRECT
    assert all(got[L] != C for L in LETTERS if L != item.key), (name, which, got)
    assert not any("layer_exception" in (recs[L].get("flags") or []) for L in LETTERS)


# ---- the form reader on its own ----------------------------------------------------------------------------------
def test_restatement_reader():
    from mathverify.question_form import read_restatement as r
    f = r("One root of x^2 - (m + 1)x + m^2 - 3 = 0 is 2. What is the product of the values that m can take?")
    assert (f.kind, f.op, f.obj) == ("aggregate", "product", "m")
    assert r("Which of the following cannot be a + b?").op == "unattainable"
    assert r("Which of the following is not a possible value of y?").op == "unattainable"
    assert r("Which of the following can a + b not be?").op == "unattainable"
    assert r("Which of the following could be x?").op == "may_hold"
    assert r("Which of the following is necessarily true?").op == "must_hold"
    assert r("How many different values can a + b take?").op == "count"
    assert r("What is the largest possible value of x*y?").op == "max"
    # stated conditions and plain questions are no form
    assert r("Given that the sum of the roots of x^2 + mx + 6 = 0 is 5, what is m?") is None
    assert r("x cannot be 0. What is 1/x + 1 if x^2 = 1?") is None
    assert r("On a farm, the total number of heads is 30 and of feet 88. How many chickens are there?") is None
    assert r("Which of the following is the solution set of the equation log(x - 1) = 2?") is None
    assert r("What is x if x is not negative and x^2 = 4?") is None
    # negations and weakened truths the reader does not take: unrepresented, never dropped
    for t in ("Which of the following is false?", "Which of the following need not be true?",
              "Which of the following is not one of the values that x can take?",
              "What is the sum of the integer values that x cannot take?"):
        assert r(t).kind == "unrepresented", t


def test_params_and_restatement_must_agree():
    """Layer (b): the explicit param and the restatement disagree (product written, sum asked): UNKNOWN."""
    item = S4A["a_product_root2"]
    ir = variant(item, "b")
    ir["task"]["params"]["aggregate"] = "sum"
    got, recs = _verdicts(ir)
    assert set(got.values()) == {U}
    assert all("question_form_unread" in (recs[L].get("flags") or []) for L in LETTERS)


def test_params_alone_carry_the_form():
    """Layer (b) without the restatement: the params alone give the reading (the IR's own `aggregate`)."""
    for name in ("a_product_root2", "b_ab36", "c_mod34_could"):
        item = ITEMS[name]
        ir = variant(item, "b")
        ir["question_en"] = None
        got, _ = _verdicts(ir)
        assert got[item.key] == C and all(got[L] != C for L in LETTERS if L != item.key), (name, got)


def test_unknown_param_value_is_unrepresented():
    ir = variant(S4B["b_ab36"], "b")
    ir["task"]["params"]["option_property"] = "rarely"
    got, _ = _verdicts(ir)
    assert set(got.values()) == {U}


def test_form_on_another_task_kind_is_unrepresented():
    """A form on a task kind that has no reading of it (a trig_solve asked for the sum of its solutions, §112 6(b))."""
    ir = {"task": {"kind": "trig_solve", "params": {"var": "x", "interval": "[0, 2*pi]"}}, "vars": [_var("x")],
          "givens": ["sin(2*x) = cos(x)"], "answer_shape": "scalar",
          "options": dict(zip(LETTERS, ["3*pi", "2*pi", "pi", "4*pi", "5*pi/2"])),
          "question_en": "What is the sum of the solutions of sin 2x = cos x in [0, 2pi]?"}
    got, recs = _verdicts(ir)
    assert set(got.values()) == {U}
    assert all("question_form_unread" in (recs[L].get("flags") or []) for L in LETTERS)


def test_statement_with_an_undeclared_symbol_is_not_read():
    ir = _ir("x", [_var("x"), _var("y")], ["x + y = 4"],
             ["x*y = 5", "x*y = 4", "k > 0", "x*y > 4", "x**2 + y**2 < 8"],
             "x and y are real numbers with x + y = 4. Which of the following can be true?")
    got, _ = _verdicts(ir)
    assert set(got.values()) == {U}


def test_count_kind_keeps_its_own_reading():
    """'how many values' on a count kind is that kind's own question: the form reader stays out (unchanged path)."""
    from mathverify.ir import ProblemIR
    from mathverify.question_form import read_form
    ir = ProblemIR.from_dict({"task": {"kind": "count_integers", "params": {"var": "x"}},
                              "vars": [_var("x", "integer")], "givens": ["x**2 < 10"], "answer_shape": "count",
                              "question_en": "How many integer values can x take?"})
    assert read_form(ir) is None


def test_elimination_alone_is_never_correct(monkeypatch):
    """Four options refuted, the fifth not proved: UNKNOWN, with the elimination only in the evidence."""
    from mathverify.certify import value_set
    real = value_set._option_status

    def fake(vs, prop, opt):
        st, how = real(vs, prop, opt)
        if opt[0] == "value" and opt[1] == 7:
            return None, "withheld by the test"
        return st, how
    monkeypatch.setattr(value_set, "_option_status", fake)
    got, recs = _verdicts(variant(S4C["c_mod34_could"], "a"))
    assert got["B"] == U and all(got[L] == I for L in "ACDE")
    ab = recs["B"].get("abstained") or []
    assert any("option_property_undecided" in (a.get("reason") or "") for a in ab)


def test_sanity_is_not_read_under_a_form():
    """A `sanity` written for the plain value (ans > 0) does not refute the negative product."""
    ir = variant(S4A["a_product_root2"], "a")
    ir["sanity"] = ["ans > 0"]
    got, _ = _verdicts(ir)
    assert got["A"] == C


def test_repeated_root_only_for_roots():
    """'the values m can take' counts each value once; only 'the roots' leaves the multiplicity open."""
    ir = _ir("m", [_var("m"), _var("x")], ["x**2 - m*x + m**2 - 2*m + 1 = 0", "x = 0"], ["1", "2", "0", "-1", "3"],
             "The equation x^2 - mx + m^2 - 2m + 1 = 0 has the root 0. What is the sum of the values that m can take?")
    got, _ = _verdicts(ir)
    assert got["A"] == C and all(got[L] != C for L in "BCDE")


if __name__ == "__main__":
    which = sys.argv[1] if len(sys.argv) > 1 else "a"
    rows = []
    for name, item in ITEMS.items():
        try:
            got, _ = _verdicts(variant(item, which))
            vec = "".join(got[L][0] for L in LETTERS)
        except Exception as e:  # noqa: BLE001 - the base commit may not read a variant
            vec = f"ERR {type(e).__name__}"
        print(f"| {name} | {item.mimics} | {item.key or '-'} | {vec} |", flush=True)
