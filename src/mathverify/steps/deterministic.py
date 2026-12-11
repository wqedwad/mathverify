"""Deterministic step refuter.

For every step of kind `eq` or `compute` with a parseable claim:
  * `compute`: claim `lhs = rhs` where lhs contains an unevaluated operation (Derivative,
    Integral, Limit, Sum) or is plain arithmetic -> evaluate lhs with the CAS and compare
    with rhs (domain-aware). A definite difference => REFUTED.
  * `eq`: claim is a relation that should follow from the premises. Premises are the
    IR givens plus ALL earlier parseable step claims (not only the cited ones, so that
    under-citation is never penalised), the variables' domain constraints and the task's own
    interval (when the premises have an instance inside it). We look for a point that satisfies every premise,
    lies in the problem domain, and violates the claim. Found => REFUTED with that point.
    A claim that restates one of the problem's own objects (the curve of a tangent line) is
    neither checked nor a premise (`_task_objects`).
Outcomes per step: verified | refuted | unknown | skipped. The layer result is `fail`
(hard) only when at least one step is refuted; otherwise `unknown` (never `pass`).
"""
from __future__ import annotations

import re
import time
from contextvars import ContextVar
from enum import Enum
from typing import Any

import sympy as sp
from sympy import S, Eq, Or, And

from ..certify.base import Ctx, Timer, result, unknown
from ..certify.domain import relation_holds_at, in_domain
from ..equiv import answers_equivalent
from ..equiv.random_point import sample_points
from ..normalize.parse import ParseError, parse_answer, parse_relation, UndeclaredSymbolError, _refuse_reversed_ranges
from ..sandbox import run as sb_run
from ..sandbox.pool import failures as sandbox_failures

LAYER = "steps.refute"

_IN_SET = re.compile(r"^\s*([A-Za-z_]\w*)\s+in\s+(\{.*\})\s*$")

# Seconds one step may spend re-checking itself on the premises (solving them, sampling their region,
# searching a counterexample there). A step over a cubic premise with three real roots spent 120-390 s
# sampling a set of radicals in-process (fourth audit, D4-ADIM-F). Checked between the expensive calls;
# past it the step is unknown (`step_time_budget_exceeded`).
_STEP_BUDGET = 60.0
_deadline: ContextVar[float | None] = ContextVar("mathverify_step_deadline", default=None)


class _OutOfTime(BaseException):
    """The step's time budget ran out. A BaseException, so that no `except Exception` on the way, which
    keeps the identity check's refutation when a re-check fails, turns it into a refutation."""


def _tick() -> None:
    d = _deadline.get()
    if d is not None and time.monotonic() > d:
        raise _OutOfTime()


# A solution's steps together get this many seconds; past it the remaining steps are unknown without a check
# (`solution_time_budget_exceeded`). A comparison of two sides runs in the sandbox for at most
# _COMPARE_TIMEOUT seconds (and never past the step's budget): its numerics (adaptive evalf of
# 1 + 2*exp(-exp(exp(x))) against (1 + exp(-exp(exp(x))))**2) held the GIL for 400 s and more in one call,
# which no check between calls can stop (d4g review S8, S11, S12).
_SOLUTION_BUDGET = 300.0
_COMPARE_TIMEOUT = 40.0


def _sandboxed_equivalent(a, b, shape, domain, seed):
    """`answers_equivalent` in the sandbox's worker. Its own CAS calls run inline there (the worker is a
    daemon and starts no worker of its own); the caller's timeout bounds them all."""
    import os
    os.environ["MATHVERIFY_SANDBOX"] = "inline"
    return answers_equivalent(a, b, shape=shape, domain=domain, seed=seed)


def _equivalent(a, b, ctx: Ctx, shape: str, domain=None) -> tuple[bool | None, dict]:
    _tick()
    d = _deadline.get()
    timeout = _COMPARE_TIMEOUT if d is None else max(1.0, min(_COMPARE_TIMEOUT, d - time.monotonic()))
    r = sb_run("mathverify.steps.deterministic:_sandboxed_equivalent", a, b, shape, domain, ctx.seed,
               timeout=timeout)
    if not r.ok:
        return None, {"error": f"comparison_not_finished: {str(r.error)[:160]}", "timed_out": bool(r.timed_out)}
    return r.value


# Heads under which an expression is analytic on the complex plane minus a discrete set: entire functions,
# meromorphic ones, sums, products, integer powers, powers of a positive constant. The class is closed
# under composition, and minus a discrete set the plane stays connected, so two such expressions that
# agree on a set with an accumulation point agree wherever both are defined (identity theorem); a nonzero
# difference vanishes only on a discrete set, which random points miss. Agreement of anything else at
# sample points proves nothing: asin(sin(x)) = x on 0 < x < 1.58, log(x**2) = 2*log(x) on x > -1/1000
# (fourth audit, D4-ADIM-A). A whitelist, not the comparison's list of non-smooth functions.
_ENTIRE = (sp.exp, sp.sin, sp.cos, sp.sinh, sp.cosh)
_MEROMORPHIC = (sp.tan, sp.cot, sp.sec, sp.csc, sp.tanh, sp.coth, sp.sech, sp.csch)


def _analytic_off_discrete(e) -> bool:
    if isinstance(e, (sp.Symbol, sp.Number, sp.NumberSymbol)) or e is S.ImaginaryUnit:
        return e.is_finite is not False
    if isinstance(e, (sp.Add, sp.Mul)):
        return all(_analytic_off_discrete(a) for a in e.args)
    if isinstance(e, sp.Pow):
        b, x = e.args
        if isinstance(x, sp.Integer):
            return _analytic_off_discrete(b)
        if b.is_number and not b.free_symbols and b.is_positive is True and b.is_finite is True:
            return _analytic_off_discrete(x)
        return False
    if isinstance(e, _ENTIRE + _MEROMORPHIC) and len(e.args) == 1:
        return _analytic_off_discrete(e.args[0])
    return False


def _has_interior(dom) -> bool:
    """Does the set hold an interval of positive length (so random points of it accumulate)? A set of
    integers or a finite set does not: binomial(n, 200) vanishes at every integer 0..199, and agreement
    with 0 at sample integers proved nothing (D4-ADIM-A)."""
    try:
        if dom.is_subset(S.Integers) is not False:
            return False
        m = dom.measure
        return bool(m.is_positive) or m == sp.oo
    except Exception:  # noqa: BLE001 - a set whose measure is not known: no interior proved
        return False


def _agreement_proves(a, b, dom: dict, cev: dict, ctx=None) -> bool:
    """Is the comparison's True (`answers_equivalent`) a proof? A symbolic proof, or the comparison's own
    proof for a non-smooth expression (cells between breakpoints, a period checked), is. Agreement at random
    points is only for two expressions analytic off a discrete set (`_analytic_off_discrete`) compared on
    sets with interior, or analytic near the one interval they are compared on (`_analytic_on_interval`);
    otherwise it decides nothing."""
    if cev.get("method") != "random_point":
        return True
    proof = (cev.get("random_point") or {}).get("nonsmooth_proof")
    if isinstance(proof, str) and (proof.startswith("cells_proved") or proof.startswith("period_")):
        return True
    # a symbol compared on one value (a cell of the premises' region, n = 3) is evaluated there, not sampled
    one = {q: next(iter(d)) for q, d in dom.items() if isinstance(d, sp.FiniteSet) and len(d) == 1}
    a, b = sp.sympify(a).xreplace(one), sp.sympify(b).xreplace(one)
    dom = {q: d for q, d in dom.items() if q not in one}
    if not dom:
        # every symbol has one value: the comparison decided the constants exactly (random_point counts no
        # numeric agreement as equality since part d4c; 1 + log(1 + exp(-exp(30))) = 1 is not, review S1)
        return True
    if not (_analytic_off_discrete(a) and _analytic_off_discrete(b)):
        return _analytic_on_interval(a, b, dom, ctx)
    return all(_has_interior(d) for d in dom.values())


def _proved_empty(rel, v, iv, ctx) -> bool:
    if ctx is None:
        return False
    _tick()
    r = sb_run("mathverify.sandbox.ops:solveset_in", rel, v, iv, timeout=ctx.timeout)
    try:
        return r.ok and isinstance(r.value, sp.Set) and r.value.is_empty is True
    except Exception:  # noqa: BLE001
        return False


def _analytic_on_interval(a, b, dom: dict, ctx) -> bool:
    """Are both sides analytic on a complex neighbourhood of the one real interval they are compared on? A
    branch function is, where its argument stays off its cut: log(u) and a fractional power of u where u > 0
    on the interval, asin/acos(u) where |u| < 1, atan(u) everywhere, with u a rational function of the
    variable whose denominator does not vanish there (each proved by solving the negation on the interval).
    Agreement at random points of a connected interval then proves the identity there (identity theorem):
    log(x - 1) + log(x - 3) = log((x - 1)*(x - 3)) for x > 3, while log(x**2) = 2*log(x) on x > -1/1000 is
    not proved (the argument of log(x) is not positive there)."""
    if len(dom) != 1:
        return False
    (v, iv), = dom.items()
    if not isinstance(iv, sp.Interval) and iv != S.Reals or not _has_interior(iv):
        return False

    def arg_ok(u) -> bool:
        if not u.free_symbols <= {v}:
            return False
        num, den = sp.fraction(sp.together(u))
        if not (num.is_polynomial(v) and den.is_polynomial(v)):
            return False
        return den.free_symbols == set() or _proved_empty(Eq(den, 0), v, iv, ctx)

    def ok(e) -> bool:
        if isinstance(e, (sp.Symbol, sp.Number, sp.NumberSymbol)):
            return e.is_finite is not False
        if isinstance(e, (sp.Add, sp.Mul)):
            return all(ok(t) for t in e.args)
        if isinstance(e, sp.Pow):
            base_, ex = e.args
            if isinstance(ex, sp.Integer) or (base_.is_number and base_.is_positive is True and not base_.free_symbols):
                return ok(base_) and ok(ex)
            if isinstance(ex, sp.Rational):
                return arg_ok(base_) and _proved_empty(sp.Le(base_, 0), v, iv, ctx)
            return False
        if isinstance(e, _ENTIRE + _MEROMORPHIC) and len(e.args) == 1:
            return ok(e.args[0])
        if isinstance(e, sp.log) and len(e.args) == 1:
            return arg_ok(e.args[0]) and _proved_empty(sp.Le(e.args[0], 0), v, iv, ctx)
        if isinstance(e, (sp.asin, sp.acos)):
            return arg_ok(e.args[0]) and _proved_empty(sp.Ge(sp.Abs(e.args[0]), 1), v, iv, ctx)
        if isinstance(e, sp.atan):
            return arg_ok(e.args[0])
        return False

    return ok(a) and ok(b)


def _parse_claim(claim: str, ns: dict[str, Any]):
    from ..normalize.parse import _strip_invisible, strip_presentation
    # invisible characters and display wrappers (\boxed{}, $…$) are removed before the `x in {…}`
    # form is recognised: otherwise the form fell through to the general parser, whose guard
    # refuses Python's `in`, and 7 correct solutions became UNKNOWN (adversarial run, 25 Sep 2026)
    m = _IN_SET.match(strip_presentation(_strip_invisible(claim)))
    if m:
        from ..normalize.parse import parse_set_str
        var = ns.get(m.group(1))
        if var is None:
            raise UndeclaredSymbolError(f"unknown symbol {m.group(1)}")
        s_ = parse_set_str(m.group(2), ns)
        return Or(*[Eq(var, e) for e in s_.args]) if len(s_.args) > 1 else Eq(var, list(s_.args)[0])
    return parse_relation(claim, ns)


def _is_relation(e) -> bool:
    return isinstance(e, (sp.core.relational.Relational, And, Or)) or e in (sp.true, sp.false)


def _holds(rel, point: dict) -> bool | None:
    """Tri-state truth of `rel` at `point` ({Symbol: value})."""
    if rel is sp.true:
        return True
    if rel is sp.false:
        return False
    if isinstance(rel, And):
        rs = [_holds(a, point) for a in rel.args]
        if any(r is False for r in rs):
            return False
        return True if all(r is True for r in rs) else None
    if isinstance(rel, Or):
        rs = [_holds(a, point) for a in rel.args]
        if any(r is True for r in rs):
            return True
        return False if all(r is False for r in rs) else None
    if isinstance(rel, (Eq, sp.Ne)) and (isinstance(rel.lhs, sp.MatrixBase) or isinstance(rel.rhs, sp.MatrixBase)):
        # matrix sides: compared entrywise, as `compute` claims are. A wrong `eq` step
        # "M*M**-1 = Matrix([[1, 0], [0, 2]])" stayed "unknown" and was never refuted (audit of
        # 25 Sep 2026, linalg).
        try:
            lhs = rel.lhs.subs(point, simultaneous=True)
            rhs = rel.rhs.subs(point, simultaneous=True)
        except Exception:  # noqa: BLE001
            return None
        if getattr(lhs, "free_symbols", None) or getattr(rhs, "free_symbols", None):
            return None
        ok, _ = answers_equivalent(lhs, rhs, shape="scalar")
        if ok is None:
            return None
        return ok if isinstance(rel, Eq) else (not ok)
    if isinstance(rel, sp.core.relational.Relational):
        # substitute the two sides separately: `Eq(a, b).subs(...)` with Float points
        # auto-evaluates to False on last-bit rounding differences (measured: the identity
        # x^2-5x-14 = (x-7)(x+2) was 'refuted'). Compare tolerantly instead.
        try:
            lhs = rel.lhs.subs(point, simultaneous=True)
            rhs = rel.rhs.subs(point, simultaneous=True)
        except Exception:
            return None
        if lhs.free_symbols or rhs.free_symbols:
            return None
        d = sp.Symbol("_d")
        if lhs.is_Number and rhs.is_Number:
            return relation_holds_at(type(rel)(lhs, rhs, evaluate=False), d, 0)
        # evaluated in the sandbox, bounded in time (d4g review S12: one evaluation of a side with
        # exp(-exp(exp(x))) held the GIL for minutes)
        r = sb_run("mathverify.steps.deterministic:_inline_call", "mathverify.certify.domain:relation_holds_at",
                   type(rel)(lhs, rhs, evaluate=False), d, 0, timeout=_bounded(10.0))
        return r.value if r.ok else None
    try:
        sub = rel.subs(point, simultaneous=True)
    except Exception:
        return None
    if sub is sp.true:
        return True
    if sub is sp.false:
        return False
    return None


def _at_convention(point: dict, ctx: Ctx) -> bool:
    """Is a coordinate of the point outside its symbol's domain only because a value of the problem is a
    convention there (`Ctx.convention_region`)?"""
    for s_, v in point.items():
        if not isinstance(s_, sp.Symbol) or v.free_symbols or ctx.ns.get(s_.name) != s_:
            continue
        if in_domain(ctx.domain_for(s_), v) is False and in_domain(ctx.convention_region(s_), v) is not False:
            return True
    return False


def _in_domains(ctx: Ctx, point: dict) -> bool:
    for s_, v in point.items():
        if v.free_symbols:
            continue
        if in_domain(ctx.domain_for(s_), v) is False:
            return False
    for c in ctx.var_constraints():
        if _holds(c, point) is False:
            return False
    return True


def _step_namespace(ns: dict[str, Any]) -> dict[str, Any]:
    """Namespace for `compute` claims: the calculus operators stay UNEVALUATED so the certificates
    below see them. SymPy stores `Limit(e, x, a)` with dir='+' and `limit(...)` / `diff(...)` /
    `at(diff(...))` evaluate at parse time, so "Limit(|x|/x, x, 0) = 1" was checked from the right
    only and "at(diff(Abs(x), x), x, 0) = 0" became 0 = 0 (audit of 25 Sep 2026). A limit written
    without a direction is two-sided (SOLVER_FORMAT, E6)."""
    out = dict(ns)

    def _limit(e, v, p, d=None):
        if d is None:
            p_ = sp.sympify(p)
            d = "-" if p_ == sp.oo else "+" if p_ == -sp.oo else "+-"
        return sp.Limit(e, v, p, d)

    def _at(e, v, val):
        e = sp.sympify(e)
        return sp.Subs(e, v, val) if e.has(sp.Derivative) else e.subs(v, val)

    def _integral(*a):
        return sp.Integral(*a)

    _integral.binds_range = True          # its variable is a dummy (normalize.parse._binds_range)
    _limit.binds_point = _at.binds_point = True   # likewise (normalize.parse._binds_point)
    out["Limit"] = out["limit"] = _limit
    out["Integral"] = out["integrate"] = _integral
    out["Derivative"] = out["diff"] = lambda *a: sp.Derivative(*a)
    out["at"] = _at
    out["Subs"] = sp.Subs
    return out


def _derivative_points(expr) -> list:
    """Subs(Derivative(f, (x, n)), x, a) atoms: a derivative evaluated at a point."""
    return [s_ for s_ in expr.atoms(sp.Subs)
            if isinstance(s_.expr, sp.Derivative) and len(s_.variables) == 1
            and s_.expr.variables and set(s_.expr.variables) == set(s_.variables)]


def _compare_domains(free, ctx: Ctx, doms: dict | None) -> dict:
    """The set each free symbol of a `compute` claim is compared on: `doms`' when it gives one (the region
    the premises leave, `_on_premises`), else the symbol's domain."""
    return {s_: (doms or {}).get(s_, ctx.domain_for(s_) if s_.name in ctx.ns else S.Reals) for s_ in free}


def _verified_where_conventions(claim, ctx: Ctx, status: str, ev: dict) -> tuple[str, dict]:
    """A `compute` claim verified as an identity on its symbols' domains, which leave out the points where
    the value of a problem expression is a convention (`Ctx.convention_region`): an instance of the problem
    may lie there. Under the given x**(1/3) = x the real root makes x = -1 an instance, and "Abs(x) = x",
    verified on [0, oo), was a verified step (fourth audit, D4-ADIM-K). Checked again with those points;
    verified only when it holds there too (a non-integer Sum/Product bound of the problem is such a point,
    `Ctx.integer_bound_region`). Where a bound of the claim's own Sum/Product may be no integer no reading is the
    curriculum's: not verified (Σ_{k=n}^{n+2} k = 3n + 3 with n real holds in SymPy's stepping alone, review of
    d4f, YO-3)."""
    from ..certify.domain import definedness_conditions, is_integer_bound
    try:
        own = [c for c in definedness_conditions(claim, None) if is_integer_bound(c) and c.free_symbols]
    except Exception:  # noqa: BLE001 - no conditions read: as before
        own = []
    if own:
        return "unknown", {**ev, "reason": "not_verified_where_a_bound_is_not_an_integer"}
    doms: dict = {}
    for s_ in getattr(claim, "free_symbols", set()):
        if ctx.ns.get(s_.name) != s_:
            continue
        reg = ctx.convention_region(s_)
        try:
            empty = reg.is_empty
        except Exception:  # noqa: BLE001
            empty = None
        if empty is not True:
            doms[s_] = sp.Union(ctx.domain_for(s_), reg)
    if not doms:
        return status, ev
    s2, ev2 = _check_compute(claim, ctx, doms=doms)
    if s2 == "verified":
        return status, ev
    return "unknown", {**ev, "reason": "not_verified_where_a_value_is_a_convention", "recheck": ev2}


def _jump_undecided(*rels) -> bool:
    """Does one of `rels` hold a jump (ceiling, floor, sign, frac, Mod, Heaviside, a Piecewise of constant
    conditions) of a number no certified sign settles (equiv.numeric.undecided_jumps)? doit, simplify and the
    solvers read it off rounding noise: with Z = gd(1) - gd(1) exactly 0, the step "Piecewise((1, Z**2 > 0),
    (0, Z**2 <= 0)) = 1" was verified, and "x = ceiling(Z**2)" refuted under x = 0, the right answer then
    INCORRECT (round 9 of part d4b, YO-4). Such a step decides nothing."""
    from ..equiv.numeric import undecided_jumps
    return undecided_jumps(*[r for r in rels if isinstance(r, sp.Basic)])


def _check_compute(claim, ctx: Ctx, doms: dict | None = None) -> tuple[str, dict]:
    ev: dict[str, Any] = {}
    if _jump_undecided(claim):
        return "unknown", {"reason": "jump_of_an_unproved_number"}
    if not isinstance(claim, Eq):
        if isinstance(claim, (sp.core.relational.Relational, And, Or, sp.logic.boolalg.BooleanAtom)) \
                and not getattr(claim, "free_symbols", None):
            # a closed inequality is checkable like a closed equation: "sin(pi/6) < 0" was skipped
            # and the solution stayed CORRECT (audit of 29 Sep 2026)
            status = _closed_claim(claim, ctx)
            if status != "unknown":
                return status, {"reason": "closed_relation"}
        return "skipped", {"reason": "compute_claim_not_equation"}
    lhs, rhs = claim.lhs, claim.rhs
    if rhs.has(sp.Integral, sp.Limit, sp.Subs) and not lhs.has(sp.Integral, sp.Limit, sp.Subs):
        lhs, rhs = rhs, lhs                    # "1 = Limit(...)" is the same claim
    indefinite = [i for i in (lhs.atoms(sp.Integral) | rhs.atoms(sp.Integral))
                  if any(len(a) == 1 for a in i.limits)]
    if indefinite:
        from ..certify.calculus import antiderivative_certificate
        integ = indefinite[0]
        var = integ.limits[0][0]
        if lhs == integ and not rhs.has(sp.Integral, sp.Limit, sp.Derivative, sp.Subs):
            # indefinite integral: derivative certificate on rhs
            F = rhs.subs(sp.Symbol("C"), 0)
            # on the region the premises leave (`_on_premises`): an antiderivative of |x| on the task's
            # [0, 2] is x**2/2 (fourth audit, D4-ADIM-E)
            dom = (doms or {}).get(var, ctx.domain_for(var) if var.name in ctx.ns else S.Reals)
            ok, cev = antiderivative_certificate(F, integ.function, var, timeout=ctx.timeout, discourse=dom)
            ev["antiderivative"] = cev
            return ("verified" if ok is True else "refuted" if ok is False else "unknown"), ev
        # inside a larger expression ("2*Integral(x, x) = x**3"): both sides are families that
        # differ by a constant, so their derivatives must agree. It was skipped before (measured).
        if len(indefinite) != len(lhs.atoms(sp.Integral) | rhs.atoms(sp.Integral)) \
                or any(i.limits[0][0] != var or len(i.limits) != 1 for i in indefinite) \
                or claim.has(sp.Limit, sp.Subs, sp.Sum):
            return "unknown", {"reason": "indefinite_integral_mixed_with_other_operations"}
        r = sb_run("mathverify.steps.deterministic:_diff_doit", lhs - rhs, var, timeout=ctx.timeout)
        if not r.ok:
            return "unknown", {"reason": f"diff_failed: {r.error}"}
        d = r.value
        ev["derivative_of_difference"] = str(d)
        if d == 0:
            return "verified", ev
        dom = _compare_domains(d.free_symbols, ctx, doms)
        ok, cev = _equivalent(d, S.Zero, ctx, "expression" if d.free_symbols else "scalar",
                              dom or None)
        ev["compare"] = cev
        return ("refuted" if ok is False else "unknown"), ev
    subst: dict[Any, Any] = {}
    lims = lhs.atoms(sp.Limit) | rhs.atoms(sp.Limit)
    ders = _derivative_points(lhs) + _derivative_points(rhs)
    if lims or ders:
        # E6 leaks into the step layer otherwise: Limit.doit() is SymPy's one-sided default,
        # so "Limit(|x|/x, x, 0) = 1" would be *verified*. Classify two-sidedly instead; the same
        # for a derivative at a point (sign(0) = 0 is not a derivative). Every such atom is
        # replaced by its certified value, wherever it sits in the claim.
        from ..certify.limits import classify_limit
        from ..certify.calculus import point_derivative
        if any(L.free_symbols for L in lims):
            # a limit with a parameter has no value (DECISIONS §80): with n an integer SymPy gives 0
            # for the limit of a*n*sin(pi/n) at oo (a*pi), so "... = 0" was verified and "... = pi*a"
            # refuted (part iv, 1 Oct 2026). Pinned by a given, the parse made it closed.
            return "unknown", {"reason": "parametric_form",
                               "forms": [str(L) for L in lims if L.free_symbols][:3]}
        for L in lims:
            e_, v_, p_, d_ = L.args
            side = None if str(d_) in ("+-", "real") else str(d_)
            cls = classify_limit(e_, v_, p_, side, timeout=ctx.timeout)
            ev.setdefault("limit_classification", []).append({k: str(v) for k, v in cls.items()})
            if cls["kind"] == "UNKNOWN":
                return "unknown", ev
            if cls["kind"] == "DNE":
                return "refuted", {**ev, "reason": "limit_does_not_exist"}
            subst[L] = cls["value"]
        for D in ders:
            der = D.expr
            v_ = der.variables[0]
            f_ = der.expr
            dap = point_derivative(f_, v_, len(der.variables), D.point[0], timeout=ctx.timeout)
            ev.setdefault("derivative_at_point", []).append({k: str(v) for k, v in dap.items()})
            if dap["status"] in ("corner", "discontinuous", "cusp"):
                return "refuted", {**ev, "reason": "derivative_does_not_exist"}
            if dap["status"] != "value":
                return "unknown", ev
            subst[D] = dap["value"]
        lhs, rhs = lhs.xreplace(subst), rhs.xreplace(subst)
        if lhs.has(sp.Integral, sp.Derivative, sp.Limit, sp.Subs, sp.Sum):
            return "unknown", {**ev, "reason": "operation_left_after_substitution"}
        if lhs.has(sp.oo, -sp.oo) or rhs.has(sp.oo, -sp.oo):
            if lhs == rhs:
                return "verified", ev
            if (lhs in (sp.oo, -sp.oo) or rhs in (sp.oo, -sp.oo)) and lhs.is_number and rhs.is_number \
                    and not lhs.has(sp.zoo, sp.nan) and not rhs.has(sp.zoo, sp.nan):
                return "refuted", ev
            return "unknown", ev
    from ..equiv.forms import UnverifiedForm, checked_forms
    try:
        lhs, rhs = checked_forms(lhs, ctx.timeout), checked_forms(rhs, ctx.timeout)
    except UnverifiedForm as e:
        # SymPy's value of a closed integral/sum/product that numbers do not confirm decides
        # nothing: "Integral(Abs(cos(x)), (x, -1, 1)) = 0" was verified (audit of 29 Sep 2026);
        # the integrator's own value can still refute it
        if _integrals_refute(claim, ctx):
            return "refuted", {**ev, "reason": "integrals_numeric_value_differs"}
        return "unknown", {**ev, "reason": f"unverified_form: {str(e)[:200]}"}
    from ..equiv.forms import has_parametric_form
    if has_parametric_form(lhs) or has_parametric_form(rhs):
        # an integral with a parameter has no value (DECISIONS §80): SymPy's doit of it was the value
        # ("Integral(x, (x, 0, a)) = a**2/2" verified). Compared as expressions, only an identity
        # that needs no value, or a counterexample at a value of the parameter (the closed integral
        # there, confirmed by numbers), decides; a pin of the parameter re-checks it there.
        free = lhs.free_symbols | rhs.free_symbols
        dom = _compare_domains(free, ctx, doms)
        ok, cev = _equivalent(rhs, lhs, ctx, "expression", dom)
        ev["compare"] = cev
        if ok is True and not _agreement_proves(rhs, lhs, dom, cev, ctx):
            return "unknown", {**ev, "reason": "sample_agreement_is_no_proof_here"}
        if ok is True:
            return _forward_ranges_only(claim, ctx, doms, ev)
        if ok is False:
            return "refuted", ev
        return "unknown", {**ev, "reason": "parametric_form"}
    r = sb_run("mathverify.steps.deterministic:_doit", lhs, timeout=ctx.timeout)
    if not r.ok:
        return "unknown", {"reason": f"doit_failed: {r.error}"}
    val = r.value
    ev["lhs_evaluated"] = str(val)
    if val.has(sp.Integral, sp.Derivative, sp.Limit, sp.Sum):
        return "unknown", {"reason": "cas_could_not_evaluate", **ev}
    if rhs.has(sp.Integral, sp.Derivative, sp.Limit, sp.Sum, sp.Subs):
        r2 = sb_run("mathverify.steps.deterministic:_doit", rhs, timeout=ctx.timeout)
        if not r2.ok or r2.value.has(sp.Integral, sp.Derivative, sp.Limit, sp.Sum):
            return "unknown", {"reason": "cas_could_not_evaluate_rhs", **ev}
        rhs = r2.value
    free = val.free_symbols | rhs.free_symbols
    if free:
        dom = _compare_domains(free, ctx, doms)
        ok, cev = _equivalent(rhs, val, ctx, "expression", dom)
        if ok is True and not _agreement_proves(rhs, val, dom, cev, ctx):
            ev["compare"] = cev
            return "unknown", {**ev, "reason": "sample_agreement_is_no_proof_here"}
    else:
        ok, cev = _equivalent(rhs, val, ctx, "scalar")
    ev["compare"] = cev
    if ok is True:
        return _forward_ranges_only(claim, ctx, doms, ev)
    return ("refuted" if ok is False else "unknown"), ev


def _binders_keep_clear_of(claim, syms) -> bool:
    """Does `claim` bind variables only in Sums, Products and definite Integrals, none of whose
    bound variables is one of `syms`? Then replacing `syms` by values (xreplace) reaches their
    limits and bodies and never a bound variable. A Limit is left out: SymPy's `Limit.subs` also
    replaces the variable it binds; so are a Derivative, a Subs, a Lambda, an indefinite Integral
    (its variable is free) and any other binder."""
    if claim.has(sp.Limit, sp.Derivative, sp.Order):      # they bind without listing bound_symbols
        return False
    for node in sp.preorder_traversal(claim):
        if isinstance(node, (sp.Sum, sp.Product, sp.Integral)):
            if any(len(lim) != 3 or lim[0] in syms for lim in node.limits):
                return False
        elif getattr(node, "bound_symbols", None):        # Subs, Lambda, any other binder
            return False
    return True


def _pins(claim, premises: list) -> dict | None:
    """The one value each free symbol of `claim` is pinned to by the premises (`a = 1`, `b = -5`),
    or None: a symbol no premise pins, or pins to two values not proved equal, or a claim with an
    operation whose bound variable a substitution could reach. A `compute` claim with the
    problem's parameters ("f(2) = 2" for f = x³ + ax² + bx) was checked as an identity in them
    and refuted at a = b = 0, which violates the givens (V15 S1, DECISIONS §72). A Sum, Product or
    definite Integral whose bound variables are not pinned symbols is no such operation: with n = 3
    given, "Sum(k, (k, 1, n)) = 6" was refuted at an n != 3 (part 8, 30 Sep 2026)."""
    from ..certify.base import closed_binding
    from ..equiv.numeric import exact_equal
    syms = getattr(claim, "free_symbols", None)
    if not isinstance(claim, Eq) or not syms or not _binders_keep_clear_of(claim, syms):
        return None
    vals: dict[Any, list] = {}
    for p in premises:
        b = closed_binding(p)
        if b is not None and b[0] in syms:
            vals.setdefault(b[0], []).append(b[1])
    if set(vals) != syms:
        return None
    if any(exact_equal(v, vs[0]) is not True for vs in vals.values() for v in vs[1:]):
        return None
    return {s_: vs[0] for s_, vs in vals.items()}


# The values a finite premise set may hold for each of them to be checked one by one, and the symbols
# the premises may link a claim's symbols to.
_MAX_INSTANCES = 20
_MAX_LINKED = 4


def _premise_parts(premises: list) -> list:
    """The premises with free symbols, an And split into its parts (a chain 0 < n < 5)."""
    out: list = []
    for p in premises:
        for q in (p.args if isinstance(p, And) else (p,)):
            if getattr(q, "free_symbols", None):
                out.append(q)
    return out


def _linked(premises: list, syms) -> tuple[list, set]:
    """The premises that share a symbol with `syms`, directly or through another such premise, and the
    symbols they name together with `syms`."""
    want, out, left = set(syms), [], list(premises)
    grew = True
    while grew:
        grew = False
        for p in list(left):
            if p.free_symbols & want:
                out.append(p)
                want |= p.free_symbols
                left.remove(p)
                grew = True
    return out, want


def _holds_exactly(p, point: dict, ctx: Ctx) -> bool | None:
    """Truth of a premise at a point: a relation exactly (`_decide`), a membership by `decide_membership`
    (a Sum/Product range's condition stays undecided where the range runs backwards)."""
    from ..certify.domain import decide_membership
    if p is sp.true or p is sp.false:
        return bool(p)
    if isinstance(p, sp.Contains):
        try:
            return decide_membership(p.args[0].xreplace(point), p.args[1])
        except Exception:  # noqa: BLE001
            return None
    if isinstance(p, (And, Or)):
        vals = [_holds_exactly(a, point, ctx) for a in p.args]
        if isinstance(p, And):
            return False if False in vals else True if all(v_ is True for v_ in vals) else None
        return True if True in vals else False if all(v_ is False for v_ in vals) else None
    return _decide(p, point, ctx)


def _solved_both_readings(p, v, ctx: Ctx) -> sp.Set | None:
    """The solution set over ℝ of the relation `p` on `v`, under both readings of an odd root written as a
    power (SymPy solves on the principal branch, the curriculum reads the real root: x**(1/3) = x is
    {0, 1} and {-1, 0, 1}), their union; None when one is not solved exactly. The principal branch alone
    left out -1, and "Abs(x) = x" was verified under x**(1/3) = x (fourth audit, D4-ADIM-K); a point there
    is a convention (`Ctx.convention_region`) and decides nothing."""
    from ..equiv.numeric import real_odd_roots
    out = None
    for q in dict.fromkeys([p, real_odd_roots(p)]):
        # the written power read on the principal branch (a negative radicand: not real); the guarded
        # solveset alone leaves no set where the reading is a convention
        r = sb_run("mathverify.sandbox.ops:solveset_principal", q, v, S.Reals, timeout=ctx.timeout)
        if not r.ok or not isinstance(r.value, sp.Set) or r.value.has(sp.ConditionSet):
            return None
        out = r.value if out is None else sp.Union(out, r.value)
    return out


def _confined_values(v, rels: list, ctx: Ctx) -> list | None:
    """The values of `v` its domain (with the points where a range of the problem runs backwards) and the
    relations `rels` on `v` alone leave, when they are finitely many exact real numbers; None otherwise.
    A relation solveset cannot solve exactly is left out (the set stays a superset; each point is checked
    against every premise afterwards)."""
    region = sp.Union(ctx.domain_for(v), ctx.reversed_region(v))
    narrowed = False
    for p in rels:
        sol = _solved_both_readings(p, v, ctx)
        if sol is None:
            continue
        region = sp.Intersection(region, sol)
        narrowed = True
    if not narrowed:
        return None
    if region is S.EmptySet:
        return []
    if isinstance(region, sp.Range) and region.is_finite_set is True and region.size <= _MAX_INSTANCES:
        region = sp.FiniteSet(*region)       # integers between two bounds: 1 <= n <= 5
    if not isinstance(region, sp.FiniteSet) or len(region) > _MAX_INSTANCES:
        return None
    vals = list(region)
    if any(not isinstance(c, sp.Expr) or c.free_symbols or c.is_real is not True for c in vals):
        return None
    return vals


def _real_symbols(syms, ctx: Ctx) -> bool:
    """Are `syms` all the problem's symbols, each with a domain inside ℝ?"""
    try:
        return all(ctx.ns.get(q.name) == q and ctx.domain_for(q).is_subset(S.Reals) is True for q in syms)
    except Exception:  # noqa: BLE001
        return False


def _completed_squares(d, syms) -> list | None:
    """`d` = 0 for a quadratic `d` = vᵀAv + bᵀv + c in `syms` with exact number coefficients and A positive definite
    (every leading principal minor > 0: a sum of squares once completed, x**2 + 2*x*y + 2*y**2 = (x + y)**2 + y**2),
    read over the reals: d = (v - v0)ᵀA(v - v0) + r with v0 = -A⁻¹b/2 and r = c + bᵀv0/2. r = 0: its one real point,
    [q = v0_q, ...]; r > 0: no real point, [false]; otherwise None (an ellipse: not finite). Exact arithmetic only."""
    order = sorted(syms, key=lambda q: q.name)
    try:
        poly = sp.Poly(d, *order)
    except Exception:  # noqa: BLE001
        return None
    if poly.total_degree() != 2 or any(not c.is_number or c.is_real is not True or c.has(sp.Float)
                                       for c in poly.coeffs()):
        return None
    n = len(order)
    A = sp.zeros(n, n)
    b = sp.zeros(n, 1)
    for mono, c in poly.terms():
        idx = [i for i, e in enumerate(mono) for _ in range(e)]
        if len(idx) == 2:
            i, j = idx
            if i == j:
                A[i, i] += c
            else:
                A[i, j] += c / 2
                A[j, i] += c / 2
        elif len(idx) == 1:
            b[idx[0]] += c
    if any(A[:k, :k].det().is_positive is not True for k in range(1, n + 1)):
        return None                                  # not positive definite: a line, a hyperbola, a parabola
    v0 = -A.inv() * b / 2
    r = sp.simplify(poly.coeff_monomial(1) + (b.T * v0)[0, 0] / 2)
    if r.is_zero is True:
        return [Eq(q, v0[i, 0]) for i, q in enumerate(order)]
    if r.is_positive is True:
        return [sp.false]
    return None


def _nonnegative_terms(d, syms) -> list | None:
    """The terms of the sum `d` when each is nonnegative at every real point where it has a value (a square, an
    absolute value, an even root, their positive multiples), else None: `d` = 0 holds at a real point exactly where
    each term is 0. An even root is nonnegative where it is real; where it is not, `d` has no real value and the point
    is no instance."""
    if not isinstance(d, sp.Add) or len(d.args) < 2:
        return None
    reps = {q: sp.Dummy(q.name, real=True) for q in syms}
    terms = []
    for a in d.args:
        e = a.xreplace(reps)
        roots = {p: sp.Dummy(nonnegative=True) for p in e.atoms(sp.Pow)
                 if p.exp.is_Rational and p.exp.q % 2 == 0 and p.base.is_real is True}
        if e.xreplace(roots).is_nonnegative is not True:
            return None
        terms.append(a)
    return terms


def _real_parts(premises: list, ctx: Ctx) -> list:
    """The premises (`_premise_parts`) with an equation over real symbols that holds at a real point only where each of
    its nonnegative terms vanishes read as those terms = 0: (x + 1)**2 + (y - 2)**2 = 0, sqrt(x - 2) + Abs(y + 3) = 0,
    and x**2 + y**2 + 2*x - 4*y + 5 = 0 once its squares are completed (`_completed_squares`); one with no real point
    is [false]. SymPy solves them over ℂ (x = -1 ± i(y - 2)), so a wrong step under such a given was never refuted
    (final attack G4-K-4)."""
    out: list = []
    for p in _premise_parts(premises):
        if isinstance(p, Eq):
            d = p.lhs - p.rhs
            syms_ = d.free_symbols
            if len(syms_) > 1 and _real_symbols(syms_, ctx):
                sq = _completed_squares(d, syms_)
                if sq is not None:
                    out.extend(sq)
                    continue
                terms = _nonnegative_terms(d, syms_)
                if terms is not None:
                    out.extend(Eq(a, 0) for a in terms)
                    continue
        out.append(p)
    return out


def _finite_instances(syms, premises: list, ctx: Ctx) -> tuple[list[dict], list[dict]] | None:
    """The points the premises allow for `syms` when they confine `syms`, and every symbol a premise links
    them to, to finitely many exact values: (the points where every premise holds and every symbol is in
    its domain, the points where that is undecided). A point where a Sum/Product range of the problem runs
    backwards is undecided (`Ctx.reversed_region`, DECISIONS §80). The symbols are confined one at a time
    (n**2 = 4, then y = x + 1 at each x), or all at once by a polynomial system (`_system_points`). None when
    a symbol is not confined to a finite set computed exactly, or the points are too many. An equation of
    nonnegative terms is read as its terms = 0 (`_real_parts`); one with no real point leaves none ([], [])."""
    parts = _real_parts(premises, ctx)
    if any(p is sp.false for p in parts):
        return [], []
    linked, names = _linked(parts, syms)
    if not linked or len(names) > _MAX_LINKED or any(ctx.ns.get(q.name) != q for q in names):
        return None
    rels = [p for p in linked if isinstance(p, sp.core.relational.Relational)]
    order = sorted(names, key=lambda q: q.name)
    points: list[dict] = []

    def expand(pt: dict) -> bool:
        _tick()
        rest = [q for q in order if q not in pt]
        if not rest:
            points.append(pt)
            return len(points) <= _MAX_INSTANCES
        for v in rest:
            own = []
            for p in rels:
                q_ = p.xreplace(pt) if pt else p
                if isinstance(q_, sp.core.relational.Relational) and q_.free_symbols == {v}:
                    own.append(q_)
            vals = _confined_values(v, own, ctx) if own else None
            if vals is not None:
                return all(expand({**pt, v: c}) for c in vals)
        return False

    if not expand({}):
        # no symbol confined alone (x + y = 5, x - y = 1): the polynomial system, when it determines all
        points[:] = _system_points(rels, order, ctx) or []
        if not points:
            return None
    certain: list[dict] = []
    undecided: list[dict] = []
    for pt in points:
        state: bool | None = True
        for q, c in pt.items():
            inside = in_domain(ctx.domain_for(q), c)
            if inside is True:
                continue
            if inside is False and in_domain(ctx.reversed_region(q), c) is False:
                state = False
                break
            state = None                     # a reversed range there, or a membership undecided
        if state is not False:
            for p in linked:
                h = _holds_exactly(p, pt, ctx)
                if h is False:
                    state = False
                    break
                if h is None:
                    state = None
        if state is True:
            certain.append(pt)
        elif state is None:
            undecided.append(pt)
    return certain, undecided


def _proved_points(eqs: list, order: list, ctx: Ctx) -> list[dict] | None:
    """The real solutions of polynomial equations in the symbols `order`, when their list is PROVED
    complete (`certify.algebra._polynomial_system_worker`: a linear system, or a zero-dimensional ideal
    with as many proved distinct solutions as its radical's quotient dimension); None otherwise.
    `solve`'s list is no proof (round 5 of part d4b, 2 Oct 2026)."""
    r = sb_run("mathverify.certify.algebra:_polynomial_system_worker", eqs, order, timeout=ctx.timeout)
    if not r.ok or not isinstance(r.value, tuple) or r.value[0] is None:
        return None
    pts = r.value[0]
    if any(not isinstance(v, sp.Expr) or v.free_symbols for s_ in pts for v in s_.values()):
        return None
    return [dict(s_) for s_ in pts]


def _system_points(rels: list, order: list, ctx: Ctx) -> list[dict] | None:
    """The real solutions of the premises' equations when they are polynomial and determine every symbol
    in `order` (finitely many points, each exact) and their list is proved complete (`_proved_points`);
    None otherwise. `_check_eq_in` relies on that completeness (route 1, `exhaustive`)."""
    eqs = [p for p in rels if isinstance(p, Eq)]
    if not eqs or not all(_is_polynomial(p, order) for p in eqs):
        return None
    pts = _proved_points(eqs, order, ctx)
    if pts is None:
        return None
    out: list[dict] = []
    for s_ in pts:
        if not isinstance(s_, dict) or set(s_) != set(order):
            return None
        if any(not isinstance(v, sp.Expr) or v.free_symbols for v in s_.values()):
            return None
        if any(v.is_real is False for v in s_.values()):
            continue                         # a complex solution is no instance
        if any(v.is_real is not True for v in s_.values()):
            return None
        out.append(dict(s_))
    return out if 0 < len(out) <= _MAX_INSTANCES else None


def _counterexample_point(ev: dict, syms) -> dict | None:
    """The point at which the comparison of a `compute` claim found its sides to differ, read back from
    the evidence (`equiv.random_point`), or None."""
    from ..normalize.parse import parse_expr_str
    cx = ((ev.get("compare") or {}).get("random_point") or {}).get("counterexample")
    if cx is None:
        # an antiderivative certificate compares F' with the integrand on its own domain: its point
        # (D4-ADIM-E: Integral(Abs(x), x) = x**2/2 refuted at x < 0 on the task's [0, 2])
        cx = (((ev.get("antiderivative") or {}).get("random_point") or {}).get("counterexample")
              if isinstance(ev.get("antiderivative"), dict) else None)
    pt = cx.get("point") if isinstance(cx, dict) else None
    if not isinstance(pt, dict) or not pt:
        return None
    by_name = {q.name: q for q in syms}
    out: dict = {}
    for k, s_ in pt.items():
        q = by_name.get(k)
        if q is None:
            return None
        try:
            out[q] = parse_expr_str(str(s_))
        except Exception:  # noqa: BLE001
            return None
    return out


def _range_spans(claim) -> list:
    """The convention conditions of the claim that name a symbol (`certify.domain.is_convention`): the
    range of its own Sums and Products, `Contains(hi - lo + 1, FORWARD_SPANS)`, which holds where the range
    runs forward or is empty and is undecided where it runs backwards (hi < lo - 1); and the base of an
    odd root written as a power, of b**0, the arguments of C(n, r) and the divisor of Mod
    (`certify.domain.Convention`, part d4a), undecided where the value is a convention."""
    if not isinstance(claim, sp.Basic) or not claim.has(sp.Sum, sp.Product, sp.Pow, sp.binomial, sp.Mod):
        return []
    from ..certify.domain import definedness_conditions, is_value_convention
    try:
        conds = definedness_conditions(claim, None)
    except Exception:  # noqa: BLE001 - no conditions read: the claim is refuted as before
        return []
    # a closed one is left standing only where it is undecided (Mod(7, -5) = 2): no point decides it.
    # Where the other reading is "undefined" (0**0, C(2, 5)) a refutation stands (is_value_convention)
    return [c for c in conds if is_value_convention(c)]


def _runs_backwards_at(spans: list, point: dict) -> bool:
    """Is one of the ranges `spans` (`_range_spans`) not proved to run forward at `point` (symbols matched
    by name; a symbol the point does not fix leaves it undecided)? There the claim's value is a convention,
    SymPy's Karr sum (Σ_{k=3}^{1} k = -2) or the empty sum (0), not the curriculum's: the point is no
    counterexample and verifies nothing (DECISIONS §80). The parser refuses such a range written with
    numbers; with a symbol, the eq step `Sum(k, (k, 3, n)) = 0` under the given n = 1 was refuted with
    Karr's -2 and a solution with the right answer was INCORRECT (part 11, 1 Oct 2026)."""
    from ..certify.domain import decide_membership
    by_name = {str(k): v for k, v in point.items()}
    for c in spans:
        sub = {q: by_name[q.name] for q in c.free_symbols if q.name in by_name}
        try:
            held = decide_membership(c.args[0].xreplace(sub), c.args[1])
        except Exception:  # noqa: BLE001
            held = None
        if held is not True:
            return True
    return False


def _refutation_point(ev: dict, syms) -> dict | None:
    """The point a refutation was found at, read back from its evidence: the counterexample of the
    premises' route, the values the premises pin the symbols to, or the comparison's random point."""
    from ..normalize.parse import parse_expr_str
    for key in ("counterexample", "pinned_by_premises"):
        pt = ev.get(key)
        if isinstance(pt, dict) and pt:
            try:
                return {str(k): parse_expr_str(str(v)) for k, v in pt.items()}
            except Exception:  # noqa: BLE001
                return None
    return _counterexample_point(ev, syms)


def _symbolic_range_nodes(claim) -> list | None:
    """The Sums and Products of `claim` whose range names a free symbol of the claim (no bound variable of
    an enclosing binder), or None when one of them has several limits or a range that also names a bound
    variable (its empty reading is not built here)."""
    free = getattr(claim, "free_symbols", set())
    out = []
    for node in sp.preorder_traversal(claim):
        if not isinstance(node, (sp.Sum, sp.Product)):
            continue
        if any(len(lim) == 3 and (lim[2] - lim[1]).free_symbols for lim in node.limits):
            if len(node.limits) != 1 or not (node.limits[0][2] - node.limits[0][1]).free_symbols <= free:
                return None
            out.append(node)
    return out


def _named(point: dict, ctx: Ctx) -> dict | None:
    """A point read back from evidence (keys are names or symbols) with the problem's symbols as keys."""
    out = {}
    for k, v in point.items():
        q = ctx.ns.get(str(k))
        if not isinstance(q, sp.Symbol):
            return None
        out[q] = v
    return out


def _span_state(ranges: list, point: dict) -> str | None:
    """'forward' when every range (`Contains(hi - lo + 1, FORWARD_SPANS)`) runs forward or is empty at the
    point, 'backward' when one runs backwards there (hi < lo - 1), None when that is not decided."""
    from ..certify.domain import decide_membership
    state = "forward"
    for c in ranges:
        span = c.args[0].xreplace(point)
        if span.free_symbols:
            state = None
            continue
        if span.is_integer is True and span.is_negative is True:
            return "backward"
        try:
            held = decide_membership(span, c.args[1])
        except Exception:  # noqa: BLE001
            held = None
        if held is not True:
            state = None
    return state


def _empty_reading(claim, nodes: list, point: dict | None = None):
    """`claim` with every Sum/Product of `nodes` that runs backwards at `point` (each of them, without a
    point) read as the empty sum (0) or product (1), the reading other than Karr's (DECISIONS §80); None
    when the direction of one is not decided at the point."""
    rep = {}
    for node in nodes:
        _, lo, hi = node.limits[0]
        if point is not None:
            span = (hi - lo + 1).xreplace(point)
            if span.free_symbols or span.is_integer is not True:
                return None
            if span.is_negative is not True:
                continue
        rep[node] = S.Zero if isinstance(node, sp.Sum) else S.One
    return claim.xreplace(rep)


_KARR_ONLY = "verified_only_with_karr_where_a_range_runs_backwards"


def _forward_ranges_only(claim, ctx: Ctx, doms: dict | None, ev: dict) -> tuple[str, dict]:
    """A `compute` claim found equal on the compared sets, checked where one of its own Sum/Product ranges
    runs backwards there: SymPy's value at such a point is Karr's convention, and with the empty sum
    (§80's other reading) "Sum(k, (k, 1, n)) = n*(n + 1)/2" is false at n = -2 (0 != 1). Verified only when
    no compared point runs a range backwards, or the claim with those ranges read as empty (0, or 1 for a
    Product) is verified on those points too; otherwise unknown (`_KARR_ONLY`, fourth audit, D4-ADIM-H).
    The backward points are solved for a range on one symbol; with ranges on several symbols, or ranges
    whose backward sets differ, the claim is unknown."""
    from ..certify.domain import is_range_span
    ranges = [c for c in _range_spans(claim) if is_range_span(c) and c.free_symbols]
    if not ranges:
        return "verified", ev
    syms = set().union(*(c.free_symbols for c in ranges))
    nodes = _symbolic_range_nodes(claim)
    if len(syms) != 1 or nodes is None or any(ctx.ns.get(q.name) != q for q in syms):
        return "unknown", {**ev, "reason": _KARR_ONLY}
    (v,) = syms
    region = (doms or {}).get(v, ctx.domain_for(v))
    backs = []
    for c in ranges:
        _tick()
        r = sb_run("mathverify.sandbox.ops:solveset_in", sp.Lt(c.args[0], 0), v, region, timeout=ctx.timeout)
        if not r.ok or not isinstance(r.value, sp.Set) or r.value.has(sp.ConditionSet):
            return "unknown", {**ev, "reason": _KARR_ONLY}
        backs.append(r.value)
    try:
        empty = sp.Union(*backs).is_empty
    except Exception:  # noqa: BLE001
        empty = None
    if empty is True:
        return "verified", ev
    if len(set(backs)) != 1:
        return "unknown", {**ev, "reason": _KARR_ONLY}
    s2, ev2 = _check_compute(_empty_reading(claim, nodes), ctx, doms={**(doms or {}), v: backs[0]})
    if s2 == "verified":
        return "verified", {**ev, "empty_reading_where_a_range_runs_backwards": "verified"}
    return "unknown", {**ev, "reason": _KARR_ONLY, "empty_reading": {"status": s2, "reason": ev2.get("reason")}}


def _substituted(claim, point: dict):
    """The relation with `point` substituted, each side separately (Eq would evaluate itself)."""
    if isinstance(claim, sp.core.relational.Relational):
        return type(claim)(claim.lhs.xreplace(point), claim.rhs.xreplace(point), evaluate=False)
    return claim.xreplace(point)


_RANGE_PROBES = list(range(-8, 13)) + [20, 50]


def _binds_none_of(claim, syms) -> bool:
    """Does no operation of `claim` bind one of `syms` (a Sum/Product/Integral variable, a Limit's or a
    Derivative's variable, any other binder's)? Then `xreplace` of `syms` reaches only their free
    occurrences."""
    for node in sp.preorder_traversal(claim):
        if isinstance(node, (sp.Sum, sp.Product, sp.Integral)):
            bound = {lim[0] for lim in node.limits}
        elif isinstance(node, sp.Limit):
            bound = {node.args[1]}
        elif isinstance(node, sp.Derivative):
            bound = set(node.variables)
        else:
            bound = set(getattr(node, "bound_symbols", ()) or ())
        if bound & set(syms):
            return False
    return True


def _reading_free(nodes: list, point: dict, ctx: Ctx) -> bool:
    """Is the value of every Sum/Product of `nodes` that runs backwards at `point` the same under both
    readings, Karr's (SymPy's) and the empty sum (0) or product (1)? Then the claim's value there is no
    convention (Sum(0, (k, 1, n)) at n = -3); otherwise it is one, and the point decides nothing (part 11:
    floor(Σ_{k=3}^{1} k) is -2 or 0)."""
    if nodes is None:
        return False
    for node in nodes:
        _, lo, hi = node.limits[0]
        span = (hi - lo + 1).xreplace(point)
        if span.free_symbols or span.is_integer is not True:
            return False
        if span.is_negative is not True:
            continue
        empty = S.Zero if isinstance(node, sp.Sum) else S.One
        r = sb_run("mathverify.steps.deterministic:_doit", node.xreplace(point), timeout=ctx.timeout)
        if not r.ok or not isinstance(r.value, sp.Expr) or r.value.has(sp.Sum, sp.Product):
            return False
        d = sb_run("mathverify.sandbox.ops:simplify_diff", r.value, empty, timeout=ctx.timeout)
        if not d.ok or d.value != 0:
            return False
    return True


def _claim_reading_free(claim, nodes, point: dict, ctx: Ctx) -> bool:
    """Is each side of `claim` worth the same at `point` under both readings of its ranges that run
    backwards there, though a range's own value is not (55 + Sum(1, (k, 1, m)) - Sum(1, (j, 1, m)) is 55
    at m = -3 with Karr's -3 - (-3) and with the empty 0 - 0, d4g review B2)? `_reading_free` per side."""
    if nodes is None or not isinstance(claim, sp.core.relational.Relational):
        return False
    rep = {}
    for node in nodes:
        _, lo, hi = node.limits[0]
        span = (hi - lo + 1).xreplace(point)
        if span.free_symbols or span.is_integer is not True:
            return False
        if span.is_negative is True:
            rep[node] = S.Zero if isinstance(node, sp.Sum) else S.One
    for side in (claim.lhs, claim.rhs):
        r1 = sb_run("mathverify.steps.deterministic:_doit", side.xreplace(point), timeout=ctx.timeout)
        r2 = sb_run("mathverify.steps.deterministic:_doit", side.xreplace(rep).xreplace(point), timeout=ctx.timeout)
        if not (r1.ok and r2.ok) or any(not isinstance(r.value, sp.Basic) or r.value.has(sp.Sum, sp.Product)
                                         for r in (r1, r2)):
            return False
        d = sb_run("mathverify.sandbox.ops:simplify_diff", r1.value, r2.value, timeout=ctx.timeout)
        if not d.ok or d.value != 0:
            return False
    return True


def _neutralized(claim):
    """`claim` with every Sum/Product whose summand is identically 0 (a factor identically 1), inner ones
    first, replaced by that value: it is 0 (1) under every reading of its range, Karr's and the empty one,
    nested or not (Sum(Sum(0, (j, 1, k)), (k, 1, m)), Product(Product(1, ...), ...), d4g review B1, B5,
    B14-B16)."""
    if not isinstance(claim, sp.Basic) or not claim.has(sp.Sum, sp.Product):
        return claim
    rep: dict = {}
    for node in sp.postorder_traversal(claim):
        if isinstance(node, (sp.Sum, sp.Product)):
            neutral = S.Zero if isinstance(node, sp.Sum) else S.One
            body = node.function.xreplace(rep)
            try:
                if sp.expand(body - neutral) == 0:
                    rep[node] = neutral
            except Exception:  # noqa: BLE001
                continue
    return claim.xreplace(rep) if rep else claim


def _refuted_in_both_readings(claim, ranges: list, nodes, ctx: Ctx, premises: list, recheck) -> bool:
    """Is `claim` refuted, re-checked (`recheck`, the step's own check) at values of its ranges' symbols the
    premises allow, at a point where its value is no convention: where every range runs forward (both
    readings agree there), or where the ranges running backwards have the same value under both readings
    (`_reading_free`)? Values of at most two such symbols are probed; a premise that links them to another
    symbol leaves the question open (False)."""
    from itertools import product
    rsyms = set().union(*(c.free_symbols for c in ranges))
    if nodes is None or len(rsyms) > 2 or any(ctx.ns.get(q.name) != q for q in rsyms) \
            or not _binds_none_of(claim, rsyms):
        return False
    on = [p for p in _premise_parts(premises) if p.free_symbols & rsyms]
    if any(not p.free_symbols <= rsyms for p in on):
        return False
    order = sorted(rsyms, key=lambda q: q.name)
    fwd: list[dict] = []
    bwd: list[dict] = []
    for combo in product(_RANGE_PROBES, repeat=len(order)):
        pt = {q: sp.Integer(c) for q, c in zip(order, combo)}
        if any(in_domain(ctx.domain_for(q), v) is not True for q, v in pt.items()):
            continue
        if any(_holds_exactly(p, pt, ctx) is not True for p in on):
            continue
        st = _span_state(ranges, pt)
        if st == "forward" and len(fwd) < 3:
            fwd.append(pt)
        elif st == "backward" and len(bwd) < 3:
            bwd.append(pt)
    for pt in fwd:
        _tick()
        if recheck(_substituted(claim, pt)) == "refuted":
            return True
    for pt in bwd:
        _tick()
        if (_reading_free(nodes, pt, ctx) or _claim_reading_free(claim, nodes, pt, ctx)) and recheck(_substituted(claim, pt)) == "refuted":
            return True
    return False


def _refuted_where_backwards(claim, ev: dict, ctx: Ctx | None = None, premises: list = (),
                             recheck=None) -> bool:
    """Does the refutation of `claim` rest on a convention of one of its own operations (DECISIONS §80), so
    that it is withdrawn? Every route's point is checked here: the premises' solution set, a value pinned
    by a given (`floor` evaluated the pinned Sum, so the parser's range check missed it), a random point of
    the identity check.

    * A value convention other than a range (odd root, Mod divisor, part d4a): withdrawn when the point is
      not read back or does not decide it.
    * A Sum/Product range: the refutation stands where every range runs forward at the point. Where one
      runs backwards it stands only when the value there is the same under both readings, Karr's and the
      empty sum (`_reading_free`). Where the point is not read back or does not fix the range's symbols (a
      closed comparison after SymPy folded Sum(0, (k, 1, n - 5)) away, an antiderivative certificate, a
      random point of x alone), the claim is re-checked at values of those symbols
      (`_refuted_in_both_readings`): withdrawn unless refuted at such a point. Withdrawn before for any
      such point, a wrong step padded with a sum that is 0 under every reading was hidden (fourth audit,
      D4-ADIM-B)."""
    spans = _range_spans(claim)
    if not spans:
        return False
    from ..certify.domain import is_range_span
    pt = _refutation_point(ev, getattr(claim, "free_symbols", set()))
    others = [c for c in spans if not is_range_span(c)]
    ranges = [c for c in spans if is_range_span(c)]
    if others and (pt is None or _runs_backwards_at(others, pt)):
        return True
    if not ranges:
        return False
    if ctx is None or recheck is None:
        return pt is None or _runs_backwards_at(ranges, pt)
    # a Sum/Product that is 0 (1) under every reading takes no part (nested ones too, d4g review)
    claim = _neutralized(claim)
    ranges = [c for c in _range_spans(claim) if is_range_span(c)]
    if not ranges:
        return False
    point = _named(pt, ctx) if pt is not None else None
    state = _span_state(ranges, point) if point is not None else None
    nodes = _symbolic_range_nodes(claim)
    if state == "forward":
        return False
    if state == "backward":
        return not (_reading_free(nodes, point, ctx) or _claim_reading_free(claim, nodes, point, ctx))
    return not _refuted_in_both_readings(claim, ranges, nodes, ctx, list(premises), recheck)


def _undefined_at(conds, point: dict, ctx: Ctx) -> bool:
    """Is one of the claim's written conditions (`_written_relations`) false at the point (symbols matched
    by name)? There the claim, read as written, has no value (principle 12): the point neither refutes nor
    verifies it. A condition the point does not decide does not count."""
    by_name = {str(k): v for k, v in point.items()}
    for c in conds:
        sub = {q: by_name[q.name] for q in c.free_symbols if q.name in by_name}
        if len(sub) != len(c.free_symbols):
            continue
        if _decide(c, sub, ctx) is False:
            return True
    return False


def _check_at(claim, text: str, point: dict, ctx: Ctx, conds=()) -> tuple[str, dict]:
    """The `compute` claim checked at a point: the sides substituted separately (Eq would evaluate itself
    on substitution), a Sum/Product range there through the parser's range checks (reversed, or not an
    integer apart: the claim is not read there). A range that runs backwards at the point decides nothing,
    also when the substitution evaluated it away (`floor` of a pinned Sum: `_runs_backwards_at`). Nor does
    a point where the claim, read as written, is undefined (`conds`): sqrt(x**3) = x*sqrt(x) at x = -2,
    where neither side is real, was refuted (fourth audit, D4-ADIM-J)."""
    _tick()
    if _undefined_at(conds, point, ctx):
        return "unknown", {"reason": "claim_undefined_at_the_point"}
    pinned = Eq(claim.lhs.xreplace(point), claim.rhs.xreplace(point), evaluate=False)
    try:
        _refuse_reversed_ranges(pinned, text)
    except ParseError as e:
        return "unknown", {"reason": f"pinned_claim_not_read: {str(e)[:160]}"}
    if _runs_backwards_at(_range_spans(claim), point):
        return "unknown", {"reason": "a_range_of_the_claim_runs_backwards_at_the_point"}
    return _check_compute(pinned, ctx)


def _antiderivative_on_region(claim, ctx: Ctx, doms: dict) -> tuple[str, dict]:
    """An antiderivative claim `Integral(f, x) = F` checked on the region `doms` as F' = f: the certificate
    compares on its own domain, and its counterexample outside the region (x < 0 for the task's [0, 1])
    was no instance; a point of the region where F' != f is one (uni-010: the wrong antiderivative
    2*sqrt(x)*log(x) - 2*sqrt(x) of log(x)/sqrt(x) stays refuted under the task's interval)."""
    if not isinstance(claim, Eq):
        return "unknown", {}
    lhs, rhs = claim.lhs, claim.rhs
    if isinstance(rhs, sp.Integral) and not isinstance(lhs, sp.Integral):
        lhs, rhs = rhs, lhs
    if not isinstance(lhs, sp.Integral) or len(lhs.limits) != 1 or len(lhs.limits[0]) != 1 \
            or rhs.has(sp.Integral, sp.Limit, sp.Derivative, sp.Subs, sp.Sum, sp.Product):
        return "unknown", {}
    var = lhs.limits[0][0]
    r = sb_run("mathverify.steps.deterministic:_diff_doit", rhs.subs(sp.Symbol("C"), 0), var, timeout=ctx.timeout)
    if not r.ok:
        return "unknown", {}
    return _check_compute(Eq(r.value, lhs.function, evaluate=False), ctx, doms=doms)


def _closed_form_set(d) -> bool:
    """Is `d` a set the comparison can sample without deciding memberships in SymPy: an interval or a union
    of them, the integers or naturals, a Range, a finite set of real numbers, such a set minus finitely many
    points?"""
    if d in (S.Reals, S.Integers, S.Naturals, S.Naturals0) or isinstance(d, (sp.Interval, sp.Range)):
        return True
    if isinstance(d, sp.FiniteSet):
        return all(isinstance(c, sp.Expr) and not c.free_symbols and c.is_real is True for c in d)
    if isinstance(d, sp.Union):
        return all(_closed_form_set(a) for a in d.args)
    if isinstance(d, sp.Complement):
        return _closed_form_set(d.args[0]) and isinstance(d.args[1], sp.FiniteSet)
    return False


def _on_premises(claim, text: str, premises: list, ctx: Ctx, status: str, ev: dict,
                 conds=()) -> tuple[str, dict]:
    """A `compute` claim refuted as an identity (or a parametric form without a value), re-checked where
    the premises (the givens, the variables' constraints, the `eq` steps proved in the same branch) put
    its symbols. The identity's counterexample is no instance of the problem when the premises exclude
    it (principle 5): with n an integer, n**2 = 4 and n > 0, the right step "n**3 = 8" was refuted at
    n = 48, and with the given x > 0 "Abs(x) = x" at x = -0.00919 (part 10, 1 Oct 2026; `_pins` read only
    `s = c`).

    * The premises confine the symbols to finitely many exact values (`_finite_instances`): the claim is
      checked at each. Refuted at one where every premise holds: refuted there. Verified at every point
      not excluded: verified. Otherwise unknown; a point where a range of the problem runs backwards, or
      a premise is undecided, decides nothing (DECISIONS §80). No point at all (premises that contradict
      each other, a = 3 and a = 2): the identity check stands here, and `_compute_status` reads it against the
      problem's own premises when they hold nowhere in ℝ (`_vacuous`: withdrawn only where the step is proved to follow
      from them, kept where it is false at their exact complex solution, undecided otherwise).
    * Otherwise (a Limit or a Derivative in the claim, a premise linking a symbol that is not confined,
      too many values) a refutation stands when its point satisfies every premise on the claim's symbols
      alone. When it does not, the claim is compared again on the region those premises leave each
      symbol (solved exactly; a symbol confined to a few values at each value alone, `_region_cells`),
      and the new counterexample must satisfy them; while a point where a range of the problem runs
      backwards may be in the region, nothing is verified. Without such a counterexample one is searched
      where the premises hold (`_counterexample_on_premises`: on their equations' solutions, y = 2x + 1,
      or by sampling, x > y). A premise that also names a symbol outside the claim is not read here
      (x > 0 from x > y and y > 0 is not derived): that refutation stands.
    * `conds`, the claim's own written conditions (`_written_relations`), sort out its counterexamples too:
      a point where the claim has no value is none (D4-ADIM-J). They narrow the region a counterexample is
      searched in, never the region a refuted identity is verified on (verified only where the claim is
      defined, it is unknown).
    * The point of an antiderivative certificate is read back too (`_counterexample_point`, D4-ADIM-E); a
      refutation that names no point still stands.
    * A claim verified only with Karr's value of a range that may run backwards (`_KARR_ONLY`) is checked
      again on the region: the premises may leave no such point (n > 0)."""
    syms = getattr(claim, "free_symbols", None)
    if not isinstance(claim, Eq) or not syms or any(ctx.ns.get(q.name) != q for q in syms):
        return status, ev
    if _binders_keep_clear_of(claim, syms):
        _tick()
        inst = _finite_instances(syms, premises, ctx)
        if inst is not None:
            if inst[0] or inst[1]:
                return _check_instances(claim, text, syms, inst, ctx, ev, conds)
            return status, {**ev, "no_premise_instance": True}   # no instance at all: nothing to check it at
    if status != "refuted" and ev.get("reason") != _KARR_ONLY:
        return status, ev
    direct = [p for p in _premise_parts(premises) if p.free_symbols <= syms]
    own = [c for c in conds if c.free_symbols <= syms and c not in direct]
    if not direct and not own:
        return status, ev
    pt = _counterexample_point(ev, syms) if status == "refuted" else None
    if status == "refuted" and pt is None:
        return status, ev                    # no point read back: the refutation stands, as before
    if pt is not None and set(pt) == syms and all(_holds_exactly(p, pt, ctx) is True for p in direct) \
            and not _undefined_at(own, pt, ctx):
        return status, {**ev, "counterexample_satisfies_premises": True}
    # the region the premises leave each symbol alone (solved exactly), and within it the part where the
    # claim is defined as written
    region: dict = {}
    narrowed = False
    back: list = []
    for q in syms:
        dom, rev = ctx.domain_for(q), ctx.reversed_region(q)
        for part in (direct, own):
            before = dom
            for p in part:
                if p.free_symbols != {q} or not isinstance(p, sp.core.relational.Relational):
                    continue
                _tick()
                sol = _solved_both_readings(p, q, ctx)
                if sol is not None:
                    dom, rev = sp.Intersection(dom, sol), sp.Intersection(rev, sol)
            if part is own and dom != before:
                narrowed = True
        if dom != ctx.domain_for(q):
            region[q] = dom
        back.append(rev)
    if any(d is S.EmptySet for d in region.values()):
        return status, {**ev, "no_premise_instance": True}   # no instance: nothing to check it at

    def instance(p_):
        """Is the counterexample `p_` an instance? A symbol it does not fix was compared away (SymPy folded
        Sum(0, (k, 1, n - 5)), an antiderivative's derivative lost the constant): the refutation holds for
        each of its values, so a premise on such a symbol alone does not exclude it (D4-ADIM-B, -E); one
        that links it to a fixed symbol is not decided."""
        fixed = set(p_)
        for p in direct:
            if p.free_symbols <= fixed:
                if _holds_exactly(p, p_, ctx) is not True:
                    return False
            elif p.free_symbols & fixed:
                return False
        return not _undefined_at(own, p_, ctx)

    if pt is not None and set(pt) != syms and instance(pt):
        return status, {**ev, "counterexample_satisfies_premises": True}
    base = {"identity_refuted": ev, "premise_region": {str(k): str(v) for k, v in region.items()}}
    pending = None
    for doms in (_region_cells(region) if region else []):
        _tick()
        if not all(_closed_form_set(d) for d in doms.values()):
            # a set SymPy left unevaluated (the real roots of a cubic as an Intersection of radicals):
            # sampling it decides each membership in SymPy and took minutes (D4-ADIM-F)
            if pending is None:
                pending = ("unknown", {"reason": "premise_region_not_in_closed_form"})
            continue
        s2, ev2 = _check_compute(claim, ctx, doms=doms)
        if s2 == "refuted":
            pt2 = _counterexample_point(ev2, syms)
            if pt2 is not None and instance(pt2):
                return "refuted", {**ev2, **base, "counterexample": {str(k): str(v) for k, v in pt2.items()}}
            s3, ev3 = _antiderivative_on_region(claim, ctx, doms)
            pt3 = _counterexample_point(ev3, syms) if s3 == "refuted" else None
            if pt3 is not None and instance(pt3):
                return "refuted", {**ev3, **base, "counterexample": {str(k): str(v) for k, v in pt3.items()}}
            s2 = "unknown"
            ev2 = {**ev2, "reason": "counterexample_not_proved_an_instance"}
        if s2 != "verified" and pending is None:
            pending = (s2, ev2)
    if region and pending is None:
        try:
            reversed_left = any(b.is_empty is not True for b in back)
        except Exception:  # noqa: BLE001
            reversed_left = True
        if reversed_left:
            # a point where a range of the problem runs backwards may be an instance: no verification
            return "unknown", {**base, "reason": "reversed_range_points_undecided"}
        if narrowed and status == "refuted":
            # verified only where the claim is defined as written, a part of what the premises allow:
            # outside it the claim has no value, which verifies nothing either
            return "unknown", {**base, "reason": "verified_only_where_the_claim_is_defined"}
        return "verified", base
    # no counterexample the premises allow yet: one is searched where they put the symbols
    if _binders_keep_clear_of(claim, syms):
        found = _counterexample_on_premises(claim, text, direct, syms, ctx, region, own)
        if found is not None:
            return "refuted", {**found[1], **base, "counterexample": {str(k): str(v) for k, v in found[0].items()}}
    if pending is None:
        return "unknown", {**base, "reason": "identity_counterexample_not_an_instance"}
    return "unknown", {**pending[1], **base, "reason": pending[1].get("reason") or "undecided_on_the_premise_region"}


_MAX_TRIES = 6                       # premise-satisfying points the claim is checked at in the search


def _counterexample_on_premises(claim, text: str, direct: list, syms, ctx: Ctx, region: dict, own=()):
    """(a point every premise in `direct` holds at, where the claim is refuted, the evidence), or None:
    searched on the solutions of the premises' equations (a parametric solution sampled: y = 2x + 1) or,
    without equations, among sample points of the region (x > y). At most _MAX_TRIES points are checked.
    A point where the claim is undefined as written (`own`) is none (`_check_at`); a region not in closed
    form (`_closed_form_set`) is not sampled."""
    order = sorted(syms, key=lambda q: q.name)
    doms = {q: region.get(q, ctx.domain_for(q)) for q in order}
    eqs = [p for p in direct if isinstance(p, Eq)]
    cands: list[dict] = []
    if eqs:
        _tick()
        r = sb_run("mathverify.sandbox.ops:solve_system", eqs, order, True, timeout=ctx.timeout)
        for s_ in (r.value if r.ok and isinstance(r.value, list) else []):
            if not isinstance(s_, dict):
                continue
            rem = set(order) - set(s_)
            for v in s_.values():
                rem |= getattr(v, "free_symbols", set())
            if rem - set(order):
                continue
            rdoms = {q: doms[q] for q in sorted(rem, key=lambda q: q.name)}
            if rem and not all(_closed_form_set(d) for d in rdoms.values()):
                continue
            for pt in (sample_points(rdoms, 12, ctx.seed) + _small_integer_grid(rdoms)[:12] if rem else [{}]):
                full = {k: v.xreplace(pt) for k, v in s_.items()}
                full.update(pt)
                cands.append(full)
    elif all(_closed_form_set(d) for d in doms.values()):
        cands = sample_points(doms, 30, ctx.seed) + _small_integer_grid(doms)[:30]
    tried = 0
    for pt in cands:
        _tick()
        if set(pt) != set(order) or any(getattr(v, "free_symbols", True) for v in pt.values()):
            continue
        if not _in_domains(ctx, pt) or any(_holds(p, pt) is not True for p in direct):
            continue
        if any(_holds_exactly(p, pt, ctx) is not True for p in direct):
            continue
        tried += 1
        s_, e_ = _check_at(claim, text, pt, ctx, own)
        if s_ == "refuted":
            return pt, e_
        if tried >= _MAX_TRIES:
            break
    return None


def _region_cells(region: dict) -> list[dict]:
    """The premise region split so that a symbol confined to a few values is compared at each value alone
    (a random choice from a finite set may miss one); `region` itself when the cells would be too many."""
    from itertools import product
    choices = []
    for q, d in region.items():
        if isinstance(d, sp.Range) and d.is_finite_set is True and d.size <= _MAX_INSTANCES:
            d = sp.FiniteSet(*d)
        if isinstance(d, sp.FiniteSet) and len(d) <= _MAX_INSTANCES:
            choices.append([(q, sp.FiniteSet(c)) for c in d])
        else:
            choices.append([(q, d)])
    n = 1
    for c in choices:
        n *= len(c)
    if n > _MAX_INSTANCES:
        return [region]
    return [dict(cell) for cell in product(*choices)]


def _check_instances(claim, text: str, syms, inst, ctx: Ctx, ev: dict, conds=()) -> tuple[str, dict]:
    certain, undecided = inst
    base = {"identity_refuted": ev, "instances_by_premises": {
        "certain": [{str(k): str(v) for k, v in pt.items() if k in syms} for pt in certain],
        "undecided": [{str(k): str(v) for k, v in pt.items() if k in syms} for pt in undecided]}}
    seen: dict = {}

    def at(pt):
        key = tuple(sorted(((str(k), sp.srepr(v)) for k, v in pt.items() if k in syms)))
        if key not in seen:
            seen[key] = _check_at(claim, text, {k: v for k, v in pt.items() if k in syms}, ctx, conds)
        return seen[key]

    for pt in certain:
        s_, e_ = at(pt)
        if s_ == "refuted":
            return "refuted", {**e_, **base, "counterexample": {str(k): str(v) for k, v in pt.items() if k in syms}}
    pending = None
    for pt in certain + undecided:
        s_, e_ = at(pt)
        if s_ != "verified":
            pending = {"at": {str(k): str(v) for k, v in pt.items() if k in syms}, "status": s_,
                       "reason": e_.get("reason")}
            break
    if pending is None:
        return "verified", base
    return "unknown", {**base, "reason": "not_decided_at_every_instance", "undecided_at": pending}


def _diff_doit(e, var):
    from ..certify.calculus import classical
    return sp.simplify(classical(sp.diff(e, var).doit()))


def _doit(e):
    return sp.simplify(e.doit())


def _small_integer_grid(doms: dict) -> list[dict]:
    """Deterministic small values for integer-domain symbols (TYT solutions are small):
    guarantees that a diophantine premise like 3x+5y=41 gets hit by an integer point."""
    int_syms = [q for q, d in doms.items() if d.is_subset(S.Integers)]
    if not int_syms or len(int_syms) > 2:
        return []
    vals = list(range(-12, 41))
    pts: list[dict] = []
    if len(int_syms) == 1:
        q = int_syms[0]
        for v in vals:
            if doms[q].contains(v) == True:  # noqa: E712
                pts.append({q: sp.Integer(v)})
    else:
        a, b = int_syms
        for va in range(-6, 21):
            for vb in range(-6, 21):
                if doms[a].contains(va) == True and doms[b].contains(vb) == True:  # noqa: E712
                    pts.append({a: sp.Integer(va), b: sp.Integer(vb)})
    # non-integer symbols in the same domain map get a fixed sample so the point is complete
    for q, d in doms.items():
        if q in int_syms:
            continue
        for pt in pts:
            pt[q] = sp.Rational(1, 2) if d.contains(sp.Rational(1, 2)) == True else sp.Integer(2)  # noqa: E712
    return pts


def _negation(claim):
    if isinstance(claim, Eq):
        return sp.Ne(claim.lhs, claim.rhs)
    if isinstance(claim, sp.core.relational.Relational):
        return claim.negated
    return None


def _claim_parts(claim) -> list | None:
    """The relations an And/Or claim is made of (a chain `0 <= p <= 1`, a choice `x in {1, 2}`),
    None when a part is not a plain relation."""
    parts = list(claim.args)
    return parts if all(isinstance(a, sp.core.relational.Relational) for a in parts) else None


def _fail_set(claim, v, region, ctx: Ctx):
    """The part of `region` where the claim is false, or None when it cannot be computed exactly."""
    neg = _negation(claim)
    if neg is not None:
        rb = sb_run("mathverify.sandbox.ops:solveset_in", neg, v, region, timeout=ctx.timeout)
        return rb.value if rb.ok and not rb.value.has(sp.ConditionSet) else None
    parts = _claim_parts(claim) if isinstance(claim, (And, Or)) else None
    if parts is None:
        return None
    sets = []
    for a in parts:
        r = sb_run("mathverify.sandbox.ops:solveset_in", a, v, S.Reals, timeout=ctx.timeout)
        if not r.ok or r.value.has(sp.ConditionSet):
            return None
        sets.append(r.value)
    rb = sb_run("mathverify.steps.deterministic:_outside", region, sets, isinstance(claim, And), timeout=ctx.timeout)
    return rb.value if rb.ok and not rb.value.has(sp.ConditionSet) else None


def _outside(region, sets, conjunction: bool):
    from ..equiv.sets import unify_endpoints
    region, *sets = unify_endpoints([region, *sets])      # raises when two endpoints are undecided
    inside =sp.Intersection(*sets) if conjunction else sp.Union(*sets)
    return sp.Complement(region, inside)


def _set_counterexample(claim, premises: list, v, ctx: Ctx) -> tuple[dict | None, bool, bool]:
    """(a point of the premises' solution set, within the domain, where the claim is false; whether
    the claim is PROVED on that set; whether that set is PROVED empty). Proved means the premises'
    set is exactly computed, not empty, and the part of it where the claim fails is exactly empty.
    An And/Or claim was never tried here: "x in {pi/6, 5*pi/6}" under cos 2x = 1/2 on [0, 2*pi) was
    not refuted, and `solve`'s two principal roots made it "verified" (ayt-trig-010, 28 Sep 2026)."""
    from ..certify.calculus import _points_of
    if any(not isinstance(p, sp.core.relational.Relational) for p in premises):
        return None, False, False
    region = ctx.domain_for(v) if v.name in ctx.ns else S.Reals
    # the points where a value of the problem is a convention: an instance there (x = -1 of
    # x**(1/3) = x under the real root) is neither in nor out, so nothing is proved while one may exist
    conv = ctx.convention_region(v) if v.name in ctx.ns else S.EmptySet
    from ..equiv.numeric import real_odd_roots
    from ..sandbox.exactsets import at_risk
    periodic = []
    for p in premises:
        if at_risk(p, v) and real_odd_roots(p) == p:
            periodic.append(p)
            continue
        sol = _solved_both_readings(p, v, ctx)
        if sol is None:
            return None, False, False
        region = sp.Intersection(region, sol)
        conv = sp.Intersection(conv, sol)
    if periodic:
        # a premise with a trigonometric function is solved on what the others leave (Ctx.cut_by): on ℝ
        # SymPy reads it on one period (sandbox.exactsets), and the written cos(x) != 0 of tan x = sqrt(3)
        # on [0, pi) then left no exact set at all
        region = ctx.cut_by(v, region, periodic)
        if region is None:
            return None, False, False
        if conv is not S.EmptySet:
            conv = sp.Intersection(conv, *[sp.ConditionSet(v, p, S.Reals) for p in periodic])
    fail = _fail_set(claim, v, region, ctx)
    if fail is None:
        return None, False, False
    if fail is S.EmptySet:
        try:
            clear = conv.is_empty is True
        except Exception:  # noqa: BLE001
            clear = False
        if not clear:
            return None, False, False
        e = sb_run("mathverify.steps.deterministic:_emptiness", region, timeout=ctx.timeout)
        return None, bool(e.ok and e.value is False), bool(e.ok and e.value is True)
    spans = _range_spans(claim)
    for pt in _points_of(fail):
        point = {v: pt}
        if not _in_domains(ctx, point):
            continue
        if _runs_backwards_at(spans, point):
            continue                         # the claim's value there is a convention (part 11)
        if all(_decide(p, point, ctx) is True for p in premises) and _decide(claim, point, ctx) is False \
                and _real_instance(premises, point, ctx):
            return point, False, False
    return None, False, False


def _real_instance(premises: list, point: dict, ctx: Ctx) -> bool:
    """Whether `point` is an instance of the premises as statements about REAL values (review M1, DECISIONS §103):
    no premise is undefined as a real statement BECAUSE of the point. A premise holds at a point only as the
    statement the problem makes: `x*log(x) = log(x)/(1/x)` "holds" at x = -1 as the complex equality -i*pi = -i*pi,
    and the right reminder `x > 0` was refuted there.

    Review of §103 (DECISIONS §106): what disqualifies is a part of a premise that is real by construction (no `I`
    in it) and that the point takes out of the reals (log or an even root of a negative, a division by zero, asin(2),
    ...), or whose reality there is not decided. A premise that is complex by construction (`(a + b*I)*(1 - I) =
    3 + I` with real a, b) is a statement about complex numbers that real points satisfy or not: its sides are not
    real, and the §103 rule ("every side real") discarded every counterexample under such a given, so `a = 2` and
    `(a + b)**2 = a**2 + b**2` were no longer refuted. Only for variables of a real domain (a complex one takes
    complex values)."""
    try:
        if any(not (ctx.domain_for(v) if v.name in ctx.ns else S.Reals).is_subset(S.Reals) for v in point):
            return True
    except Exception:  # noqa: BLE001 - the domain not read: the real reading, the stricter one
        pass
    names = set(point)

    def relations(p):
        if isinstance(p, (And, Or, sp.Not)):
            for a in p.args:
                yield from relations(a)
        elif isinstance(p, sp.core.relational.Relational):
            yield p

    for p in premises:
        for rel in relations(p):
            for side in (rel.lhs, rel.rhs):
                if not isinstance(side, sp.Basic):
                    continue
                for node in sp.preorder_traversal(side):
                    if not isinstance(node, sp.Expr) or node.is_Atom or not (node.free_symbols & names) \
                            or node.has(sp.I):
                        continue                  # a constant, or a part complex by construction: not the point's
                    try:
                        v = node.subs(point, simultaneous=True)
                    except Exception:  # noqa: BLE001
                        return False
                    if not isinstance(v, sp.Expr) or v.free_symbols:
                        continue                  # not a number here: the premise's own check decides
                    r = v.is_extended_real
                    if r is True and v.is_finite is False:
                        r = False                 # oo: a division by zero read as a limit is no real value
                    if r is None:
                        try:
                            n = v.evalf(30)
                            r = bool(n.is_real) if n.is_number else None
                        except Exception:  # noqa: BLE001
                            r = None
                    if r is not True:
                        return False
    return True


def _emptiness(s) -> bool | None:
    """SymPy's decision on whether the set is empty; None when undecided. Only False proves a claim
    on the set: a vacuous proof is no proof."""
    return s.is_empty


def _decide(rel, point: dict, ctx: Ctx) -> bool | None:
    """Truth of a relation at a point, exact at exact zeros: the difference of the sides is
    simplified first, and a numeric sign is only trusted when it is far from zero. `_holds`
    compares tolerantly, which misreads x^2 - 2x - 1 >= 0 at x = 1 - sqrt(2) (measured; on 28 Sep 2026
    `_holds` read it right, and agreed with this function on every boundary point tried)."""
    if isinstance(rel, (And, Or)):
        vals = [_decide(a, point, ctx) for a in rel.args]
        if isinstance(rel, And):
            return False if False in vals else True if all(v_ is True for v_ in vals) else None
        return True if True in vals else False if all(v_ is False for v_ in vals) else None
    if not isinstance(rel, sp.core.relational.Relational):
        return None
    try:
        a, b = rel.lhs.subs(point, simultaneous=True), rel.rhs.subs(point, simultaneous=True)
    except Exception:  # noqa: BLE001
        return None
    if a.free_symbols or b.free_symbols:
        return None
    from ..equiv.forms import UnverifiedForm, checked_forms
    try:
        a, b = checked_forms(a, ctx.timeout), checked_forms(b, ctx.timeout)
    except UnverifiedForm:
        return None                       # SymPy's closed form unconfirmed: simplify would trust it
    r = sb_run("mathverify.sandbox.ops:simplify_diff", a, b, timeout=ctx.timeout)
    if not r.ok:
        return None
    d = r.value
    if d == 0:
        sign = 0
    elif isinstance(d, sp.Rational):
        # an exact difference has an exact sign, however small: with SymPy's confirmed 0 for
        # ∫_0^{2π} sin x dx, the step "∫_0^{2π} sin x dx = 10^-40" went undecided below (30 Sep 2026)
        sign = 1 if d > 0 else -1
    else:
        # evaluated in the sandbox, bounded in time: one in-process evaluation held the GIL for minutes
        # (d4g review S8-S12)
        r = sb_run("mathverify.steps.deterministic:_numeric_sign", d, a, b, timeout=_bounded(ctx.timeout))
        if not r.ok or r.value is None or r.value == "small":
            return None
        if r.value == "complex":
            return None if isinstance(rel, (Eq, sp.Ne)) else False
        sign = r.value
    if isinstance(rel, Eq):
        return sign == 0
    if isinstance(rel, sp.Ne):
        return sign != 0
    if isinstance(rel, sp.StrictLessThan):
        return sign < 0
    if isinstance(rel, sp.LessThan):
        return sign <= 0
    if isinstance(rel, sp.StrictGreaterThan):
        return sign > 0
    if isinstance(rel, sp.GreaterThan):
        return sign >= 0
    return None


def _numeric_sign(d, a, b):
    """The sign of the difference `d` of `a` and `b` at 60 digits, trusted only far from zero: 1 or -1,
    "small" (within 1e-40 of the larger side), "complex", or None (not evaluated). Run in the sandbox."""
    from ..equiv.numeric import to_mp
    import mpmath as mp
    try:
        dv = to_mp(d, 60)
        av, bv = to_mp(a, 60), to_mp(b, 60)
    except Exception:  # noqa: BLE001
        return None
    if isinstance(dv, mp.mpc) or isinstance(av, mp.mpc) or isinstance(bv, mp.mpc):
        return "complex"
    scale = max(abs(av), abs(bv), mp.mpf(1))
    if abs(dv) <= mp.mpf(10) ** -40 * scale:
        return "small"
    return 1 if dv > 0 else -1


def _inline_call(fn_path: str, *args):
    """`fn_path(*args)` in the sandbox's worker, its own CAS calls inline there (see _sandboxed_equivalent)."""
    import os
    from ..sandbox.pool import _resolve
    os.environ["MATHVERIFY_SANDBOX"] = "inline"
    return _resolve(fn_path)(*args)


def _bounded(t: float) -> float:
    """A sandbox timeout of at most `t` seconds that does not run past the step's budget."""
    d = _deadline.get()
    return t if d is None else max(1.0, min(t, d - time.monotonic()))


def _is_assignment(claim) -> bool:
    """An equation, or a finite choice of equations (`x in {1, 2}`): the shape of "let n = 20"."""
    return isinstance(claim, Eq) or (isinstance(claim, Or) and all(isinstance(a, Eq) for a in claim.args))


def _outside_domain(claim, ctx: Ctx) -> bool:
    """True when the assignment has one variable and no value of its domain satisfies it (proved):
    "n = 0" for a positive integer n, "n = 2" where the declared constraints leave only n = 1. Such a
    step defines nothing, every instance of the problem contradicts it; made definitional with
    "n = 20", it was no longer refuted and a solution with it and the right answer became CORRECT
    (probe of 28 Sep 2026; refuted before). Anything undecided is False: the step stays a definition."""
    if len(claim.free_symbols) != 1:
        return False
    (v,) = claim.free_symbols
    if ctx.ns.get(v.name) != v:
        return False
    # a point where a value of the problem is a convention (x = 0 next to x**0) is not outside it
    dom = sp.Union(ctx.domain_for(v), ctx.convention_region(v))
    for part in (claim.args if isinstance(claim, Or) else (claim,)):
        r = sb_run("mathverify.sandbox.ops:solveset_in", part, v, dom, timeout=ctx.timeout)
        if not r.ok or r.value.has(sp.ConditionSet):
            return False
        e = sb_run("mathverify.steps.deterministic:_emptiness", r.value, timeout=ctx.timeout)
        if not (e.ok and e.value is True):
            return False
    return True


def _nowhere_true(claim, ctx: Ctx) -> dict | None:
    """A point of the (single) variable's domain where the claim is false, checked exactly."""
    (v,) = claim.free_symbols
    dom = ctx.domain_for(v)
    for c in (0, 1, -1, 2, sp.Rational(1, 2), 10):
        try:
            if dom.contains(c) is not sp.true:
                continue
        except Exception:  # noqa: BLE001
            continue
        if _holds(claim, {v: sp.Integer(c) if isinstance(c, int) else c}) is False:
            return {str(v): str(c)}
    return None


def _point_symbol(claim, ctx: Ctx):
    """The symbol a claim gives a constant value ("x = 0", "y = -1", "x in {1, 2}"), else None."""
    sym = None
    for a in (claim.args if isinstance(claim, Or) else (claim,)):
        if not isinstance(a, Eq):
            return None
        side = next((s_ for s_, o in ((a.lhs, a.rhs), (a.rhs, a.lhs))
                     if isinstance(s_, sp.Symbol) and not o.free_symbols), None)
        if side is None or ctx.ns.get(side.name) != side or (sym is not None and side != sym):
            return None
        sym = side
    return sym


def _has_continuum(s) -> bool:
    """True when the set holds an interval of positive length. A discrete infinite set (the roots
    k*pi + pi/3 of tan x = sqrt(3), the natural numbers) does not: a value picked from it is a root,
    to be checked, not a free choice."""
    if s == S.Reals:
        return True
    if isinstance(s, sp.Interval):
        return bool((s.measure > 0) == True)  # noqa: E712 (sympy tri-state)
    if isinstance(s, sp.Union):
        return any(_has_continuum(a) for a in s.args)
    if isinstance(s, sp.Complement):
        return _has_continuum(s.args[0]) and s.args[1].is_finite_set is True
    return False


def _continuum(s, ctx: Ctx) -> bool:
    r = sb_run("mathverify.steps.deterministic:_has_continuum", s, timeout=ctx.timeout)
    return bool(r.ok and r.value is True)


def _free_choice(claim, v, premises: list, ctx: Ctx, every: bool = False) -> dict | None:
    """A witness when the premises leave `v` free over a continuum and the claim's value of `v` is
    one of those they allow; None otherwise. "x = 0" after the line y = 2x − 1 is then a CHOICE (the
    point where the line meets the y-axis), not a consequence: it was refuted and a right solution
    was INCORRECT (V13, 28 Sep 2026). A value the premises exclude is still refuted, and so is one
    picked from a finite or discrete set (a root of x² = 4, of tan x = sqrt(3)). `every`: each value
    the claim names must be allowed. A list of values one of which the premises exclude is no choice
    ("x = 1 or x = -5" for x**2 - 4x - 5 < 0 is a wrong list of its roots; skipped for its 1, a right
    solution with it was CORRECT once its root equation was no longer refuted, audit of the branch);
    nor is a claim refuted on the boundary of an inequality ("x = 2 or x = 4" for x**2 - 5x + 6 <= 0)."""
    if any(not isinstance(p, sp.core.relational.Relational) for p in premises):
        return None
    syms = set().union({v}, *(p.free_symbols for p in premises))
    if any(ctx.ns.get(q.name) != q for q in syms):
        return None
    eqs = [p for p in premises if isinstance(p, Eq)]
    if syms == {v} or not eqs:
        region = ctx.domain_for(v)
        for p in premises:
            if p.free_symbols == {v}:
                r = sb_run("mathverify.sandbox.ops:solveset_in", p, v, S.Reals, timeout=ctx.timeout)
                if not r.ok or r.value.has(sp.ConditionSet):
                    return None
                region = sp.Intersection(region, r.value)
        if not _continuum(region, ctx):
            return None
    else:
        r = sb_run("mathverify.sandbox.ops:solve_system", eqs, sorted(syms, key=lambda s_: s_.name), True,
                   timeout=ctx.timeout)
        sols = [s_ for s_ in r.value if isinstance(s_, dict)] if r.ok and isinstance(r.value, list) else []
        if not sols:
            return None
        params = set()
        for s_ in sols:
            params |= s_[v].free_symbols if v in s_ else {v}
        if not any(_continuum(ctx.domain_for(q), ctx) for q in params):
            return None
    first = None
    for part in (claim.args if isinstance(claim, Or) else (claim,)):
        c = part.rhs if part.lhs == v else part.lhs
        rest = sorted(syms - {v}, key=lambda s_: s_.name)
        cands: list[dict] = [{}]
        if rest:
            sub = [p.subs(v, c) for p in eqs]
            sub = [p for p in sub if p is not sp.true]
            cands = []
            if sub and all(isinstance(p, Eq) for p in sub):
                r = sb_run("mathverify.sandbox.ops:solve_system", sub, rest, True, timeout=ctx.timeout)
                for s_ in (r.value if r.ok and isinstance(r.value, list) else []):
                    if isinstance(s_, dict):
                        free = {q: sp.Integer(0) for q in rest if q not in s_}
                        free.update({q: sp.Integer(0) for e in s_.values() for q in e.free_symbols})
                        cands.append({q: s_.get(q, q).subs(free) for q in rest})
            if not sub:
                cands = sample_points({q: ctx.domain_for(q) for q in rest}, 24, ctx.seed)
        found = next((point for point in ({v: c, **pt} for pt in cands)
                      if _in_domains(ctx, point) and all(_decide(p, point, ctx) is True for p in premises)), None)
        if found is not None and not every:
            return found
        if found is None and every:
            return None
        first = first or found
    return first if every else None


def _premises_hold_nowhere(ctx: Ctx) -> bool:
    """Are the problem's own premises (its givens, the task's relation, the variables' constraints and written
    conditions) PROVED to hold at no point (cached)? One symbol: the domain (with its convention points) cut by the
    exactly solved sets of the premises, proved empty; a premise with a trigonometric function (`at_risk`) or not
    solved exactly is left out (the set stays a superset). Several: no point by `_finite_instances`, or equations with
    no real solution by a proved complete list (`_proved_points`). The steps the solution takes are no premise here: a
    step may be wrong."""
    key = "steps:premises_hold_nowhere"
    if key not in ctx.cache:
        try:
            ctx.cache[key] = _premises_proved_empty(ctx)
        except _OutOfTime:
            raise
        except Exception:  # noqa: BLE001 - a failed proof proves nothing
            ctx.cache[key] = False
    return ctx.cache[key]


def _problem_premise_parts(ctx: Ctx) -> list:
    """The problem's own premises (`_premise_parts` of the givens, the task's relation, the variables' constraints and
    written conditions); never a step of the solution."""
    return _premise_parts(list(ctx.givens()) + _task_relations(ctx.ir, ctx) + list(ctx.var_constraints()))


def _premises_proved_empty(ctx: Ctx) -> bool:
    from ..equiv.numeric import real_odd_roots
    from ..sandbox.exactsets import at_risk
    parts = _problem_premise_parts(ctx)
    if not parts:
        return False
    syms = set().union(*(p.free_symbols for p in parts))
    if any(ctx.ns.get(q.name) != q for q in syms):
        return False
    if len(syms) > 1:
        inst = _finite_instances(syms, parts, ctx)
        if inst is not None:
            return not inst[0] and not inst[1]
        # equations with no real solution, proved (`_proved_points`: x + y = 1 and 2x + 2y = 3)
        eqs = [p for p in _real_parts(parts, ctx) if isinstance(p, Eq) or p is sp.false]
        if any(p is sp.false for p in eqs):
            return True
        if not eqs:
            return False
        return _proved_points(eqs, sorted(set().union(*(p.free_symbols for p in eqs)), key=lambda q: q.name),
                              ctx) == []
    (v,) = syms
    region = sp.Union(ctx.domain_for(v), ctx.reversed_region(v))
    solved = False
    for p in parts:
        if not isinstance(p, sp.core.relational.Relational) or (at_risk(p, v) and real_odd_roots(p) == p):
            continue
        s_ = _solved_both_readings(p, v, ctx)
        if s_ is not None:
            region, solved = sp.Intersection(region, s_), True
    if not solved:
        return False
    e = sb_run("mathverify.steps.deterministic:_emptiness", region, timeout=ctx.timeout)
    return bool(e.ok and e.value is True)


# a `compute` step refuted as an identity under premises with no instance, neither shown to follow from them nor refuted
# at one of their complex solutions: its reading is undecided (a wrong identity, or a vacuous consequence), and the
# solution is never CORRECT with it (final attack, audit of the lens-4 branch SA-YO-1)
STEP_READING_UNDECIDED = "step_reading_undecided"

# A step whose check did not run to its end is not a step the checkers could not decide. A crash (an exception in the
# checker, a sandbox worker that never ran the call) decided nothing, so its silence is no agreement: the solution is
# never CORRECT with it, as for a crash of the whole layer (`layer_exception`). It never occurs on the item set (0 of
# 280 items, DECISIONS §97); a measured instance was a worker that could not be started, after which every step of a D
# item was left unknown and the wrong step was approved without a word. A step that ran out of its time (or its
# worker's memory cap) is a check left undecided, a not-proved abstention like `cas_timeout`: said on the result, so
# a measurement counts it, while a certificate's CORRECT stands.
STEP_CHECK_CRASHED = "step_check_crashed"
STEP_CHECK_TIMED_OUT = "step_check_timed_out"

# A solver's own symbol is skipped without penalty (principle 5) because some step ties it to the problem's symbols
# (`u = sqrt(x + 4)`): the steps around it are still read. A symbol no step ties to any variable of the IR is not a
# substitution but another vocabulary for the problem: every step that names it goes unread, and the steps that were
# read can all be silent, so the answer alone decided CORRECT. Measured (F3 stage 2, DECISIONS §98): tyt-say-016's
# hand steps name `n`, its extracted IR names the number otherwise, all four steps were skipped and the wrong
# `3*n = 74` was approved. The solution is never CORRECT with such a symbol.
# A tie is no longer a step that merely names the symbol next to a variable (DECISIONS §99): `c = n + 4`, itself
# unread, let every other step go unread. A symbol is read through its explicit definition (`u = sqrt(x + 4)`,
# `n = 24`: the symbol alone on one side), substituted into the steps after it; it is tied when the definition
# names a variable of the IR, or when a step that names both is read and verified. A step left unread, and a
# symbol never tied, forbid CORRECT.
STEP_SYMBOLS_UNBOUND = "step_symbols_unbound"
_IDENT = re.compile(r"[A-Za-z_][A-Za-z_0-9]*")

# P2 (DECISIONS §101). A claim written under `note`, `assert` or `conclude` was skipped unread (`kind_not_checkable`):
# a provably false statement written there was approved in 827 of 828 injected variants (design P2 §4, class b). Such
# a claim is now read verify-only, with the premises an `eq` step would get at its position: it never joins the
# premise pool, the choices or the solver's definitions, and never counts as a refutation (`n_refuted`), because
# SOLVER_FORMAT does not make these kinds checked steps and a note may hold a hypothesis ("try x = 4"). One that the
# step layer refutes when it reads it forbids CORRECT (UNKNOWN, not INCORRECT: ambiguity abstains). On the 280 items
# no aside is refuted (20 asides with a claim, none refuted), so no verdict moves.
UNCHECKED_CLAIM_REFUTED = "unchecked_claim_refuted"
ASIDE_KINDS = ("note", "assert", "conclude")

# The accounting of each step for the argument status (`verifier.argument_status`, design P2 §2). A claim is
# verified (V, V_ASIDE), refuted (REFUTED, ASIDE_REFUTED), accepted without a check because it claims nothing (DEF: a
# solver's definition, the problem's own object, the choice of a free symbol), an assumption (ASSUME: a `case`),
# prose (PROSE: no claim), or unread (UNREAD, ASIDE_UNREAD). STATES_ANSWER: a claim the checkers could not decide that
# states the claimed answer itself (a `conclude`, or an equation that defines the task's object, the tangent
# `y - 1 = 2*(x - 1)`); it counts as verified only when the answer is certified, which the verifier decides later.
class Account(str, Enum):
    """The closed set of step accounts (review A3, DECISIONS §103): `step_account` returns one of these and
    `verifier.argument_status` maps every member explicitly, so a new or misspelt account is a reading gap there,
    never a silent pass."""
    V = "V"
    DEF = "DEF"
    ASSUME = "ASSUME"
    PROSE = "PROSE"
    V_ASIDE = "V_ASIDE"
    ASIDE_REFUTED = "ASIDE_REFUTED"
    ASIDE_UNREAD = "ASIDE_UNREAD"
    UNREAD = "UNREAD"
    REFUTED = "REFUTED"
    STATES_ANSWER = "STATES_ANSWER"
    RESTRICT = "RESTRICT"


ACCOUNTS = tuple(a.value for a in Account)
# DECISIONS §101.9. RESTRICT: a domain reminder (`assert x > 0`) that is no consequence of what the IR declares about its
# variable, but excludes only points the task never reads: where the task's own operand (the limit's expression, the
# integrand, f) has no value, or, for a limit, points away from the limit point. It claims nothing about the problem
# that could be false there, so it is not unread; it is no verified claim either (`x > 3` for x -> oo is false at
# x = 1), so it never counts as one and never anchors. A reminder that restricts anything else (a case restriction the
# problem does not imply) stays unread, or refuted when a premise point violates it.
RESTRICTION = "restriction"
_ACCEPTED_SKIPS = ("solver_definition", "states_a_task_object", "choice_of_a_free_symbol")
_DEFINITIONAL = "definitional_claim_introduces_unconstrained_symbols"
# the shape `answers_equivalent` compares an answer of each kind under; the other kinds (dne, none, infinite,
# condition) have no claim that states them as a value, so no anchor is defined for them
_ANSWER_SHAPES = {"value": "scalar", "expression": "expression", "count": "count", "set": "set", "interval": "set",
                  "equation": "equation"}
_UNREAD_SYMBOL_REASONS = ("undeclared_symbol", "redefinition_of_a_solver_symbol")
# one number and one trailing degree mark, in the notations `normalize.parse.unit_marks` reads (review M4)
_ONE_DEGREE_NUMBER = re.compile(r"\s*[+-]?\d+(?:\.\d+)?\s*(?:°|\bderece\b|\bdeg\b"
                                r"|(?:\^|\*\*)\s*(?:\{\s*\\circ\s*\}|\\circ)|\\degree)\s*", re.IGNORECASE)


def step_account(entry: dict, answer_certified: bool | None) -> Account:
    """The class of one step entry of `check_steps` (see `ACCOUNTS`), from the entry as it stands: the verifier
    rewrites statuses after the layer ran (an arg convention, `verifier._convention_steps_unknown`), so the class
    is computed from the status, never stored as a verdict. `answer_certified`: whether the claimed answer was
    certified; None while it is not known yet (a claim that states the answer is then STATES_ANSWER)."""
    kind = entry.get("kind")
    if kind == "case":
        return Account.ASSUME
    if kind in ASIDE_KINDS:
        read = entry.get("read")
        if read is None:
            return Account.PROSE
        if read == "verified":
            return Account.V_ASIDE
        if read == "refuted":
            return Account.ASIDE_REFUTED
        if read == "accepted":
            return Account.DEF
        if read == RESTRICTION:
            return Account.RESTRICT
        if read == "states_the_answer":
            return (Account.STATES_ANSWER if answer_certified is None
                    else Account.V_ASIDE if answer_certified else Account.ASIDE_UNREAD)
        return Account.ASIDE_UNREAD
    status, reason = entry.get("status"), str(entry.get("reason") or "")
    ev = entry.get("evidence")
    ev_reason = str(ev.get("reason") or "") if isinstance(ev, dict) else ""
    if reason == "no_claim":
        return Account.PROSE
    if status == "verified":
        return Account.V
    if status == "refuted":
        # a claim refuted only at the solver's chosen point is not counted as a refutation (`chosen` in the loop):
        # it is a claim the layer did not decide
        return Account.UNREAD if entry.get("chosen") else Account.REFUTED
    if status == "skipped" and (reason in _ACCEPTED_SKIPS or ev_reason in _ACCEPTED_SKIPS):
        return Account.DEF
    if entry.get("states_answer"):
        return Account.STATES_ANSWER if answer_certified is None else Account.V if answer_certified else Account.UNREAD
    return Account.UNREAD


def unread_is_symbol(entry: dict) -> bool:
    """An unread entry that is unread because it names a symbol nothing defines (or redefines one)."""
    return str(entry.get("reason") or "").startswith(_UNREAD_SYMBOL_REASONS)


def _claim_value_set(c):
    """{values} of `x = v` / `x = a | x = b`, or the solution set of a one-variable relation; else None."""
    try:
        if isinstance(c, Eq) and c.lhs.is_Symbol and not c.rhs.free_symbols:
            return sp.FiniteSet(c.rhs)
        if isinstance(c, Or) and all(isinstance(a, Eq) and a.lhs.is_Symbol and not a.rhs.free_symbols
                                     for a in c.args):
            return sp.FiniteSet(*[a.rhs for a in c.args])
        if isinstance(c, sp.Contains) and c.args[0].is_Symbol and isinstance(c.args[1], sp.Set) \
                and not c.args[1].free_symbols:
            return c.args[1]
        if isinstance(c, sp.core.relational.Relational) and len(c.free_symbols) == 1:
            return c.as_set()
    except Exception:  # noqa: BLE001 - no set read
        return None
    return None


# DECISIONS §101.9: the task kinds whose variable is bound by the task's own operator, with the parameter that holds the
# operand. Only there can a reminder be a restriction (RESTRICT): elsewhere the variable is the problem's unknown, whose
# domain (`Ctx.domain_for`) already holds the problem's written conditions, so a reminder about it is a consequence of
# the IR or it is not read.
_BOUND_OPERAND = {"limit": "expr", "derivative": "f", "antiderivative": "integrand", "definite_integral": "integrand",
                  "extremum": "f", "tangent_line": "f"}
_REMINDER_RELATIONS = (sp.StrictLessThan, sp.LessThan, sp.StrictGreaterThan, sp.GreaterThan, sp.Unequality)
# a call of a computing operator in an aside's text: such an aside is read as a `compute` step when the `eq` reading
# leaves it undecided (§101.9)
_CALCULUS_CALL = re.compile(r"(?<![\w.])(Integral|Derivative|Limit|Sum|Product|integrate|diff|limit|summation)\s*\(")


def _is_reminder(c) -> bool:
    """A domain reminder: an inequality or `!=`, or a chain (And) of them. An equation is a claim, never a reminder."""
    if isinstance(c, And):
        return bool(c.args) and all(isinstance(a, _REMINDER_RELATIONS) for a in c.args)
    return isinstance(c, _REMINDER_RELATIONS)


def _reminder_reading(cond, var, domain, window: list, natural: list | None, point, side,
                      written: list = ()):
    """Sandboxed (it solves): how the reminder `cond`, on `var` alone, stands to the task (DECISIONS §101.9, §106).

    'entailed': it holds at every point of the region the IR declares for `var` (its domain, `Ctx.domain_for`, cut to
    the task's interval and the step's case assumptions on `var`, `window`), and that region is not empty: a
    consequence of the IR, like a verified `eq` step.
    'restriction': `natural` (the definedness conditions of the task's operand, as written) is given, and inside that
    region the reminder fails only where the operand has no value (`point` None); for a limit at `point` (from `side`,
    '+', '-' or None for both) it fails at no point of the operand's domain near `point`, and the points it keeps still
    approach `point`.
    ('refuted', value): `natural` is given (the variable is the one the task's own operator binds) and the reminder
    keeps NO point the task reads its variable at: for a limit, on no side the limit reads does a point of the
    operand's domain where it holds approach `point` (`x > 5`, `x < 0` for x -> 2; `x > 1` for x -> 0+; `x < 3` for
    x -> oo); for another operator, it holds at no point of the operand's domain in the declared region. No reading
    saves it: as a claim it is false where the task reads the variable, and as a case it leaves the task nothing to
    compute. `value` is a point the task reads where it is false, checked exactly. A reminder that keeps part of what
    the task reads (`x > 2` for a two-sided limit at 2, `x > 0` for the antiderivative of x**2) may be a case the
    solver splits on: neither a restriction nor refuted, it stays unread (None). Review of §103 (DECISIONS §106): such
    reminders went to the `eq` reading, unconstrained before any step on `var` and refuted at an arbitrary point after
    one, so their reading depended on where they stood.
    `written`: the conditions under which the reminder, read as written, has a value (`_written_relations`); it holds
    only where they do (principle 12: SymPy's solution set of `1/x != 0` is all of ℝ, 0 included, where the text has
    no value), and a point where one fails is no counterexample. None otherwise; a set that is not solved exactly
    decides nothing (`Ctx.condition_set`)."""
    held = Ctx.condition_set(cond, var)
    if held is None:
        return None
    defined = S.Reals
    for c in written:
        part = Ctx.condition_set(c, var)
        if part is None:
            return None
        defined = sp.Intersection(defined, part)
    false_set = sp.Complement(defined, held)          # where the reminder has a value and is false
    held = sp.Intersection(held, defined)
    region = domain
    for w in window:
        part = Ctx.condition_set(w, var)
        if part is None:
            return None
        region = sp.Intersection(region, part)
    if region.is_empty is False and region.is_subset(held) is True:
        return "entailed"
    if natural is None:
        return None
    reach = region
    for c in natural:
        part = Ctx.condition_set(c, var)
        if part is None:
            return None
        reach = sp.Intersection(reach, part)
    wrong = sp.Intersection(reach, false_set)          # points the task reads where the reminder is false

    def refuted(candidates):
        for pt in candidates:
            got = _reminder_counterexample(cond, var, written, wrong, pt)
            if got is not None:
                return "refuted", got
        return None

    good = sp.Intersection(reach, held)
    if point is None:
        if reach.is_empty is False and reach.is_subset(held) is True:
            return "restriction"
        return refuted(_set_samples(wrong)) if good.is_empty is True else None
    bad = sp.Complement(reach, held)
    if point in (sp.oo, -sp.oo):
        up = point == sp.oo
        far = (lambda s_: s_.sup) if up else (lambda s_: s_.inf)
        bad_ok = bad.is_empty is True or sp.sympify(far(bad)).is_finite is True
        if bad_ok and good.is_empty is False and far(good) == point:
            return "restriction"
        kept_far = good.is_empty is False and far(good) == point
        if not kept_far and (good.is_empty is True or sp.sympify(far(good)).is_finite is True) \
                and wrong.is_empty is False and far(wrong) == point:
            return refuted((1 if up else -1) * sp.Integer(2) ** k for k in range(1, 64))
        return None
    if not (getattr(point, "is_real", None) and point.is_finite):
        return None
    approached, restricts, kept_nowhere, witness_sides = False, True, True, []
    for s_ in (("+", "-") if side not in ("+", "-") else (side,)):
        half = sp.Interval.open(point, sp.oo) if s_ == "+" else sp.Interval.open(-sp.oo, point)
        sign = 1 if s_ == "+" else -1
        b, g = sp.Intersection(bad, half), sp.Intersection(good, half)
        edge = (lambda x_: x_.inf) if s_ == "+" else (lambda x_: x_.sup)
        if not (b.is_empty is True or (sp.sympify((edge(b) - point) * sign)).is_positive is True):
            restricts = False
        if g.is_empty is False and sp.sympify(edge(g) - point).is_zero is True:
            approached = True
        if not (g.is_empty is True or (sp.sympify((edge(g) - point) * sign)).is_positive is True):
            kept_nowhere = False            # kept points near `point` on this side, or not decided
        w = sp.Intersection(wrong, half)
        if w.is_empty is False and sp.sympify(edge(w) - point).is_zero is True:
            witness_sides.append(sign)
    if restricts and approached:
        return "restriction"
    if kept_nowhere:
        for sign in witness_sides:
            got = refuted(point + sign * sp.Rational(1, 2 ** k) for k in range(1, 64))
            if got is not None:
                return got
    return None


def _set_samples(s, limit: int = 12):
    """A few exact points of a set of reals, for a counterexample: a finite set's elements, an interval's midpoint
    (or a point one past its finite end), the same for each part of a union. Nothing for any other set."""
    out = []
    parts = list(s.args) if isinstance(s, sp.Union) else [s]
    for part in parts:
        if isinstance(part, sp.FiniteSet):
            out.extend(list(part.args)[:limit])
        elif isinstance(part, sp.Interval):
            a, b = part.start, part.end
            if a.is_finite and b.is_finite:
                out.append((a + b) / 2)
            elif a.is_finite:
                out.append(a + 1)
            elif b.is_finite:
                out.append(b - 1)
            else:
                out.append(sp.Integer(0))
        if len(out) >= limit:
            break
    return out


def _reminder_counterexample(cond, var, written, wrong, pt):
    """`pt` when it is an exact real point of `wrong` where the reminder is defined as written and false, decided
    exactly (no tolerance); else None."""
    try:
        pt = sp.nsimplify(pt) if isinstance(pt, sp.Float) else sp.sympify(pt)
        if not (pt.is_real and pt.is_finite) or wrong.contains(pt) is not sp.true:
            return None
        if any(sp.sympify(c).subs(var, pt) is not sp.true for c in written):
            return None
        return pt if sp.sympify(cond).subs(var, pt) is sp.false else None
    except Exception:  # noqa: BLE001 - no point decided
        return None


def _condition_value_set(cond, var):
    """Sandboxed: `Ctx.condition_set` of a condition on `var` alone (None when it is not solved exactly)."""
    return Ctx.condition_set(cond, var)


def _solver_text(text: str) -> str:
    from ..normalize.parse import _strip_invisible, preclean
    return preclean(_strip_invisible(text))


def _with_definitions(text: str, defs: dict[str, str]) -> str | None:
    """`text` with each defined solver symbol replaced by its definition, or None where a name is used as a
    function (`f(2)`): a definition of a value says nothing about a call."""
    out = _solver_text(text)
    for name, expr in defs.items():
        if re.search(rf"(?<![A-Za-z_0-9.]){re.escape(name)}\s*\(", out):
            return None
        out = re.sub(rf"(?<![A-Za-z_0-9.]){re.escape(name)}(?![A-Za-z_0-9])", lambda _m, e=expr: e, out)
    return out


def _bare_sides(text: str) -> tuple[str, str] | None:
    """The two sides of a claim written as one equation `L = R`, else None."""
    from ..normalize.parse import _split_top_level
    try:
        parts = _split_top_level(_solver_text(text))
    except Exception:  # noqa: BLE001
        return None
    if len(parts) != 2 or parts[1][0] != "=":
        return None
    return parts[0][1].strip(), parts[1][1].strip()


def _tuple_parts(text: str) -> list[str] | None:
    """The top-level comma-separated parts of a parenthesized tuple `(a, b, ...)` (two or more), else None."""
    t = text.strip()
    if len(t) < 2 or t[0] != "(" or t[-1] != ")":
        return None
    parts, depth, cur = [], 0, []
    for ch in t[1:-1]:
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
            if depth < 0:
                return None             # `(a), (b)`: the outer parentheses close early, no tuple
        if ch == "," and depth == 0:
            parts.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    parts.append("".join(cur).strip())
    return parts if depth == 0 and len(parts) >= 2 and all(parts) else None


def _solver_definition(text: str, fresh: set, defs: dict[str, str], ns: dict[str, Any]):
    """(name, expression text) when `text` defines one new solver symbol: the symbol alone on one side, the other
    side over names the problem declares or the solver defined earlier. Else None."""
    sides = _bare_sides(text)
    new = set(fresh) - set(defs)
    if sides is None or len(new) != 1:
        return None
    name = next(iter(new))
    for alone, other in (sides, sides[::-1]):
        if alone != name or name in _IDENT.findall(other):
            continue
        if not set(_IDENT.findall(other)) - set(ns) <= set(defs):
            return None
        expr = _with_definitions(other, defs)
        if expr is None:
            return None
        try:
            parse_relation(f"({expr}) = 0", ns)
        except Exception:  # noqa: BLE001 - not an expression the parser reads
            return None
        return name, f"({expr})"
    return None


def _undeclared_names(text: str, ns: dict[str, Any]) -> set:
    from ..normalize.parse import _check_safe, _strip_invisible, preclean
    try:
        return {n for n in _check_safe(preclean(_strip_invisible(text)), ns) if n not in ns}
    except Exception:  # noqa: BLE001 - reported as malformed elsewhere
        return set()


def _check_not_run(status: str, ev, sandbox_failures=()) -> str | None:
    """`STEP_CHECK_CRASHED` or `STEP_CHECK_TIMED_OUT` for a step left unknown because its check did not finish:
    an exception in the checker, its time budget, or a sandbox call made for it that did not run (`sandbox_failures`,
    the failed calls `sandbox.pool.failures` collected while the step was checked). A call that ran and raised is the
    computation's own answer (SymPy could not do it), not a check that did not run."""
    if status != "unknown":
        return None
    reason = str(ev.get("reason") or "") if isinstance(ev, dict) else ""
    if reason.startswith("checker_exception") or any("sandbox_unavailable" in r.flags for r in sandbox_failures):
        return STEP_CHECK_CRASHED
    if reason in ("step_time_budget_exceeded", "solution_time_budget_exceeded") or any(
            r.timed_out or "cas_worker_died" in r.flags for r in sandbox_failures):
        return STEP_CHECK_TIMED_OUT
    return None


def _vacuous(status: str, ev: dict, ctx: Ctx, claim=None, compute: bool = False) -> tuple[str, dict]:
    """A refutation where the problem's own premises hold nowhere in ℝ (`_premises_hold_nowhere`). There no real point is
    a counterexample (principle 5), and how the empty solution set is shown is a step that is false everywhere in ℝ:
    '0 = 2' from 2x + 1 = 2x + 3, x**2 = -1 from x**2 + 1 = 0 were refuted and the right ∅ INCORRECT (final attack
    G4-RK-5). A closed relation is withdrawn (unknown). An open one only when it is proved a consequence of the premises
    (`_empty_premise_reading`): then unknown; refuted at an exact complex solution of the premises, it stays refuted
    there ((x - 1)**2 + 6 for x**2 - 2*x + 5 at 1 + 2i: a wrong identity, not a consequence; audit SA-YO-1);
    undecided, an `eq` step is unknown as before and a `compute` step unknown with `STEP_READING_UNDECIDED` (no
    CORRECT). Never verified. A closed `compute` claim is a computation, not a consequence: its caller keeps its
    refutation (`_compute_status`)."""
    if status != "refuted" or not _premises_hold_nowhere(ctx):
        return status, ev
    why = "premises_hold_nowhere: the problem's premises have no real instance"
    if claim is None or not getattr(claim, "free_symbols", None):
        return "unknown", {"reason": f"{why}, no point refutes a step", "withdrawn": ev}
    try:
        reading = _empty_premise_reading(claim, _problem_premise_parts(ctx), compute)
    except _OutOfTime:
        raise
    except Exception:  # noqa: BLE001 - not decided
        reading = None
    if reading == "consequence":
        return "unknown", {"reason": f"{why}, and the step follows from them", "withdrawn": ev}
    if isinstance(reading, dict):
        return "refuted", {**ev, "reason": f"{why}; the step is false at an exact complex solution of them",
                           "complex_counterexample": reading}
    if compute:
        return "unknown", {"reason": f"{why}; the identity is not shown to follow from them nor refuted at a complex "
                                     "solution: undecided", "withdrawn": ev, "flags": [STEP_READING_UNDECIDED]}
    return "unknown", {"reason": f"{why}; the step is not shown to follow from them", "withdrawn": ev}


_ORDER_SIGN = {sp.StrictLessThan: (-1, True), sp.LessThan: (-1, False), sp.StrictGreaterThan: (1, True),
               sp.GreaterThan: (1, False)}


def _multiple_of_premise(claim, parts: list) -> bool:
    """Is the relation `claim` a premise multiplied by a nonzero number: its difference of sides k times the premise's
    (an order keeps or turns its direction with the sign of k, and a strict premise gives a strict or a non-strict
    one)? sqrt(x) = -1 from sqrt(x) + 1 = 0, 2*(x + y) = 2 from x + y = 1, (x - 1)**2 + 1 < 0 from x**2 + 2 < 2*x."""
    if not isinstance(claim, sp.core.relational.Relational) or isinstance(claim, sp.Ne):
        return False
    dc = claim.lhs - claim.rhs
    for p in parts:
        if not isinstance(p, sp.core.relational.Relational) or isinstance(p, sp.Ne):
            continue
        if isinstance(claim, Eq) != isinstance(p, Eq):
            continue
        dp = p.lhs - p.rhs
        if dp == 0:
            continue
        _tick()
        k = sp.simplify(dc / dp)
        if not (k.is_number and k.is_real is True and k.is_zero is False):
            continue
        if isinstance(claim, Eq):
            return True
        (sign_p, strict_p), (sign_c, strict_c) = _ORDER_SIGN[type(p)], _ORDER_SIGN[type(claim)]
        if sign_p * (1 if k.is_positive else -1) == sign_c and (strict_p or not strict_c):
            return True
    return False


def _rational_premises(parts: list):
    """The premises `parts` as rational equations (with `!=` conditions): (their symbols, the numerators of the
    equations, the polynomials whose roots are excluded: their poles and the points the conditions exclude); None
    when one is no such relation (an order, a root, a transcendental function)."""
    eqs = [p for p in parts if isinstance(p, Eq)]
    conds = [p for p in parts if isinstance(p, sp.Ne)]
    if not eqs or len(eqs) + len(conds) != len(parts):
        return None
    syms = sorted(set().union(*(p.free_symbols for p in eqs + conds)), key=lambda q: q.name)
    if not syms or any(not (p.lhs - p.rhs).is_rational_function(*syms) for p in eqs + conds):
        return None
    nums, excluded = [], []
    for p in eqs:
        n_, d_ = sp.fraction(sp.together(p.lhs - p.rhs))
        nums.append(sp.expand(n_))
        excluded.append(d_)
    excluded += [sp.fraction(sp.together(c.lhs - c.rhs))[0] for c in conds]
    return syms, nums, excluded


def _complex_solutions(syms: list, nums: list, excluded: list):
    """For one unknown: the square-free polynomial whose roots are the complex solutions of the equations `nums` = 0
    that no polynomial of `excluded` vanishes at (None when every number solves them). For several: True when they
    are proved to have no complex solution (a Groebner basis [1]), else None."""
    if len(syms) > 1:
        _tick()
        G = sp.groebner([n_ for n_ in nums if n_ != 0], *syms, order="lex")
        return True if list(G.exprs) == [1] else None
    (x,) = syms
    P = sp.Poly(0, x)
    for n_ in nums:
        P = sp.Poly(n_, x) if P.is_zero else sp.gcd(P, sp.Poly(n_, x))
    if P.is_zero:
        return None
    P = P.sqf_part()
    for e in excluded:                           # poles of the premises and the points their conditions exclude
        ep = sp.Poly(e, x)
        if not ep.is_zero:
            P = sp.Poly(sp.quo(P, sp.gcd(P, ep)), x)
    return P


def _empty_premise_reading(claim, parts: list, compute: bool, poles=()):
    """For an open claim under premises with no real instance: "consequence" when it is proved to follow from them
    (`_multiple_of_premise`, or every complex solution of their equations, rational and finite, makes it exactly true),
    a complex solution (as text, symbol -> value) where it is exactly false, or None. Rational premises with no complex
    solution at all (every root a pole, (x**2 - 4)/(x - 2) = 4; or an inconsistent system) leave None before
    anything else: every claim, a wrong identity too, would follow from them vacuously, and a multiple of the premise
    as well once the pole is cancelled (x**2 - 4 = (x - 2)*(x + 4)); the step is undecided, decision (iii) (audit of
    the second round, YO-T2-2). Only equations: an order has no complex reading; a premise that is no rational equation
    (other than a `!=` condition) is read through `_multiple_of_premise` alone. `poles`: the denominators of the claim
    as written (`_written_poles`); a solution where one vanishes is no counterexample (principle 12: (x**4 - 1)/(x**2 +
    1) = 0 evaluates to x**2 - 1 = 0, false at ±i, where the claim as written is 0/0)."""
    rational = _rational_premises(parts)
    sols = _complex_solutions(*rational) if rational is not None else None
    if sols is True or (isinstance(sols, sp.Poly) and sols.degree() <= 0):
        return None
    if _multiple_of_premise(claim, parts):
        return "consequence"
    if not isinstance(claim, Eq) or not isinstance(sols, sp.Poly):
        return None
    (x,) = rational[0]
    P = sols
    d = (_doit(claim.lhs - claim.rhs) if compute else claim.lhs - claim.rhs)
    if not d.free_symbols <= {x} or not d.is_rational_function(x):
        return None
    N, D = sp.fraction(sp.together(d))
    Np, Dp = sp.Poly(N, x), sp.Poly(D, x)
    if sp.gcd(P, Dp).degree() == 0 and sp.rem(Np, P).is_zero:
        return "consequence"                     # the claim vanishes at every solution, none of them its pole
    Q = sp.Poly(sp.quo(P, sp.gcd(P, Np)), x)     # the solutions where the claim's numerator does not vanish
    Q = sp.Poly(sp.quo(Q, sp.gcd(Q, Dp)), x)     # ... and that are no pole of the claim
    for b in poles:                              # ... nor of the claim as written
        b = b.xreplace({q: x for q in b.free_symbols if q.name == x.name})
        if b.free_symbols - {x} or not b.is_polynomial(x):
            return None
        if b.free_symbols:
            Q = sp.Poly(sp.quo(Q, sp.gcd(Q, sp.Poly(b, x))), x)
    if Q.degree() <= 0:
        return None
    root = Q.all_roots()[0] if Q.degree() <= 4 else sp.CRootOf(Q.as_expr(), 0)
    return {str(x): str(root)}


def _written_poles(text: str, ns: dict[str, Any]) -> list | None:
    """The bases of the negative integer powers of the claim read as written (`parse_as_written`: x/x keeps its x);
    None when it is not read so, or a symbol stands in anything but a sum, a product, an integer power or a derivative
    (a root or a function has no value at a complex point in the real reading)."""
    from ..normalize.parse import parse_as_written
    try:
        w = parse_as_written(text, ns)
    except Exception:  # noqa: BLE001 - not read as written
        return None
    if w is None:
        return None
    poles = []
    for n in sp.preorder_traversal(w):
        if not getattr(n, "free_symbols", None) or isinstance(n, (sp.Symbol, sp.Tuple, sp.Add, sp.Mul,
                                                                  sp.Derivative)):
            continue
        if isinstance(n, sp.Pow) and n.exp.is_Integer:
            if n.exp.is_negative:
                poles.append(n.base)
            continue
        return None
    return poles


def _complex_counterexample_as_written(claim, text: str, ns: dict[str, Any], kind: str, ctx: Ctx, status: str,
                                       ev: dict):
    """A step refuted at a complex solution of premises with no real instance (`_vacuous`), read again with the
    denominators of its text as written (`_written_poles`): the solution must be one where the claim as written has
    a value (principle 12), or the step is undecided (a `compute` step with `STEP_READING_UNDECIDED`, an `eq` step
    unknown as in `_vacuous`)."""
    try:
        poles = _written_poles(text, ns)
        again = None if poles is None else \
            _empty_premise_reading(claim, _problem_premise_parts(ctx), kind == "compute", poles)
    except _OutOfTime:
        raise
    except Exception:  # noqa: BLE001 - not decided
        again = None
    if isinstance(again, dict):
        return status, {**ev, "complex_counterexample": again}
    flags = {"flags": [STEP_READING_UNDECIDED]} if kind == "compute" else {}
    return "unknown", {"reason": "complex_counterexample_where_the_claim_as_written_is_undefined", "withdrawn": ev,
                       **flags}


def _finite_counterexample(claim, premises: list, syms: list, ctx: Ctx) -> dict | None:
    """A point of the finitely many exact ones the premises allow (`_finite_instances`) where every premise holds, the
    point is in the domains and the claim is false, all exactly; None otherwise. The premises' equations solved over ℂ
    (x = -1 ± i(y - 2) for x**2 + y**2 + 2*x - 4*y + 5 = 0) gave no real point to refute at, and a wrong step under
    such a given was never refuted (final attack G4-K-4). Only where such an equation is read (`_real_parts`): the
    other systems are left to the routes of `_check_eq_in`, as before."""
    if _real_parts(premises, ctx) == _premise_parts(premises):
        return None
    inst = _finite_instances(set(syms), premises, ctx)
    if not inst:
        return None
    spans = _range_spans(claim)
    for pt in inst[0]:
        if set(pt) < set(syms) or not _in_domains(ctx, pt) or _runs_backwards_at(spans, pt):
            continue
        if all(_holds_exactly(p, pt, ctx) is True for p in premises) and _decide(claim, pt, ctx) is False \
                and _real_instance(premises, pt, ctx):
            return pt
    return None


def _check_eq(claim, premises: list, ctx: Ctx, restrictions: list = (), window: list = ()) -> tuple[str, dict]:
    """`premises`: the givens, earlier claims and case assumptions. `restrictions`: the variables'
    domain constraints (`var_constraints`). `window`: the task's own interval for its variable
    (`_task_window`). All three bound the counterexample search; they differ in what they BIND.

    The window only counts when the premises have an instance inside it. When they have none, every
    claim held vacuously: "x = 3" from 3x² − 3 = 0 (roots ±1) on the interval [2, 4] was no longer
    refuted, and a solution with that wrong step and the right maximum became CORRECT (probe of
    28 Sep 2026; refuted before the window existed). The step is then checked without the window."""
    status, ev = _check_eq_in(claim, premises, ctx, restrictions, window)
    if ev.pop("_window_without_instance", False):
        status, ev = _check_eq_in(claim, premises, ctx, restrictions, ())
        ev["window_dropped"] = "no_premise_instance_inside_the_task_interval"
    return _vacuous(status, ev, ctx, claim)


def _closed_claim(claim, ctx: Ctx) -> str:
    """A claim with no free symbol is true or false whatever the premises: decided exactly on its own
    (`_decide`); a numeric evaluation that tells the sides apart refutes it too. Sent through the
    premises' set route, a closed relation SymPy could not decide came back "proved": the LaTeX step
    "\\gcd(84, 120) = 7" and "gcd(pi, 2) != 1" were verified (audit of 29 Sep 2026)."""
    h = True if claim is sp.true else False if claim is sp.false else _decide(claim, {}, ctx)
    if h is None:
        if not isinstance(claim, sp.Basic) or not claim.has(sp.Integral, sp.Sum, sp.Product, sp.Limit, sp.Derivative):
            h = False if _holds(claim, {}) is False else None
        elif _integrals_refute(claim, ctx) or _limits_refute(claim, ctx):
            h = False
    return "verified" if h is True else "refuted" if h is False else "unknown"


def _limits_refute(claim, ctx: Ctx) -> bool:
    """A closed equation with a limit that does not exist is false, as `_check_compute` rules for a
    compute step: the eq step "\\lim_{x \\to 2} |x - 2|/(x - 2) = 1" (two-sided: the one-sided limits
    are 1 and -1) was left unknown and its solution certified CORRECT (third audit of 30 Sep 2026, N3).
    A limit that exists but is infinite against a finite side, or finite against an infinite one, is
    false too; `_decide` cannot tell (its difference oo - 5 is no number it compares). Each limit is
    classified by `classify_limit` (two-sided unless a side is written, both sides corroborated
    numerically); an undecided classification refutes nothing (principle 5)."""
    if not isinstance(claim, Eq):
        return False
    from ..certify.limits import classify_limit
    lims = [L for L in claim.atoms(sp.Limit) if not L.free_symbols]
    for L in lims:
        e_, v_, p_, d_ = L.args
        side = None if str(d_) in ("+-", "real") else str(d_)
        cls = classify_limit(e_, v_, p_, side, timeout=ctx.timeout)
        if cls.get("kind") == "DNE":
            return True
        if L in (claim.lhs, claim.rhs) and cls.get("kind") in ("VAR", "INF") and cls.get("value") is not None:
            other = claim.rhs if L == claim.lhs else claim.lhs
            if not other.is_number or other.has(sp.Integral, sp.Sum, sp.Product, sp.Limit, sp.Derivative,
                                                 sp.zoo, sp.nan):
                continue
            val = cls["value"]
            if val in (sp.oo, -sp.oo) and other in (sp.oo, -sp.oo):
                if val != other:
                    return True
            elif (val in (sp.oo, -sp.oo)) != (other in (sp.oo, -sp.oo)) and \
                    (val in (sp.oo, -sp.oo) or val.is_finite) and (other in (sp.oo, -sp.oo) or other.is_finite):
                return True
    return False


def _integrals_refute(claim, ctx: Ctx) -> bool:
    """A closed equation whose only forms are integrals over finite ranges is refuted when, with each
    integral replaced by a RIGOROUS enclosure (`certify.calculus.rigorous_integral`, interval
    arithmetic), the interval value of lhs - rhs excludes 0: "Integral(Abs(cos(x)), (x, -1, 1)) = 0"
    stays refuted where SymPy's closed form is wrong. A quadrature's error estimate is no enclosure:
    tanh-sinh and Gauss-Legendre missed a narrow sech² peak together and refuted a true value (review
    of d4c, 2 Oct 2026), and SymPy's evalf of the Dirichlet integral, '-0.e+0', refuted
    "∫_0^oo sin x/x dx = π/2" (S3); an infinite range refutes nothing. The tolerant `_holds` is not used
    over forms: its value of a sum (Euler-Maclaurin) is wrong for oscillating terms (Σ cos(πk/4)/k² came
    out 0.565345, it is 11π²/192 = 0.565446) and refuted true identities; nor over a sum or product at
    all (audit of 29 Sep 2026)."""
    if not isinstance(claim, Eq) or claim.has(sp.Sum, sp.Product, sp.Limit, sp.Derivative):
        return False
    import mpmath as mp
    from ..certify.calculus import integral_excludes, rigorous_integral
    from ..certify.enclosure import Unsupported, iv_eval
    forms = list(claim.atoms(sp.Integral))
    if not forms or len(forms) > 3:
        return False
    for n in forms:
        if n.free_symbols or len(n.limits) != 1 or len(n.limits[0]) != 3:
            return False
    if len(forms) == 1 and forms[0] in (claim.lhs, claim.rhs):
        # one integral equated with a number: refine the enclosure against that number
        n = forms[0]
        other = claim.rhs if n == claim.lhs else claim.lhs
        var, a, b = n.limits[0]
        return integral_excludes(n.function, var, a, b, other, timeout=ctx.timeout)[0]
    env = {}
    for n in forms:
        var, a, b = n.limits[0]
        enc = rigorous_integral(n.function, var, a, b, timeout=ctx.timeout)
        if enc is None or not (mp.isfinite(enc[0]) and mp.isfinite(enc[1])):
            return False
        env[n] = mp.iv.mpf([enc[0], enc[1]])
    reps = {n: sp.Dummy(f"I{k}") for k, n in enumerate(forms)}
    try:
        mp.iv.dps = 30
        d = iv_eval((claim.lhs - claim.rhs).xreplace(reps), {reps[n]: env[n] for n in forms})
        lo, hi = d._mpi_
        lo, hi = mp.make_mpf(lo), mp.make_mpf(hi)
    except (Unsupported, ArithmeticError, ValueError, TypeError):
        return False
    return bool(not (mp.isnan(lo) or mp.isnan(hi)) and (lo > 0 or hi < 0))


def _check_eq_in(claim, premises: list, ctx: Ctx, restrictions: list, window: list) -> tuple[str, dict]:
    if _jump_undecided(claim, *premises):
        return "unknown", {"reason": "jump_of_an_unproved_number"}
    if not getattr(claim, "free_symbols", None):
        return _closed_claim(claim, ctx), {"n_premises": len(premises), "route": "closed_claim"}
    syms = set(claim.free_symbols)
    prem_syms: set = set()
    for p in premises:
        syms |= p.free_symbols
        prem_syms |= p.free_symbols
    # A domain restriction only narrows a symbol, it never determines one: an assignment whose
    # symbols nothing but their domains constrain is a definition. "n = 20" (the 20th term) was
    # refuted with the point {k: 109, n: 50}, which satisfies only k > 0 and n > 0 and is no
    # instance of the problem (K4, 28 Sep 2026: 11 correct ayt-diz solutions). An inequality still
    # counts them: "x >= 3" against the written condition x - 2 >= 0 is a refutable consequence. So
    # does an assignment no value of the domain satisfies (`_outside_domain`).
    binds = not _is_assignment(claim) or (not claim.free_symbols <= prem_syms and _outside_domain(claim, ctx))
    for p in restrictions:
        syms |= p.free_symbols
        if binds:
            prem_syms |= p.free_symbols
    # The window binds nothing, so the definitional test below is the same with or without it and
    # it can only shrink the set a counterexample is drawn from. It joins only when its variable
    # is already in play.
    window = [w for w in window if w.free_symbols <= syms]
    base = list(premises) + list(restrictions)
    premises = base + window
    ev: dict[str, Any] = {"n_premises": len(premises)}
    # A claim that introduces symbols the premises do not constrain is *definitional*
    # ("the tangent line is y = 2x - 1", "let x = 4") and cannot be refuted as a
    # consequence. The only refutable shape without premise support is an identity
    # candidate: both sides depend on exactly the same symbols (sin(3x) = 3 sin x).
    new_syms = set(claim.free_symbols) - prem_syms
    if new_syms:
        identity_shaped = (isinstance(claim, Eq) and claim.lhs.free_symbols == claim.rhs.free_symbols
                           and bool(claim.lhs.free_symbols))
        if not identity_shaped:
            # a "definition" no value of its variable's domain satisfies defines nothing: x**2 + 1 = 0
            # about the integration variable of an integral over x (third audit of 30 Sep 2026, once
            # the integrand's conditions no longer reached the problem's variables). Every point is a
            # counterexample; one is checked and reported.
            w = _nowhere_true(claim, ctx) if _outside_domain(claim, ctx) else None
            if w is not None:
                ev["counterexample"] = w
                ev["reason"] = "no_value_of_the_domain_satisfies_the_claim"
                return "refuted", ev
            ev["reason"] = "definitional_claim_introduces_unconstrained_symbols"
            return "skipped", ev
    syms = sorted(syms, key=lambda s_: s_.name)
    if not syms:
        h = _holds(claim, {})
        return ("verified" if h is True else "refuted" if h is False else "unknown"), ev
    # route 0 (one unknown): the premises' solution SET, and the part of it where the claim fails.
    # Random samples miss thin sets: "x < 1.4" under x^2 < 2, "x != 3" under (x-3)/(x+2) <= 0 and
    # "-2 < x" under x^2 - 5x - 14 <= 0 all went unrefuted (audit of 25 Sep 2026). A witness is
    # still checked pointwise against every premise, so a wrong solveset cannot refute a step.
    if len(syms) == 1:
        w, proved, empty = _set_counterexample(claim, premises, syms[0], ctx)
        if w is not None:
            ev["counterexample"] = {str(k): str(v) for k, v in w.items()}
            ev["route"] = "premise_set"
            return "refuted", ev
        if proved:
            ev["route"] = "premise_set"
            return "verified", ev
        if empty and window:
            return "unknown", {**ev, "_window_without_instance": True}
    elif premises:
        # several unknowns the premises confine to finitely many exact real points (a sum of squares = 0): the claim
        # is checked at each (G4-K-4); anything else is left to the routes below
        w = _finite_counterexample(claim, premises, syms, ctx)
        if w is not None:
            ev["counterexample"] = {str(k): str(v) for k, v in w.items()}
            ev["route"] = "finite_instances"
            return "refuted", ev
    eqs = [p for p in premises if isinstance(p, Eq)]
    others = [p for p in base if not isinstance(p, Eq)]
    bounds = [p for p in window if not isinstance(p, Eq)]
    points: list[dict] = []
    # Only a finite solution set of polynomial equations is known to be complete; anything sampled
    # (a parametric solution, rejection sampling, `solve`'s principal roots of a transcendental
    # equation) can miss the one point where the claim fails. "verified" was said for all of them:
    # x >= 6 under x + y = 10, x >= y (x = y = 5), and the wrong "x in {pi/6, 5*pi/6}" of ayt-trig-010.
    # Nothing but the L6 cross-check reads "verified", and it overrules the critic on it.
    exhaustive = False
    # route 1: solve the equational premises
    if eqs:
        r = sb_run("mathverify.sandbox.ops:solve_system", eqs, syms, True, timeout=ctx.timeout)
        if r.ok and isinstance(r.value, list):
            sols = [s_ for s_ in r.value if isinstance(s_, dict)]
            ev["solutions"] = len(sols)
            if not sols:
                return "unknown", {"reason": "premises_inconsistent_or_unsolved", **ev}
            # complete only when proved so (`_proved_points`): `solve`'s list of a polynomial system is no
            # proof (round 5 of part d4b, 2 Oct 2026)
            proved = _proved_points(eqs, syms, ctx) if all(_is_polynomial(p, syms) for p in eqs) else None
            exhaustive = bool(proved)              # no real solution: nothing is proved by it
            if exhaustive:
                sols = proved
            for s_ in sols:
                # parametric solution: sample the remaining free symbols
                rem = set()
                for v in s_.values():
                    rem |= v.free_symbols
                rem |= set(syms) - set(s_.keys())
                if rem:
                    exhaustive = False
                    doms = {q: ctx.domain_for(q) for q in rem}
                    for pt in sample_points(doms, 24, ctx.seed) + _small_integer_grid(doms):
                        full = {k: sp.simplify(v.subs(pt)) for k, v in s_.items()}
                        full.update(pt)
                        points.append(full)
                else:
                    points.append(dict(s_))
        elif r.timed_out:
            ev["flags"] = ["cas_timeout"]
    # route 2: rejection sampling over the domain when nothing solvable
    if not points:
        doms = {q: ctx.domain_for(q) for q in syms}
        # the window's variable is drawn from inside the window: drawn from its whole domain, the
        # samples could all miss a narrow window that the premises do meet
        wdoms = _window_domains(doms, window, ctx)
        for pt in sample_points(wdoms, 60, ctx.seed) + _small_integer_grid(wdoms):
            if all(_holds(p, pt) is True for p in premises):
                points.append(pt)
        ev["rejection_sampled"] = len(points)
        if window and not points and any(all(_holds(p, pt) is True for p in base)
                                         for pt in sample_points(doms, 60, ctx.seed) + _small_integer_grid(doms)):
            return "unknown", {**ev, "_window_without_instance": True}
        if len(points) < 3 and premises:
            return "unknown", {"reason": "no_premise_satisfying_points", **ev}
    checked = inside = outside = backwards = at_convention = 0
    spans = _range_spans(claim)
    for pt in points:
        if not _in_domains(ctx, pt):
            # a solution where a value of the problem is a convention (n = -2 of n**2 = 4 next to
            # C(n, 2)) is neither an instance nor excluded: nothing is verified while one exists
            at_convention += _at_convention(pt, ctx)
            continue
        if any(_holds(p, pt) is False for p in others):
            continue
        if any(_holds(p, pt) is False for p in bounds):
            outside += 1
            continue
        inside += 1
        if _runs_backwards_at(spans, pt):
            # a range of the claim runs backwards here: its value is a convention, neither a
            # counterexample nor a check (part 11); another point may still refute it
            backwards += 1
            ev["reversed_range_points"] = backwards
            continue
        h = _holds(claim, pt)
        if h is False:
            # confirm robustly: every premise must hold definitively at this point, as a real statement there
            if all(_holds(p, pt) is True for p in premises) and _real_instance(premises, pt, ctx):
                ev["counterexample"] = {str(k): str(v) for k, v in pt.items()}
                return "refuted", ev
        if h is True:
            checked += 1
    if outside and not inside:
        return "unknown", {**ev, "_window_without_instance": True}
    ev["points_checked"] = checked
    if checked and checked == len([p for p in points if _in_domains(ctx, p)]):
        if exhaustive and not at_convention:
            return "verified", ev
        if at_convention:
            ev["convention_points"] = at_convention
        ev["reason"] = "no_counterexample_at_sampled_points"
    return "unknown", ev


# the strict part of an inequality: where it holds off its boundary equation
_STRICT_PART = {sp.StrictLessThan: sp.StrictLessThan, sp.LessThan: sp.StrictLessThan,
                sp.StrictGreaterThan: sp.StrictGreaterThan, sp.GreaterThan: sp.StrictGreaterThan}


def _relation_set(c, v, ctx: Ctx) -> sp.Set | None:
    """The set over ℝ where the relation `c` on `v` holds (an And/Or of relations too), under both readings of an odd
    root (`_solved_both_readings`); None when a part is not solved exactly."""
    if isinstance(c, (And, Or)):
        parts = [_relation_set(a, v, ctx) for a in c.args]
        if any(p is None for p in parts):
            return None
        return sp.Intersection(*parts) if isinstance(c, And) else sp.Union(*parts)
    if not isinstance(c, sp.core.relational.Relational):
        return None
    return _solved_both_readings(c, v, ctx)


def _nowhere_inside(claim, p, ctx: Ctx) -> bool:
    """Is the claim PROVED to hold at no point of the problem's domain where the inequality `p` holds strictly (off its
    boundary equation), that strict part proved to have a point? One variable only; a set not solved exactly, or an
    emptiness SymPy does not decide, proves nothing (False). With no point inside (x**2 - 6*x + 9 < 0, (2, 3) of an
    integer), "nowhere inside" held of every claim, and the right restatement (x - 3)**2 < 0 was refuted on the boundary
    (audit of the branch, SA-RK-1)."""
    _tick()
    syms = set(getattr(claim, "free_symbols", set())) | p.free_symbols
    if len(syms) != 1:
        return False
    (v,) = syms
    if ctx.ns.get(v.name) != v:
        return False
    inside = _solved_both_readings(_STRICT_PART[type(p)](p.lhs, p.rhs, evaluate=False), v, ctx)
    held = _relation_set(claim, v, ctx)
    if inside is None or held is None:
        return False
    inside = sp.Intersection(ctx.domain_for(v), inside)
    e = sb_run("mathverify.steps.deterministic:_emptiness", inside, timeout=_bounded(ctx.timeout))
    if not (e.ok and e.value is False):
        return False
    e = sb_run("mathverify.steps.deterministic:_emptiness", sp.Intersection(inside, held), timeout=_bounded(ctx.timeout))
    return bool(e.ok and e.value is True)


def _critical_equations(p, v) -> list | None:
    """The critical point equations of the inequality `p` in `v`, as the sign table reads them, each with whether it is
    a denominator's: its numerator = 0 and, where it has one, its denominator = 0 ((x - 1)/(x + 2) >= 0: x - 1 = 0 and
    x + 2 = 0; the root of a denominator is a point of the table where the expression is undefined, and the step
    "x + 2 = 0" was refuted, SA-RK-7), each kept as written (an evaluated x**2 + 1 = 0 of a real x folds to False). A
    part free of `v` has no root; None when neither names `v`."""
    num, den = sp.together(p.lhs - p.rhs).as_numer_denom()
    out = [(Eq(e, 0, evaluate=False), is_den) for e, is_den in ((num, False), (den, True)) if v in e.free_symbols]
    return [(e, d_) for e, d_ in out if not isinstance(e, sp.logic.boolalg.BooleanAtom)] or None


def _is_equation_claim(claim) -> bool:
    """An equation, or a choice of equations (x = 2 or x = 3): the shape of a critical point step. An inequality step is
    checked against the inequality as it stands (x <= 2 or x >= 3 for x**2 - 5x + 6 < 0 is the wrong region, SA-YO-3)."""
    return isinstance(claim, Eq) or (isinstance(claim, Or) and all(isinstance(a, Eq) for a in claim.args))


def _boundary_region(v, premises: list, ctx: Ctx, restrictions: list, undefined_ok: bool):
    """The points of `v` the premises leave (None when one is not solved exactly). `undefined_ok`: on the domain the
    problem declares, without the definedness of its expressions (the root of a denominator is no point of
    `Ctx.domain_for`); its other restrictions still bound it."""
    if undefined_ok:
        region = ctx.discourse(v)
        vd = next((d_ for d_ in ctx.ir.vars if d_.name == v.name), None)
        if vd is not None and vd.domain in ctx._DECLARED_SETS:
            region = sp.Intersection(region, ctx._DECLARED_SETS[vd.domain])
        bounds = list(premises) + list(restrictions)
    else:
        region, bounds = ctx.domain_for(v), list(premises)
    for p in bounds:
        _tick()
        if not p.free_symbols <= {v}:
            continue                        # a premise of other symbols only: no bound on v
        s_ = _relation_set(p, v, ctx)
        if s_ is None:
            return None
        region = sp.Intersection(region, s_)
    return region


def _boundary_premises(claim, premises: list, swappable: list, ctx: Ctx,
                       restrictions: list = ()) -> tuple[list, list] | None:
    """The (premises, restrictions) lists in which each inequality among `swappable` (the problem's own: the task's, a
    given; and the earlier claims that restate them) inside which the equation claim holds nowhere is replaced by one of
    its critical point equations (`_critical_equations`; on a denominator's, without the problem's definedness
    conditions, which exclude that very point), and those inequalities; None when there is none, when a premise or
    restriction naming the claim's variable names another symbol too (a > 0 next to x**2 - a*x - 6 = 0: no boundary is
    read in a system, SA-YO-4), or when every list so changed is proved to have no common point (the claim is then no
    boundary of theirs: x = -2 under x > 0 and x**2 = 4 stays refuted). Such a claim is no consequence of the
    inequality: x**2 - 5*x + 6 = 0, (x - 2)*(x - 3) = 0 and "x = 2 or x = 3" of the sign-table method for
    x**2 - 5*x + 6 < 0 were refuted at every point of (2, 3), and the right (2, 3) was INCORRECT (final attack G1RK-2).
    Checked on each critical equation instead, a wrong critical point (x = 5) is still refuted.

    Inequalities whose critical equations have the same roots (the task's and each step restating it: '(x + 1)/(x - 2)
    >= 2', '(5 - x)/(x - 2) >= 0', '(x - 5)/(x - 2) <= 0') take the same choice together: chosen apart, the lists
    doubled with every restatement, and a step took 265 s past its budget (second audit of the branch, T2-RK-4). More
    than `_BOUNDARY_CHOICES` lists: no boundary is read (the claim is checked as it stands)."""
    from itertools import product
    if not _is_equation_claim(claim):
        return None
    hit = [p for p in swappable if type(p) in _STRICT_PART and p in premises and _nowhere_inside(claim, p, ctx)]
    if not hit:
        return None
    (v,) = hit[0].free_symbols
    if any(v in p.free_symbols and not p.free_symbols <= {v} for p in list(premises) + list(restrictions)):
        return None
    crit = [_critical_equations(p, v) for p in hit]
    if any(c is None for c in crit):
        return None
    # each critical equation by its roots: (the roots as text, a denominator's) names one choice of every
    # inequality with those roots
    groups: dict[frozenset, list[int]] = {}
    named: list[list[tuple]] = []
    for i, c in enumerate(crit):
        _tick()
        keys = []
        for e, is_den in c:
            roots = _relation_set(e, v, ctx)
            keys.append((str(roots) if roots is not None else f"unsolved:{e}", is_den))
        named.append(keys)
        groups.setdefault(frozenset(keys), []).append(i)
    reps = list(groups.values())
    n_lists = 1
    for g in reps:
        n_lists *= len(crit[g[0]])
    if n_lists > _BOUNDARY_CHOICES:
        return None
    written = ctx.written_conditions()[0]
    alts = []
    for picks in product(*(range(len(crit[g[0]])) for g in reps)):
        _tick()
        swap, choice = {}, []
        for g, k in zip(reps, picks):
            key = named[g[0]][k]
            for i in g:
                e, is_den = crit[i][named[i].index(key)]
                swap[hit[i]] = e
                choice.append(is_den)
        out = [swap.get(p, p) for p in premises]
        undefined_ok = any(choice)
        restr = [r for r in restrictions if not (undefined_ok and r in written and v in r.free_symbols)]
        region = _boundary_region(v, out, ctx, restr, undefined_ok)
        if region is not None:
            e = sb_run("mathverify.steps.deterministic:_emptiness", region, timeout=_bounded(ctx.timeout))
            if e.ok and e.value is True:
                continue
        alts.append((out, restr, (v, region) if undefined_ok else None))
    return (alts, hit) if alts else None


# at most this many premise lists are read on the boundary of a claim (`_boundary_premises`)
_BOUNDARY_CHOICES = 16


def _check_boundary(claim, alt: tuple, ctx: Ctx, window: list) -> tuple[str, dict]:
    """The claim checked on one premise list of `_boundary_premises`. On a denominator's root, a point outside the
    problem's domain that `_check_eq` never draws, it is read at each point of the finite set the list leaves: false at
    one, refuted (x = 5 for (x - 1)/(x + 2) >= 0 is no root of x + 2 either); anything else is unknown."""
    premises, restrictions, at = alt
    if at is None:
        return _check_eq(claim, premises, ctx, restrictions, window)
    v, region = at
    ev: dict[str, Any] = {"n_premises": len(premises) + len(restrictions), "route": "undefined_point"}
    if not isinstance(region, sp.FiniteSet) or not region.args or len(region.args) > 16:
        return "unknown", {**ev, "reason": "undefined_points_not_listed"}
    for x0 in region.args:
        pt = {v: x0}
        if all(_holds(p, pt) is True for p in list(premises) + list(restrictions)) and _holds(claim, pt) is False:
            return "refuted", {**ev, "counterexample": {str(v): str(x0)}}
    return "unknown", ev


def _on_boundary(checked: list, bounds: list) -> tuple[str, dict]:
    """The status of a claim checked on the critical equations of `bounds` (`_boundary_premises`), one (status,
    evidence) per premise list: refuted on every one, refuted; anything else is unknown, never verified (the claim is no
    consequence of the problem's inequality, and its boundary is no premise the solution was given)."""
    ev = {**checked[0][1], "boundary_of": [str(p) for p in bounds]}
    if all(st == "refuted" for st, _ in checked):
        return "refuted", ev
    return "unknown", {**ev, "reason": "claim_holds_nowhere_inside_an_inequality_premise",
                       "on_boundary": [st for st, _ in checked]}


def _window_domains(doms: dict, window: list, ctx: Ctx) -> dict:
    """`doms` with the window's variable restricted to the window; `doms` itself when the window
    cannot be read as a set."""
    out = dict(doms)
    for w in window:
        if len(w.free_symbols) != 1 or next(iter(w.free_symbols)) not in out:
            return dict(doms)
        (v,) = w.free_symbols
        r = sb_run("mathverify.sandbox.ops:solveset_in", w, v, S.Reals, timeout=ctx.timeout)
        if not r.ok or r.value.has(sp.ConditionSet):
            return dict(doms)
        out[v] = sp.Intersection(out[v], r.value)
    return out


def _is_polynomial(rel, syms) -> bool:
    try:
        return bool((rel.lhs - rel.rhs).is_polynomial(*syms))
    except Exception:  # noqa: BLE001 - a matrix, or anything else that is not an expression
        return False


# the task kinds whose own relation may stand in `params` instead of givens[0] (docs/SOLVER_FORMAT.md; trig_solve's
# certificate reads `equation` or givens[0] the same way, `certify.trig.verify`)
_TASK_RELATION_PARAMS = {"solve_equation": "equation", "solve_inequality": "inequality", "trig_solve": "equation"}
# the task kinds that count the roots of an expression in `params`: their relation is expr = 0
_TASK_ZERO_PARAMS = {"count_roots": "expr"}


def _task_relations(ir, ctx: Ctx) -> list:
    """The task's own relation when it is written in `params` (solve_equation's and trig_solve's `equation`,
    solve_inequality's `inequality`): a premise as it is when written as givens[0], the other form SOLVER_FORMAT
    gives. Left out, a step derived from it had no premise and was refuted at a random point: x + 2 = x**2 for
    x**2 - x - 2 = 0, and the right solution {-1, 2} was INCORRECT (fourth audit PRE-RK-4); for 2 sin x = 1 in
    trig_solve's params every step was skipped, the wrong sin x = 1/3 too, which givens[0] refutes (round 2 of
    d4h, the same mechanism). count_roots counts the roots of its `expr`, the equation expr = 0: x + 2 = x**2 for
    x**2 - x - 2 was refuted and the right count 2 INCORRECT (merge of d4h round 2). Unreadable: no premise (as
    before)."""
    zero = ir.task.kind in _TASK_ZERO_PARAMS
    key = _TASK_ZERO_PARAMS.get(ir.task.kind) or _TASK_RELATION_PARAMS.get(ir.task.kind)
    src = (ir.task.params or {}).get(key) if key else None
    if not isinstance(src, str) or not src.strip():
        return []
    try:
        rel = Eq(ctx.expr(src), 0) if zero else ctx.rel(src)
    except Exception:  # noqa: BLE001 - LeakageError cannot come from a parse; unread: no premise
        return []
    return [rel] if _is_relation(rel) and rel not in (sp.true, sp.false) else []


def _task_window(ir, ctx: Ctx) -> list:
    """The task's own interval for its variable (`params.interval` of `trig_solve` and `extremum`)
    as relations. It was not a premise: "x = pi/3" from tan x = sqrt(3) on [0, pi) was refuted with
    x = 4*pi/3 (K4, 28 Sep 2026: ayt-trig-004/-013/-017), and a solver's `assert` steps stating the
    interval never join the pool. An And is split so the premise-set route stays open."""
    from ..normalize.parse import parse_set_str
    p = ir.task.params or {}
    iv = p.get("interval")
    v = ctx.ns.get(p.get("var", "x"))
    if not isinstance(iv, str) or not iv.strip() or not isinstance(v, sp.Symbol):
        return _integration_window(ir, ctx)
    try:
        rel = parse_set_str(iv, ctx.ns).as_relational(v)
    except Exception:  # noqa: BLE001 - an interval we cannot read restricts nothing
        return []
    parts = list(rel.args) if isinstance(rel, And) else [rel]
    if any(r in (sp.true, sp.false) or not _is_relation(r) for r in parts):
        return []
    return parts


def _integration_window(ir, ctx: Ctx) -> list:
    """The interval of the problem's own integral for its variable: [a, b] of a definite_integral
    task, or of the one closed integral over a declared variable in an evaluate-like task when that
    variable occurs nowhere else. A solver's step about x there means x in [a, b]: sqrt(x**2) = x
    in the integral over [0, 2] was refuted with x = -1 (known limit K of the V14 audit), and
    log(x**2) = 2*log(x) on [1, e] too, once the integrand's conditions no longer reached the
    problem's variables (third audit of 30 Sep 2026). Like the task interval, it binds nothing."""
    from ..normalize.parse import parse_as_written
    p = ir.task.params or {}
    try:
        if ir.task.kind == "definite_integral":
            v = ctx.ns.get(p.get("var", "x"))
            a, b = ctx.expr(str(p["a"])), ctx.expr(str(p["b"]))
        else:
            src = next((p[k] for k in ("expr", "f") if isinstance(p.get(k), str)), None)
            w = parse_as_written(src, ctx.ns) if src else None
            if w is None or len(w) != 1:
                return []
            ints = [n for n in sp.preorder_traversal(w[0]) if isinstance(n, sp.Integral)]
            if len(ints) != 1 or len(ints[0].limits) != 1 or len(ints[0].limits[0]) != 3:
                return []
            v, a, b = ints[0].limits[0]
            outside = w[0].xreplace({ints[0]: sp.Dummy()})
            if ctx.ns.get(getattr(v, "name", "")) != v or v in outside.free_symbols:
                return []
        if not (isinstance(v, sp.Symbol) and a.is_real and b.is_real and a.is_number and b.is_number):
            return []
        lo, hi = (a, b) if bool(a <= b) else (b, a)
    except Exception:  # noqa: BLE001 - a window we cannot read restricts nothing
        return []
    return [sp.Ge(v, lo, evaluate=False), sp.Le(v, hi, evaluate=False)]


def _task_objects(ir, ctx: Ctx) -> list:
    """Equations of the problem's own objects that are NOT the answer, written in the answer's
    coordinates: the curve of a tangent line, the given line of a parallel/perpendicular line, the
    circle of a tangent to a circle. A solver that writes the curve as `y = x**2` and the tangent as
    `y = 2*x - 1` names two objects with one `y`; the tangent was refuted against the curve with
    (x, x**2) (K4, 28 Sep 2026: ayt-tur-003/-010/-013)."""
    p = ir.task.params or {}
    kind = ir.task.kind
    try:
        if kind == "tangent_line" and isinstance(p.get("f"), str):
            x, y = ctx.ns.get(p.get("var", "x")), ctx.ns.get(p.get("dep", "y"))
            if isinstance(x, sp.Symbol) and isinstance(y, sp.Symbol):
                return [Eq(y, ctx.expr(p["f"]))]
        if kind == "equation_of":
            obj = p.get("object")
            if obj in ("line_point_parallel", "line_point_perpendicular") and isinstance(p.get("line"), str):
                return [ctx.rel(p["line"])]
            x, y = ctx.ns.get("x"), ctx.ns.get("y")
            if obj == "tangent_to_circle_at_point" and isinstance(x, sp.Symbol) and isinstance(y, sp.Symbol):
                (cx, cy), (px, py) = ([ctx.expr(str(c)) for c in p[k]] for k in ("center", "point"))
                return [Eq((x - cx) ** 2 + (y - cy) ** 2, (px - cx) ** 2 + (py - cy) ** 2)]
    except Exception:  # noqa: BLE001 - parameters we cannot read name no object
        return []
    return []


def _ratio(a, b):
    return sp.simplify(sp.cancel(a / b))


def _states_task_object(claim, objects: list, ctx: Ctx) -> bool:
    """True when the claim is the equation of one of `objects` up to a nonzero constant factor.
    Anything less certain is False, and the claim is checked as before."""
    if not isinstance(claim, Eq):
        return False
    a = claim.lhs - claim.rhs
    for obj in objects:
        if not isinstance(obj, Eq) or obj.free_symbols != claim.free_symbols or not claim.free_symbols:
            continue
        b = obj.lhs - obj.rhs
        if a == 0 or b == 0:
            continue
        r = sb_run("mathverify.steps.deterministic:_ratio", a, b, timeout=ctx.timeout)
        if r.ok and isinstance(r.value, sp.Expr) and not r.value.free_symbols and r.value.is_finite \
                and r.value.is_zero is False:
            return True
    return False


def _with_undeclared(text: str, ns: dict[str, Any], names) -> dict[str, Any]:
    """`ns` with the claim's undeclared names: a symbol, or a function where the text calls it (the sequence a of
    a recurrence: read as a symbol, a(3) = 3 + 1/factorial(-1) was no reading at all and its 1/zoo was verified,
    review of d4f, YO-6)."""
    import re
    out = dict(ns)
    for n in names:
        if n not in ns:
            called = re.search(rf"(?<![\w.]){re.escape(n)}\s*\(", text)
            out[n] = sp.Function(n) if called else sp.Symbol(n)
    return out


def _undefined_as_written(text: str, ns: dict[str, Any], unread: bool | str = False) -> bool | str:
    """Is the claim, read AS WRITTEN, undefined whatever its free symbols are (a closed condition
    that fails, e.g. a term of a finite sum at one of its indices)? The value parse folds j/j to 1,
    and the compute step `Sum(j/j, (j, -1, 1)) = 3` was verified (V14 tests, 30 Sep 2026). Undeclared
    names are read as `_with_bound_dummies` reads them. A text the as-written reading does not take is `unread`:
    a step the value reading verified is not proved defined then (review of d4f, YO-1)."""
    from ..certify.domain import closed_condition_undecided, definedness_conditions
    from ..normalize.parse import _check_safe, _strip_invisible, parse_set_as_written, preclean
    try:
        names = _check_safe(preclean(_strip_invisible(text)), ns)
    except Exception:  # noqa: BLE001 - LaTeX, or not well-formed: the parse decides
        names = []
    if names:
        ns = _with_undeclared(text, ns, names)
    try:
        # a membership (x in {0, 4}) or a compound step (x = 1 or x = 2) part by part
        w = parse_set_as_written(text, ns)
        if w is None:
            return unread
        conds = definedness_conditions(w, None)
        # a binder whose body is not proved to exist (DEFINEDNESS_UNDECIDED) is not verified either
        return any(c is sp.false for c in conds) or closed_condition_undecided(conds)
    except Exception:  # noqa: BLE001 - no reading as written: as above
        return unread


def _written_relations(text: str, ns: dict[str, Any]) -> list:
    """The conditions on the claim's free symbols under which it, read AS WRITTEN, has a value: relations
    (x != 0 for x/x, x >= 0 for sqrt(x)), not the range or convention memberships. A point where one is
    false is no instance of the claim (principle 12): it neither refutes nor verifies it."""
    from ..certify.domain import definedness_conditions
    from ..normalize.parse import _check_safe, _strip_invisible, parse_as_written, preclean
    try:
        names = _check_safe(preclean(_strip_invisible(text)), ns)
    except Exception:  # noqa: BLE001 - LaTeX, or not well-formed: the parse decides
        names = []
    if names:
        ns = _with_undeclared(text, ns, names)
    try:
        w = parse_as_written(text, ns)
        conds = definedness_conditions(w, None) if w is not None else []
    except Exception:  # noqa: BLE001 - no reading as written: nothing is added
        return []
    return [c for c in conds if isinstance(c, (sp.core.relational.Relational, And, Or))
            and getattr(c, "free_symbols", None)]


def _convention_as_written(text: str, ns: dict[str, Any]) -> bool:
    """Does the claim, read AS WRITTEN, hold a closed operation whose value is a convention with another
    value (`certify.domain.is_value_convention`: Mod(7, -5), (-8)**(1/3)) left standing? The value parse
    computed it SymPy's way before any check saw it. 0**0 and C(2, 5) are 1 and 0 or undefined: a claim
    refuted with SymPy's value is not true under the other reading either. A text the as-written reading does
    not take counts too: its value is not proved the curriculum's (review of d4f, YO-1). Σ_{k=c}^{c+2} k with
    c = 1/2 written in nested roots has a closed bound not proved an integer (`certify.domain.INTEGER_BOUND`), and
    the step "= 3" was refuted with SymPy's 9/2."""
    from ..certify.domain import definedness_conditions, is_value_convention
    from ..normalize.parse import _check_safe, _strip_invisible, parse_set_as_written, preclean
    try:
        names = _check_safe(preclean(_strip_invisible(text)), ns)
    except Exception:  # noqa: BLE001 - LaTeX, or not well-formed: the parse decides
        names = []
    if names:
        ns = _with_undeclared(text, ns, names)
    try:
        w = parse_set_as_written(text, ns)
        if w is None:
            return True
        return any(is_value_convention(c) and not c.free_symbols for c in definedness_conditions(w, None))
    except Exception:  # noqa: BLE001 - no reading as written: as above
        return True


_MAX_DEFINED_POINTS = 200            # points of the premises' sets a claim's definedness is checked at one by one


def _finite_values(s) -> list | None:
    """The elements of `s` when it is a finite set (a Range included) of at most _MAX_DEFINED_POINTS exact
    real numbers; None otherwise."""
    if isinstance(s, sp.Range) and s.is_finite_set is True and s.size <= _MAX_DEFINED_POINTS:
        s = sp.FiniteSet(*s)
    if not isinstance(s, sp.FiniteSet) or len(s) > _MAX_DEFINED_POINTS:
        return None
    vals = list(s)
    if any(not isinstance(c, sp.Expr) or c.free_symbols or c.is_real is not True for c in vals):
        return None
    return vals


def _held_at(c, point: dict, ctx: Ctx) -> bool | None:
    from ..certify.domain import decide_membership
    if c is sp.true or c is sp.false:
        return bool(c)
    if isinstance(c, sp.Contains):
        try:
            return decide_membership(c.args[0].xreplace(point), c.args[1])
        except Exception:  # noqa: BLE001
            return None
    return _decide(c, point, ctx)


def _holds_on(c, v, region, ctx: Ctx) -> bool:
    """Is the condition `c` on the one symbol `v` proved to hold on all of `region` (its negation solved
    there is empty)? A range's condition is read as `span >= 0`; a value convention is left to its own
    rules (`_range_spans`); a membership holds when the region lies in the set."""
    from ..certify.domain import is_convention, FORWARD_SPANS
    if isinstance(c, sp.Contains):
        if c.args[1] == FORWARD_SPANS:
            c = sp.Ge(c.args[0], 0)
        elif is_convention(c):
            return True
        else:
            try:
                return c.args[0] == v and region.is_subset(c.args[1]) is True
            except Exception:  # noqa: BLE001
                return False
    if not isinstance(c, sp.core.relational.Relational):
        return False
    _tick()
    r = sb_run("mathverify.sandbox.ops:solveset_in", c.negated, v, region, timeout=ctx.timeout)
    if not r.ok or not isinstance(r.value, sp.Set) or r.value.has(sp.ConditionSet):
        return False
    try:
        return r.value.is_empty is True
    except Exception:  # noqa: BLE001
        return False


def _split_nonnegative_sums(premises: list, ctx: Ctx) -> list:
    """The premises with an equation `a1 + a2 + ... = 0` whose terms are each nonnegative for real symbols
    (x**2 + y**2 = 0, Abs(x) + (y - 1)**2 = 0) read as `a1 = 0, a2 = 0, ...`: its real solutions. SymPy
    solves it over the complex numbers (x = ±I*y), and "x/x = 1" was verified under x**2 + y**2 = 0, whose
    one real point has x = 0 (d4g review Q4-Q10)."""
    out: list = []
    for p in _premise_parts(premises):
        if isinstance(p, Eq):
            d = p.lhs - p.rhs
            syms_ = d.free_symbols
            try:
                real = all(ctx.domain_for(q).is_subset(S.Reals) is True for q in syms_ if ctx.ns.get(q.name) == q) \
                    and all(ctx.ns.get(q.name) == q for q in syms_)
            except Exception:  # noqa: BLE001
                real = False
            if real and isinstance(d, sp.Add) and len(d.args) > 1:
                reps = {q: sp.Dummy(q.name, real=True) for q in syms_}
                if all(a.xreplace(reps).is_nonnegative is True for a in d.args):
                    out.extend(Eq(a, 0) for a in d.args)
                    continue
        out.append(p)
    return out


def _proved_on_system(c, multi: list, sets: dict, ctx: Ctx) -> bool:
    """Is the condition `c` proved where the premises `multi` (each on several symbols) hold: on its one
    symbol's set alone, or at each explicit real solution of their equations (y = x**2: y >= 0 becomes
    x**2 >= 0, proved on x's set)? A non-real solution (x = I*y) leaves a condition
    the reals do not prove (its negation solved over the reals is not empty): not proved."""
    cs = c.free_symbols
    if len(cs) == 1:
        (u,) = cs
        if _holds_on(c, u, sets.get(u, ctx.domain_for(u)), ctx):
            return True
    eqs = [p for p in multi if isinstance(p, Eq) and p.free_symbols & cs]
    if not eqs:
        return False
    # solved for the condition's own symbols, in terms of the others
    order = sorted(set().union(*(p.free_symbols for p in eqs)) & cs, key=lambda q: q.name)
    _tick()
    # only a solution PROVED complete proves anything at its points (`solve`'s list is no proof: round 5
    # of part d4b, 2 Oct 2026): each symbol defined explicitly by an equation (y = x**2), or the points of
    # a system in these symbols alone whose completeness is proved (`_proved_points`)
    defs: dict = {}
    for p in eqs:
        for a, b in ((p.lhs, p.rhs), (p.rhs, p.lhs)):
            if a in order and a not in defs and not (b.free_symbols & set(order)):
                defs[a] = b
                break
    if set(defs) == set(order):
        sols = [defs]
    elif set().union(*(p.free_symbols for p in eqs)) <= set(order):
        sols = _proved_points(eqs, order, ctx)
        if not sols:
            return False
    else:
        return False
    for sol in sols:
        if not isinstance(sol, dict) or any(not isinstance(v, sp.Expr) for v in sol.values()):
            return False
        try:
            c2 = c.xreplace(sol)
        except Exception:  # noqa: BLE001 - an order relation between non-real values
            return False
        rem = c2.free_symbols if isinstance(c2, sp.Basic) else set()
        if not rem:
            if _held_at(c2, {}, ctx) is not True:
                return False
            continue
        if len(rem) != 1:
            return False
        (u,) = rem
        if not _holds_on(c2, u, sets.get(u, ctx.domain_for(u)), ctx):
            return False
    return True


def _undefined_at_premises(text: str, ns: dict[str, Any], premises: list, ctx: Ctx) -> bool:
    """Is the claim, read AS WRITTEN, not proved defined at a point the premises allow? `_undefined_as_written`
    looks at closed conditions only, and the value parse folds the rest away: the eq step "x/x = 1" was
    verified under x = 0, "sqrt(x - 3)**2 = x - 3" under x = 2, "x + gcd(x, 2) - gcd(2, x) = pi + E" under
    x = pi + E and "sqrt(x)**2 = x" under x**2 = 4 (V16, 30 Sep 2026).

    Each condition (`certify.domain.definedness_conditions`) is read on the set the premises leave its
    symbols: the solution of the premises on that symbol alone (a pinned value x = 0 among them),
    each symbol on its own (x**2 = 4 and y**2 = 1), and the points of a system the premises solve together
    (`_finite_instances`). On a finite set (a Range of integers too, up to _MAX_DEFINED_POINTS points) it
    must hold at every point; on a larger one, for a condition left on one symbol, it is proved by solving
    its negation there. Not proved: True. Before, only one symbol, or every symbol pinned, and at most 12
    points were read: "x/x = 1" for an integer -1 <= x <= 10, "sqrt(x)**2 + sqrt(y)**2 = x + y" under
    x**2 = 4, y**2 = 1 and "x/x + sqrt(y) - sqrt(y) = 1" under x = 0 with y free were verified (fourth
    audit, D4-ADIM-D, TAN-11). A symbol no premise narrows is not read: the claim is an identity where it
    is defined."""
    from itertools import product
    from ..certify.domain import definedness_conditions
    from ..normalize.parse import _check_safe, _strip_invisible, parse_as_written, preclean
    try:
        names = _check_safe(preclean(_strip_invisible(text)), ns)
    except Exception:  # noqa: BLE001 - LaTeX, or not well-formed: the parse decides
        names = []
    if names:
        ns = _with_undeclared(text, ns, names)
    try:
        w = parse_as_written(text, ns)
        conds = [c for c in definedness_conditions(w, None) if getattr(c, "free_symbols", None)] if w is not None else []
    except Exception:  # noqa: BLE001 - no reading as written: nothing is added
        return False
    if not conds:
        return False
    premises = _split_nonnegative_sums(premises, ctx)
    syms = set().union(*(c.free_symbols for c in conds))
    sets: dict = {}
    for v in syms:
        if ctx.ns.get(v.name) != v:
            continue
        own = [p for p in _premise_parts(premises)
               if isinstance(p, sp.core.relational.Relational) and p.free_symbols == {v}]
        if not own:
            continue
        region = ctx.domain_for(v)
        for p in own:
            _tick()
            r = sb_run("mathverify.sandbox.ops:solveset_in", p, v, S.Reals, timeout=ctx.timeout)
            if not r.ok or not isinstance(r.value, sp.Set) or r.value.has(sp.ConditionSet):
                region = None                # a premise not solved: the symbol is read as not narrowed
                break
            region = sp.Intersection(region, r.value)
        try:
            whole = region is not None and ctx.domain_for(v).is_subset(region) is True
        except Exception:  # noqa: BLE001
            whole = False
        if region is not None and not whole:
            # a premise that leaves the whole domain (x*log(x) = log(x)/(1/x), an identity) narrows nothing
            sets[v] = region
    # a system the premises solve together (x + y = 5, x - y = 1): its points
    linked = {v for v in syms if ctx.ns.get(v.name) == v and v not in sets}
    if linked:
        _tick()
        inst = _finite_instances(linked, premises, ctx)
        for pt in ((inst[0] + inst[1]) if inst is not None else []):
            for c in conds:
                if c.free_symbols <= set(pt) and _held_at(c, pt, ctx) is not True:
                    return True
        if inst is None:
            # symbols a premise on several symbols links (y = x**2, x**2 + y**2 = 1) whose real solution set
            # was not read: a condition on them must be proved on that set (`_proved_on_system`)
            multi = [p for p in _premise_parts(premises)
                     if isinstance(p, sp.core.relational.Relational) and len(p.free_symbols) > 1]
            unresolved = {v for v in linked if any(v in p.free_symbols for p in multi)}
            for c in conds:
                if c.free_symbols & unresolved and not _proved_on_system(c, multi, sets, ctx):
                    return True
    for c in conds:
        narrowed = sorted((v for v in c.free_symbols if v in sets), key=lambda q: q.name)
        if not narrowed:
            continue
        values = {v: _finite_values(sets[v]) for v in narrowed}
        fin = [v for v in narrowed if values[v] is not None]
        count = 1
        for v in fin:
            count *= len(values[v])
        if count > _MAX_DEFINED_POINTS:
            fin = []
        for combo in product(*(values[v] for v in fin)):
            _tick()
            assign = dict(zip(fin, combo))
            c2 = c.xreplace(assign) if assign else c
            rem = c2.free_symbols if isinstance(c2, sp.Basic) else set()
            if not rem:
                if _held_at(c2, {}, ctx) is not True:
                    return True
                continue
            if rem - set(narrowed):
                continue                     # a symbol no premise narrows is left: not read
            if len(rem) != 1:
                return True                  # several symbols on infinite sets: not proved
            (u,) = rem
            if not _holds_on(c2, u, sets[u], ctx):
                return True
    return False


def _with_bound_dummies(text: str, ns: dict[str, Any]):
    """`text` read with its undeclared names as symbols, when every one of them is a BOUND variable
    (the index of a Sum or Product, the variable of an Integral or a Limit) and none is left free.
    `Sum(k, (k, 1, 4)) = 11` was skipped as naming an undeclared `k`, so the wrong step was never
    checked, while `1 + 2 + 3 + 4 = 11` was refuted (audit of 25 Sep 2026). A free undeclared name
    is still the solver's own symbol and the step is skipped (principle 5)."""
    from ..normalize.parse import _check_safe, _strip_invisible, preclean
    try:
        names = _check_safe(preclean(_strip_invisible(text)), ns)
    except Exception:  # noqa: BLE001 - not well-formed: reported by the caller
        return None
    if not names or any(n in ns for n in names):
        return None
    try:
        rel = _parse_claim(text, dict(ns, **{n: sp.Symbol(n) for n in names}))
    except Exception:  # noqa: BLE001
        return None
    free = {getattr(f, "name", None) for f in getattr(rel, "free_symbols", set())}
    return None if free & set(names) else rel


def _with_sequence_terms(ir, ctx: Ctx, text: str, ns: dict[str, Any]):
    """`text` with every call of the task's sequence at an integer index replaced by the exact
    term, or None when that does not make it a checkable relation (a symbolic index, a term the
    recurrence does not determine, another undeclared name)."""
    from sympy.core.function import AppliedUndef
    from ..certify.series import sequence_term_values
    p = ir.task.params or {}
    if ir.task.kind not in ("recurrence_term", "closed_form") or not isinstance(p.get("recurrence"), str):
        return None
    fname = p.get("name", "a")
    if not isinstance(fname, str) or fname in ns:
        return None
    try:
        rel = _parse_claim(text, dict(ns, **{fname: sp.Function(fname)}))
    except Exception:  # noqa: BLE001 - another undeclared name, or not well-formed
        return None
    calls = [c for c in rel.atoms(AppliedUndef) if c.func.__name__ == fname]
    if not calls or any(len(c.args) != 1 or not isinstance(c.args[0], sp.Integer) for c in calls):
        return None
    _, terms = sequence_term_values(ir, ctx, {int(c.args[0]) for c in calls})
    if any(int(c.args[0]) not in terms for c in calls):
        return None
    out = rel.xreplace({c: terms[int(c.args[0])] for c in calls})
    return None if out.atoms(AppliedUndef) else out


def _sequence_closed_form(ir, ctx: Ctx, text: str, ns: dict[str, Any]):
    """(status, evidence) of a step that states the general term of the task's own sequence (`a(n) = 3*n + 2`),
    else None. Refuted where it differs from a term the recurrence determines, at an index the claim's variable
    may take; verified when it also satisfies the recurrence identically and the initial values (induction);
    unknown otherwise. Such a step was unread, and an unread step forbids CORRECT (ayt-diz-008, DECISIONS §99)."""
    from sympy.core.function import AppliedUndef
    from ..certify.series import _parse_initial, _rec_ns, _shifts, _written_conditions, sequence_term_values
    p = ir.task.params or {}
    if ir.task.kind not in ("recurrence_term", "closed_form") or not isinstance(p.get("recurrence"), str):
        return None
    fname, var = p.get("name", "a"), p.get("var", "n")
    if not isinstance(fname, str) or fname in ns:
        return None
    try:
        rel = _parse_claim(text, dict(ns, **{fname: sp.Function(fname)}))
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(rel, Eq):
        return None
    for call, g in ((rel.lhs, rel.rhs), (rel.rhs, rel.lhs)):
        if (isinstance(call, AppliedUndef) and call.func.__name__ == fname and len(call.args) == 1
                and isinstance(call.args[0], sp.Symbol) and not g.atoms(AppliedUndef)
                and g.free_symbols <= {call.args[0]}):
            k_ = call.args[0]
            break
    else:
        try:
            return _sequence_relation(ir, ctx, rel, fname, var, p)
        except Exception:  # noqa: BLE001 - not read: left to the solver-symbol rule
            return None
    try:
        rns, f, n = _rec_ns(ctx, fname, var)
        initial = _parse_initial(p.get("initial", {}), rns)
    except Exception:  # noqa: BLE001
        return None
    if not initial:
        return None
    restr = [r for r in (ctx.var_constraints() or []) if getattr(r, "free_symbols", set()) == {k_}]
    target = p.get("index")
    idx = set(range(min(initial), min(initial) + 12)) | ({int(target)} if isinstance(target, int) else set())
    idx = {i for i in idx if all(_holds(r.subs(k_, i), {}) is True for r in restr)}
    _, terms = sequence_term_values(ir, ctx, idx)
    ev: dict[str, Any] = {"reason": "general_term_of_the_task_sequence", "indices_checked": len(terms)}
    for i in sorted(terms):
        d = sp.simplify(g.subs(k_, i) - terms[i])
        if d.is_number and d != 0:
            return "refuted", {**ev, "counterexample": {str(k_): str(i)}, "term": str(terms[i]),
                               "claimed": str(g.subs(k_, i))}
    try:
        rec = parse_relation(p["recurrence"], rns)
        conds = _written_conditions(p["recurrence"], rns)
        sh = _shifts(rec, f, n)
        if conds or not sh or not isinstance(rec, Eq):
            return "unknown", ev
        rec = rec.subs(n, n - max(sh))
        order = max(sh) - min(sh)
        i0 = min(initial)
        if not set(range(i0, i0 + order)) <= set(initial) or not terms:
            return "unknown", ev
        calls = {c: g.subs(k_, c.args[0]) for c in rec.atoms(AppliedUndef) if c.func == f}
        if sp.simplify((rec.lhs - rec.rhs).xreplace(calls)) == 0 and \
                all(sp.simplify(g.subs(k_, i) - v) == 0 for i, v in initial.items()):
            return "verified", {**ev, "route": "induction"}
    except Exception:  # noqa: BLE001 - not proved
        pass
    return "unknown", ev


def _sequence_relation(ir, ctx: Ctx, rel, fname: str, var: str, p: dict):
    """(status, evidence) of a step that relates terms of the task's own sequence at one symbolic index
    (`a(n) = a(n-1) + 2*a(n-2)`), else None. Refuted where it fails at an index whose terms the recurrence
    determines; verified when it is the task's recurrence itself, shifted or with its sides swapped; unknown
    otherwise (true at the indices checked is no proof). It was read through the IR's variable before §99; the
    solver-symbol rule must not call the task's own sequence name a solver symbol (DECISIONS §99.7)."""
    from sympy.core.function import AppliedUndef
    from ..certify.series import _parse_initial, _rec_ns, _shifts, _written_conditions, sequence_term_values
    calls = [c for c in rel.atoms(AppliedUndef)]
    if not calls or any(c.func.__name__ != fname or len(c.args) != 1 for c in calls):
        return None
    syms = rel.free_symbols
    if len(syms) != 1:
        return None
    k_ = next(iter(syms))
    offs = []
    for c in calls:
        o = sp.simplify(c.args[0] - k_)
        if not (o.is_Integer):
            return None
        offs.append(int(o))
    try:
        rns, f, n = _rec_ns(ctx, fname, var)
        initial = _parse_initial(p.get("initial", {}), rns)
    except Exception:  # noqa: BLE001
        return None
    if not initial:
        return None
    restr = [r for r in (ctx.var_constraints() or []) if getattr(r, "free_symbols", set()) == {k_}]
    lo, target = min(initial), p.get("index")
    span = range(lo - min(offs), lo - min(offs) + 12)
    need = {i + o for i in span for o in offs} | ({int(target)} if isinstance(target, int) else set())
    _, terms = sequence_term_values(ir, ctx, need)
    ev: dict[str, Any] = {"reason": "relation_among_terms_of_the_task_sequence"}
    checked = 0
    for i in span:
        if any(i + o not in terms for o in offs):
            continue
        if not all(_holds(r.subs(k_, i), {}) is True for r in restr):
            continue
        diff = (rel.lhs - rel.rhs).subs(k_, i)
        d = sp.simplify(diff.xreplace({c.subs(k_, i): terms[int(c.args[0].subs(k_, i))] for c in calls}))
        checked += 1
        if d.is_number and d != 0:
            return "refuted", {**ev, "counterexample": {str(k_): str(i)}, "indices_checked": checked}
    ev["indices_checked"] = checked
    try:
        rec = parse_relation(p["recurrence"], rns)
        if _written_conditions(p["recurrence"], rns) or not isinstance(rec, Eq):
            return "unknown", ev
        mine = (rel.lhs - rel.rhs).subs(k_, n)
        theirs = rec.lhs - rec.rhs
        sh_m, sh_t = max(_shifts(Eq(mine, 0), f, n) or [0]), max(_shifts(rec, f, n) or [0])
        mine, theirs = mine.subs(n, n - sh_m), theirs.subs(n, n - sh_t)
        if checked and (sp.simplify(mine - theirs) == 0 or sp.simplify(mine + theirs) == 0):
            return "verified", {**ev, "route": "the_task_recurrence"}
    except Exception:  # noqa: BLE001 - not proved
        pass
    return "unknown", ev


# An undecided identity check that the premises' values may decide: a parameter with no value, Karr's value
# of a backward range, or an operation SymPy cannot close while a symbol is free. With a = 1/2 given,
# "Sum(a**k, (k, 0, oo)) = 3" stayed unknown (SymPy's sum is a Piecewise in |a| < 1), and the right
# "= 2" was never verified (V16, DECISIONS §79)
_RECHECKED_WHERE_PINNED = ("parametric_form", _KARR_ONLY, "cas_could_not_evaluate", "cas_could_not_evaluate_rhs")


def _compute_status(claim, text: str, pool: list, ctx: Ctx, conds=()) -> tuple[str, dict]:
    """A `compute` claim checked as an identity (`_check_compute`), then where the premises `pool` put its
    symbols when the identity failed: its counterexample is no instance of the problem when the premises
    pin every symbol of the claim (principle 5), or exclude it (`_on_premises`). An integral with a
    parameter has no value until the premises pin it (DECISIONS §80); a claim verified only with Karr's
    value of its own range may be verified where the premises leave no backward point. `conds`: the claim's
    written conditions (D4-ADIM-J; a pinned point where one fails is sorted out by `check_steps`)."""
    status, ev = _check_compute(claim, ctx)
    if status == "verified":
        status, ev = _verified_where_conventions(claim, ctx, status, ev)
    if status == "refuted" or (status == "unknown" and ev.get("reason") in _RECHECKED_WHERE_PINNED):
        pins = _pins(claim, pool)
        if not pins:
            # the premises confine the symbols to finitely many values, or narrow them; a failure there
            # leaves the identity check as it was
            try:
                status, ev = _on_premises(claim, text, pool, ctx, status, ev, conds)
            except Exception as e:  # noqa: BLE001
                ev = {**ev, "premise_recheck_failed": f"{type(e).__name__}: {str(e)[:120]}"}
        if pins:
            # the sides separately: Eq would evaluate itself on substitution
            pinned = Eq(claim.lhs.xreplace(pins), claim.rhs.xreplace(pins), evaluate=False)
            try:
                # a pinned limit of a Sum or Product must pass the parser's range checks (reversed, or not
                # an integer apart), or the claim is not read there
                _refuse_reversed_ranges(pinned, text)
            except ParseError as e:
                status, pev = "unknown", {"reason": f"pinned_claim_not_read: {str(e)[:160]}"}
            else:
                status, pev = _check_compute(pinned, ctx)
            ev = {**pev, "pinned_by_premises": {str(k): str(v) for k, v in pins.items()}, "identity_refuted": ev}
    if not getattr(claim, "free_symbols", None):
        return status, ev                   # a closed computation is true or false whatever the premises
    return _vacuous(status, ev, ctx, claim, compute=True)   # premises with no real instance (G4-RK-5, SA-YO-1)


def _counterexample_where_undefined(claim, ev: dict, conds, ctx: Ctx) -> bool:
    """Is the point a refutation was found at (`_refutation_point`) one where the claim, read as written,
    has no value (`_undefined_at`)? Then it is no counterexample (principle 12, D4-ADIM-J)."""
    if not conds:
        return False
    pt = _refutation_point(ev, getattr(claim, "free_symbols", set()))
    return pt is not None and _undefined_at(conds, pt, ctx)


def _both_unit_readings(text: str, kind: str, ns: dict[str, Any], ctx: Ctx, status: str, ev: dict, recheck):
    """A step's status when its claim carries a unit mark the question does not fix (`Ctx.open_unit_marks`): the
    claim read with the marks as units decided `status`; read with them as plain numbers (`recheck` of that reading)
    it must decide the same, or the step is unknown: refuted only when refuted under both readings. "x = 30°" after
    6x = 180 and "(60 - 50)/50*100 = %20" were refuted, and right solutions INCORRECT (final attack G1RK-3, the step
    layer's sibling). Always both readings in a step: a mark in it is a factor of its arithmetic ('10/50 = %20',
    'cos(60°) = 1/2'), whatever unit the answer counts in (T2-RK-1). Unknown this way, the step is no premise
    (`check_steps`, SA2-YO-1)."""
    marks = ctx.open_unit_marks(text)
    if not marks:
        return status, ev
    from ..normalize.parse import without_unit_marks
    try:
        plain = _parse_claim(without_unit_marks(text, marks), ns)
        other = recheck(_neutralized(plain) if kind == "compute" else plain) if _is_relation(plain) else None
    except _OutOfTime:
        raise
    except Exception:  # noqa: BLE001 - the plain reading is not read: it confirms nothing
        other = None
    if other == status:
        return status, ev
    return "unknown", {"reason": "unit_mark_read_as_a_unit_and_as_a_plain_number_decide_differently",
                       "withdrawn": ev, "plain_reading": other}


def _coverage(per_step: list, read_claims: dict, anchor_of, solution) -> dict[str, Any]:
    """What was read of the written argument (design P2 §2), recorded on the layer's evidence for
    `verifier.argument_status`: each entry's account (`step_account`, the answer's certification not known yet) and,
    on each verified claim, whether it is an anchor (states the claimed answer). The anchor tests share one step's
    budget: they describe, they decide nothing, and one that did not finish is None."""
    accounts = [step_account(e, None) for e in per_step]
    for e, a in zip(per_step, accounts):
        e["account"] = a.value
    anchors: list = []
    token = _deadline.set(time.monotonic() + _STEP_BUDGET)
    try:
        for e, a in zip(per_step, accounts):
            if a == "STATES_ANSWER":
                e["anchor"] = True
                anchors.append(e["id"])
            elif a in ("V", "V_ASIDE") and e.get("index") in read_claims:
                e["anchor"] = None
                try:
                    e["anchor"] = anchor_of(read_claims[e["index"]])
                except _OutOfTime:
                    raise
                except Exception:  # noqa: BLE001 - no anchor read
                    e["anchor"] = None
                if e["anchor"]:
                    anchors.append(e["id"])
    except _OutOfTime:
        pass
    finally:
        _deadline.reset(token)
    return {"unread": [e["id"] for e, a in zip(per_step, accounts) if a in ("UNREAD", "ASIDE_UNREAD")],
            "aside_refuted": [e["id"] for e, a in zip(per_step, accounts) if a == "ASIDE_REFUTED"],
            "states_answer": [e["id"] for e, a in zip(per_step, accounts) if a == "STATES_ANSWER"],
            "restrictions": [e["id"] for e, a in zip(per_step, accounts) if a == "RESTRICT"],
            "anchors": anchors,
            "n_claims": sum(1 for s in solution.steps if s.claim.strip())}


def check_steps(ir, solution, ctx: Ctx):
    with Timer() as t:
        per_step: list[dict[str, Any]] = []
        parsed: dict[str, Any] = {}
        parsed_cases: dict[str, frozenset] = {}
        givens, restrictions = [], []
        try:
            givens, restrictions = ctx.givens(), ctx.var_constraints()
        except Exception:
            pass
        givens = givens + [r for r in _task_relations(ir, ctx) if r not in givens]
        window = _task_window(ir, ctx)
        objects = _task_objects(ir, ctx)
        first_bad = None
        step_flags: set = set()                   # a step's own abstention flags (`STEP_READING_UNDECIDED`)
        defs: dict[str, str] = {}                 # solver symbol -> its definition, as text (`(sqrt(x + 4))`)
        tied: set = set()                         # solver symbols whose meaning reached the problem
        fresh_seen: set = set()                   # every solver symbol a step named
        unread: list = []                         # (entry, claim, names, namespace) of the steps left unread
        declared = {v.name for v in getattr(ctx.ir, "vars", ()) or ()}
        started = time.monotonic()
        n_ref = n_ver = n_unk = n_skip = n_malformed = 0
        case_claims: dict[str, Any] = {}          # id -> relation assumed in a case branch
        choices: dict[Any, Any] = {}              # symbol -> the solver's latest choice of its value
        verified: set[str] = set()                # ids of the `eq` claims the premises proved
        from_map: dict[str, list[str]] = {s.id: list(s.from_ids) for s in solution.steps}
        read_claims: dict[int, Any] = {}          # entry index -> the claim as read, for the anchor test (P2)
        aside_spent = 0.0                         # seconds spent reading asides: their own budget (P2)
        aside_bindings: dict[str, list] = {}      # name -> [(entry, value)] an aside bound it to (review M3, §106)

        def case_closure(sid: str) -> list:
            """Case assumptions reachable through the `from` links of step `sid`."""
            seen, stack, out = set(), list(from_map.get(sid, [])), []
            while stack:
                k = stack.pop()
                if k in seen:
                    continue
                seen.add(k)
                if k in case_claims:
                    out.append(case_claims[k])
                stack.extend(from_map.get(k, []))
            return out

        def check_claim(sid: str, kind: str, claim, text: str, step_ns: dict, my_cases: list,
                        my_case_ids: frozenset, left: float):
            """The checkers' reading of one parsed claim at its position, as an `eq`/`compute` step: (status,
            evidence, why it is not read, chosen, point, on_boundary, the failed sandbox calls, the claim as
            read). It reads the premise pool and the choices and changes neither: the loop decides what joins
            them. A claim written under `note`/`assert`/`conclude` is read through it too, verify-only."""
            point = None
            chosen = on_boundary = False
            conds: list = []
            token = _deadline.set(time.monotonic() + min(_STEP_BUDGET, left))
            sandbox_scope = sandbox_failures()
            sb_failed = sandbox_scope.__enter__()
            try:
                try:
                    conds = _written_relations(text, step_ns)
                    if kind == "compute":
                        # the premises: the givens, the variables' constraints, the `eq` claims proved in
                        # this branch and the task's own interval (it binds nothing but bounds the region:
                        # outside it a point is no instance, D4-ADIM-E)
                        # a Sum/Product worth 0 (1) under every reading is that value (Product(1, (j, 1, m))
                        # kept the comparison from evaluating a wrong identity, d4g review B4)
                        claim = _neutralized(claim)
                        # and the case assumptions the step depends on (a case bounds the region like the
                        # interval: under case x < 0 "Abs(x) = -x" was refuted at x > 0, d4g review Z1-Z4)
                        pool = (list(givens) + list(restrictions) + list(window)
                                + [parsed[k] for k in verified
                                   if k in parsed and parsed_cases.get(k, frozenset()) <= my_case_ids]
                                + list(my_cases))
                        status, ev = _compute_status(claim, text, pool, ctx, conds)
                        if status == "refuted" and window and ev.get("no_premise_instance"):
                            # the task's interval leaves the premises no instance (a case x < 0 on [0, 2]):
                            # like the eq steps' window, it is dropped and the step checked without it
                            pool = [p for p in pool if p not in window]
                            status, ev = _compute_status(claim, text, pool, ctx, conds)
                            ev = {**ev, "window_dropped": "no_premise_instance_inside_the_task_interval"}
                        range_premises = pool

                        def recheck(c, pool=pool, conds=conds, text=text):
                            return _compute_status(c, text, pool, ctx, conds)[0]
                    else:
                        # premises: givens + unconditional earlier claims + claims from the same
                        # case branch(es) + the case assumptions themselves
                        premises = list(givens) + [parsed[k] for k in parsed
                                                   if k != sid and parsed_cases.get(k, frozenset()) <= my_case_ids]
                        premises += my_cases
                        # a point assignment ("x = 0") is checked with the solver's latest choices of the
                        # OTHER symbols: "y = -1" after the choice "x = 0" is a fact about that point
                        point = _point_symbol(claim, ctx)
                        extra = [c for s_, c in choices.items() if s_ != point] if point is not None else []
                        used = premises + extra
                        status, ev = _check_eq(claim, used, ctx, restrictions, window)
                        if status in ("refuted", "unknown"):
                            # a claim that holds nowhere inside an inequality of the problem is no consequence
                            # of it: the boundary equation of the sign-table method (G1RK-2)
                            swapped = _boundary_premises(claim, used, [p for p in premises if p not in my_cases], ctx,
                                                         list(restrictions))
                            if swapped is not None:
                                alts, bounds_ = swapped
                                status, ev = _on_boundary([_check_boundary(claim, a_, ctx, window) for a_ in alts],
                                                          bounds_)
                                used, on_boundary = alts[0][0], True
                        range_premises = used + list(restrictions)

                        def recheck(c, prem=used, alts=alts if on_boundary else None):
                            if alts is not None:
                                return _on_boundary([_check_boundary(c, a_, ctx, window) for a_ in alts], [])[0]
                            return _check_eq(c, prem, ctx, restrictions, window)[0]
                        if point is not None and status == "refuted":
                            w = _free_choice(claim, point, premises + extra + list(restrictions), ctx,
                                             every=on_boundary or isinstance(claim, Or))
                            if w is not None:
                                status, chosen = "skipped", True
                                ev = {"reason": "choice_of_a_free_symbol", "witness": {str(k): str(v) for k, v in w.items()}}
                        elif point is not None and extra and status != "skipped":
                            # decided only thanks to a choice: a fact about the chosen point, not a
                            # premise for the general relations that follow
                            chosen = _check_eq(claim, premises, ctx, restrictions, window)[0] == "refuted"
                except Exception as e:  # noqa: BLE001
                    status, ev = "unknown", {"reason": f"checker_exception: {type(e).__name__}: {str(e)[:120]}"}
                    range_premises, recheck = [], None
                if status in ("refuted", "verified") and recheck is not None:
                    status, ev = _both_unit_readings(text, kind, step_ns, ctx, status, ev, recheck)
                if status == "refuted" and _convention_as_written(text, step_ns):
                    # a closed value of the claim is a convention (Mod(7, -5): -3 floored, 2 Euclidean);
                    # SymPy's reading refutes nothing (part d4a, DECISIONS §80)
                    status, ev = "unknown", {"reason": "claim_value_is_a_convention", "withdrawn": ev}
                if status == "refuted" and _refuted_where_backwards(claim, ev, ctx, range_premises, recheck):
                    # the refutation rests on the reading of a range of the claim that runs backwards:
                    # Karr's value or the empty sum, a convention (part 11, D4-ADIM-B, DECISIONS §80)
                    status, ev = "unknown", {"reason": "counterexample_where_a_range_of_the_claim_runs_backwards",
                                             "withdrawn": ev}
                if status == "refuted" and _counterexample_where_undefined(claim, ev, conds, ctx):
                    # the claim, read as written, has no value at the counterexample (principle 12): sqrt(x**3)
                    # = x*sqrt(x) at x = -2, where neither side is real (D4-ADIM-J)
                    status, ev = "unknown", {"reason": "counterexample_where_the_claim_is_undefined", "withdrawn": ev}
                if status == "refuted" and isinstance(ev, dict) and ev.get("complex_counterexample"):
                    status, ev = _complex_counterexample_as_written(claim, text, step_ns, kind, ctx, status, ev)
                why = None
                if status != "refuted":
                    written = _undefined_as_written(text, step_ns,
                                                    unread="unread" if status == "verified" else False)
                    if written:
                        # a text the as-written reading does not take is not read, not undefined (attack on d4f
                        # round 2, RK-3)
                        why = "claim_not_read_as_written" if written == "unread" else "claim_undefined_as_written"
                    else:
                        try:
                            undefined = _undefined_at_premises(text, step_ns, list(givens) + [
                                parsed[k] for k in parsed if parsed_cases.get(k, frozenset()) <= my_case_ids]
                                + my_cases, ctx)
                        except Exception:  # noqa: BLE001 - not proved defined
                            undefined = True
                        if undefined:
                            why = "claim_undefined_at_the_premises_point"
            except _OutOfTime:
                status, ev, why, chosen = "unknown", {"reason": "step_time_budget_exceeded"}, None, False
            finally:
                _deadline.reset(token)
                sandbox_scope.__exit__(None, None, None)
            return status, ev, why, chosen, point, on_boundary, sb_failed, claim

        def equivalent_to(a, b, shape: str) -> bool:
            """`_equivalent` (sandboxed, bounded by the current deadline) as a yes; anything else is no."""
            try:
                ok, _ = _equivalent(a, b, ctx, shape)
            except _OutOfTime:
                raise
            except Exception:  # noqa: BLE001 - not shown equivalent
                return False
            return ok is True

        def states_answer(text: str) -> bool:
            """Whether `text`, read as an answer of the claimed answer's kind, is equivalent to the claimed answer
            (P2): a `conclude`, or an equation that defines the task's object, that restates the answer. Read in the
            claim namespace, as the certificates read the payload: a computation states no value. Only the solver's
            own claimed answer is compared, never anything the certificates derived."""
            ca = solution.claimed_answer
            shape = _ANSWER_SHAPES.get(ca.kind)
            if shape is None or ca.payload in (None, "") or not str(text or "").strip():
                return False
            try:
                ns = ctx.claim_ns()
                a, b = parse_answer(ca.kind, text, ns), parse_answer(ca.kind, ca.payload, ns)
            except Exception:  # noqa: BLE001 - not an answer of that kind
                return False
            calc = (sp.Integral, sp.Derivative, sp.Limit, sp.Sum, sp.Product)
            if a is None or b is None or any(getattr(x, "has", None) and x.has(*calc) for x in (a, b)):
                return False
            token = _deadline.set(time.monotonic() + _COMPARE_TIMEOUT)
            try:
                return equivalent_to(a, b, shape)
            except _OutOfTime:
                return False
            finally:
                _deadline.reset(token)

        def anchor_of(claim) -> bool | None:
            """Whether a verified claim states the claimed answer (design P2 §2): for a value, expression or count one
            side of the equation is equivalent to the payload; for a set or interval the claim's solution set equals
            it; for an equation the claim is equivalent to it. None where no anchor is defined (dne, infinite,
            condition answers). A descriptor only: one filler line (`(answer)*1 = answer`) makes an anchor, so no
            gate reads it (design P2 §4, g2-g5)."""
            ca = solution.claimed_answer
            shape = _ANSWER_SHAPES.get(ca.kind)
            if shape is None or ca.payload in (None, ""):
                return None
            try:
                want = parse_answer(ca.kind, ca.payload, ctx.ns)
            except Exception:  # noqa: BLE001 - the payload has no reading to compare with
                return None
            if ca.kind in ("set", "interval"):
                got = _claim_value_set(claim)
                return got is not None and isinstance(want, sp.Set) and equivalent_to(got, want, "set")
            if not isinstance(claim, Eq):
                return False
            if ca.kind == "equation":
                return equivalent_to(claim, want, "equation")
            closed = not getattr(want, "free_symbols", True)
            return any(equivalent_to(side, want, shape) for side in (claim.lhs, claim.rhs)
                       if not (closed and shape in ("scalar", "count") and side.free_symbols))

        def read_reminder(st) -> tuple[str, str, Any] | None:
            """§101.9: (read, reason, claim) of an aside whose claim is a domain reminder (an inequality or `!=`, or a
            chain of them) on ONE symbol the problem declares. `verified` when the region the IR declares for the
            symbol (cut to the step's case assumptions on it) entails it; for the variable bound by the task's own
            operator, RESTRICTION when it excludes only points the task never reads, `refuted` when it is false at a
            point the task reads (`_reminder_reading`), and otherwise undecided; a `conclude` is never a restriction.
            None otherwise: the aside goes to the `eq` reading. Undeclared symbols are never read here.

            Review of §103 (DECISIONS §106): the reading of a reminder on the bound variable is final here. The `eq`
            reading judged it by the premise pool, and the pool's steps on the bound variable are identities that
            constrain nothing: before any of them the variable was unconstrained (undecided), after one it was refuted
            at an arbitrary point, so `x > 5` for x -> 2 was undecided first and refuted last. The region the task
            reads its variable at is fixed by the IR alone, whatever stands before the reminder."""
            try:
                claim = _parse_claim(st.claim, ctx.ns)
            except Exception:  # noqa: BLE001 - an undeclared symbol or a malformed text: no reminder about the problem
                return None
            if not _is_reminder(claim) or len(claim.free_symbols) != 1:
                return None
            var = next(iter(claim.free_symbols))
            if ctx.ns.get(var.name) is not var:
                return None
            p = ir.task.params or {}
            bound = ir.task.kind in _BOUND_OPERAND and ctx.ns.get(p.get("var", "x")) is var
            undecided = ("undecided", "reminder_on_the_bound_variable_undecided", None) if bound else None
            cases = case_closure(st.id)
            if any(not isinstance(c, sp.Basic) or getattr(c, "free_symbols", set()) - {var} for c in cases):
                return undecided            # a case on other symbols: the region is not the IR's alone
            natural, point, side = None, None, None
            if bound:
                from ..certify.domain import written_definedness
                src = p.get(_BOUND_OPERAND[ir.task.kind])
                if isinstance(src, str):
                    conds, nowhere = written_definedness(src, ctx.ns)
                    if not nowhere and all(getattr(c, "free_symbols", set()) <= {var} for c in conds):
                        natural = list(conds)
                if natural is not None and ir.task.kind == "limit":
                    point = ctx.expr(str(p.get("to")))
                    side = p.get("side") if p.get("side") in ("+", "-") else None
            written = _written_relations(st.claim, ctx.ns)
            if any(getattr(c, "free_symbols", set()) - {var} for c in written):
                return undecided
            r = sb_run("mathverify.steps.deterministic:_reminder_reading", claim, var, ctx.domain_for(var),
                       [w for w in window if w.free_symbols == {var}] + list(cases), natural, point, side, written,
                       timeout=ctx.timeout)
            if not r.ok or r.value is None:
                return undecided
            if r.value == "entailed":
                return "verified", "reminder_entailed_by_the_declared_domain", claim
            if isinstance(r.value, tuple) and r.value[0] == "refuted":
                where = "near_the_limit_point" if point is not None else "on_the_operand_domain"
                return "refuted", f"reminder_false_{where}: {var} = {r.value[1]}", claim
            if st.kind == "conclude":
                return undecided
            return (RESTRICTION, "reminder_holds_near_the_limit_point" if point is not None
                    else "reminder_implied_by_the_operand_domain", None)

        def answer_name(name: str) -> bool:
            """§101.9: whether `name` has no value in the claim namespace (undeclared, SymPy's registry `S`, a function
            such as `C`): `name = v` then says nothing but v. A declared variable or a constant (`pi`, `E`) has one."""
            from ..normalize.parse import parse_expr_str
            try:
                v = parse_expr_str(name, ctx.claim_ns())
            except (ParseError, sp.SympifyError):
                return True
            return not isinstance(v, sp.Basic)

        def aside_bindings_of(text: str) -> list[tuple[str, Any]]:
            """Review M3 (DECISIONS §103, §106): the (name, value) pairs an aside binds, for every form the reader
            accepts as a definition or as the answer restated. `value` is a text, or ("in", set text) for a
            membership.
            - an equation (`_bare_sides`, either orientation, as `_solver_definition` takes it): each side that is a
              bare name with no value in the claim namespace (`answer_name`) and does not occur on the other side is
              bound to the other side. `25 = L` binds L as `L = 25` does: §103 recorded only `NAME = value` while the
              reader accepted both, so `note 25 = L` with `conclude L = 4` reached the answer. `L = K` binds both;
            - a tuple of such names equated to a tuple of as many parts (`(P, Q) = (1, 1)`, as `restated_value`
              reads it, either orientation): each name to its part;
            - a membership `L in S` / `Contains(L, S)` (as `restated_set` reads it): L to ("in", S)."""
            t = str(text or "").strip()
            m = re.fullmatch(r"Contains\(\s*([A-Za-z_]\w*)\s*,(.*)\)", t, re.S) \
                or re.fullmatch(r"([A-Za-z_]\w*)\s+in\s+(.+)", t, re.S)
            if m is not None:
                return [(m.group(1), ("in", m.group(2).strip()))] if answer_name(m.group(1)) else []
            sides = _bare_sides(t)
            if sides is None:
                return []
            out = []
            for alone, other in (sides, sides[::-1]):
                if not other:
                    continue
                if re.fullmatch(r"[A-Za-z_]\w*", alone):
                    if alone not in _IDENT.findall(other) and answer_name(alone):
                        out.append((alone, other))
                    continue
                names, parts = _tuple_parts(alone), _tuple_parts(other)
                if names is None or parts is None or len(names) != len(parts):
                    continue
                for n, v in zip(names, parts):
                    if re.fullmatch(r"[A-Za-z_]\w*", n) and n not in _IDENT.findall(v) and answer_name(n):
                        out.append((n, v))
            return out

        def same_value(a: str, b: str) -> bool:
            """Whether two value texts of one name are shown equal (claim namespace, compared as `states_answer`
            compares, bounded); anything not shown equal is a conflict."""
            from ..normalize.parse import parse_expr_str
            if a.replace(" ", "") == b.replace(" ", ""):
                return True
            token = _deadline.set(time.monotonic() + _COMPARE_TIMEOUT)
            try:
                cns = ctx.claim_ns()
                x, y = parse_expr_str(a, cns), parse_expr_str(b, cns)
                return isinstance(x, sp.Basic) and isinstance(y, sp.Basic) and equivalent_to(x, y, "expression")
            except _OutOfTime:
                return False
            except Exception:  # noqa: BLE001 - not read: not shown equal
                return False
            finally:
                _deadline.reset(token)

        def same_set(a: str, b: str) -> bool:
            """Whether two set texts are shown to name one set (claim namespace, bounded); else a conflict."""
            from ..normalize.parse import parse_set_str
            if a.replace(" ", "") == b.replace(" ", ""):
                return True
            token = _deadline.set(time.monotonic() + _COMPARE_TIMEOUT)
            try:
                cns = ctx.claim_ns()
                x, y = parse_set_str(a, cns), parse_set_str(b, cns)
                return isinstance(x, sp.Set) and isinstance(y, sp.Set) and equivalent_to(x, y, "set")
            except _OutOfTime:
                return False
            except Exception:  # noqa: BLE001 - not read: not shown equal
                return False
            finally:
                _deadline.reset(token)

        def unread_conflicting_bindings() -> None:
            """Review M3 (DECISIONS §103, §106): a name that asides bind to values not shown equal (`note L = 25`, then
            `conclude L = 4`, or `25 = L`), or to a value other than an `eq` step's definition of it, says two things;
            every such aside is left unread, wherever it stands. Written as `eq` steps the same pair was already unread
            (the redefinition of a solver symbol), and as a note and a conclusion it reached the answer.
            A membership (`conclude T in Interval.open(-2, 7)`, the answer restated) reads T as ranging over the set:
            next to a value binding of T (`note T = 9`, or `T = 3`, a member) it is a second reading of one name, a
            conflict unless the set is shown to be that one value; two memberships conflict unless their sets are
            shown equal."""
            for name, binds in aside_bindings.items():
                values = [v for _e, v in binds if isinstance(v, str)] + ([defs[name]] if name in defs else [])
                sets = [v[1] for _e, v in binds if isinstance(v, tuple)]
                ok = all(same_value(values[0], v) for v in values[1:]) if values else True
                if ok and sets:
                    ok = all(same_set(sets[0], x) for x in sets[1:])
                    if ok and values:
                        ok = same_set(sets[0], "{" + values[0] + "}")
                if ok:
                    continue
                for e, _v in binds:
                    e["read"], e["read_reason"] = "undecided", "conflicting_bindings_of_a_name"

        def restates_answer(text: str) -> bool:
            """§101.9: whether a `conclude` restates the solver's own claimed answer in another notation, compared as
            `states_answer` compares (claim namespace, the payload never rewritten, only the claimed answer):
            - set or interval answer: a condition on the task's variable whose exact solution set is the answer
              (`x in Interval(3, oo)`, `Contains(x, S)`, `(x < -2) | (x >= 1)`, `Or(Eq(x, a), Eq(x, b))`, `x = 5`),
              or the membership of a name with no value in the answer set (`L in {1, 3}`);
            - value, expression or count answer: `lhs = v` with v equivalent to the answer, where lhs is a name with no
              value, a tuple of such names, or the task's own object (`evaluate`'s expression, `unknown_of_interest`)
              written as the IR writes it. A degree mark is read as the plain number only where the task's target is
              an angle of `synthetic_geometry` (angle() is in degrees there, `geometry_numeric`); anywhere else a
              degree mark on either side restates nothing.
            It counts as verified only when the answer is certified (`step_account`), like `states_answer`."""
            ca = solution.claimed_answer
            shape = _ANSWER_SHAPES.get(ca.kind)
            t = str(text or "").strip()
            if shape is None or ca.payload in (None, "") or not t or ca.kind == "equation":
                return False
            token = _deadline.set(time.monotonic() + _COMPARE_TIMEOUT)
            try:
                cns = ctx.claim_ns()
                if ca.kind in ("set", "interval"):
                    got = restated_set(t, cns)
                    want = parse_answer(ca.kind, ca.payload, cns)
                    return isinstance(got, sp.Set) and not got.free_symbols and isinstance(want, sp.Set) \
                        and equivalent_to(got, want, "set")
                pair = restated_value(t, cns, str(ca.payload))
                if pair is None:
                    return False
                a, b = parse_answer(ca.kind, pair[0], cns), parse_answer(ca.kind, pair[1], cns)
                calc = (sp.Integral, sp.Derivative, sp.Limit, sp.Sum, sp.Product)
                if a is None or b is None or any(getattr(x, "has", None) and x.has(*calc) for x in (a, b)):
                    return False
                return equivalent_to(a, b, shape)
            except _OutOfTime:
                return False
            except Exception:  # noqa: BLE001 - not read as the answer
                return False
            finally:
                _deadline.reset(token)

        def contradicts_answer(text: str) -> bool:
            """§101.9: whether a `conclude` binds a name with no value to a number other than the claimed value or
            count answer (both sides numbers, compared exactly as `restates_answer` compares)."""
            ca = solution.claimed_answer
            shape = _ANSWER_SHAPES.get(ca.kind)
            t = str(text or "").strip()
            if ca.kind not in ("value", "count") or shape is None or ca.payload in (None, "") or not t:
                return False
            token = _deadline.set(time.monotonic() + _COMPARE_TIMEOUT)
            try:
                cns = ctx.claim_ns()
                pair = restated_value(t, cns, str(ca.payload))
                if pair is None:
                    return False
                a, b = parse_answer(ca.kind, pair[0], cns), parse_answer(ca.kind, pair[1], cns)
                if not all(isinstance(x, sp.Expr) and x.is_number for x in (a, b)):
                    return False
                return not equivalent_to(a, b, shape)
            except _OutOfTime:
                return False
            except Exception:  # noqa: BLE001 - nothing read: the definition stands
                return False
            finally:
                _deadline.reset(token)

        def restated_set(t: str, cns: dict):
            """The set a `conclude` text names (see `restates_answer`), or None."""
            from ..normalize.parse import parse_set_str, read_condition
            m = re.fullmatch(r"Contains\(\s*([A-Za-z_]\w*)\s*,(.*)\)", t, re.S)
            if m is not None:
                t = f"{m.group(1)} in {m.group(2).strip()}"
            m = re.fullmatch(r"([A-Za-z_]\w*)\s+in\s+(.+)", t, re.S)
            if m is not None and answer_name(m.group(1)):
                return parse_set_str(m.group(2), cns)
            p = ir.task.params or {}
            var = ctx.ns.get(p["var"]) if isinstance(p.get("var"), str) else None
            if not isinstance(var, sp.Symbol):
                named = [ctx.ns.get(v.name) for v in getattr(ctx.ir, "vars", ()) or ()]
                var = named[0] if len(named) == 1 and isinstance(named[0], sp.Symbol) else None
            if var is None:
                return None
            cond = read_condition(t, cns)
            if getattr(cond, "free_symbols", None) != {var}:
                return None
            r = sb_run("mathverify.steps.deterministic:_condition_value_set", cond, var, timeout=ctx.timeout)
            return r.value if r.ok else None

        def restated_value(t: str, cns: dict, payload: str) -> tuple[str, str] | None:
            """(the value's text, the payload's text) of `lhs = v` (see `restates_answer`), degree marks resolved; or
            None when the text is no such restatement."""
            from ..certify.geometry_numeric import has_degree_mark, strip_degree_marks
            from ..normalize.parse import parse_expr_str
            if t.count("=") != 1 or any(op in t for op in ("<=", ">=", "!=", "==")):
                return None
            lhs, rhs = (s_.strip() for s_ in t.split("="))
            if not lhs or not rhs:
                return None
            m = re.fullmatch(r"\(\s*([A-Za-z_]\w*(?:\s*,\s*[A-Za-z_]\w*)+)\s*\)|([A-Za-z_]\w*)", lhs)
            names = ([n.strip() for n in m.group(1).split(",")] if m.group(1) else [m.group(2)]) if m else []
            if not (names and all(answer_name(n) for n in names)):
                p = ir.task.params or {}
                objs = [p["expr"]] if ir.task.kind == "evaluate" and isinstance(p.get("expr"), str) else []
                uoi = getattr(ctx.ir, "unknown_of_interest", None)
                objs += [uoi] if isinstance(uoi, str) else []
                try:
                    left = parse_expr_str(lhs, cns)
                except Exception:  # noqa: BLE001 - no object read
                    return None
                ok = False
                for o in objs:
                    try:
                        ok = ok or parse_expr_str(o, cns) == left
                    except Exception:  # noqa: BLE001 - an object written in prose names nothing here
                        continue
                if not ok:
                    return None
            if has_degree_mark(rhs) or has_degree_mark(payload):
                target = str((ir.task.params or {}).get("target", ""))
                if not (ir.task.kind == "synthetic_geometry" and "angle(" in target):
                    return None
                # review M4: only a single number with one trailing degree mark is that number of degrees; a mark
                # inside an expression (`7°*10°`, `70*sin(90°)`) converts, and stripped it restated a wrong product
                if any(has_degree_mark(x) and not _ONE_DEGREE_NUMBER.fullmatch(x) for x in (rhs, payload)):
                    return None
                rhs, payload = strip_degree_marks(rhs), strip_degree_marks(payload)
            return rhs, payload

        def read_aside_claim(st) -> tuple[str, str | None, Any]:
            """(read, reason, the claim as read) of a claim written under note/assert/conclude, at its position, with
            the premises an `eq` step would get there. Verify-only: it changes no state of the loop (premise pool,
            choices, definitions, tied symbols, counts), except a flag for a check that did not run."""
            my_cases = case_closure(st.id)
            my_case_ids = frozenset(k for k in case_claims if case_claims[k] in my_cases)
            text, redefines = st.claim, None
            try:
                claim = _parse_claim(st.claim, ctx.ns)
            except UndeclaredSymbolError:
                claim = _with_sequence_terms(ir, ctx, st.claim, ctx.ns)
                if claim is None:
                    claim = _with_bound_dummies(st.claim, ctx.ns)
                if claim is None:
                    gen = _sequence_closed_form(ctx.ir, ctx, st.claim, ctx.ns)
                    if gen is not None:
                        return {"verified": "verified", "refuted": "refuted"}.get(gen[0], "undecided"), \
                            "task_sequence", None
                    names = _undeclared_names(st.claim, ctx.ns)
                    if names and names <= set(defs):
                        sub = _with_definitions(st.claim, defs)
                        try:
                            claim = _parse_claim(sub, ctx.ns) if sub is not None else None
                        except Exception:  # noqa: BLE001 - left unread below
                            claim = None
                        if claim is not None:
                            text = sub
                            redefines = next((x for x in (_bare_sides(st.claim) or ()) if x in defs), None)
                    if claim is None:
                        if _solver_definition(st.claim, names, defs, ctx.ns) is not None:
                            return "accepted", "solver_definition", None
                        return "undecided", "undeclared_symbol", None
            except Exception:  # noqa: BLE001 - not well-formed: a claim nobody read
                return "not_a_relation", "malformed_claim", None
            if not _is_relation(claim):
                return "not_a_relation", "claim_is_not_a_relation", None
            if objects and _states_task_object(claim, objects, ctx):
                return "accepted", "states_a_task_object", None
            left = _SOLUTION_BUDGET - aside_spent
            if left <= 0:
                step_flags.add(STEP_CHECK_TIMED_OUT)
                return "undecided", "solution_time_budget_exceeded", None
            status, ev, why, chosen, _pt, _bd, sb_failed, claim = check_claim(
                st.id, "eq", claim, text, ctx.ns, my_cases, my_case_ids, left)
            if status not in ("verified", "refuted") and redefines is None and text == st.claim \
                    and _CALCULUS_CALL.search(st.claim) \
                    and (ev.get("reason") if isinstance(ev, dict) else None) not in _ACCEPTED_SKIPS:
                # §101.9: a claim that computes (an antiderivative, a sum, a limit) and that the `eq` reading left
                # undecided is read as the `compute` step it is, with the same verify-only discipline: a computing
                # operator is unevaluated in the step namespace, so its value is the CAS's, compared as a compute
                # step's (`Integral(log(x), x) = x*log(x) - x` by the derivative certificate, E8)
                step_ns = _step_namespace(ctx.ns)
                try:
                    as_computed = _parse_claim(st.claim, step_ns)
                except Exception:  # noqa: BLE001 - no computation read: the `eq` reading stands
                    as_computed = None
                if as_computed is not None and _is_relation(as_computed):
                    got = check_claim(st.id, "compute", as_computed, st.claim, step_ns, my_cases, my_case_ids, left)
                    if got[0] in ("verified", "refuted") and got[2] is None:
                        status, ev, why, chosen, _pt, _bd, sb_failed, claim = got
            not_run = _check_not_run(status, ev, sb_failed)
            if not_run:
                step_flags.add(not_run)
            if why is not None:
                return "undecided", why, None
            if status == "refuted" and (redefines is not None or chosen):
                # refuted only through a redefined symbol, or only at the solver's chosen point: as for an `eq`
                # step, no refutation (the loop below)
                return "undecided", "redefinition_of_a_solver_symbol" if redefines is not None else "chosen_point", None
            if status == "skipped":
                why_skipped = str((ev or {}).get("reason") or "") if isinstance(ev, dict) else ""
                return ("accepted" if why_skipped in _ACCEPTED_SKIPS else "undecided"), why_skipped or None, None
            if status in ("verified", "refuted"):
                return status, None, claim
            return "undecided", str((ev or {}).get("reason") or "") if isinstance(ev, dict) else None, None

        def read_aside(st, entry: dict) -> None:
            """P2: the reading of an aside's claim, recorded on its entry (`read`); a refuted one sets
            UNCHECKED_CLAIM_REFUTED. Its time is its own budget: the steps the solution's checks rest on keep all of
            theirs, so notes cannot spend it (`started` moves by the time spent here)."""
            nonlocal started, aside_spent
            t0 = time.monotonic()
            try:
                # §101.9, review M1 (DECISIONS §103): a domain reminder on one declared symbol is read against what the
                # IR declares FIRST. That reading depends on the problem alone, so it is the same wherever the reminder
                # stands; read after the `eq` reading, a reminder placed after an identity step (`x*log(x) = ...`) was
                # refuted at a point the identity leaves free (x = 3 for `x != 3`), and placed first it was a
                # restriction. A reminder it does not place still goes through the `eq` reading, so a false one is
                # still refuted there.
                try:
                    rem = read_reminder(st)
                except _OutOfTime:
                    raise
                except Exception:  # noqa: BLE001 - not read as a reminder: the `eq` reading below
                    rem = None
                if rem is not None:
                    read, why, claim = rem
                else:
                    try:
                        read, why, claim = read_aside_claim(st)
                    except Exception as e:  # noqa: BLE001 - an aside that crashed its reading is unread
                        read, why, claim = "undecided", f"checker_exception: {type(e).__name__}: {str(e)[:120]}", None
                if read not in ("verified", "refuted", "accepted", RESTRICTION) and st.kind == "conclude" \
                        and (states_answer(st.claim) or restates_answer(st.claim)):
                    read = "states_the_answer"
                elif read == "accepted" and st.kind == "conclude":
                    # §101.9, review M2: a conclusion that binds a name (`L = 3`, `turev = x/(x**2 + 1)`) is the answer
                    # restated, or it is left unread; never a definition that says nothing, for any kind of answer
                    # (only a number contradicting a value or count answer was caught before, and a wrong expression
                    # passed as a definition)
                    if states_answer(st.claim) or restates_answer(st.claim):
                        read = "states_the_answer"
                    else:
                        read, why = "undecided", ("conclusion_contradicts_the_answer" if contradicts_answer(st.claim)
                                                  else "conclusion_is_not_the_answer")
                if read in ("accepted", "states_the_answer"):
                    for name, value in aside_bindings_of(st.claim):
                        aside_bindings.setdefault(name, []).append((entry, value))
            finally:
                spent = time.monotonic() - t0
                aside_spent += spent
                started += spent
            entry["read"] = read
            if why:
                entry["read_reason"] = why
            if read == "verified" and claim is not None:
                read_claims[entry["index"]] = claim
            if read == "refuted":
                step_flags.add(UNCHECKED_CLAIM_REFUTED)

        for idx, st in enumerate(solution.steps, start=1):
            entry: dict[str, Any] = {"id": st.id, "kind": st.kind, "index": idx}
            text, named, redefines = st.claim, set(), None
            if st.kind == "case" and st.claim.strip():
                try:
                    c = _parse_claim(st.claim, ctx.ns)
                    if _is_relation(c):
                        case_claims[st.id] = c
                except Exception:  # noqa: BLE001
                    pass
            if st.kind not in ("eq", "compute") or not st.claim.strip():
                entry["status"] = "skipped"
                entry["reason"] = "kind_not_checkable" if st.kind not in ("eq", "compute") else "no_claim"
                n_skip += 1
                if st.kind in ASIDE_KINDS and st.claim.strip():
                    # still skipped for every count and premise pool; read verify-only (P2)
                    read_aside(st, entry)
                per_step.append(entry)
                continue
            step_ns = _step_namespace(ctx.ns) if st.kind == "compute" else ctx.ns
            try:
                claim = _parse_claim(st.claim, step_ns)
            except UndeclaredSymbolError as e:
                # A term of the task's own sequence at an integer index (`a(3) = 6`) is not the
                # solver's symbol: it is read with the term's exact value (audit of 25 Sep 2026).
                claim, read_with = _with_sequence_terms(ir, ctx, st.claim, step_ns), "sequence_terms"
                if claim is None:
                    claim, read_with = _with_bound_dummies(st.claim, step_ns), "bound_variables"
                if claim is None:
                    gen = _sequence_closed_form(ctx.ir, ctx, st.claim, step_ns)
                    if gen is not None:
                        entry["status"], entry["evidence"] = gen
                        entry["read_with"] = "task_sequence"
                        per_step.append(entry)
                        n_ref += gen[0] == "refuted"
                        n_ver += gen[0] == "verified"
                        n_unk += gen[0] == "unknown"
                        if gen[0] == "refuted" and first_bad is None:
                            first_bad = idx
                        continue
                    names = _undeclared_names(st.claim, step_ns)
                    fresh_seen |= names
                    if names and names <= set(defs):
                        # every solver symbol is defined: the step is read with the definitions (DECISIONS §99)
                        sub = _with_definitions(st.claim, defs)
                        try:
                            claim = _parse_claim(sub, step_ns) if sub is not None else None
                        except Exception:  # noqa: BLE001 - left unread below
                            claim = None
                        if claim is not None:
                            text, named, read_with = sub, names, "solver_definitions"
                            sides = _bare_sides(st.claim)
                            redefines = next((x for x in (sides or ()) if x in defs), None)
                    if claim is None:
                        d = _solver_definition(st.claim, names, defs, step_ns)
                        if d is not None:
                            # a definition states what the symbol means, it claims nothing: not checked
                            defs[d[0]] = d[1]
                            if set(_IDENT.findall(d[1])) & (declared | tied):
                                tied.add(d[0])
                            entry["status"] = "skipped"
                            entry["reason"] = "solver_definition"
                            entry["defines"] = d[0]
                            n_skip += 1
                            per_step.append(entry)
                            continue
                    if claim is None:
                        # The solver named something of its own that no definition reads. Well-formed mathematics
                        # we cannot check: skipped, and the solution is never CORRECT (STEP_SYMBOLS_UNBOUND).
                        entry["status"] = "skipped"
                        entry["reason"] = f"undeclared_symbol: {str(e)[:120]}"
                        unread.append((entry, st.claim, names, step_ns))
                        n_skip += 1
                        per_step.append(entry)
                        continue
                entry["read_with"] = read_with
            except Exception as e:  # noqa: BLE001
                # Not well-formed at all. This is NOT "an unproven step", it is a solution that
                # does not meet the structured contract, and silently skipping it let an
                # attacker cancel a refutation by corrupting the claim: measured, appending `}`
                # to a refuted step turned INCORRECT into CORRECT. Abstain instead of accepting.
                entry["status"] = "skipped"
                entry["reason"] = f"malformed_claim: {type(e).__name__}: {str(e)[:120]}"
                n_malformed += 1
                n_skip += 1
                per_step.append(entry)
                continue
            if not _is_relation(claim):
                # SOLVER_FORMAT: every `eq`/`compute` claim IS a relation. Something that
                # parses into an expression is as much a contract violation as something that
                # does not parse, and skipping it silently is the same hole: measured, a
                # refuted step wrapped in \boxed{} came back as a non-relation and its
                # refutation disappeared.
                entry["status"] = "skipped"
                entry["reason"] = "claim_is_not_a_relation"
                n_malformed += 1
                n_skip += 1
                per_step.append(entry)
                continue
            my_cases = case_closure(st.id)
            my_case_ids = frozenset(k for k in case_claims if case_claims[k] in my_cases)
            if st.kind == "eq" and objects and _states_task_object(claim, objects, ctx):
                # the problem's own curve (or given line, circle), not a constraint on the
                # answer's coordinates: not checked, and it never becomes a premise
                entry["status"] = "skipped"
                entry["reason"] = "states_a_task_object"
                n_skip += 1
                per_step.append(entry)
                continue
            left = _SOLUTION_BUDGET - (time.monotonic() - started)
            if left <= 0:
                # the solution's budget is spent: this step is not checked (and joins no premise pool)
                entry["status"] = "unknown"
                entry["reason"] = "solution_time_budget_exceeded"
                step_flags.add(STEP_CHECK_TIMED_OUT)
                n_unk += 1
                per_step.append(entry)
                continue
            status, ev, why, chosen, point, on_boundary, sb_failed, claim = check_claim(
                st.id, st.kind, claim, text, step_ns, my_cases, my_case_ids, left)
            if redefines is not None and status == "refuted":
                # `t = 3` after `t = 2`: the symbol may name something new, and its old meaning is no premise
                # of the new claim. Not a refutation, not read either (DECISIONS §99).
                status, ev, why = "skipped", {"reason": "redefinition_of_a_solver_symbol", "withdrawn": ev}, None
                entry["reason"] = "redefinition_of_a_solver_symbol"
                tied.discard(redefines)
                unread.append((entry, st.claim, {redefines}, step_ns))
            step_flags.update((ev or {}).get("flags", ()) if isinstance(ev, dict) else ())
            not_run = _check_not_run(status, ev, sb_failed)
            if not_run:
                step_flags.add(not_run)
            if why is not None:
                # the value SymPy checked is not the value of what was written: neither verified
                # nor a premise (principle 12). A refutation stands: the checkers refute only a
                # value they computed, and an undefined claim is no true step either.
                entry["status"] = "unknown"
                entry["reason"] = why
                n_unk += 1
                per_step.append(entry)
                continue
            entry["status"] = status
            entry["evidence"] = ev
            per_step.append(entry)
            if status == "verified":
                read_claims[idx] = claim
            elif status == "skipped" and isinstance(ev, dict) and ev.get("reason") == _DEFINITIONAL \
                    and states_answer(text):
                # an equation in a symbol nothing constrains that restates the claimed answer (the tangent
                # `y - 1 = 2*(x - 1)`): read by the answer's certificate, decided in `verifier.argument_status` (P2)
                entry["states_answer"] = True
            if named and status == "verified" and set(_IDENT.findall(st.claim)) & declared:
                tied |= named
            if entry.get("reason") == "redefinition_of_a_solver_symbol":
                n_skip += 1                       # neither a refutation nor a premise
                continue
            # a claim with a unit mark read both ways (`_both_unit_readings`) and not verified under both is no premise
            # under either reading: 'A = 40°' (unknown) joined the pool read as A = 2*pi/9 next to the given A = 40,
            # the pool had no point, and every later step, the wrong 'C = 2*B' too, was left unknown: CORRECT
            # (second audit of the branch, SA2-YO-1)
            unit_open = status != "verified" and bool(ctx.open_unit_marks(text))
            if chosen:
                # neither refuted nor a premise of the pool; it stands for its symbol until the next choice
                entry["chosen"] = True
                n_skip += status == "skipped"
                n_ver += status == "verified"
                n_unk += status == "unknown"
                if isinstance(claim, Eq) and not unit_open:
                    choices[point] = claim
                continue
            if status == "refuted":
                n_ref += 1
                if first_bad is None:
                    first_bad = idx
                # do not add a refuted claim to the premise pool
                continue
            if status == "verified":
                n_ver += 1
                if st.kind == "eq":
                    verified.add(st.id)
            elif status == "unknown":
                n_unk += 1
            elif status == "skipped":
                n_skip += 1
            # only `eq` claims join the premise pool: compute claims (Derivative/Integral
            # equations) are statements about operations, not constraints on the unknowns. A claim read on the
            # boundary of an inequality is no consequence of the premises: it joins no pool (the empty {p < 0, p = 0}
            # left every later wrong step unrefuted, the set {2, 3} of p <= 0 verified them; audit, SA-YO-2/SA-RK-2)
            if st.kind == "eq" and not on_boundary and not unit_open \
                    and isinstance(claim, (sp.core.relational.Relational, And, Or)):
                parsed[st.id] = claim
                parsed_cases[st.id] = my_case_ids
        unread_conflicting_bindings()
        ev_all = {"steps": per_step, "n_refuted": n_ref, "n_verified": n_ver, "n_unknown": n_unk,
                  "n_skipped": n_skip, "n_malformed": n_malformed, "n_total": len(solution.steps)}
        # a step left unread before its symbol was defined is read with the later definition, verify-only: a closed
        # claim that holds is verified, anything else stays unread (`-3*c = 6` before `c = -2`)
        unbound = set()
        for entry, raw, names, ns_ in unread:
            done = False
            if entry.get("reason") != "redefinition_of_a_solver_symbol" and names and names <= set(defs):
                sub = _with_definitions(raw, defs)
                try:
                    c_ = _parse_claim(sub, ns_) if sub is not None else None
                    done = (c_ is not None and _is_relation(c_) and not getattr(c_, "free_symbols", True)
                            and _holds(c_, {}) is True)
                except Exception:  # noqa: BLE001
                    done = False
            if done:
                entry["status"], entry["reason"] = "verified", "read_with_a_later_solver_definition"
                n_skip, n_ver = n_skip - 1, n_ver + 1
                read_claims[entry["index"]] = c_
            else:
                unbound |= names
        unbound |= fresh_seen - tied
        ev_all.update({"n_skipped": n_skip, "n_verified": n_ver})
        if defs:
            ev_all["solver_definitions"] = sorted(defs)
        if unbound:
            step_flags.add(STEP_SYMBOLS_UNBOUND)
            ev_all["unbound_symbols"] = sorted(unbound)
        ev_all["coverage"] = _coverage(per_step, read_claims, anchor_of, solution)
    if n_ref:
        # the layer's own abstention flags ride on the refutation too: a later rebuild of this layer (an arg convention
        # withdraws the refutation, `verifier._convention_steps_unknown`) keeps them, so a refuted aside or an unbound
        # symbol still blocks a CORRECT there (review A1, DECISIONS §103)
        return result(LAYER, "fail", 0.97, True, ev_all, t.ms, primary=False, first_bad_step=first_bad,
                      flags=["step_refuted"] + (["malformed_step_claim"] if n_malformed else []) + sorted(step_flags))
    if n_malformed:
        return unknown(LAYER, "malformed_step_claim", t.ms, ev_all, flags=["malformed_step_claim"] + sorted(step_flags))
    return unknown(LAYER, "no_step_refuted", t.ms, ev_all, flags=sorted(step_flags))
