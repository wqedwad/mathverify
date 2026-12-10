"""HANDOFF V20(a): the five open false approvals of the second-round audit (10 Dec 2026, DECISIONS §95). Each test
failed on 588c930 unless it is a control or a guard (the 'abstains' cases and the sibling doubt words '5 tahmini',
'5 galiba', '5 sanırım' already held there; they pin the new allow lists). Scope test: a YKS question or a standard university course
question, answered by a realistic solver.

* SS2-YO-1 (in scope, false acceptance): the first-derivative test of `certify_local_extremum` presumes continuity.
  At a jump of sign / Heaviside / atan2 / acot both one-sided derivatives can point "up" while a one-sided limit lies
  below the value: x**2 + sign(x) has no local minimum at 0 (the left limit is -1 < f(0) = 0), yet 'local_min 0' was
  CORRECT. The derivative test now runs only on an f built from functions continuous on their real domain (an allow
  list); a jump point of sign / Heaviside / atan2 / acot is classified by its one-sided limits and one-sided slopes
  together; anything else (floor, gamma, an unknown function) abstains.
* YO-T2-4 (in scope, false acceptance): 'muhtemel', 'olası', 'mümkün' and 'tahmin edilen' after a value were on the
  allow list, so '5 muhtemel' was CORRECT while '5 muhtemelen' was UNKNOWN. A likelihood word is a doubt unless it is
  part of a range or count phrase ('olası en büyük değer', '36 olası durum'); 'muhtemel en büyük' (the likely
  maximum) is a doubt.
* YO-T2-6 (in scope, false acceptance): 'radyan' and 'rad' were dropped as prose, so '30 radyan' took the plain reading
  of an IR value that may be in degrees (EK 8). A radian word is dropped only when the IR is proved to be in radians.
* YO-T2-5 (artificial, false acceptance): the domain prefixes of SA-RK-2 ('Tanım kümesi ∅', 'T.K. = ∅', 'D(f) = ∅')
  read as the empty solution set in every task; now only in domain_of.
* SS2-YO-2 (artificial, false acceptance, fixed because it was cheap): the [0, 2π) reading of arg in a pointwise task
  read the sign of the imaginary part at the point and assumed it held nearby; with sign/floor the left limit of
  arg(1 + (sign(x) + 1/2)*I) at 0 took the wrong branch and the (-π, π] value was CORRECT. The local reading now
  needs an imaginary part built from continuous functions.

The milestone review panel of the same day (three independent reviewers, DECISIONS §95 item 13) found more of the
same kind, also present on 588c930, and they are fixed and pinned here:

* a degree word on a value proved to be in radians ('pi/6 derece' for asin(1/2) is pi**2/1080, not pi/6);
* doubt phrases the allow list still dropped ('5 olasılıkla', '5 büyük olasılıkla', '5 muhtemel durum', '5 gibi',
  '5 olabilecek değer', '5 alabileceği değer', '5 olası durumdur', '5 olası en az', '5 mümkün olan en fazla');
* 'olası en büyük': TDK reads 'olası' as 'muhtemel', so '5 olası en büyük değer' may say "probably the largest";
  it is UNKNOWN now (a correction of §95 item 2, which had kept it CORRECT). The range phrases kept are 'mümkün
  olan en büyük', 'olabilecek en büyük', 'alabileceği en büyük';
* prefixes of the empty set: any single letter was read as the solution set ('D = ∅', 'T = ∅', 'f = ∅', 'G = ∅'
  beside the empty solution set of sqrt(x) = -1), and in domain_of the solution-set prefix and the words about roots
  ('Ç.K. = ∅', 'Çözüm yok', 'Fonksiyonun kökü yoktur') were read as an empty domain;
* the continuity test of the extremum certificate looked at function nodes only: 0**(x**2) + x**2 (1 at 0, x**2
  around it) passed it, and its local maximum 1 at 0 was refuted. The three continuity lists of the verifier are one
  module now (`mathverify.continuity`), applied to the whole expression tree.
"""
import pytest
import sympy as sp

from mathverify.certify.extremum import certify_local_extremum
from mathverify.continuity import continuous_where_real
from mathverify.verifier import verify

X = {"name": "x", "domain": "real"}


def _ir(kind, params, shape="scalar", options=None, givens=()):
    d = {"task": {"kind": kind, "params": params}, "vars": [X], "givens": list(givens), "answer_shape": shape}
    if options is not None:
        d["options"] = options
    return d


def _sol(payload, kind="value", option=None):
    ca = {"kind": kind, "payload": payload}
    if option is not None:
        ca["option"] = option
    return {"claimed_answer": ca, "steps": []}


def _flags(r):
    return {f for la in r.layers for f in (la.flags or [])} | set(r.flags)


def _ext(f, which, claim):
    return verify(_ir("extremum", {"f": f, "var": "x", "which": which}), _sol(claim)).verdict


# ---- SS2-YO-1 -----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("f, which, claim", [
    ("x**2 + sign(x)", "local_min", "0"),             # left limit -1 < f(0) = 0: no local minimum at 0
    ("x**2 - sign(x)", "local_min", "0"),             # right limit -1 < f(0) = 0
    ("Abs(x) + sign(x)", "local_min", "0"),           # left limit -1 < f(0) = 0
    ("(x - 1)**2 + 2*sign(x - 1)", "local_min", "0"),
])
def test_ss2yo1_a_jump_point_is_no_local_extremum_by_the_derivative_test_alone(f, which, claim):
    assert _ext(f, which, claim) != "CORRECT", f


@pytest.mark.parametrize("f, which, claim", [
    ("x*sign(x)", "local_min", "0"),                  # = |x|: continuous, a true local minimum (control)
    ("x**3 - 3*x", "local_min", "-2"),                # smooth (control)
    ("x**3 - 3*x", "local_max", "2"),                 # smooth (control)
])
def test_ss2yo1_control_continuous_extrema_stay_certified(f, which, claim):
    assert _ext(f, which, claim) == "CORRECT", f


def test_ss2yo1_control_a_wrong_local_value_is_still_refuted():
    assert _ext("x**3 - 3*x", "local_min", "-3") == "INCORRECT"


@pytest.mark.parametrize("f, which, claim", [
    ("floor(x) + x**2", "local_min", "0"), ("x**2 + frac(x)", "local_min", "0"), ("ceiling(x)", "local_max", "1"),
    ("x**2 + gamma(x)", "local_min", "0"),
])
def test_ss2yo1_a_function_off_the_continuity_list_abstains(f, which, claim):
    assert _ext(f, which, claim) == "UNKNOWN", f


def test_ss2yo1_heaviside_jump_is_never_confirmed():
    # The parser reads no Heaviside, so through `verify` this is UNKNOWN by a parse error; the certificate itself is
    # called below. Heaviside(0) is a convention (1/2 in SymPy): x**2 + Heaviside(x) jumps from 0 to 1 at 0, its value
    # 1/2 lies between the one-sided limits, so 0 is neither a local minimum nor a local maximum.
    assert _ext("x**2 + Heaviside(x)", "local_min", "0") != "CORRECT"
    x = sp.Symbol("x", real=True)
    for which, claim in (("local_min", sp.Rational(1, 2)), ("local_max", sp.Rational(1, 2))):
        ok, ev = certify_local_extremum(x**2 + sp.Heaviside(x), x, sp.Interval(-1, 1), which, claim)
        assert ok is not True, (which, ev)


def test_ss2yo1_acot_jump_is_classified_by_the_certificate():
    # SymPy's acot jumps at 0: its left limit is -pi/2, acot(0) = pi/2 its right limit. acot(x) + x**2 decreases on
    # (0, 0.38) and lies near -pi/2 on the left of 0, so f(0) = pi/2 IS a local maximum, found by the one-sided test;
    # the left limit -pi/2 is no value f takes, so it is no local minimum. The parser maps acot to arccot, so only the
    # certificate meets SymPy's acot.
    x = sp.Symbol("x", real=True)
    ok, ev = certify_local_extremum(sp.acot(x) + x**2, x, sp.Interval(-1, 1), "local_max", sp.pi / 2)
    assert ok is True, ev
    ok, ev = certify_local_extremum(sp.acot(x) + x**2, x, sp.Interval(-1, 1), "local_min", -sp.pi / 2)
    assert ok is not True, ev


def test_ss2yo1_a_power_with_a_variable_exponent_abstains():
    # 0**(x**2) is 1 at 0 and 0 around it: 0**(x**2) + x**2 has the local maximum 1 at 0. Read as continuous it was
    # refuted (math panel of 10 Dec 2026, finding 6); the classification now abstains.
    x = sp.Symbol("x", real=True)
    ok, ev = certify_local_extremum(sp.Pow(0, x**2, evaluate=False) + x**2, x, sp.Interval(-1, 1), "local_max", 1)
    assert ok is None, ev


@pytest.mark.parametrize("e, cont", [
    ("x**2 + sin(x)", True), ("sqrt(x) + log(x)", True), ("2**x + exp(-x)", True), ("acsc(x) + sech(x)", True),
    ("Abs(x - 1) + Max(x, 0)", True), ("sign(x)", False), ("floor(x)", False), ("acot(x)", False),
    ("0**(x**2)", False), ("x**x", False), ("Derivative(f(x), x)", False), ("Integral(x, (x, 0, y))", False),
    ("x + I", False), ("Piecewise((1, x > 0), (0, True))", False), ("f(x)", False),
])
def test_continuity_one_allow_list_over_the_whole_tree(e, cont):
    from sympy.parsing.sympy_parser import parse_expr
    expr = parse_expr(e, evaluate=False) if e.startswith("0**") else sp.sympify(e)
    assert continuous_where_real(expr) is cont, e


# ---- YO-T2-4 ------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("p", ["5 muhtemel", "5 (muhtemel)", "5 muhtemel cevaptır", "5 muhtemel değerdir",
                               "5 (tahmin edilen değer)", "5 tahmin edilen değerdir", "5 olası", "5 olası cevap",
                               "5 mümkün", "5, muhtemel", "5 muhtemel en büyük değer", "5 tahmini", "5 galiba",
                               "5 sanırım",
                               # math panel of 10 Dec 2026, findings 2 and 3
                               "5 (olası en büyük değer)", "5 olası en büyük değerdir", "5 olasılıkla",
                               "5 büyük olasılıkla", "5 yüksek ihtimalle", "5 muhtemel durum", "5 muhtemel durumdur",
                               "5 muhtemel sonuç vardır", "5 olası durumdur", "5 olabilecek", "5 olabilecek değer",
                               "5 alabileceği değer", "5 gibi", "5 olası en az", "5 mümkün olan en fazla"])
def test_yot24_a_likelihood_word_after_the_value_is_a_doubt(p):
    r = verify(_ir("evaluate", {"expr": "2 + 3"}), _sol(p))
    assert r.verdict == "UNKNOWN", (p, r.verdict, _flags(r))


@pytest.mark.parametrize("p", ["5 mümkün olan en büyük değerdir", "5 olasılık", "5 alabileceği en büyük değerdir",
                               "5 olabilecek en büyük değerdir", "5 olası durum vardır", "5 olası sonuç vardır",
                               "5 olası sonuç sayısıdır", "5 beklendiği gibi", "5 cevaptır", "5 kesinlikle"])
def test_yot24_control_range_and_count_phrases_are_still_cleaned(p):
    assert verify(_ir("evaluate", {"expr": "2 + 3"}), _sol(p)).verdict == "CORRECT", p
    assert verify(_ir("evaluate", {"expr": "2 + 4"}), _sol(p)).verdict == "INCORRECT", p


# ---- YO-T2-6 ------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("p", ["30 radyan", "30 rad"])
def test_yot26_a_radian_word_on_an_unproved_unit_is_unread(p):
    # x + 2x + 3x = 180: the IR value 30 is a count of degrees; 30 rad is 1718.87°.
    q = _ir("evaluate", {"expr": "x"}, givens=["x + 2*x + 3*x = 180"])
    assert verify(q, _sol(p)).verdict == "UNKNOWN", p


@pytest.mark.parametrize("p", ["pi/6 derece", "pi/6 derecedir", "pi/6 degrees"])
def test_yot26_a_degree_word_on_a_proved_radian_value_is_unread(p):
    # asin(1/2) is pi/6 radians; 'pi/6 derece' is pi**2/1080 radians (math panel of 10 Dec 2026, finding 1)
    assert verify(_ir("evaluate", {"expr": "asin(1/2)"}), _sol(p)).verdict != "CORRECT", p


def test_yot26_control_a_radian_word_on_a_proved_radian_value_is_read():
    q = _ir("evaluate", {"expr": "asin(1/2)"})
    assert verify(q, _sol("pi/6 radyan")).verdict == "CORRECT"
    assert verify(q, _sol("pi/3 radyan")).verdict == "INCORRECT"


# ---- YO-T2-5 ------------------------------------------------------------------------------------------------------

_DOMAIN_OPTIONS = ["Tanım kümesi ∅", "T.K. = ∅", "TK = ∅", "D(f) = ∅", "Tanım kümesi boş kümedir", "Df = ∅"]


@pytest.mark.parametrize("d", _DOMAIN_OPTIONS)
def test_yot25_a_domain_statement_is_no_empty_solution_set(d):
    q = _ir("solve_equation", {"var": "x", "equation": "sqrt(x) = -1"}, shape="set",
            options={"A": "{-1, 1}", "B": "{1}", "C": "{0}", "D": d, "E": "{2}"})
    assert verify(q, _sol(None, "set", option="D")).verdict != "CORRECT", d
    assert verify(q, _sol("∅", "set", option="D")).verdict != "CORRECT", d


@pytest.mark.parametrize("d", _DOMAIN_OPTIONS)
def test_yot25_control_the_same_words_answer_a_domain_question(d):
    q = _ir("domain_of", {"expr": "sqrt(-x**2 - 1)", "var": "x"}, shape="set",
            options={"A": "ℝ", "B": "[-1, 1]", "C": "(0, ∞)", "D": d, "E": "{0}"})
    assert verify(q, _sol(None, "set", option="D")).verdict == "CORRECT", d
    assert verify(q, _sol("∅", "set", option="D")).verdict == "CORRECT", d


@pytest.mark.parametrize("d", ["D = ∅", "T = ∅", "f = ∅", "G = ∅", "y = ∅"])
def test_yot25_a_single_letter_other_than_the_variable_names_no_solution_set(d):
    # math panel of 10 Dec 2026, finding 4: any letter was read as the solution set
    q = _ir("solve_equation", {"var": "x", "equation": "sqrt(x) = -1"}, shape="set",
            options={"A": "{-1, 1}", "B": "{1}", "C": "{0}", "D": d, "E": "{2}"})
    assert verify(q, _sol(None, "set", option="D")).verdict != "CORRECT", d


@pytest.mark.parametrize("d", ["Ç.K. = ∅", "ÇK = ∅", "Çözüm kümesi ∅", "Çözüm yok", "Fonksiyonun kökü yoktur",
                               "Gerçek kökü yoktur"])
def test_yot25_solution_words_answer_no_domain_question(d):
    # the domain of sqrt(-x**2 - 1) is empty, but these options speak of solutions or roots (finding 4)
    q = _ir("domain_of", {"expr": "sqrt(-x**2 - 1)", "var": "x"}, shape="set",
            options={"A": "ℝ", "B": "[-1, 1]", "C": "(0, ∞)", "D": d, "E": "{0}"})
    assert verify(q, _sol(None, "set", option="D")).verdict != "CORRECT", d


@pytest.mark.parametrize("d", ["Çözüm kümesi boş kümedir.", "ÇK = ∅", "Gerçek kökü yoktur", "x ∈ ∅", "S = ∅",
                               "∅", "Boş küme"])
def test_yot25_control_solution_set_words_still_read_as_empty(d):
    q = _ir("solve_equation", {"var": "x", "equation": "x**2 + 4 = 0"}, shape="set",
            options={"A": "{-2, 2}", "B": "{2}", "C": "{-2}", "D": "{0}", "E": d})
    assert verify(q, _sol(None, "set", option="E")).verdict == "CORRECT", d


# ---- SS2-YO-2 -----------------------------------------------------------------------------------------------------

def _lim(expr, side):
    return _ir("limit", {"expr": expr, "var": "x", "to": "0", "side": side}, shape="dne_or_scalar")


@pytest.mark.parametrize("expr", ["arg(1 + (sign(x) + 1/2)*I)", "arg(1 + (floor(x) + 1/2)*I)"])
@pytest.mark.parametrize("claim", ["-atan(1/2)", "2*pi - atan(1/2)"])
def test_ss2yo2_a_jumping_imaginary_part_leaves_the_branch_to_the_convention(expr, claim):
    # on (-1, 0) the imaginary part is -1/2: -atan(1/2) in (-pi, pi], 2*pi - atan(1/2) in [0, 2*pi)
    assert verify(_lim(expr, "-"), _sol(claim)).verdict == "UNKNOWN", (expr, claim)


def test_ss2yo2_control_the_side_where_both_readings_agree_is_certified():
    assert verify(_lim("arg(1 + (sign(x) + 1/2)*I)", "+"), _sol("atan(3/2)")).verdict == "CORRECT"


def test_ss2yo2_control_a_continuous_imaginary_part_is_read_at_the_point():
    q = _ir("limit", {"expr": "arg(1 + (x + 1)*I)", "var": "x", "to": "0"}, shape="dne_or_scalar")
    assert verify(q, _sol("pi/4")).verdict == "CORRECT"
