"""DECISIONS §108: the layer crashes and z3 gaps the ÖSYM sample showed (§107), on synthetic items of the same shape.

Each option is verified answer-only, as the real measurement does (`harness.run_p1.verify_options`). Per capability:
the key option CORRECT, the four distractors (a swapped pair, a partial answer, a near value) INCORRECT or UNKNOWN,
and adversarial items where the old code was UNKNOWN (or crashed) and a naive implementation would certify a wrong
option (several solutions, an undetermined system, a supremum not attained, a bounded search that is ambiguous, a
binomial convention point)."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
import sympy as sp

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from harness.run_p1 import verify_options  # noqa: E402
from mathverify.certify._z3bridge import Unsupported, check_sat, polynomial_integral  # noqa: E402
from mathverify.certify.algebra import _scalar_components  # noqa: E402
from mathverify.normalize.parse import HeldIntegral  # noqa: E402


def _o(*vals):
    return dict(zip("ABCDE", vals))


def _var(name, domain="real", constraints=None):
    return {"name": name, "domain": domain, "constraints": list(constraints or [])}


def _evaluate(expr, vars_, givens, options):
    return {"task": {"kind": "evaluate", "params": {"expr": expr}}, "vars": vars_, "givens": givens,
            "answer_shape": "scalar", "options": options, "level": "AYT", "topic": "t"}


def _extremum(f, var, givens, options, vars_=None, which="max", **params):
    return {"task": {"kind": "extremum", "params": {"f": f, "var": var, "which": which, **params}},
            "vars": vars_ if vars_ is not None else [_var("x"), _var("y")], "givens": givens,
            "answer_shape": "scalar", "options": options, "level": "AYT", "topic": "t"}


C, I, U = "CORRECT", "INCORRECT", "UNKNOWN"
POS = [_var("x", "positive_real"), _var("y", "positive_real")]

# name -> (ir, verdict per option)
CASES = {
    # --- tuple targets in evaluate (crash: algebra.py `target.free_symbols` on a Python tuple) ---
    "pair_system": (_evaluate("(x, y)", [_var("x"), _var("y")], ["x + y = 7", "x - y = 1"],
                              _o("(3, 4)", "(4, 3)", "(4, 4)", "4", "(4, 3, 0)")),
                    {"A": I, "B": C, "C": I, "D": U, "E": U}),
    "pair_comma_target": (_evaluate("x, y", [_var("x"), _var("y")], ["2*x + y = 8", "x - y = 1"],
                                    _o("(3, 2)", "(2, 3)", "(3, 3)", "(4, 0)", "(1, 6)")),
                          {"A": C, "B": I, "C": I, "D": I, "E": I}),
    "pair_closed": (_evaluate("(2 + 3, 2*3)", [], [], _o("(5, 6)", "(6, 5)", "(5, 5)", "(6, 6)", "(5, 7)")),
                    {"A": C, "B": I, "C": I, "D": I, "E": I}),
    "pair_with_pi": (_evaluate("(r, 2*pi*r)", [_var("r", "positive_real")], ["pi*r**2 = 16*pi"],
                               _o("(4, 8*pi)", "(4, 4*pi)", "(16, 8*pi)", "(2, 4*pi)", "(8, 16*pi)")),
                     {"A": C, "B": I, "C": I, "D": I, "E": I}),
    "pair_irrational": (_evaluate("(x, y)", [_var("x"), _var("y")], ["x + y = 2*sqrt(2)", "x - y = 0"],
                                  _o("(sqrt(2), sqrt(2))", "(1.41421356, 1.41421356)", "(2, 2)", "(1, 1)",
                                     "(sqrt(2), 0)")),
                        {"A": C, "B": I, "C": I, "D": I, "E": I}),
    "pair_positive_root": (_evaluate("(x, y)", [_var("x", "positive_real"), _var("y")], ["x**2 = 4", "y = x + 1"],
                                     _o("(2, 3)", "(-2, -1)", "(2, -1)", "(4, 5)", "(0, 1)")),
                           {"A": C, "B": I, "C": I, "D": I, "E": I}),
    # adversarial: two solutions; a naive first-solution reading certifies (2, 3)
    "pair_two_solutions": (_evaluate("(x, y)", [_var("x"), _var("y")], ["x**2 = 4", "y = x + 1"],
                                     _o("(2, 3)", "(-2, -1)", "(2, -1)", "(4, 5)", "(0, 1)")),
                           {L: U for L in "ABCDE"}),
    # adversarial: one equation, two unknowns
    "pair_undetermined": (_evaluate("(x, y)", [_var("x"), _var("y")], ["x + y = 7"],
                                    _o("(4, 3)", "(3, 4)", "(5, 2)", "(1, 6)", "(0, 7)")),
                          {L: U for L in "ABCDE"}),
    "pair_nested_target": (_evaluate("((1, 2), (3, 4))", [], [], _o("((1, 2), (3, 4))", "(1, 2)", "(3, 4)", "1", "2")),
                           {L: U for L in "ABCDE"}),
    # --- two-variable extremum (crash: `ctx.sym` on a list) ---
    "xy_under_sum": (_extremum("x*y", ["x", "y"], ["x + y = 10"], _o("25", "20", "24", "50", "100")),
                     {"A": C, "B": I, "C": I, "D": I, "E": I}),
    "xy_under_sum_positive": (_extremum("x*y", ["x", "y"], ["x + y = 10"], _o("25", "20", "24", "50", "100"),
                                        vars_=POS),
                              {"A": C, "B": I, "C": I, "D": I, "E": I}),
    "squares_min_on_line": (_extremum("x**2 + y**2", ["x", "y"], ["x + 2*y = 5"], _o("5", "25/4", "4", "1", "0"),
                                      which="min"),
                            {"A": C, "B": I, "C": I, "D": I, "E": I}),
    # adversarial: the supremum 10 (x -> 0) is not attained; a critical-point/endpoint reading certifies 10
    "sup_not_attained": (_extremum("x + y", ["x", "y"], ["2*x + y = 10"], _o("10", "5", "20", "0", "15"), vars_=POS),
                         {L: I for L in "ABCDE"}),
    # adversarial: x*(10 - x) has no minimum on the reals
    "min_unbounded": (_extremum("x*y", ["x", "y"], ["x + y = 10"], _o("0", "-25", "25", "-100", "1"), which="min"),
                      {L: I for L in "ABCDE"}),
    "no_constraint": (_extremum("x*y", ["x", "y"], [], _o("25", "20", "24", "50", "100")), {L: U for L in "ABCDE"}),
    "nonlinear_constraint": (_extremum("x + y", ["x", "y"], ["x**2 + y**2 = 2"], _o("2", "1", "sqrt(2)", "4", "0")),
                             {L: U for L in "ABCDE"}),
    "argmax_two_variables": (_extremum("x*y", ["x", "y"], ["x + y = 10"], _o("5", "4", "6", "10", "0"),
                                       which="argmax"),
                             {L: U for L in "ABCDE"}),
    "integer_two_variables": (_extremum("x*y", ["x", "y"], ["x + y = 9"], _o("20", "81/4", "18", "14", "8"),
                                        vars_=[_var("x", "positive_integer"), _var("y", "positive_integer")]),
                              {L: U for L in "ABCDE"}),
    "one_variable_in_a_list": (_extremum("-(x - 1)**2", ["x"], [], _o("0", "1", "-1", "2", "3"), vars_=[_var("x")],
                                         interval="[-3, 3]"),
                               {"A": C, "B": I, "C": I, "D": I, "E": I}),
    # --- z3: integer functions of a bounded integer variable, polynomial held integrals ---
    "factorial_bounded": (_evaluate("n", [_var("n", "positive_integer", ["n <= 10"])], ["factorial(n) = 120"],
                                    _o("5", "4", "6", "120", "24")),
                          {"A": C, "B": I, "C": I, "D": I, "E": I}),
    "factorial_unbounded": (_evaluate("n", [_var("n", "positive_integer")], ["factorial(n) = 120"],
                                      _o("5", "4", "6", "120", "24")),
                            {L: U for L in "ABCDE"}),
    "binomial_bounded": (_evaluate("n + 1", [_var("n", "positive_integer", ["n >= 2", "n <= 12"])],
                                   ["binomial(n, 2) = 10"], _o("6", "5", "4", "7", "11")),
                         {"A": C, "B": I, "C": I, "D": I, "E": I}),
    # adversarial: n = 1 is a convention point of C(n, 2) (0 or no value): neither kept nor dropped. It solves
    # C(n, 2) = 10 under neither reading, so the answer is 5 under both: z3 still refuses the enumeration, and the
    # target-value certificate of DECISIONS §109 decides it (was UNKNOWN as a coverage cost, never a wrong approval;
    # the convention point that IS a solution under one reading, C(n, 2) = 0, stays UNKNOWN: test_review_109.py)
    "binomial_convention_point": (_evaluate("n", [_var("n", "positive_integer", ["n <= 12"])], ["binomial(n, 2) = 10"],
                                            _o("5", "4", "6", "10", "3")),
                                  {"A": C, "B": I, "C": I, "D": I, "E": I}),
    "gcd_lcm_bounded": (_evaluate("a", [_var("a", "positive_integer", ["a <= 30"])], ["gcd(a, 12) = 4",
                                                                                      "lcm(a, 12) = 24"],
                                  _o("8", "4", "16", "24", "12")),
                        {"A": C, "B": I, "C": I, "D": I, "E": I}),
    # adversarial: gcd(a, 12) = 4 has five solutions up to 30; several options satisfiable
    "gcd_ambiguous": (_evaluate("a", [_var("a", "positive_integer", ["a <= 30"])], ["gcd(a, 12) = 4"],
                                _o("8", "4", "16", "24", "12")),
                      {L: U for L in "ABCDE"}),
    "held_polynomial_integral": (_evaluate("a", [_var("a", "positive_real"), _var("t")],
                                           ["Integral(2*t + 1, (t, 0, a)) = 6"], _o("2", "3", "-3", "6", "1")),
                                 {"A": C, "B": I, "C": I, "D": I, "E": I}),
    # adversarial: a real, so a = -3 is a second solution (both options satisfiable)
    "held_integral_two_roots": (_evaluate("a", [_var("a"), _var("t")], ["Integral(2*t + 1, (t, 0, a)) = 6"],
                                          _o("2", "3", "-3", "6", "1")),
                                {L: U for L in "ABCDE"}),
    "held_integral_not_polynomial": (_evaluate("a", [_var("a", "positive_real"), _var("t")],
                                               ["Integral(1/t, (t, 1, a)) = 1"], _o("E", "1", "2", "E**2", "0")),
                                     {L: U for L in "ABCDE"}),
}


@pytest.mark.parametrize("name", sorted(CASES))
def test_options_as_the_measurement_reads_them(name):
    ir, want = CASES[name]
    out, _ = verify_options(ir, [])
    got = {L: o["verdict"] for L, o in out.items()}
    assert got == want, (name, got, [o.get("abstained") for o in out.values()])
    # no layer crashes on these shapes any more
    assert not any("layer_exception" in (o.get("flags") or []) for o in out.values()), name


def test_extremum_malformed_params_abstain_without_raising():
    for params in ({"var": "x", "which": "max"},                       # no f
                   {"f": "x", "var": 3, "which": "max"},                # var not a name
                   {"f": "x*y*z", "var": ["x", "y", "z"], "which": "max"},
                   {"f": "x*y", "var": ["x", "x"], "which": "max"}):
        ir = {"task": {"kind": "extremum", "params": params}, "vars": [_var("x"), _var("y"), _var("z")],
              "givens": ["x + y = 1"], "answer_shape": "scalar", "options": _o("1", "2", "3", "4", "5")}
        out, _ = verify_options(ir, [])
        assert all(o["verdict"] == U for o in out.values()), params
        assert not any("layer_exception" in (o.get("flags") or []) for o in out.values()), params


def test_scalar_components():
    x = sp.Symbol("x")
    assert _scalar_components((1, x)) == [1, x]
    assert _scalar_components(sp.Tuple(1, 2)) == [1, 2]
    assert _scalar_components((1,)) is None
    assert _scalar_components(((1, 2), (3, 4))) is None
    assert _scalar_components((1, "a")) is None
    assert _scalar_components((1, sp.FiniteSet(1))) is None
    assert _scalar_components(x) is None


def test_polynomial_integral_is_exact_and_refuses_the_rest():
    a, b, t = sp.symbols("a b t")
    assert polynomial_integral(HeldIntegral(2 * t + 1, (t, 0, a))) == a ** 2 + a
    assert polynomial_integral(HeldIntegral(a * t ** 2, (t, b, 2 * b))) == sp.expand(a * (8 * b ** 3 - b ** 3) / 3)
    for bad in (HeldIntegral(1 / t, (t, 1, a)), HeldIntegral(sp.cos(t), (t, 0, a)), HeldIntegral(t, (t, 0, t + a)),
                HeldIntegral(t, (t, 0, sp.sqrt(a))), HeldIntegral(t, t)):
        with pytest.raises(Unsupported):
            polynomial_integral(bad)


def test_bridge_translates_held_polynomial_integral_only():
    a, t = sp.symbols("a t", real=True)
    st, model = check_sat([sp.Eq(HeldIntegral(2 * t + 1, (t, 0, a)), 6), sp.Gt(a, 0)], {"a": "real"}, [])
    assert st == "sat" and sp.Rational(model["a"]) == 2
    assert check_sat([sp.Eq(HeldIntegral(2 * t + 1, (t, 0, a)), 6), sp.Gt(a, 0)], {"a": "real"},
                     [sp.Ne(a, 2)])[0] == "unsat"
    assert check_sat([sp.Eq(HeldIntegral(1 / t, (t, 1, a)), 1)], {"a": "real"}, [])[0] == "unsupported"


@pytest.mark.parametrize("const", ["pi", "log(3)", "cos(1)", "exp(2)"])
def test_irrational_closed_constants_stay_unsupported(const):
    """No rounding of a transcendental constant (the snap is kept only when proved equal, `exact_equal`)."""
    from mathverify.normalize.parse import parse_expr_str
    x = sp.Symbol("x", real=True)
    assert check_sat([sp.Eq(x, parse_expr_str(const))], {"x": "real"}, [])[0] == "unsupported"
