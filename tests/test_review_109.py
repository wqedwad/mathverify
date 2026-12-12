"""DECISIONS §109: the target-value certificate (`certify.target_value`), on synthetic items of the shapes the ÖSYM
sample left UNKNOWN (§107/§108): `evaluate` with givens where the solution set is not listed completely (a periodic
equation, a positive-dimensional system, a factorial or binomial SymPy does not solve), and z3 cannot read the
givens (cos, pi, factorial, log).

Each option is verified answer-only, as the real measurement does (`harness.run_p1.verify_options`). Per capability:
the key option CORRECT, four distractors INCORRECT or UNKNOWN (a sign or branch error, a near value, a partial
answer). Adversarial items where a naive version of the certificate approves a wrong option: a target with two values
on two branches, givens with no real solution (the complex variety still pins the target), solutions only outside
the domain, an inconsistent system, a transcendental constant where the value is single only at a special value of
it, a rational snap of pi, a target undefined at one admissible point, an atom only the target writes, a time-out."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
import sympy as sp

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from harness.run_p1 import verify_options  # noqa: E402
from mathverify.certify import target_value as tv  # noqa: E402


def _o(*vals):
    return dict(zip("ABCDE", vals))


def _var(name, domain="real", constraints=None):
    return {"name": name, "domain": domain, "constraints": list(constraints or [])}


def _evaluate(expr, vars_, givens, options):
    return {"task": {"kind": "evaluate", "params": {"expr": expr}}, "vars": vars_, "givens": givens,
            "answer_shape": "scalar", "options": options, "level": "AYT", "topic": "t"}


C, I, U = "CORRECT", "INCORRECT", "UNKNOWN"
KEY_A = {"A": C, "B": I, "C": I, "D": I, "E": I}
ALL_U = {L: U for L in "ABCDE"}
X = [_var("x")]
ACUTE = [_var("x", "real", ["x > 0", "x < pi/2"])]
POS_XY = [_var("x", "positive_real"), _var("y", "positive_real")]

# name -> (ir, verdict per option). At 58f7653 tan_acute_sin, tan_obtuse_cos, exp_quadratic and exp_e_sum were already
# decided (a bounded hull or a monotone class lists their solutions) and stay as regressions; every other case was
# UNKNOWN on all five options there (DECISIONS §109)
CASES = {
    # --- periodic equations: the solution list is infinite, the target single ---
    "sin_plus_cos": (_evaluate("sin(x)*cos(x)", X, ["sin(x) + cos(x) = 1/2"],
                               _o("-3/8", "3/8", "-3/4", "1/4", "-1/4")), KEY_A),
    "tan_quotient": (_evaluate("(sin(x) + cos(x))/(sin(x) - cos(x))", X, ["tan(x) = 2"],
                               _o("3", "-3", "1/3", "2", "1")), KEY_A),
    "tan_acute_sin": (_evaluate("sin(x)", ACUTE, ["tan(x) = 2"],
                                _o("2*sqrt(5)/5", "-2*sqrt(5)/5", "sqrt(5)/5", "2", "0.894")), KEY_A),
    "tan_obtuse_cos": (_evaluate("cos(x)", [_var("x", "real", ["x > pi/2", "x < pi"])], ["tan(x) = -2"],
                                 _o("-sqrt(5)/5", "sqrt(5)/5", "-2*sqrt(5)/5", "-1/2", "1/5")), KEY_A),
    "double_angle": (_evaluate("cos(2*x)", X, ["sin(x) = 1/3"], _o("7/9", "1/9", "2/3", "-7/9", "8/9")), KEY_A),
    "tan_equals_pi": (_evaluate("(sin(x) + cos(x))/(sin(x) - cos(x))", X, ["tan(x) = pi"],
                                _o("(pi + 1)/(pi - 1)", "(pi - 1)/(pi + 1)", "pi", "1", "(pi + 1)/(pi - 2)")), KEY_A),
    # --- exponentials, logarithms ---
    "exp_quadratic": (_evaluate("2**x", X, ["4**x - 3*2**x - 4 = 0"], _o("4", "-1", "2", "16", "1")), KEY_A),
    "exp_e_sum": (_evaluate("exp(2*x) + exp(-2*x)", X, ["exp(x) + exp(-x) = 3"], _o("7", "9", "11", "5", "3")),
                  KEY_A),
    "log_product": (_evaluate("x*y", POS_XY, ["log(x, 2) + log(y, 2) = 5"], _o("32", "10", "25", "5", "64")), KEY_A),
    # --- integer functions SymPy does not solve ---
    "factorial_ratio": (_evaluate("n", [_var("n", "positive_integer")], ["factorial(n + 1)/factorial(n - 1) = 30"],
                                  _o("5", "6", "30", "4", "-6")), KEY_A),
    "binomial_unbounded": (_evaluate("n", [_var("n", "positive_integer")], ["binomial(n, 2) = 10"],
                                     _o("5", "4", "10", "6", "-4")), KEY_A),
    # --- pi inside the givens of a positive-dimensional system ---
    "pi_squares_positive": (_evaluate("x/y", POS_XY, ["pi*x**2 = 4*pi*y**2"], _o("2", "-2", "4", "1/2", "pi")),
                            KEY_A),
    # --- adversarial ---
    # two branches (sin x = ±2/sqrt(5)): no domain picks one
    "tan_sin_two_branches": (_evaluate("sin(x)", X, ["tan(x) = 2"],
                                       _o("2*sqrt(5)/5", "-2*sqrt(5)/5", "sqrt(5)/5", "2", "1/2")), ALL_U),
    # no real x: on the complex variety sin x*cos x = 3/2, a membership without a witness would certify it
    "no_real_solution": (_evaluate("sin(x)*cos(x)", X, ["sin(x) + cos(x) = 2"], _o("3/2", "-3/2", "1", "2", "1/2")),
                         ALL_U),
    # both solutions lie outside 0 < x < pi/2 (sin x + cos x >= 1 there)
    "solutions_outside_domain": (_evaluate("sin(x)*cos(x)", ACUTE, ["sin(x) + cos(x) = 1/2"],
                                           _o("-3/8", "3/8", "1/4", "-1/4", "1/2")), ALL_U),
    # inconsistent: every polynomial is in the ideal
    "inconsistent_tangents": (_evaluate("sin(x)*cos(x)", X, ["tan(x) = 2", "tan(x) = 3"],
                                        _o("2/5", "3/10", "1/2", "0", "1")), ALL_U),
    # (x - 3)(x - pi) = 0: single only where pi would be 3
    "pi_special_value": (_evaluate("x", X, ["x**2 - (pi + 3)*x + 3*pi = 0"], _o("3", "pi", "pi + 3", "3*pi", "0")),
                         ALL_U),
    # x - pi*y = (355/113 - pi)*y varies with y; a rounded pi makes it 0
    "pi_rational_snap": (_evaluate("x - pi*y", [_var("x"), _var("y", "positive_real")], ["x = 355/113*y"],
                                   _o("0", "1", "355/113 - pi", "pi", "-1")), ALL_U),
    "two_signs": (_evaluate("x/y", [_var("x"), _var("y")], ["x**2 = 9*y**2", "y != 0"], _o("3", "-3", "9", "1/3", "1")),
                  ALL_U),
    # cos x = -1 at x = pi: the target has no value there
    "target_undefined_somewhere": (_evaluate("cos(x)/(1 + cos(x))", X, ["sin(x) = 0"],
                                             _o("1/2", "0", "1", "-1/2", "2")), ALL_U),
    # sqrt(cos x) has no value where cos x = -sqrt(3)/2; only the target writes the root
    "root_only_in_target": (_evaluate("sqrt(cos(x))", X, ["sin(x) = 1/2"],
                                      _o("3**(1/4)/sqrt(2)", "0", "1", "1/2", "sqrt(3)/2")), ALL_U),
    # n = 1 solves C(n, 2) = 0 only where C(1, 2) is read as 0 (a convention point, DECISIONS §80)
    "binomial_convention_solution": (_evaluate("n", [_var("n", "positive_integer", ["n <= 12"])],
                                               ["binomial(n, 2) = 0"], _o("1", "0", "2", "3", "4")), ALL_U),
    # n! = 120 for an unbounded n: the relaxation has no link between n and n! (DECISIONS §108 (d), unchanged)
    "factorial_unbounded": (_evaluate("n", [_var("n", "positive_integer")], ["factorial(n) = 120"],
                                      _o("5", "4", "6", "120", "24")), ALL_U),
    # --- the review of §109 (DECISIONS §111) ---
    # F1: C(10, r) = C(10, r + 2) holds at r = 4 and, where C(10, r) is read as 0 (r > 10, §80), at r = 11, 12, ...;
    # the factorial ratio of a non-literal lower index holds only for 0 <= r <= 10. Observed A CORRECT, B..E INCORRECT
    "binomial_convention_lower_index": (_evaluate("r", [_var("r", "nonneg_integer")],
                                                  ["binomial(10, r) = binomial(10, r + 2)"],
                                                  _o("4", "11", "12", "3", "5")), ALL_U),
    # the same with r an integer: r = -3, -4, ... solve it too where C(10, r) is read as 0 below 0
    "binomial_convention_integer": (_evaluate("r", [_var("r", "integer")], ["binomial(10, r) = binomial(10, r + 2)"],
                                              _o("4", "-3", "11", "3", "5")), ALL_U),
    # F2: a target without a value at one admissible solution of the givens has no single value (strict reading):
    # (a) tan x*cot x at sin x = 0 (the Mul cancels to 1 after tan = sin/cos, cot = cos/sin)
    "undefined_tan_cot_cancels": (_evaluate("tan(x)*cot(x)", X, ["sin(x)*(2*sin(x) - 1) = 0"],
                                            _o("1", "0", "2", "-1", "1/2")), ALL_U),
    "undefined_tan_squared_cancels": (_evaluate("tan(x)**2*cos(x)**2 + cos(x)**2", X, ["cos(x)**2 = cos(x)"],
                                                _o("1", "0", "2", "-1", "1/2")), ALL_U),
    "undefined_tan_cos_cancels": (_evaluate("tan(x)*cos(x) - sin(x) + 5", X, ["sin(2*x) = 0"],
                                            _o("5", "0", "4", "6", "1")), ALL_U),
    # (b) the root inside sin/cos has no value where cos x = -sqrt(3)/2
    "undefined_inside_sin_argument": (_evaluate("sin(sqrt(cos(x)))**2 + cos(sqrt(cos(x)))**2 + sin(x)", X,
                                                ["sin(x) = 1/2"], _o("3/2", "1", "1/2", "2", "0")), ALL_U),
    # (c) |tan x| at x = pi/2 (sin x = 1): the target's own |u| relation took the pole out of the variety
    "undefined_abs_tan_pole": (_evaluate("Abs(tan(x))", [_var("x", "real", ["x > 0", "x < pi"])],
                                         ["2*sin(x)**2 - 3*sin(x) + 1 = 0"],
                                         _o("sqrt(3)/3", "1", "sqrt(3)", "0", "2")), ALL_U),
    # the same on the certificate's own route (a periodic given): cos x = 0 solves cos x**2 = cos x, and
    # a**2*cos**2 = sin**2 has no such point, so |tan x| = 0 was "proved" on the cos x = 1 points alone (A CORRECT
    # at 7a94bd5)
    "undefined_abs_tan_periodic": (_evaluate("Abs(tan(x))", X, ["cos(x)**2 = cos(x)"], _o("0", "1", "2", "-1", "1/2")),
                                   ALL_U),
    "undefined_tan_cot_closed_interval": (_evaluate("tan(x) + cot(x)", [_var("x", "real", ["x >= 0", "x <= pi/2"])],
                                                    ["2*sin(x)**2 - 3*sin(x) + 1 = 0"],
                                                    _o("4*sqrt(3)/3", "2", "sqrt(3)", "1", "4")), ALL_U),
    # (d) x = 0 solves x**2 - 4xy = 0 with y != 0, and y/x has no value there
    "undefined_pole_of_quotient": (_evaluate("x/y + y/x", [_var("x"), _var("y")], ["x**2 - 4*x*y = 0", "y != 0"],
                                             _o("17/4", "4", "1/4", "2", "0")), ALL_U),
    # the strict reading on the solved route and on z3 too (Ctx.target_is_a_requirement): x = 1 solves x**2 = 1, and
    # 1/(x - 1) has no value there (A CORRECT -1/2 at 7a94bd5, the target's condition x != 1 dropped the solution)
    "undefined_pole_at_a_listed_solution": (_evaluate("1/(x - 1)", X, ["x**2 = 1"], _o("-1/2", "1/2", "0", "1", "2")),
                                            ALL_U),
    "undefined_pole_of_a_problem_function": (dict(_evaluate("f(x)", X, ["x**2 = 1"], _o("-1/2", "1/2", "0", "1", "2")),
                                                  functions=[{"name": "f", "expr": "1/(x - 1)", "args": ["x"]}]),
                                             ALL_U),
    # positive controls: the target defined at every admissible solution, proved, still certified
    "defined_pole_excluded_by_a_given": (_evaluate("1/(x - 1)", X, ["x**2 = 1", "x < 1"],
                                                   _o("-1/2", "1/2", "0", "1", "2")), KEY_A),
    "defined_problem_function_excluded": (dict(_evaluate("f(x)", X, ["x**2 = 1", "x < 1"],
                                                         _o("-1/2", "1/2", "0", "1", "2")),
                                               functions=[{"name": "f", "expr": "1/(x - 1)", "args": ["x"]}]), KEY_A),
    "defined_tan_plus_cot": (_evaluate("tan(x) + cot(x)", X, ["tan(x) = 2"], _o("5/2", "2", "1/2", "-5/2", "4")),
                             KEY_A),
    "defined_positive_denominator": (_evaluate("1/(1 + cos(x)**2)", X, ["sin(x) = 1/3"],
                                               _o("9/17", "9/8", "17/9", "1/2", "3/4")), KEY_A),
    "defined_abs_tan_open_quarter": (_evaluate("Abs(tan(x))", [_var("x", "real", ["x > 0", "x < pi/2"])],
                                               ["2*sin(x)**2 - 3*sin(x) + 1 = 0"],
                                               _o("sqrt(3)/3", "1", "sqrt(3)", "0", "2")), KEY_A),
    "defined_quotient_both_nonzero": (_evaluate("x/y + y/x", [_var("x"), _var("y")],
                                                ["x**2 - 4*x*y = 0", "x != 0", "y != 0"],
                                                _o("17/4", "4", "1/4", "2", "0")), KEY_A),
    # the reviewer's missing adversarial cases: a value excluded by a NEGATIVE sign (x > 0, y < 0: x/y = -2, not 2)
    "pi_squares_negative_branch": (_evaluate("x/y", [_var("x", "positive_real"), _var("y", "real", ["y < 0"])],
                                             ["pi*x**2 = 4*pi*y**2"], _o("-2", "2", "4", "-1/2", "pi")), KEY_A),
    # integrality on the membership route: n**2 + n - 3 = 0 has no natural root, yet n**2 + n = 3 on the whole
    # (complex) variety; a membership without an admissible witness would certify 3
    "membership_no_natural_point": (_evaluate("n**2 + n", [_var("n", "positive_integer")],
                                              ["factorial(n + 1)/factorial(n - 1) = 3"], _o("3", "2", "6", "12", "0")),
                                    ALL_U),
    # x = -2 solves the combined (x - 1)/(x - 7) = 1/3 but no logarithm has a value there: no real solution
    "log_difference_extraneous": (_evaluate("x", [_var("x")], ["log(x - 1, 3) - log(x - 7, 3) = -1"],
                                            _o("-2", "2", "8", "10", "-1")), ALL_U),
}


@pytest.mark.parametrize("name", sorted(CASES))
def test_options_as_the_measurement_reads_them(name):
    ir, want = CASES[name]
    out, _ = verify_options(ir, [])
    got = {L: o["verdict"] for L, o in out.items()}
    assert got == want, (name, got, [o.get("abstained") for o in out.values()])
    assert not any("layer_exception" in (o.get("flags") or []) for o in out.values()), name


def test_tuple_target_componentwise():
    """§108's tuple target through the certificate, each component on its own (UNKNOWN on all five at 58f7653)."""
    ir = _evaluate("(sin(x)*cos(x), sin(2*x))", X, ["sin(x) + cos(x) = 1/2"],
                   _o("(-3/8, -3/4)", "(-3/4, -3/8)", "-3/8", "(3/8, -3/4)", "(-3/8, 3/4)"))
    out, _ = verify_options(ir, [])
    assert {L: o["verdict"] for L, o in out.items()} == {"A": C, "B": I, "C": U, "D": I, "E": I}


def test_certificate_time_out_abstains(monkeypatch):
    """A Groebner computation that runs out of time decides nothing: every option UNKNOWN."""
    real = tv.sb_run

    def short(fn, *a, timeout=5.0, **k):
        return real(fn, *a, timeout=1e-4 if fn.endswith(":certify_worker") else timeout, **k)
    monkeypatch.setattr(tv, "sb_run", short)
    ir, _ = CASES["sin_plus_cos"]
    out, _ = verify_options(ir, [])
    assert all(o["verdict"] == U for o in out.values()), {L: o["verdict"] for L, o in out.items()}


def test_membership_alone_would_certify_the_vacuous_value():
    """Why existence is required: with no real solution the relaxed (complex) variety still pins sin x*cos x."""
    x = sp.Symbol("x", real=True)
    ok, how, _ = tv.certify_worker([sp.Eq(sp.sin(x) + sp.cos(x), 2)], sp.sin(x) * sp.cos(x), sp.Rational(3, 2),
                                   [x], {x: sp.S.Reals})
    assert ok and how == "radical_membership"


_x = sp.Symbol("x", real=True)


@pytest.mark.parametrize("eq,target,why", [
    (sp.Pow(_x, sp.Rational(1, 3)) - 2, _x, "odd_root_convention"),
    (sp.sin(_x) - sp.Float(0.5), sp.cos(_x), "inexact_number"),
    (sp.sin(_x) - sp.Rational(1, 2), sp.log(_x), "target_atom_not_defined_by_givens"),
    (sp.binomial(_x, 2) - 10, sp.binomial(_x, 3), "target_binomial_not_in_givens"),
    (sp.factorial(_x) - 120, sp.factorial(_x - 1), "target_factorial_not_in_givens"),
])
def test_relaxation_refusals(eq, target, why):
    ok, reason, _ = tv.certify_worker([sp.Eq(eq, 0)], target, sp.Integer(1), [_x], {_x: sp.S.Reals})
    assert not ok and why in reason, reason


def test_signs_of_atoms_and_unknowns():
    x = sp.Symbol("x", real=True)
    R = tv._Relaxer([x], {x: sp.Interval.open(0, sp.pi / 2)})
    s, c = R.walk(sp.sin(x)), R.walk(sp.cos(x))
    assert R.sign_of_symbol(s) == "+" and R.sign_of_symbol(c) == "+" and R.sign_of_symbol(x) == "+"
    R2 = tv._Relaxer([x], {x: sp.Interval.open(sp.pi / 2, sp.pi)})
    s2, c2 = R2.walk(sp.sin(x)), R2.walk(sp.cos(x))
    assert R2.sign_of_symbol(s2) == "+" and R2.sign_of_symbol(c2) == "-"
    assert tv._poly_sign(x ** 2 + 3 * x + 1, [x], lambda v: "+") == "+"
    assert tv._poly_sign(x ** 2 - 3 * x, [x], lambda v: "+") is None


# --- F3 of the review (DECISIONS §111): the witness search has a deadline and stops on undecided candidates ---
def _ctx_and_target(ir):
    from mathverify.ir import ProblemIR
    from mathverify.certify.base import make_ctx
    d = {k: v for k, v in ir.items() if k != "options"}
    ctx = make_ctx(ProblemIR.from_dict(d))
    return ctx.givens_ctx(), ctx.expr(d["task"]["params"]["expr"])


def test_witness_search_stops_after_undecided_candidates(monkeypatch):
    calls = []

    def undecided(*a, **k):
        calls.append(1)
        return None, "given_not_proved_at_point", True
    monkeypatch.setattr(tv, "_check_witness", undecided)
    ctx, target = _ctx_and_target(CASES["sin_plus_cos"][0])
    v, why = tv.certify_target(ctx, target, {})
    assert v is None and why.startswith("witness_undecided_streak"), why
    assert len(calls) == tv._MAX_UNDECIDED_STREAK


def test_witness_search_deadline(monkeypatch):
    monkeypatch.setattr(tv, "_WITNESS_DEADLINE_TIMEOUTS", 0)
    ctx, target = _ctx_and_target(CASES["sin_plus_cos"][0])
    v, why = tv.certify_target(ctx, target, {})
    assert v is None and why.startswith("witness_deadline"), why


def test_witness_search_time_bound_on_an_undecided_given():
    """sec(x)**2 = 7/5 with 0 < x < pi/2 as givens: every candidate's check is a chain of sandbox calls that decide
    nothing. At 7a94bd5 one option took 525 s on a loaded machine (40 candidates) and five options did not finish in
    900 s here; the search now stops at about 3 sandbox time limits. The value is not certified either way."""
    import time
    from mathverify.verifier import verify_layers
    ir = _evaluate("tan(2*x)", X, ["sec(x)**2 = 7/5", "x > 0", "x < pi/2"],
                   _o("2*sqrt(10)/3", "sqrt(10)/3", "2*sqrt(10)/5", "sqrt(10)", "-2*sqrt(10)/3"))
    t0 = time.perf_counter()
    layers, _ = verify_layers(ir, {"claimed_answer": {"kind": "value", "option": "B"}, "steps": []})
    elapsed = time.perf_counter() - t0
    alg = next(lr for lr in layers if lr.layer == "certify.algebra")
    assert alg.verdict == "unknown"
    assert elapsed < 90, elapsed
