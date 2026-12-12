"""certify.value_set: the set of values an `evaluate` target takes on the admissible solutions of the givens, and the
question forms that ask about that set instead of its single element (DECISIONS §113; `question_form`).

V = { target(s) : s an admissible solution of the givens } (declarations, constraints, domain of discourse, the givens'
definedness, and the target proved defined at every solution, as `certify.wordproblem` and `certify.algebra` read them).

* aggregate (product, sum, count, max, min of V): CORRECT only when V is PROVED complete and every element exact and
  proved distinct from the others; three routes, the first that proves gives V: the algebra route's complete solution
  list (`algebra._admissible_solutions`), an exact z3 enumeration of the target's values closed by an unsatisfiable
  blocking query (integer and rational values only), the target-value certificate (V = {v}, `target_value`).
  "roots" (the aggregate of the solutions of an equation) counts each solution once: a solution that is a repeated root
  of a polynomial given in it leaves the convention open (Vieta counts it twice), UNKNOWN.
* property of each option:
    attainable(c)   c ∈ V            a witness: z3 sat(givens ∧ target = c), or c in a complete V
    unattainable(c) c ∉ V            z3 unsat(givens ∧ target = c) with an instance of the givens, or a complete V
    may_hold(P)     P somewhere      z3 sat(givens ∧ P)              (a value option c: P is target = c)
    must_hold(P)    P everywhere     z3 unsat(givens ∧ ¬P) with an instance (a value option: V = {c})
  The claim's option is CORRECT only when it is PROVED to have the property and every other option PROVED not to: the
  pattern a single-answer question implies is a condition that BLOCKS a positive verdict (two options with the property,
  or none when all are decided: the IR or the question is not the one read, every option UNKNOWN). It is never the
  evidence: an option that is the only one left after the others are refuted, but not itself proved, stays UNKNOWN
  (the elimination is recorded in the evidence, `elimination`, and nowhere else). An option PROVED not to have the
  property is INCORRECT unless the pattern is contradicted.
"""
from __future__ import annotations

from typing import Any

import sympy as sp
from sympy import Eq

from ..sandbox import run as sb_run
from .base import Ctx, Timer, result, unknown, parse_or_unknown, closed_binding
from .domain import definedness_conditions

LAYER = "certify.value_set"
FORM_KEY = "question_form"
# the IR carries a form the verifier does not represent (`question_form`): what is certified would be another question
QUESTION_FORM_UNREAD = "question_form_unread"
# an aggregate of roots where one is a repeated root: counted once or with its multiplicity is the question's convention
REPEATED_ROOT = "repeated_root_multiplicity"

_MAX_VALUES = 60


class _Abstain(Exception):
    def __init__(self, reason: str, flags: list[str] | None = None):
        super().__init__(reason)
        self.reason = reason
        self.flags = list(flags or [])


# ------------------------------------------------------------------------------------------------ sandbox workers
def enumerate_exact_worker(constraints, syms_info, target, timeout_ms=4000, max_values=_MAX_VALUES):
    """(status, values): the distinct values of `target` over the constraints, by blocking clauses. status "complete"
    when the last query is unsatisfiable (no further value: the list is the value set), "inexact" when a value is not
    an integer or a rational (an algebraic model value is not read here), "unknown", "truncated" or "unsupported"."""
    import z3
    from ._z3bridge import Unsupported, _model_value, build
    try:
        tr, zs = build(constraints, syms_info, [])
        zt = tr.tr(sp.sympify(target))
        zs = list(zs) + list(tr.side)
    except Unsupported as e:
        return "unsupported", str(e)
    s = z3.Solver()
    s.set("timeout", int(timeout_ms))
    for c in zs:
        s.add(c)
    vals = []
    for _ in range(max_values):
        r = s.check()
        if r == z3.unknown:
            return "unknown", vals
        if r == z3.unsat:
            return "complete", vals
        m = s.model()
        v = m.eval(zt, model_completion=True)
        if not (z3.is_int_value(v) or z3.is_rational_value(v)):
            return "inexact", vals
        vals.append(_model_value(m, zt))
        s.add(zt != v)
    return "truncated", vals


# ------------------------------------------------------------------------------------------------ the value set
class _ValueSet:
    def __init__(self, ctx: Ctx, target, ev: dict):
        self.ctx = ctx
        self.gctx = ctx.givens_ctx()
        self.target = target
        self.ev = ev
        self._z3 = None
        self._complete = None
        self._instance = None
        self.solutions = None

    # -- z3: the constraints the wordproblem certificate reads (`certify.wordproblem.verify`, evaluate branch)
    def z3_setup(self):
        if self._z3 is not None:
            return self._z3
        from .domain import is_convention
        from .target_value import _norm_condition
        from .wordproblem import _DomainUntranslatable, _check, _constraints, _enumerate_integer_functions
        try:
            syms_info = self.ctx.syms_info()
            try:
                cons = _constraints(self.gctx)
            except _DomainUntranslatable as e:
                raise _Abstain(f"domain_of_discourse_not_translatable: {e}")
            tconds = self.gctx.target_conditions()
            if tconds is None:
                raise _Abstain("target_definedness_unread", ["target_undefined_somewhere"])
            tconds = [_norm_condition(c) for c in tconds if not is_convention(c)]
            for v in self.ctx.syms():
                for c in definedness_conditions(self.target, v):
                    if c not in tconds and not is_convention(c):
                        tconds.append(c)
            held = set(cons) | {_norm_condition(c) for c in cons}
            for c in tconds:
                if c is sp.true or c in held:
                    continue
                st, m = _check(cons, syms_info, [sp.Not(c)], 4000)
                if st == "unsupported":
                    raise _Abstain(f"z3_unsupported: {m}", ["z3_unsupported"])
                if st != "unsat":
                    self.ev["target_condition"] = {"condition": str(c), "status": st}
                    raise _Abstain("target_undefined_somewhere" if st == "sat" else "target_definedness_undecided",
                                   ["target_undefined_somewhere"])
                cons.append(c)
            target = self.target
            enum, enum_ev = _enumerate_integer_functions(self.gctx, cons + [target])
            if enum is not None and enum_ev:
                cons, target = enum[:-1], enum[-1]
            self._z3 = (cons, target, syms_info, None)
        except _Abstain as a:
            self._z3 = (None, None, None, a)
        return self._z3

    def z3(self, extra: list) -> str:
        """'sat' | 'unsat' | 'unknown' | 'unsupported' | 'error' | 'unread' of the constraints with `extra`."""
        from .wordproblem import _check
        cons, _, syms_info, ab = self.z3_setup()
        if ab is not None:
            return "unread"
        st, _m = _check(cons, syms_info, extra, 4000)
        return st if st in ("sat", "unsat", "unknown", "unsupported") else "error"

    def z3_target(self):
        cons, target, _, ab = self.z3_setup()
        return target if ab is None else None

    def has_instance(self) -> bool | None:
        """Do the givens have an admissible solution? (An unsatisfiable query refutes nothing without one.)"""
        if self._instance is None:
            st = self.z3([])
            if st == "sat":
                self._instance = True
            elif st == "unsat":
                self._instance = False
            else:
                comp = self.complete()
                self._instance = None if comp is None else bool(comp[1])
        return self._instance

    # -- the complete value set
    def complete(self) -> tuple[str, list] | None:
        """(how, the distinct exact values of the target over the admissible solutions) when PROVED complete."""
        if self._complete is not None:
            return self._complete or None
        got = self._by_algebra() or self._by_enumeration() or self._by_target_value()
        self._complete = got if got is not None else False
        return got

    def _by_algebra(self):
        from .algebra import _admissible_solutions, _target_undefined_at
        from ..equiv.sets import scalar_equal
        sub: dict[str, Any] = {}
        good, err = _admissible_solutions(self.gctx, sub)
        if err is not None:
            self.ev.setdefault("routes", {})["algebra"] = str(err.evidence.get("reason", ""))[:160]
            return None
        values: list = []
        for s_ in good:
            v = sp.simplify(self.target.subs(s_))
            if v.free_symbols or v.is_real is False:
                self.ev.setdefault("routes", {})["algebra"] = "target_not_determined_by_the_solutions"
                return None
            if _target_undefined_at(self.gctx, [s_], sub) is not None:
                self.ev.setdefault("routes", {})["algebra"] = "target_undefined_at_a_solution"
                return None
            same = [scalar_equal(v, u) for u in values]
            if any(x is None for x in same):
                self.ev.setdefault("routes", {})["algebra"] = "values_not_proved_distinct"
                return None
            if not any(same):
                values.append(v)
        self.solutions = good
        return "algebra_complete_solutions", values

    def _by_enumeration(self):
        cons, target, syms_info, ab = self.z3_setup()
        if ab is not None:
            self.ev.setdefault("routes", {})["z3_enumeration"] = ab.reason[:160]
            return None
        r = sb_run(f"{__name__}:enumerate_exact_worker", list(cons), dict(syms_info), target, 4000, _MAX_VALUES,
                   timeout=30)
        if not r.ok:
            self.ev.setdefault("routes", {})["z3_enumeration"] = f"error: {str(r.error)[:120]}"
            return None
        st, vals = r.value
        self.ev.setdefault("routes", {})["z3_enumeration"] = st
        if st != "complete":
            return None
        return "z3_enumeration_closed_by_unsat", list(vals)

    def _by_target_value(self):
        from .target_value import certify_target
        tv: dict[str, Any] = {}
        try:
            v, why = certify_target(self.gctx, self.target, tv)
        except Exception as e:  # noqa: BLE001 - its own error decides nothing
            v, why = None, f"{type(e).__name__}"
        if v is None:
            self.ev.setdefault("routes", {})["target_value"] = str(why)[:160]
            return None
        return "target_value_single", [v]


# ------------------------------------------------------------------------------------------------ helpers
def _equal(a, b) -> bool | None:
    from ..equiv import answers_equivalent
    try:
        ok, _ = answers_equivalent(a, b, shape="scalar")
    except Exception:  # noqa: BLE001
        return None
    return ok


def _greater(a, b) -> bool | None:
    from .target_value import _closed_truth
    try:
        return _closed_truth(sp.Gt(a, b, evaluate=False))
    except Exception:  # noqa: BLE001
        return None


def _aggregate_of(op: str, values: list):
    """The exact aggregate, or None when an order is not decided."""
    if op == "count":
        return sp.Integer(len(values))
    if op == "sum":
        return sp.simplify(sp.Add(*values))
    if op == "product":
        return sp.simplify(sp.Mul(*values))
    best = values[0]
    for v in values[1:]:
        g = _greater(v, best) if op == "max" else _greater(best, v)
        if g is None:
            return None
        if g:
            best = v
    return best


def _repeated_root(ctx: Ctx, u: sp.Symbol, values: list) -> str | None:
    """A given equation that is a polynomial in `u` alone (a value another given fixes put in) with one of `values`
    as a repeated root: the equation's text, else None."""
    pins = {}
    for g in ctx.givens():
        b = closed_binding(g)
        if b is not None and b[0] != u:
            pins[b[0]] = b[1]
    for g in ctx.givens():
        if not isinstance(g, Eq):
            continue
        e = sp.together((g.lhs - g.rhs).xreplace(pins))
        if e.free_symbols != {u}:
            continue
        num, _den = sp.fraction(e)
        try:
            p = sp.Poly(num, u)
        except Exception:  # noqa: BLE001 - not a polynomial: no multiplicity read
            continue
        if not p.domain.is_Exact or p.degree() < 2:
            continue
        g2 = sp.gcd(p, p.diff(u))
        if g2.degree() < 1:
            continue
        for v in values:
            z = sp.simplify(g2.as_expr().subs(u, v))
            if z == 0:
                return str(g)
            if z.is_zero is None:
                return str(g)           # not decided: the convention may matter
    return None


def _proposition(ctx: Ctx, text):
    """An option written as a relation ('a > b', 'x = 4', 'a + b >= 7'), read as one; None for anything else."""
    import re
    if not isinstance(text, str) or not re.search(r"[<>=≤≥≠]", text):
        return None
    try:
        r = ctx.rel(text)
    except Exception:  # noqa: BLE001
        return False                    # a relation the reader refuses: no reading
    if isinstance(r, (sp.core.relational.Relational, sp.And, sp.Or)):
        # a symbol the problem does not declare is free for z3: 'k > 0' would "hold somewhere" for any k
        if not r.free_symbols <= set(ctx.syms()):
            return False
        return r
    return False


# ------------------------------------------------------------------------------------------------ the forms
def _aggregate(ir, solution, ctx: Ctx, form, target, ev: dict, t):
    if form.obj:
        o, err = parse_or_unknown(LAYER, ctx.expr, form.obj)
        if err is not None:
            return unknown(LAYER, f"aggregate_object_unread: {form.obj[:60]}", 0, ev, flags=[QUESTION_FORM_UNREAD])
        try:
            same = sp.expand(o - target) == 0
        except Exception:  # noqa: BLE001
            same = False
        if not same:
            ev["aggregate_object"] = str(o)
            return unknown(LAYER, "aggregate_object_is_not_the_target", 0, ev, flags=[QUESTION_FORM_UNREAD])
    elif form.source == "question_en" and not isinstance(target, sp.Symbol):
        return unknown(LAYER, "aggregate_object_not_named_and_target_not_a_variable", 0, ev,
                       flags=[QUESTION_FORM_UNREAD])
    if form.noun == "roots" and not isinstance(target, sp.Symbol):
        return unknown(LAYER, "roots_aggregate_of_a_compound_target", 0, ev, flags=[QUESTION_FORM_UNREAD])
    claimed, err = parse_or_unknown(LAYER, ctx.claimed, solution)
    if err is not None:
        return err
    if isinstance(claimed, sp.Set) or getattr(claimed, "free_symbols", None) or not isinstance(claimed, sp.Basic):
        return unknown(LAYER, "claimed_not_scalar", 0, ev)
    vs = _ValueSet(ctx, target, ev)
    comp = vs.complete()
    if comp is None:
        return unknown(LAYER, "value_set_not_proved_complete", 0, ev, flags=["completeness_uncertified"])
    how, values = comp
    ev["value_set"] = [str(v) for v in values]
    ev["method"] = how
    if not values:
        return unknown(LAYER, "aggregate_of_an_empty_value_set", 0, ev, flags=["ir_inconsistent"])
    if form.noun == "roots" and form.op in ("sum", "product", "count") and isinstance(target, sp.Symbol):
        # "the values m can take" are distinct values; "the roots" of an equation may count a repeated root twice
        rep = _repeated_root(ctx.givens_ctx(), target, values)
        if rep is not None:
            ev["repeated_root_in"] = rep
            return unknown(LAYER, "repeated_root_counted_once_or_twice", 0, ev, flags=[REPEATED_ROOT])
    agg = _aggregate_of(form.op, values)
    if agg is None:
        return unknown(LAYER, "aggregate_order_undecided", 0, ev)
    ev["aggregate"] = str(agg)
    ok = _equal(claimed, agg)
    ev["claimed"] = str(claimed)
    if ok is True:
        return result(LAYER, "pass", 0.99, True, ev, t.ms, primary=True)
    if ok is False:
        return result(LAYER, "fail", 0.99, True, ev, t.ms, primary=True)
    return unknown(LAYER, "claim_against_aggregate_undecided", 0, ev)


def _option_status(vs: _ValueSet, prop: str, opt) -> tuple[bool | None, str]:
    """(does the option have the property, how). `opt` is ("value", c) or ("relation", P)."""
    kind, x = opt
    if kind == "value":
        zt = vs.z3_target()
        rel_eq = Eq(zt, x, evaluate=False) if zt is not None else None
        rel_ne = sp.Ne(zt, x, evaluate=False) if zt is not None else None
    else:
        rel_eq, rel_ne = x, sp.Not(x)
        defs = []
        for v in vs.ctx.syms():
            defs += [c for c in definedness_conditions(x, v) if c not in defs]
        if defs:
            rel_eq = sp.And(*defs, x)
            rel_ne = sp.Not(rel_eq)
    may = must = None
    how = ""
    if rel_eq is not None:
        a = vs.z3([rel_eq])
        if a == "sat":
            may = True
        elif a == "unsat" and vs.has_instance() is True:
            may, must = False, False
        b = vs.z3([rel_ne])
        if b == "unsat" and vs.has_instance() is True:
            must = True
            may = True if may is None else may
        elif b == "sat":
            must = False
        how = f"z3 eq:{a} ne:{b}"
    if (may is None or must is None) and kind == "relation" and vs.complete() is not None \
            and getattr(vs, "solutions", None) is not None:
        # the algebra route's complete solution list: the relation decided exactly at each solution
        from .target_value import _at, _closed_truth
        truths = []
        for s_ in vs.solutions:
            try:
                truths.append(_closed_truth(_at(rel_eq, s_)))
            except Exception:  # noqa: BLE001
                truths.append(None)
        if vs.solutions and all(h is not None for h in truths):
            may = any(truths) if may is None else may
            must = all(truths) if must is None else must
        how += "; solutions"
    if (may is None or must is None) and kind == "value":
        comp = vs.complete()
        if comp is not None:
            values = comp[1]
            eqs = [_equal(x, v) for v in values]
            if any(e is True for e in eqs):
                may = True if may is None else may
            elif values and all(e is False for e in eqs):
                may = False if may is None else may
            if values and must is None:
                if len(values) == 1 and eqs[0] is True:
                    must = True
                elif any(e is False for e in eqs):
                    must = False
            how += f"; value_set {comp[0]}"
    if prop == "attainable" or prop == "may_hold":
        return may, how
    if prop == "unattainable":
        return (None if may is None else not may), how
    return must, how


def _property(ir, solution, ctx: Ctx, form, target, ev: dict, t):
    if not ir.options:
        return unknown(LAYER, "property_question_without_options", 0, ev, flags=[QUESTION_FORM_UNREAD])
    letter = solution.claimed_answer.option
    if not letter or letter not in ir.options:
        return unknown(LAYER, "property_claim_needs_the_option_letter", 0, ev)
    opts: dict[str, tuple] = {}
    for L, text in ir.options.items():
        p = _proposition(ctx, text)
        if p is False:
            return unknown(LAYER, f"option_unread: {L}", 0, ev, flags=["option_unreadable"])
        if p is not None:
            opts[L] = ("relation", p)
            continue
        try:
            c = ctx.option_as_claim(L)
        except Exception:  # noqa: BLE001
            c = None
        if not isinstance(c, sp.Expr) or c.free_symbols or isinstance(c, sp.Set):
            return unknown(LAYER, f"option_unread: {L}", 0, ev, flags=["option_unreadable"])
        opts[L] = ("value", c)
    kinds = {k for k, _ in opts.values()}
    if len(kinds) > 1:
        return unknown(LAYER, "options_mix_values_and_relations", 0, ev, flags=["option_unreadable"])
    if form.op in ("attainable", "unattainable") and kinds != {"value"}:
        return unknown(LAYER, "attainability_of_a_relation", 0, ev, flags=[QUESTION_FORM_UNREAD])
    if isinstance(target, (tuple, list, sp.Tuple)) and kinds == {"value"}:
        return unknown(LAYER, "tuple_target_with_a_question_form", 0, ev, flags=[QUESTION_FORM_UNREAD])
    vs = _ValueSet(ctx, target, ev)
    status: dict[str, bool | None] = {}
    hows: dict[str, str] = {}
    for L, o in opts.items():
        status[L], hows[L] = _option_status(vs, form.op, o)
    ev["option_status"] = {L: status[L] for L in opts}
    ev["option_how"] = hows
    ev["instance"] = vs.has_instance()
    has = [L for L, s in status.items() if s is True]
    lacks = [L for L, s in status.items() if s is False]
    undecided = [L for L, s in status.items() if s is None]
    if len(has) >= 2:
        # two options with the property: the IR (or the question) is not the single-answer one read; no verdict
        return unknown(LAYER, "several_options_have_the_property", 0, ev, flags=["ir_incomplete"])
    if not has and not undecided:
        return unknown(LAYER, "no_option_has_the_property", 0, ev, flags=["ir_inconsistent"])
    s = status[letter]
    if s is True:
        if len(lacks) == len(opts) - 1:
            return result(LAYER, "pass", 0.99, True, ev, t.ms, primary=True)
        return unknown(LAYER, "other_options_undecided", 0, ev)
    if s is False:
        return result(LAYER, "fail", 0.99, True, ev, t.ms, primary=True)
    if not has and len(undecided) == 1:
        # the only option not refuted, but not proved: elimination is no proof (the IR may be wrong), a note only
        ev["elimination"] = "every_other_option_refuted"
    return unknown(LAYER, "option_property_undecided", 0, ev)


def verify(ir, solution, ctx: Ctx):
    form = ctx.cache.get(FORM_KEY)
    if form is None or form.kind not in ("aggregate", "property") or ir.task.kind != "evaluate":
        return unknown(LAYER, "not_applicable")
    with Timer() as t:
        ev: dict[str, Any] = {"form": form.to_dict()}
        p = ir.task.params or {}
        expr_src = p.get("expr") or ir.unknown_of_interest
        if not isinstance(expr_src, str) or not expr_src.strip():
            out = unknown(LAYER, "no_target_expression", 0, ev)
        else:
            target, err = parse_or_unknown(LAYER, ctx.expr, expr_src)
            if err is not None:
                out = err
            elif isinstance(target, (tuple, list, sp.Tuple)) and form.kind == "aggregate":
                out = unknown(LAYER, "tuple_target_with_a_question_form", 0, ev, flags=[QUESTION_FORM_UNREAD])
            elif form.kind == "aggregate":
                out = _aggregate(ir, solution, ctx, form, target, ev, t)
            else:
                out = _property(ir, solution, ctx, form, target, ev, t)
    out.latency_ms = round(t.ms, 2)
    return out
