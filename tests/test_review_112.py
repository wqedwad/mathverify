"""DECISIONS §112: the trigonometry class of the real exam sample (P1), on synthetic items of the shapes it failed on.

The real items are not in the repository; what the verifier said about them is (DECISIONS §112):
  (i)   the target depends on the solutions of a trigonometric equation on an interval; z3 has no `cos`
        (`z3_unsupported`) and the algebra route stopped at `solution_set_not_proved_complete`;
  (ii)  a target with pi in it and the same incompleteness; at e1b716a the optional target-value certificate then
        timed out (`cas_timeout`) and the option counted as an infrastructure failure, the item as not measured;
  (iii) `trig_solve` whose equation SymPy's solveset does not solve (no other flag);
  (iv)  an IR with a sum-to-product transformation read as contradictory (`ir_inconsistent`).

Every synthetic item below names the form it imitates (`mimics`). Each is checked twice, independently: the verifier
(each option answer-only, as `harness.run_p1.verify_options` measures the real items) and a brute-force numeric oracle
written here (a dense grid and high-precision root refinement with mpmath, nothing of the verifier), which must pick
the same key. The hard gate: no option the oracle calls wrong is CORRECT."""
from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path

import mpmath as mp
import pytest
import sympy as sp

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from harness.run_p1 import option_infra, optional_timeouts, verify_options  # noqa: E402
from mathverify.certify import target_value as tv  # noqa: E402
from mathverify.equiv.numeric import cyclotomic_zero_test  # noqa: E402
from mathverify.normalize.parse import preclean  # noqa: E402
from mathverify.sandbox import pool  # noqa: E402
from mathverify.sandbox.exactsets import class_solveset  # noqa: E402

C, I, U = "CORRECT", "INCORRECT", "UNKNOWN"
LETTERS = "ABCDE"


def _var(name, *cons, domain="real"):
    return {"name": name, "domain": domain, "constraints": list(cons)}


def _ir(kind, params, vars_, givens, options, shape="scalar"):
    return {"task": {"kind": kind, "params": params}, "vars": vars_, "givens": givens, "answer_shape": shape,
            "options": dict(zip(LETTERS, options)), "level": "AYT", "topic": "trigonometri"}


@dataclass
class Item:
    """One synthetic question. `eq` is the equation's lhs - rhs as the oracle reads it (x in the units of the
    interval), `lo`/`hi` and `closed` its interval, `poles` the expressions whose zeros are no point of the equation
    (the denominators as written), `ask` what the options are: 'value' (the target at the solutions, `target`),
    'count', 'set' (the solution set). `key` is the letter the oracle must find; `expect` the verdicts the verifier
    must give (default: key CORRECT, every other option INCORRECT or UNKNOWN)."""
    mimics: str
    ir: dict
    eq: str
    lo: str
    hi: str
    closed: tuple = (False, False)
    ask: str = "value"
    target: str = "x"
    key: str = "A"
    poles: tuple = ()
    expect: dict = field(default_factory=dict)


X_OPEN = lambda lo, hi: [_var("x", f"x > {lo}", f"x < {hi}")]   # noqa: E731

ITEMS: dict[str, Item] = {
    # ---- (i): the target at the solution of a mixed-frequency equation on an interval ----
    "i_sin2x_cos_x": Item("i", _ir("evaluate", {"expr": "x"}, X_OPEN(0, "pi/2"), ["sin(2*x) = cos(x)"],
                                    ["pi/6", "pi/3", "pi/4", "pi/12", "pi/2"]),
                          "sin(2*x) - cos(x)", "0", "pi/2"),
    "i_cos2x_sin_obtuse": Item("i", _ir("evaluate", {"expr": "cos(x)"}, X_OPEN("pi/2", "pi"),
                                        ["cos(2*x) + 3*sin(x) = 2"],
                                        ["sqrt(3)/2", "-sqrt(3)/2", "-1/2", "1/2", "0"]),
                               "cos(2*x) + 3*sin(x) - 2", "pi/2", "pi", target="cos(x)", key="B"),
    "i_cos_sq_sin_third_quadrant": Item("i", _ir("evaluate", {"expr": "tan(x)"}, X_OPEN("pi", "3*pi/2"),
                                                 ["2*cos(x)**2 + sin(x) - 1 = 0"],
                                                 ["-sqrt(3)/3", "sqrt(3)", "sqrt(3)/3", "1", "-sqrt(3)"]),
                                        "2*cos(x)**2 + sin(x) - 1", "pi", "3*pi/2", target="tan(x)", key="C"),
    "i_two_solutions_one_value": Item("i", _ir("evaluate", {"expr": "tan(x) + 1/tan(x)"}, X_OPEN(0, "pi/2"),
                                               ["sin(x)*cos(x) = 1/4"], ["2", "4", "1/2", "8", "1"]),
                                      "sin(x)*cos(x) - 1/4", "0", "pi/2", target="tan(x) + 1/tan(x)", key="B"),
    "i_degrees": Item("i", _ir("evaluate", {"expr": "x"}, X_OPEN(0, 90), ["sin(2*x°) = cos(x°)"],
                               ["60", "30", "pi/6", "45", "15"]),
                      "sin(2*x*pi/180) - cos(x*pi/180)", "0", "90", key="B"),
    # ---- (ii): pi in the target, and the solution set must be listed on the interval ----
    "ii_pi5_target": Item("ii", _ir("evaluate", {"expr": "sin(x)*cos(x + pi/5)"}, X_OPEN(0, "pi/2"),
                                    ["sin(x) + cos(2*x) = 1"],
                                    ["cos(11*pi/30)/2", "sin(11*pi/30)/2", "cos(pi/30)/2", "1/2", "sqrt(3)/4"]),
                          "sin(x) + cos(2*x) - 1", "0", "pi/2", target="sin(x)*cos(x + pi/5)"),
    "ii_shift_pi3": Item("ii", _ir("evaluate", {"expr": "x + pi/3"}, X_OPEN(0, "pi/2"), ["sin(2*x) = cos(x)"],
                                   ["2*pi/3", "pi/2", "pi/3", "5*pi/6", "pi"]),
                         "sin(2*x) - cos(x)", "0", "pi/2", target="x + pi/3", key="B"),
    "ii_triple_angle_pi4": Item("ii", _ir("evaluate", {"expr": "sin(3*x + pi/4)"}, X_OPEN(0, "pi/2"),
                                          ["2*sin(x)**2 + 3*cos(x) = 3"],
                                          ["sqrt(2)/2", "-1/2", "1/2", "-sqrt(2)/2", "1"]),
                                "2*sin(x)**2 + 3*cos(x) - 3", "0", "pi/2", target="sin(3*x + pi/4)", key="D"),
    "ii_x_over_pi": Item("ii", _ir("evaluate", {"expr": "x/pi"}, X_OPEN("pi/2", "2*pi"),
                                   ["2*cos(x)**2 - sin(x) - 1 = 0"], ["5/6", "7/6", "3/2", "1/6", "11/6"]),
                         "2*cos(x)**2 - sin(x) - 1", "pi/2", "2*pi", target="x/pi",
                         # two solutions there (5pi/6, 3pi/2): x/pi is not single, nothing is CORRECT
                         expect={L: U for L in LETTERS}, key=""),
    # ---- (iii): trig_solve, the set on a window and the general solution ----
    "iii_window_four": Item("iii", _ir("trig_solve", {"var": "x", "interval": "[0, 2*pi]"}, [_var("x")],
                                       ["sin(2*x) = cos(x)"],
                                       ["{pi/6, pi/2, 5*pi/6, 3*pi/2}", "{pi/6, 5*pi/6}", "{pi/2, 3*pi/2}",
                                        "{pi/6, pi/2, 5*pi/6}", "{pi/3, pi/2, 2*pi/3, 3*pi/2}"], "set"),
                            "sin(2*x) - cos(x)", "0", "2*pi", (True, True), ask="set"),
    "iii_families_meet_at_ends": Item("iii", _ir("trig_solve", {"var": "x", "interval": "[0, 2*pi]"}, [_var("x")],
                                                 ["cos(2*x) = cos(x)"],
                                                 ["{0, 2*pi/3, 4*pi/3}", "{0, 2*pi/3, 4*pi/3, 2*pi}", "{2*pi/3, 4*pi/3}",
                                                  "{0, pi/3, 2*pi/3, 4*pi/3, 2*pi}", "{0, pi, 2*pi}"], "set"),
                                      "cos(2*x) - cos(x)", "0", "2*pi", (True, True), ask="set", key="B"),
    "iii_tan_cot": Item("iii", _ir("trig_solve", {"var": "x", "interval": "(0, pi)"}, [_var("x")],
                                   ["tan(x) + cot(x) = 4"],
                                   ["{pi/6, pi/3}", "{pi/12}", "{pi/12, 5*pi/12}", "{pi/12, 5*pi/12, 7*pi/12}",
                                    "{5*pi/12}"], "set"),
                        "tan(x) + 1/tan(x) - 4", "0", "pi", ask="set", key="C", poles=("cos(x)", "sin(x)")),
    "iii_general": Item("iii", _ir("trig_solve", {"var": "x"}, [_var("x")], ["2*sin(x)**2 + 3*cos(x) = 0"],
                                   ["{2*pi/3 + 2*k*pi, 4*pi/3 + 2*k*pi}", "{2*pi/3 + 2*k*pi}",
                                    "{pi/3 + 2*k*pi, 5*pi/3 + 2*k*pi}", "{2*pi/3 + k*pi}", "{4*pi/3 + 2*k*pi}"], "set"),
                        "2*sin(x)**2 + 3*cos(x)", "0", "2*pi", (True, False), ask="set"),
    # ---- count of solutions on an interval ----
    "count_four": Item("i", _ir("count_roots", {"expr": "sin(2*x) - cos(x)", "var": "x", "lo": "0", "hi": "2*pi"},
                                [_var("x")], [], ["2", "3", "4", "5", "6"], "count"),
                       "sin(2*x) - cos(x)", "0", "2*pi", (True, True), ask="count", key="C"),
    "count_ends_closed": Item("i", _ir("count_roots", {"expr": "sin(x) + cos(2*x) - 1", "var": "x", "lo": "0",
                                                       "hi": "2*pi"}, [_var("x")], [], ["3", "4", "5", "6", "2"],
                                     "count"),
                              "sin(x) + cos(2*x) - 1", "0", "2*pi", (True, True), ask="count", key="C"),
    "count_ends_open": Item("i", _ir("count_roots", {"expr": "sin(x) + cos(2*x) - 1", "var": "x", "lo": "0",
                                                     "hi": "2*pi"}, [_var("x", "x > 0", "x < 2*pi")], [],
                                    ["3", "4", "5", "6", "2"], "count"),
                            "sin(x) + cos(2*x) - 1", "0", "2*pi", ask="count"),
    "count_degrees": Item("i", _ir("count_roots", {"expr": "sin(2*x°) - cos(x°)", "var": "x", "lo": "0",
                                                   "hi": "360"}, [_var("x")], [], ["2", "3", "4", "5", "6"], "count"),
                          "sin(2*x*pi/180) - cos(x*pi/180)", "0", "360", (True, True), ask="count", key="C"),
    "count_triple": Item("i", _ir("count_roots", {"expr": "sin(3*x) - sin(x)", "var": "x", "lo": "0", "hi": "pi"},
                                  [_var("x")], [], ["2", "3", "4", "5", "6"], "count"),
                         "sin(3*x) - sin(x)", "0", "pi", (True, True), ask="count", key="C"),
    # ---- traps ----
    # x = 3*pi/2 makes sin x = -1 but tan x has no value there: no solution at all
    "trap_tan_pole": Item("trap", _ir("count_roots", {"expr": "tan(x)*cos(x) + 1", "var": "x", "lo": "0",
                                                      "hi": "2*pi"}, [_var("x")], [], ["1", "0", "2", "3", "4"],
                                      "count"),
                          "tan(x)*cos(x) + 1", "0", "2*pi", (True, True), ask="count", key="B", poles=("cos(x)",)),
    # -2*(sin x - 1)**2: one double root, counted once
    "trap_double_root": Item("trap", _ir("count_roots", {"expr": "cos(2*x) + 4*sin(x) - 3", "var": "x", "lo": "0",
                                                         "hi": "2*pi"}, [_var("x")], [], ["2", "0", "1", "3", "4"],
                                         "count"),
                             "cos(2*x) + 4*sin(x) - 3", "0", "2*pi", (True, True), ask="count", key="C"),
    # cos 2x = cos x: the families 2k*pi and 2k*pi/3 meet at 0 and 2*pi; counted once each
    "trap_families_meet": Item("trap", _ir("count_roots", {"expr": "cos(2*x) - cos(x)", "var": "x", "lo": "0",
                                                           "hi": "2*pi"}, [_var("x")], [], ["6", "5", "3", "4", "2"],
                                           "count"),
                               "cos(2*x) - cos(x)", "0", "2*pi", (True, True), ask="count", key="D"),
    # the solution x = pi/2 is the open interval's end: left out
    "trap_end_open": Item("trap", _ir("evaluate", {"expr": "x"}, X_OPEN(0, "pi/2"), ["cos(x)*(2*sin(x) - 1) = 0"],
                                      ["pi/6", "pi/2", "pi/3", "0", "pi/4"]),
                          "cos(x)*(2*sin(x) - 1)", "0", "pi/2"),
    # the same end closed: two solutions, x is not single
    "trap_end_closed": Item("trap", _ir("evaluate", {"expr": "x"}, [_var("x", "x > 0", "x <= pi/2")],
                                        ["cos(x)*(2*sin(x) - 1) = 0"], ["pi/6", "pi/2", "pi/3", "0", "pi/4"]),
                            "cos(x)*(2*sin(x) - 1)", "0", "pi/2", (False, True),
                            expect={L: U for L in LETTERS}, key=""),
    # degrees and radians mixed: the interval and the options count in degrees; pi/6 is the radian value of 30
    "trap_degree_radian": Item("trap", _ir("evaluate", {"expr": "x"}, [_var("x", "x > 90", "x < 180")],
                                           ["2*sin(x°)**2 + 3*cos(x°) = 0"],
                                           ["2*pi/3", "120", "60", "150", "135"]),
                               "2*sin(x*pi/180)**2 + 3*cos(x*pi/180)", "90", "180", key="B"),
    # ---- (v) tan x = k, sin x + cos x = k: another expression's value (the target-value certificate) ----
    "v_tan_acute": Item("v", _ir("evaluate", {"expr": "sin(2*x)"}, X_OPEN(0, "pi/2"), ["tan(x) = 2"],
                                 ["4/5", "2/5", "-4/5", "3/5", "1"]),
                        "tan(x) - 2", "0", "pi/2", target="sin(2*x)", poles=("cos(x)",)),
    "v_sum_cubes": Item("v", _ir("evaluate", {"expr": "sin(x)**3 + cos(x)**3"}, X_OPEN(0, "2*pi"),
                                 ["sin(x) + cos(x) = 1/2"], ["11/16", "-11/16", "3/8", "13/16", "1/2"]),
                        "sin(x) + cos(x) - 1/2", "0", "2*pi", target="sin(x)**3 + cos(x)**3"),
    "v_cos_double_periodic": Item("v", _ir("evaluate", {"expr": "cos(2*x)"}, [_var("x")], ["tan(x) = 3"],
                                           ["-4/5", "4/5", "3/5", "-3/5", "1/2"]),
                                  "tan(x) - 3", "0", "2*pi", target="cos(2*x)", poles=("cos(x)",)),
    "v_trap_two_values": Item("v", _ir("evaluate", {"expr": "sin(x)"}, X_OPEN(0, "2*pi"), ["sin(x) + cos(x) = 1/2"],
                                       ["(1 + sqrt(7))/4", "(1 - sqrt(7))/4", "1/2", "1/4", "sqrt(7)/4"]),
                              "sin(x) + cos(x) - 1/2", "0", "2*pi", target="sin(x)",
                              expect={L: U for L in LETTERS}, key=""),
    # ---- special angles in degrees, sums and products (closed values) ----
    "deg_sin_product": Item("iv", _ir("evaluate", {"expr": "sin(20°)*sin(40°)*sin(80°)"}, [], [],
                                      ["sqrt(3)/8", "1/8", "sqrt(3)/4", "3/8", "1/4"]),
                            "", "", "", ask="closed", target="sin(pi/9)*sin(2*pi/9)*sin(4*pi/9)"),
    "deg_cos_product": Item("iv", _ir("evaluate", {"expr": "cos(20°)*cos(40°)*cos(80°)"}, [], [],
                                      ["1/4", "1/8", "sqrt(3)/8", "1/16", "1/2"]),
                            "", "", "", ask="closed", target="cos(pi/9)*cos(2*pi/9)*cos(4*pi/9)", key="B"),
    "deg_tan_product": Item("iv", _ir("evaluate", {"expr": "tan(20°)*tan(40°)*tan(80°)"}, [], [],
                                      ["3", "1", "sqrt(3)/3", "sqrt(3)", "1/3"]),
                            "", "", "", ask="closed", target="tan(pi/9)*tan(2*pi/9)*tan(4*pi/9)", key="D"),
    # ---- (iv): a sum-to-product transformation in the givens ----
    "iv_one_value_written_twice": Item("iv", _ir("evaluate", {"expr": "a"}, [_var("a")],
                                                 ["a = sin(70°) + sin(50°)", "a = sqrt(3)*cos(10°)"],
                                                 ["sqrt(3)*cos(10°)", "2*cos(10°)", "sqrt(3)", "1", "cos(10°)"]),
                                       "", "", "", ask="closed", target="sin(7*pi/18) + sin(5*pi/18)"),
    "iv_identity_given": Item("iv", _ir("evaluate", {"expr": "sin(2*x)"}, X_OPEN(0, "pi"),
                                        ["sin(3*x) + sin(x) = 2*sin(2*x)*cos(x)", "cos(x) = 1/2"],
                                        ["1/2", "sqrt(3)/2", "-sqrt(3)/2", "1", "0"]),
                              "cos(x) - 1/2", "0", "pi", target="sin(2*x)", key="B"),
    "iv_closed_given_true": Item("iv", _ir("evaluate", {"expr": "k"}, [_var("k")],
                                           ["sin(50°) + sin(10°) = k*cos(20°)"], ["1", "2", "sqrt(3)", "1/2", "4"]),
                                 "", "", "", ask="closed", target="(sin(5*pi/18) + sin(pi/18))/cos(pi/9)"),
}


# ------------------------------------------------------------------------------------------------ the oracle
def _mp_fn(src):
    x = sp.Symbol("x", real=True)
    e = sp.sympify(src, locals={"x": x})
    return sp.lambdify(x, e, modules="mpmath"), e, x


def oracle_roots(item: Item, n: int = 6007) -> list:
    """The solutions of `item.eq` on its interval, numerically and independently of the verifier: a grid of n
    cells, every sign change bisected and refined, every local minimum of |f| below 1e-3 refined on f' (a double
    root does not change sign), ends kept where closed and f is 0 there; points where a pole expression is 0 or f is
    not finite dropped; points closer than 1e-12 merged."""
    mp.mp.dps = 40
    f, e, x = _mp_fn(item.eq)
    df = sp.lambdify(x, sp.diff(e, x), modules="mpmath")
    poles = [sp.lambdify(x, sp.sympify(p, locals={"x": x}), modules="mpmath") for p in item.poles]
    lo, hi = mp.mpf(sp.N(sp.sympify(item.lo), 40)), mp.mpf(sp.N(sp.sympify(item.hi), 40))

    def val(t):
        try:
            if any(abs(p(t)) < mp.mpf("1e-25") for p in poles):
                return None
            v = f(t)
            return v if mp.isfinite(v) and abs(mp.im(v)) < mp.mpf("1e-30") else None
        except (ZeroDivisionError, ValueError):
            return None

    grid = [lo + (hi - lo) * k / n for k in range(n + 1)]
    vals = [val(t) for t in grid]
    cands = []
    for k in range(n):
        a, b, va, vb = grid[k], grid[k + 1], vals[k], vals[k + 1]
        if va is None or vb is None:
            continue
        if abs(va) < mp.mpf("1e-30"):
            cands.append(a)
        if mp.sign(mp.re(va)) * mp.sign(mp.re(vb)) < 0:
            try:
                cands.append(mp.findroot(lambda t: mp.re(f(t)), (a, b), solver="bisect"))
            except Exception:  # noqa: BLE001
                cands.append((a + b) / 2)
        if 0 < k < n and vals[k - 1] is not None and abs(va) < mp.mpf("1e-3") and abs(va) <= abs(vals[k - 1]) \
                and abs(va) <= abs(vb):
            # a minimum of |f| between the neighbours: f' changes sign there, bisected on that bracket (a secant
            # step from one point ran off to another critical point and lost the double root of
            # -sin x - 3 sin^2 3x - 3 tan^2 2x + 2 at 3*pi/2)
            left, right = grid[k - 1], b
            try:
                dl, dr = mp.re(df(left)), mp.re(df(right))
                if dl * dr <= 0:
                    cands.append(mp.findroot(lambda t: mp.re(df(t)), (left, right), solver="bisect"))
            except Exception:  # noqa: BLE001
                pass
    for end, closed in ((lo, item.closed[0]), (hi, item.closed[1])):
        v = val(end)
        if closed and v is not None and abs(v) < mp.mpf("1e-30"):
            cands.append(end)
    out = []
    for r in cands:
        r = mp.re(r)
        v = val(r)
        if v is None or abs(v) > mp.mpf("1e-20"):
            continue
        inside = (lo < r < hi) or (item.closed[0] and abs(r - lo) < mp.mpf("1e-25")) or \
                 (item.closed[1] and abs(r - hi) < mp.mpf("1e-25"))
        if not inside and not (lo - mp.mpf("1e-25") <= r <= hi + mp.mpf("1e-25") and
                               ((abs(r - lo) < mp.mpf("1e-25") and item.closed[0]) or
                                (abs(r - hi) < mp.mpf("1e-25") and item.closed[1]))):
            continue
        if not any(abs(r - q) < mp.mpf("1e-12") for q in out):
            out.append(r)
    return sorted(out)


def _num(s):
    s = preclean(s)
    return mp.mpf(sp.N(sp.sympify(s), 40))


def oracle_key(item: Item) -> str:
    """The letter the oracle finds ("" when no option is the answer: a target with several values)."""
    mp.mp.dps = 40
    opts = item.ir["options"]
    if item.ask == "closed":
        v = _num(item.target)
        hits = [L for L in LETTERS if abs(_num(opts[L]) - v) < mp.mpf("1e-25")]
        return hits[0] if len(hits) == 1 else ""
    roots = oracle_roots(item)
    if item.ask == "count":
        hits = [L for L in LETTERS if int(opts[L]) == len(roots)]
        return hits[0] if len(hits) == 1 else ""
    if item.ask == "set":
        if "k" in opts["A"]:                    # a general solution: compared on one period [0, 2*pi)
            k = sp.Symbol("k", integer=True)
            hits = []
            for L in LETTERS:
                fam = [sp.sympify(p, locals={"k": k}) for p in opts[L].strip("{}").split(",")]
                pts = sorted({float(sp.N(p.subs(k, j))) % float(2 * sp.pi) for p in fam for j in range(-3, 4)})
                pts = sorted({round(t, 9) for t in pts if t < float(2 * sp.pi) - 1e-9})
                if pts == sorted({round(float(r), 9) for r in roots if float(r) < float(2 * sp.pi) - 1e-9}):
                    hits.append(L)
            return hits[0] if len(hits) == 1 else ""
        hits = []
        for L in LETTERS:
            pts = sorted(_num(p) for p in opts[L].strip("{}").split(","))
            if len(pts) == len(roots) and all(abs(a - b) < mp.mpf("1e-20") for a, b in zip(pts, roots)):
                hits.append(L)
        return hits[0] if len(hits) == 1 else ""
    g, e, x = _mp_fn(item.target)
    values = []
    for r in roots:
        v = g(r)
        if not any(abs(v - w) < mp.mpf("1e-20") for w in values):
            values.append(v)
    if len(values) != 1:
        return ""
    hits = [L for L in LETTERS if abs(_num(opts[L]) - values[0]) < mp.mpf("1e-20")]
    return hits[0] if len(hits) == 1 else ""


# ------------------------------------------------------------------------------------------------ the exam
_RESULTS: dict[str, dict] = {}


def _verify(name):
    if name not in _RESULTS:
        out, _ = verify_options(ITEMS[name].ir, [])
        _RESULTS[name] = out
    return _RESULTS[name]


@pytest.mark.parametrize("name", list(ITEMS))
def test_oracle_agrees_with_the_written_key(name):
    """The brute-force oracle, which knows nothing of the verifier, finds the key written in the item."""
    assert oracle_key(ITEMS[name]) == ITEMS[name].key


@pytest.mark.parametrize("name", list(ITEMS))
def test_synthetic_exam(name):
    """Each option answer-only: the key CORRECT, every other option INCORRECT or UNKNOWN (no wrong option CORRECT);
    where the target has no single value, all five UNKNOWN. No option is an infrastructure failure."""
    item = ITEMS[name]
    out = _verify(name)
    got = {L: o["verdict"] for L, o in out.items()}
    wrong_correct = [L for L in LETTERS if L != item.key and got[L] == C]
    assert not wrong_correct, (name, got)
    if item.expect:
        assert got == item.expect, (name, got)
    else:
        assert got[item.key] == C, (name, got, out[item.key]["abstained"])
    assert not any(o.get("infra") for o in out.values()), {L: o.get("infra") for L, o in out.items()}


def test_exam_size_and_coverage():
    """At least 25 items, at least three per real form (i)-(iv) and three traps."""
    from collections import Counter
    c = Counter(it.mimics for it in ITEMS.values())
    assert len(ITEMS) >= 25 and all(c[k] >= 3 for k in ("i", "ii", "iii", "iv", "v", "trap")), c


# ------------------------------------------------------------------------------------------------ A1
def test_optional_timeout_is_a_measured_abstention(monkeypatch):
    """(ii) at e1b716a: the target-value certificate ran out of time and the option was an infrastructure failure.
    A time-out inside the optional attempt is now the measured abstention `certificate_timeout`: UNKNOWN, `infra`
    empty, the attempt named in `optional_timeouts`. The real pool runs the call with a tiny time limit."""
    real = tv.sb_run

    def short(fn, *a, timeout=5.0, **k):
        return real(fn, *a, timeout=1e-4 if fn.endswith(":certify_worker") else timeout, **k)
    monkeypatch.setattr(tv, "sb_run", short)
    ir = _ir("evaluate", {"expr": "sin(x)*cos(x)"}, [_var("x")], ["sin(x) + cos(x) = 1/2"],
             ["-3/8", "3/8", "-3/4", "1/4", "-1/4"])
    out, _ = verify_options(ir, [])
    for L, o in out.items():
        assert o["verdict"] == U and o["infra"] == [] and o["optional_timeouts"] == ["target_value"], (L, o)
        assert any(f["optional"] == "target_value" and f["timed_out"] for f in o["sandbox_failures"])


def test_a_needed_computation_timeout_stays_infrastructure(monkeypatch):
    """The algebra route's own solve is needed (no other route decides there): its time-out is still infrastructure."""
    from mathverify.certify import algebra
    real = algebra.sb_run

    def short(fn, *a, timeout=5.0, **k):
        return real(fn, *a, timeout=1e-4 if fn.endswith(":solve_system") else timeout, **k)
    monkeypatch.setattr(algebra, "sb_run", short)
    ir = _ir("evaluate", {"expr": "x + y"}, [_var("x"), _var("y")], ["x**2 + y = 7", "x - y = 1", "x > 0"],
             ["5", "4", "3", "6", "7"])
    out, _ = verify_options(ir, [])
    assert all("cas_timeout" in o["infra"] for o in out.values() if o["verdict"] == U), out


def test_option_infra_rules():
    """Unit: an optional time-out is not infrastructure; a dead or unavailable worker is, optional or not."""
    mk = lambda **k: pool.CasResult(False, **k)  # noqa: E731
    t_opt = mk(timed_out=True, flags=["cas_timeout"], optional="target_value")
    t_need = mk(timed_out=True, flags=["cas_timeout"])
    died = mk(flags=["cas_error", "cas_worker_died"], optional="target_value")
    gone = mk(flags=["cas_error", "sandbox_unavailable"], optional="target_value")
    assert option_infra(None, [t_opt]) == [] and optional_timeouts([t_opt]) == ["target_value"]
    assert option_infra(None, [t_need]) == ["cas_timeout"] and optional_timeouts([t_need]) == []
    assert option_infra(None, [died]) == ["cas_worker_died"]
    assert option_infra(None, [gone]) == ["sandbox_unavailable"]


def test_optional_attempt_marks_only_its_own_calls():
    with pool.failures() as failed:
        with pool.optional_attempt("outer"):
            with pool.optional_attempt("inner"):
                pool._noted(pool.CasResult(False, timed_out=True, flags=["cas_timeout"]))
        pool._noted(pool.CasResult(False, timed_out=True, flags=["cas_timeout"]))
    assert [f.optional for f in failed] == ["outer", ""]


# ------------------------------------------------------------------------------------------------ A2
@pytest.mark.parametrize("expr", [
    "sin(5*pi/18) + sin(7*pi/18) - sqrt(3)*cos(pi/18)",          # sin 50 + sin 70 = sqrt(3) cos 10
    "cos(pi/9)*cos(2*pi/9)*cos(4*pi/9) - 1/8",
    "sin(pi/9)*sin(2*pi/9)*sin(4*pi/9) - sqrt(3)/8",
    "tan(pi/9)*tan(2*pi/9)*tan(4*pi/9) - sqrt(3)",
    "cos(2*pi/7) + cos(4*pi/7) + cos(6*pi/7) + 1/2",
    "1/sin(pi/18) - sqrt(3)/cos(pi/18) - 4",
    "sin(pi/9) + sin(2*pi/9) - sin(4*pi/9)",
])
def test_cyclotomic_zero_test_proves_special_angle_identities(expr):
    assert cyclotomic_zero_test(sp.sympify(expr)) is True


@pytest.mark.parametrize("expr", [
    "sin(pi/9) + sin(2*pi/9) - sin(4*pi/9) + 1/10**30",          # 1e-30 off: never read as 0
    "cos(pi/9) - 9397/10000",
    "sin(37*pi/180) - 3/5",                                        # 'sin 37 = 0.6 alınız': false exactly
    "sqrt(15)*cos(pi/5) - 1",
])
def test_cyclotomic_zero_test_refutes_near_misses(expr):
    assert cyclotomic_zero_test(sp.sympify(expr)) is False


@pytest.mark.parametrize("expr", ["pi - 3", "exp(1) - 2", "sin(1) - 1/2", "sqrt(17) - 4"])
def test_cyclotomic_zero_test_leaves_other_classes(expr):
    assert cyclotomic_zero_test(sp.sympify(expr)) is None


@pytest.mark.parametrize("q", [3, 5, 7, 11, 13])
def test_gauss_sum_signs(q):
    """The square roots in the field are Gauss sums; a wrong sign would prove sqrt(q) = -sqrt(q)."""
    f = sp.cos if q % 4 == 1 else sp.sin
    g = sum(sp.jacobi_symbol(a, q) * f(2 * sp.pi * a / q) for a in range(1, q))
    assert cyclotomic_zero_test(g - sp.sqrt(q)) is True
    assert cyclotomic_zero_test(g + sp.sqrt(q)) is False


def _flags(ir):
    out, _ = verify_options(ir, [])
    return out, {f for o in out.values() for f in o["flags"]}


@pytest.mark.parametrize("givens,why", [
    (["sin(20°) + sin(40°) = sin(70°)", "a = 1"], "a wrong sum-to-product (sin 80 is right)"),
    (["a = sin(70°) + sin(50°)", "a = 2*cos(10°)"], "two values: sqrt(3) cos 10 is right"),
    (["sin(37°) = 3/5", "a = 1"], "an approximation stated as an equality is false exactly"),
])
def test_false_trigonometric_givens_stay_inconsistent(givens, why):
    """Trap: a trigonometric given that is false exactly is still `ir_inconsistent` (five options UNKNOWN)."""
    out, flags = _flags(_ir("evaluate", {"expr": "a"}, [_var("a")], givens, ["1", "2", "0", "3", "4"]))
    assert "ir_inconsistent" in flags and all(o["verdict"] == U for o in out.values()), why


def test_a_radian_lost_in_the_ir_is_inconsistent():
    """Trap: x = 30 with sin x = 1/2 (degrees lost): sin(30 rad) != 1/2, exactly."""
    out, flags = _flags(_ir("evaluate", {"expr": "2*x"}, [_var("x")], ["x = 30", "sin(x) = 1/2"],
                            ["60", "pi/3", "30", "1", "2"]))
    assert "ir_inconsistent" in flags and all(o["verdict"] == U for o in out.values())


def test_a_symbol_degree_mark_is_read():
    """x° was left in the text and the parse raised (a layer exception: infrastructure, the item not measured)."""
    assert preclean("sin(x°)") == "sin(((x)*pi/180))"
    assert preclean("2*x° + 30°") == "2*((x)*pi/180) + ((30)*pi/180)"


# ------------------------------------------------------------------------------------------------ the class itself
@pytest.mark.parametrize("eq,window,count", [
    ("sin(x) + cos(2*x) - 1", (0, 2), 5),
    ("2*sin(x)**2 + 3*cos(x)", (0, 2), 2),
    ("sin(2*x) - cos(x)", (0, 2), 4),
    ("tan(x) + cot(x) - 4", (0, 2), 4),
    ("sin(x + pi/6) - cos(2*x)", (0, 2), 4),
    ("sin(3*x) - sin(x)", (0, 2), 7),
    ("tan(x)*cos(x) + 1", (0, 2), 0),
])
def test_circle_class_sets(eq, window, count):
    x = sp.Symbol("x", real=True)
    st = class_solveset(sp.Eq(sp.sympify(eq, locals={"x": x}), 0), x, sp.Interval(window[0] * sp.pi, window[1] * sp.pi))
    assert isinstance(st, sp.FiniteSet) or st is sp.S.EmptySet, st
    assert len(st) == count
    for p in st:                                   # each point a solution, exactly (cyclotomic or radical values)
        v = sp.sympify(eq, locals={"x": x}).subs(x, p)
        assert abs(sp.N(v, 50)) < 1e-40


def test_circle_class_leaves_identities_and_unread_phases():
    x = sp.Symbol("x", real=True)
    assert class_solveset(sp.Eq(sp.sin(x) ** 2 + sp.cos(x) ** 2 - 1, 0), x, sp.Interval(0, 2 * sp.pi)) is None
    assert class_solveset(sp.Eq(sp.sin(x + sp.pi / 9) - sp.cos(2 * x), 0), x, sp.Interval(0, 2 * sp.pi)) is None
    assert class_solveset(sp.Eq(x * sp.sin(x) - sp.cos(2 * x), 0), x, sp.Interval(0, 2 * sp.pi)) is None


@pytest.mark.parametrize("e", ["Abs(sin(x)) - cos(2*x)", "sqrt(sin(x)) - cos(2*x)/2", "log(sin(x)) + cos(2*x)",
                               "floor(sin(x)) + cos(2*x)", "Max(sin(x), 0) - cos(2*x)", "sin(x)**pi - cos(2*x)"])
def test_circle_class_reads_only_rational_functions_of_the_functions(e):
    """A function of sin x other than a rational one (Abs, a root, log, floor, Max, a real power) is no class (xiii)
    factor: the polynomial reading fails and the factor is left to the other classes (or unsolved)."""
    from mathverify.sandbox.exactsets import _circle_parts
    x = sp.Symbol("x", real=True)
    assert _circle_parts(sp.sympify(e, locals={"x": x}), x) is None
