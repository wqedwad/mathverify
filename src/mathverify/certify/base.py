"""Shared helpers for certificate modules."""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any

import sympy as sp
from sympy import S

from ..ir import LeakageError, ProblemIR
from ..normalize.parse import (build_namespace, parse_relation, parse_expr_str, parse_domain,
                               parse_answer, ParseError, ClaimNotAValue, check_claim_is_value,
                               claim_namespace, given_bindings, not_collapsed, same_value,
                               substitute_free, task_variables, unit_marks, parse_as_written, single_marked_number)
from ..sandbox.exactsets import at_risk, exact_intersection, exact_solveset
from ..solution import Solution
from ..types import LayerResult


@dataclass
class Ctx:
    """Per-verification context: parsed namespace, symbols, domains, seed, evidence sink."""
    ir: ProblemIR
    ns: dict[str, Any]
    seed: int = 0
    timeout: float = 8.0
    cache: dict[str, Any] = field(default_factory=dict)
    # the answer certificates' context of an `evaluate` with givens (`givens_ctx`, DECISIONS §111)
    target_as_requirement: bool = False

    # ---- symbols / domains ------------------------------------------------
    def sym(self, name: str) -> sp.Symbol:
        v = self.ns.get(name)
        if not isinstance(v, sp.Symbol):
            v = sp.Symbol(name, real=True)
            self.ns[name] = v
        return v

    def syms(self) -> list[sp.Symbol]:
        return [self.sym(v.name) for v in self.ir.vars]

    def syms_info(self) -> dict[str, str]:
        out = {}
        for v in self.ir.vars:
            out[v.name] = "int" if v.domain in ("integer", "positive_integer", "nonneg_integer", "natural") else "real"
        return out

    def domain_for(self, var: sp.Symbol) -> sp.Set:
        """Domain of discourse for `var`: IR field ∩ var-domain ∩ var constraints."""
        key = f"dom:{var.name}"
        if key in self.cache:
            return self.cache[key]
        # conditions on var that name a symbol no given fixes: dropped here, listed for the
        # certificates (unapplied_conditions)
        unapplied: list = []
        # declared constraints that could not be applied (see `constraints_not_applied`)
        failed: list = []
        # relations with a trigonometric function: solved last, on the domain the others leave
        # (sandbox.exactsets: SymPy reads them on one period only)
        deferred: list = []
        dom = self._periodic_parts(self.discourse(var), var, deferred)
        if dom.free_symbols - {var}:
            unapplied.append(str(self.ir.domain_of_discourse))
        vd = next((v for v in self.ir.vars if v.name == var.name), None)
        if vd is not None:
            if vd.domain in ("integer",):
                dom = sp.Intersection(dom, S.Integers)
            elif vd.domain in ("positive_integer", "natural"):
                dom = sp.Intersection(dom, S.Naturals)
            elif vd.domain == "nonneg_integer":
                dom = sp.Intersection(dom, S.Naturals0)
            elif vd.domain == "positive_real":
                dom = sp.Intersection(dom, sp.Interval.open(0, sp.oo))
            elif vd.domain == "nonneg_real":
                dom = sp.Intersection(dom, sp.Interval(0, sp.oo))
            for c in vd.constraints:
                try:
                    rel = parse_relation(c, self.ns)
                except Exception:  # noqa: BLE001 - the verifier abstains on it (unreadable_constraints)
                    continue
                # a chain (0 < x < 3) is an And, which solveset does not read: each relation alone
                for r in (rel.args if isinstance(rel, sp.And) else (rel,)):
                    try:
                        r = self._with_bound_values(r, var)
                        if r is sp.false:
                            # the values the givens fix contradict it (x < a with a = 0 and x positive): no
                            # point is left. It was dropped, and {2} was certified for x² = 4 (fourth audit G8);
                            # Ctx.binding_issues abstains on the problem before any certificate reads this
                            dom = S.EmptySet
                            continue
                        if r is sp.true:
                            continue
                        if not r.free_symbols:
                            # closed: decided exactly, never dropped
                            from .domain import relation_holds_at
                            h = relation_holds_at(r, var, 0)
                            if h is False:
                                dom = S.EmptySet
                            elif h is None:
                                unapplied.append(c)
                            continue
                        if r.free_symbols == {var} and at_risk(r, var):
                            deferred.append(r)
                        elif r.free_symbols == {var}:
                            dom = exact_intersection(dom, sp.solveset(r, var, S.Reals))
                        elif var in r.free_symbols:
                            unapplied.append(c)
                    except Exception:  # noqa: BLE001 - never dropped: the verifier abstains on it
                        # an intersection whose endpoints are not ordered (3 and log(8)/log(2) + exp(-exp(10))) raised
                        # here and the constraint x >= 3 was dropped: {-2, 2} was certified for x**2 = 4 and 0 for
                        # max(-x**2) (round 9 of part d4b, YO-1). See `constraints_not_applied`
                        unapplied.append(c)
                        failed.append(c)
        # A given inequality on this variable alone restricts it like a declared constraint when
        # the task carries its own relation in params: "x² < 4" with the given "x > 0" is (0, 2),
        # but only the parameter was solved and (−2, 2) was certified (audit of 25 Sep 2026). When
        # the relation itself is a given, the algebra certificates solve the givens as a system.
        # Odd roots are real roots (equiv.numeric.real_odd_roots), as everywhere else.
        rs, _ = self.side_conditions(var)
        side: list = []
        for sol in rs:
            if isinstance(sol, sp.ConditionSet) and sol.sym == var and at_risk(sol.condition, var):
                deferred.append(sol.condition)
                side.append(sol.condition)
            else:
                dom = exact_intersection(dom, sol)
        unapplied += self.cache.get(f"side_unbound:{var.name}", [])
        # the problem's own expressions must be defined, as written (see written_conditions)
        conds, nowhere = self.written_conditions()
        if var in nowhere:
            dom = S.EmptySet
        from .domain import is_convention, is_range_span
        spans: list = []
        for c in conds:
            c = self._with_bound_values(c, var)
            if c is sp.false:
                dom = S.EmptySet
                continue
            fs = getattr(c, "free_symbols", None)
            if is_convention(c) and fs <= {var}:
                spans.append(c)                        # see _forward_ranges
                continue
            if fs != {var}:
                if fs and var in fs:
                    unapplied.append(c)                # the condition itself: see unapplied_conditions
                continue                               # several variables: var_constraints only
            if isinstance(c, sp.Contains):
                # a gcd/lcm argument must be rational (certify.domain); solveset cannot read the
                # condition and it was dropped: (x - 1/2)(x - sqrt(2)) = gcd(x, 2) - gcd(2, x) had
                # its root sqrt(2) certified (30 Sep 2026)
                dom = sp.Intersection(dom, c.args[1]) if c.args[0] == var else sp.ConditionSet(var, c, dom)
                continue
            if at_risk(c, var):
                deferred.append(c)
                continue
            try:
                sol = sp.solveset(c, var, S.Reals)
            except Exception:  # noqa: BLE001
                sol = None
            if sol is None or isinstance(sol, sp.ConditionSet) or sol.has(sp.ConditionSet):
                # never dropped: solved exactly below, or left a ConditionSet the certificates abstain on
                # (`unsolved_conditions`); 2**x + x - 2 <= 1 of an acos was dropped and the domain read as
                # all of x >= 0 (round 8 of part d4b, YO-1)
                deferred.append(c)
                continue
            dom = exact_intersection(dom, sol)           # one writing per endpoint (round 8)
        # the trigonometric conditions before the convention regions: a convention point is one of the
        # domain, and sin(x) > 0 cuts the negative bases of x**(1/3) too
        dom, unsolved = self._periodic_conditions(dom, deferred, var)
        self.cache[f"unsolved:{var.name}"] = unsolved
        from .domain import is_integer_bound, is_undefined_convention, is_value_convention
        # the points where a value of the problem is ANOTHER value under the other reading (an odd root:
        # the principal value; Mod: Euclidean): see value_convention_region
        _, vback = self._forward_ranges(dom, [c for c in spans if is_value_convention(c)
                                              and not is_range_span(c) and not is_integer_bound(c)], var)
        self.cache[f"valueconv:{var.name}"] = vback
        # the points where a Sum/Product bound is not an integer: see integer_bound_region
        _, iback = self._forward_ranges(dom, [c for c in spans if is_integer_bound(c)], var)
        self.cache[f"intbound:{var.name}"] = iback
        # the points where the other reading of a value is "undefined" (0**0): see undefined_convention_region
        _, uback = self._forward_ranges(dom, [c for c in spans if is_undefined_convention(c)], var)
        self.cache[f"undefconv:{var.name}"] = uback
        dom, back = self._forward_ranges(dom, spans, var)
        if back is not S.EmptySet:
            unapplied += [c for c in spans if c not in unapplied]
        self.cache[f"unsolved_side:{var.name}"] = [r for r in unsolved if r in side]
        self.cache[f"reversed:{var.name}"] = back
        self.cache[f"unapplied:{var.name}"] = unapplied
        self.cache[f"failed:{var.name}"] = failed
        self.cache[key] = dom
        return dom

    @staticmethod
    def _periodic_parts(dom: sp.Set, var: sp.Symbol, deferred: list) -> sp.Set:
        """`dom` without its unsolved trigonometric conditions (a domain of discourse `sin(x) > 0`
        reads as ConditionSet(x, sin(x) > 0, Reals), normalize.parse.parse_domain), which go to
        `deferred`: they are solved with the others, on what the rest leaves."""
        if isinstance(dom, sp.ConditionSet) and dom.sym == var and at_risk(dom.condition, var):
            deferred.append(dom.condition)
            return Ctx._periodic_parts(dom.base_set, var, deferred)
        if isinstance(dom, sp.Intersection):
            return sp.Intersection(*[Ctx._periodic_parts(a, var, deferred) for a in dom.args])
        return dom

    @staticmethod
    def _periodic_conditions(dom: sp.Set, rels: list, var: sp.Symbol) -> tuple[sp.Set, list]:
        """`dom` cut by relations with a trigonometric function, each solved on the domain the others
        leave (`sandbox.exactsets.exact_solveset`): on a bounded domain the set is rebuilt and checked;
        `cos(x) != 0` on ℝ is ℝ minus the progressions pi/2 + n*pi. SymPy solved them on ℝ and returned
        ONE period: (0, pi) was the domain of log(sin x), so {} was certified for x**2 = 49 with
        sin(x) > 0 and the domain of tan(x) was [0, 2*pi) minus two points (fourth audit G2, 1 Oct 2026).
        One that stays unsolved (sin(x) > 0 on ℝ) cuts `dom` as a ConditionSet: membership of a point
        is still decided, the set is not known in closed form; it is listed (`unsolved_conditions`)."""
        unsolved: list = []
        for r in rels:
            try:
                s_ = exact_solveset(r, var, dom)
            except Exception:  # noqa: BLE001 - unsolved, as below
                s_ = sp.ConditionSet(var, r, dom)
            if isinstance(s_, sp.ConditionSet) or s_.has(sp.ConditionSet):
                unsolved.append(r)
                dom = sp.Intersection(dom, sp.ConditionSet(var, r, S.Reals))
            else:
                dom = s_
        return dom, unsolved

    def cut_by(self, var: sp.Symbol, dom: sp.Set, rels) -> sp.Set | None:
        """`dom` cut by the relations on `var` alone, or None when one cannot be solved. A relation with
        a trigonometric function is solved last, on the domain the others leave (sandbox.exactsets: on
        ℝ SymPy gave ONE period, (0, pi) for sin(x) > 0, and {} was certified for x**2 = 49 with that
        given, fourth audit G2); one that stays unsolved there cuts `dom` as a ConditionSet, which
        decides the membership of each point exactly and nothing more."""
        from ..sandbox import run as sb_run
        late = [g for g in rels if at_risk(g, var)]
        for g in [g for g in rels if not at_risk(g, var)] + late:
            risky = at_risk(g, var)
            rr = sb_run("mathverify.sandbox.ops:solveset_in", g, var, dom if risky else S.Reals,
                        timeout=self.timeout)
            if not rr.ok:
                return None
            if isinstance(rr.value, sp.ConditionSet) or rr.value.has(sp.ConditionSet):
                if not risky:
                    return None
                dom = sp.Intersection(dom, sp.ConditionSet(var, g, S.Reals))
            else:
                dom = rr.value if risky else exact_intersection(dom, rr.value)
        return dom

    @staticmethod
    def condition_set(cond, var: sp.Symbol) -> sp.Set | None:
        """The reals where a condition on `var` alone holds (`normalize.parse.read_condition`): an And is
        the intersection of its parts, an Or their union, a membership of `var` its set, a relation its
        exact solution set (odd roots real). A closed part is decided exactly. None when a part cannot be
        solved exactly, is undecided, or has a trigonometric function (SymPy reads it on one period)."""
        from ..equiv.numeric import real_odd_roots
        from .domain import relation_holds_at
        if cond is sp.true:
            return S.Reals
        if cond is sp.false:
            return S.EmptySet
        if isinstance(cond, (sp.And, sp.Or)):
            parts = [Ctx.condition_set(a, var) for a in cond.args]
            if any(p is None for p in parts):
                return None
            return sp.Intersection(*parts) if isinstance(cond, sp.And) else sp.Union(*parts)
        if not getattr(cond, "free_symbols", None):
            try:
                h = relation_holds_at(cond, sp.Dummy("_closed"), 0)
            except Exception:  # noqa: BLE001
                return None
            return None if h is None else (S.Reals if h else S.EmptySet)
        if cond.free_symbols != {var}:
            return None
        if isinstance(cond, sp.Contains):
            st = cond.args[1]
            return sp.Intersection(st, S.Reals) if cond.args[0] == var and not st.free_symbols else None
        if not isinstance(cond, sp.core.relational.Relational):
            return None
        r = real_odd_roots(cond)
        if at_risk(r, var):
            return None
        try:
            sol = sp.solveset(r, var, S.Reals)
        except Exception:  # noqa: BLE001
            return None
        if isinstance(sol, sp.ConditionSet) or sol.has(sp.ConditionSet):
            return None
        return sol

    def unsolved_side_conditions(self, var: sp.Symbol) -> list:
        """The side conditions (`side_conditions`) among `unsolved_conditions`: a given like sin(x) > 0
        next to the task's own relation that no bounded domain lets `domain_for` solve. The verifier
        abstains on it as on any side condition it cannot solve (`given_not_applied`)."""
        self.domain_for(var)
        return list(self.cache.get(f"unsolved_side:{var.name}", []))

    def unsolved_conditions(self, var: sp.Symbol) -> list:
        """The relations on `var` (a trigonometric one, or a written condition no exact class solves, round 8)
        that cut its domain unsolved (as a
        ConditionSet, see `_periodic_conditions`). A certificate that reads the domain as a solved set
        (compares it, enumerates it, takes its ends) abstains while this is not empty
        (`condition_unsolved`); one that only decides the membership of points reads it as it is."""
        self.domain_for(var)
        return list(self.cache.get(f"unsolved:{var.name}", []))

    @staticmethod
    def _forward_ranges(dom: sp.Set, spans: list, var: sp.Symbol) -> tuple[sp.Set, sp.Set]:
        """(the points of `dom` where every convention condition of the problem holds (a Sum/Product
        range runs forward or is empty, an odd root's base is not negative, ...: `certify.domain.
        Convention`), the points where one does not): see `convention_region`. A condition solveset
        cannot split keeps `dom` as it was (the condition was not applied before either) and makes
        every point undecided."""
        from .domain import convention_split, finite_points
        if not spans:
            return dom, S.EmptySet
        fwd_all, back_all = S.Reals, S.EmptySet
        for c in spans:
            fwd, back = convention_split(c, var)
            fwd_all = sp.Intersection(fwd_all, fwd)
            back_all = sp.Union(back_all, back)
        back = sp.Intersection(dom, back_all)
        try:
            empty = back.is_empty
        except Exception:  # noqa: BLE001
            empty = None
        dom = sp.Intersection(dom, fwd_all)
        pts = finite_points(back) if empty is not True else None
        if pts is not None:
            back = pts
            # a point of a finite region where every condition holds read at the point itself (x**x at x = -2:
            # Convention real_power, whose split by the base's sign is an interval rule) belongs to the domain
            # (round 9 attack on part d4b, RK-1)
            from .domain import relation_holds_at
            held = [p for p in back.args if all(relation_holds_at(c, var, p) is True for c in spans)]
            if held:
                dom, back = sp.Union(dom, sp.FiniteSet(*held)), sp.Complement(back, sp.FiniteSet(*held))
                empty = back.is_empty
        return dom, (S.EmptySet if empty is True else back)

    def convention_region(self, var: sp.Symbol) -> sp.Set:
        """The points of `var`'s domain where the value of one of the problem's expressions is a
        convention, not the curriculum's (`reversed_region` for every `certify.domain.Convention`, part
        d4a): an odd root of a negative base (x**(1/3) at x = -8: -2 or 1 + √3 i), 0**0, C(n, r) outside
        0 <= r <= n, Mod with a divisor that is not positive, a Sum/Product range that runs backwards.
        `domain_for` leaves them out, and a candidate there is neither kept nor dropped."""
        return self.reversed_region(var)

    def value_convention_region(self, var: sp.Symbol) -> sp.Set:
        """The part of `convention_region` where the other reading gives ANOTHER value, not "undefined":
        an odd root of a negative base (real root or principal value), Mod by a divisor that is not
        positive (floored or Euclidean). There a comparison made on `domain_for` alone decides nothing:
        (x**3)**(1/3) agrees with Abs(x) on x >= 0 and Abs(x) was certified (part d4a, attack A). See
        `convention_counterexample`. A Sum range that runs backwards is left to §80's own rules."""
        self.domain_for(var)
        return self.cache.get(f"valueconv:{var.name}", S.EmptySet)

    def undefined_convention_region(self, var: sp.Symbol) -> sp.Set:
        """The part of `convention_region` where the other reading of a value is "undefined", not another value:
        0**0 (1 or undefined) and C(n, r) outside 0 <= r <= n (0 or undefined)."""
        self.domain_for(var)
        return self.cache.get(f"undefconv:{var.name}", S.EmptySet)

    def integer_bound_region(self, var: sp.Symbol) -> sp.Set:
        """The part of `convention_region` where a Sum/Product bound of the problem is not an integer
        (`certify.domain.Convention` `integer_bound`): SymPy's stepping sum, the index reading and "undefined"
        are its readings, so a comparison made on `domain_for` (the integers) certifies nothing while it is
        not empty, and no point of it refutes anything: Σ_{k=n}^{n+2} k with n real was CORRECT for
        3n + 3 + sin(πn) (review of d4f, YO-3)."""
        self.domain_for(var)
        return self.cache.get(f"intbound:{var.name}", S.EmptySet)

    def reversed_region(self, var: sp.Symbol) -> sp.Set:
        """The points of `var`'s domain (the declarations, constraints, side conditions and written
        conditions other than the ranges) where a Sum/Product range of the problem runs backwards
        (hi < lo - 1): Σ_{k=1}^{n} k at n = -2. The value there is a convention (Karr's sum, the empty
        sum), not undefined: `domain_for` leaves these points out, so an expression is compared where
        its value is no convention, but a candidate, root or solution there is neither kept nor dropped
        (DECISIONS §80). Dropped like an undefined point, it made the value 3 of Σ_{k=1}^{n} k with
        n**2 = 4 certified (1 Oct 2026). While this is not empty the ranges' conditions are listed in
        `unapplied_conditions`, so a certificate that reads its answer on the domain abstains. The same
        region holds the points of every other convention (`convention_region`, part d4a)."""
        self.domain_for(var)
        return self.cache.get(f"reversed:{var.name}", S.EmptySet)

    def unapplied_conditions(self, var: sp.Symbol, enforced=()) -> list:
        """The conditions on `var` that `domain_for` could not read on `var` alone: a declared
        constraint, the domain of discourse or a side-condition given (as written in the IR), or a
        written condition (the SymPy relation) that still names a symbol no given fixes to a value
        (`x > b` with b free). The domain dropped them silently, so a certificate answered on all of
        ℝ: {-2, 2} for x² = 4 under x > b, (-2, 2) for x² < 4 under x > b, 2 roots of x² − 4 (part vi
        of the third audit, 30 Sep 2026). A certificate whose answer is read on this domain abstains
        while the list is not empty. `enforced`: the written conditions the certificate checks itself,
        with the other symbols left symbolic (guard_roots at each root of √(x − a) = 2, so {a + 4}
        stays certified). A range's condition is never enforced that way (`reversed_region`): the
        domain the certificate checks a root against has already left the reversed points out."""
        from .domain import is_convention
        self.domain_for(var)
        return [c for c in self.cache.get(f"unapplied:{var.name}", [])
                if not (isinstance(c, sp.Basic) and c in enforced and not is_convention(c))]

    def discourse(self, var: sp.Symbol) -> sp.Set:
        """The domain of discourse for `var` (ℝ when it does not mention var), with each other symbol a
        given fixes read as its value: `x > b` with the given b = 0 is (0, oo). Read with b as a symbol
        it was the interval (b, oo), which no certificate could compare or sample."""
        if not self._dod_mentions(var):
            return S.Reals
        ns = dict(self.ns)
        ns.update({s_.name: v for s_, v in self.bindings().items() if s_ != var})
        return parse_domain(self.ir.domain_of_discourse, var, ns)

    def parameter_pins(self) -> dict:
        """`bindings` without the task's own variable (`normalize.parse.task_variables`)."""
        names = task_variables(self.ir)
        return {s_: v for s_, v in self.bindings().items() if s_.name not in names}

    _DECLARED_SETS = {"integer": S.Integers, "positive_integer": S.Naturals, "natural": S.Naturals,
                      "nonneg_integer": S.Naturals0, "positive_real": sp.Interval.open(0, sp.oo),
                      "nonneg_real": sp.Interval(0, sp.oo)}

    def binding_issues(self) -> tuple[str, list[str]] | None:
        """Why the values the givens fix (`bindings`, and a declared constraint `a = c`) cannot be used,
        or None. Each binding was used unchecked (fourth audit G7, G8, G9, TAN-01, TAN-03, TAN-04, P1):
        x² < 4 with x > a, a = 1 and a < 0 had (1, 2) certified; a = 0 with a declared positive, a > 1 or
        a − 1 = 0 next to it had {2} certified for x² = 4 under x > a; x < a with a = 0 and x positive
        was dropped from the domain; x + log(a) − log(a) = 2 had {2} certified with a = −1, and so did
        every task with log(a), √a, acos(a), a/a, tan(a), a!, C(a, 2), gcd(a, 2) or a Σ_{k=1}^{a} at a
        value where it is undefined, a convention or a reversed range; d/dx F(x) for F(x) = ∫_0^x t² dt
        with the given x = 2 was 0. The verifier abstains (UNKNOWN) with the first reason found:

          ir_inconsistent               a given or a constraint is false at the values (or closed and false
                                        with no value at all: `pi < 3`), a value is outside
                                        its symbol's declaration or domain, two givens fix one symbol to
                                        two values: the problem has no instance
          problem_undefined_as_written  an expression of the problem, read as written, is undefined at the
                                        values (the value a given writes, log(−1) or 0**0, too)
          given_binds_a_bound_variable  a given fixes a symbol inside an Integral or a Limit where an
                                        enclosing operator binds it (d/da, a Sum's index) or where it is
                                        the task's own variable (`normalize.parse.hold_parametric`)
          given_binding_undecided       one of those checks is not decided exactly (a convention value
                                        such as a reversed range or 0**0, an undecided comparison)"""
        key = "binding_issues"
        if key not in self.cache:
            try:
                self.cache[key] = self._binding_issues()
            except Exception as e:  # noqa: BLE001 - a binding no check reads is not used
                self.cache[key] = ("given_binding_undecided", [f"check failed: {type(e).__name__}"])
        return self.cache[key]

    def _constraint_bindings(self) -> tuple[dict, list]:
        """Declared constraints of the form `a = c` (c a closed real number), and the texts."""
        found: dict = {}
        texts: list = []
        for v in self.ir.vars:
            for c in v.constraints:
                try:
                    rel = parse_relation(c, self.ns)
                except Exception:  # noqa: BLE001 - unreadable_constraints abstains on it
                    continue
                if not isinstance(rel, sp.Eq):
                    continue
                for s_, val in ((rel.lhs, rel.rhs), (rel.rhs, rel.lhs)):
                    if isinstance(s_, sp.Symbol) and isinstance(val, sp.Expr) and not val.free_symbols \
                            and val.is_real is True and s_ not in found:
                        found[s_] = val
                        texts.append(c)
        return found, texts

    def _implied_values(self, known: dict) -> dict:
        """Symbols a given `s = expr` fixes once the symbols of expr have their values in `known`, repeated
        until nothing new comes (b = 2 and a = b - 3 give a = -1)."""
        out: dict = {}
        rels = []
        for g in self.ir.givens:
            try:
                rel = parse_relation(g, self.ns)
            except Exception:  # noqa: BLE001
                continue
            if isinstance(rel, sp.Eq):
                rels.append(rel)
        for _ in range(len(rels)):
            have = {**known, **out}
            grew = False
            for rel in rels:
                for s_, val in ((rel.lhs, rel.rhs), (rel.rhs, rel.lhs)):
                    if not isinstance(s_, sp.Symbol) or s_ in have or not isinstance(val, sp.Expr) \
                            or not val.free_symbols or not val.free_symbols <= set(have):
                        continue
                    v = val.xreplace(have)
                    if not v.free_symbols and v.is_real is True:
                        out[s_] = have[s_] = v
                        grew = True
            if not grew:
                break
        return out

    def _binding_issues(self) -> tuple[str, list[str]] | None:
        from ..normalize.parse import (PinnedBoundVariable, given_binding_report, hold_parametric,
                                       parse_as_written, read_condition)
        from .domain import _certified_compare, definedness_conditions, in_domain, relation_holds_at
        if (self.ir.domain_of_discourse or "").strip().lower() in ("complex", "complexes", "c", "ℂ"):
            return None                          # the conditions are the real ones (written_undefined too)
        bind, clash, _sources = given_binding_report(self.ir, self.ns)
        cbind, _ctexts = self._constraint_bindings()
        allb = dict(cbind)
        for s_, v in bind.items():
            if s_ in allb and not same_value(allb[s_], v):
                clash.setdefault(s_, [allb[s_]]).append(v)
            allb[s_] = v
        # a value the givens imply through other values (b = 2, a = b - 3): checked like the others, never a
        # pin (x + log(a) - log(a) = 2 with a = b - 3, b = 2 is undefined as written all the same)
        implied = self._implied_values(allb)
        allb.update(implied)
        found: dict[str, list[str]] = {}

        def note(reason, what):
            found.setdefault(reason, [])
            if str(what) not in found[reason]:
                found[reason].append(str(what))

        def closed_verdict(c):
            """True/False/None for a closed condition, decided exactly."""
            if c is sp.true or c is sp.false:
                return bool(c)
            try:
                return relation_holds_at(c, sp.Dummy("_closed"), 0)
            except Exception:  # noqa: BLE001
                return None

        # (1) one symbol, two values
        for s_, vals in clash.items():
            diff = [_certified_compare(vals[0], w) for w in vals[1:]]
            if all(d == 0 for d in diff):
                continue                        # proved one value written twice (DECISIONS §112): no issue
            note("ir_inconsistent" if any(d not in (0, None) for d in diff) else "given_binding_undecided",
                 f"{s_} = {', '.join(str(w) for w in vals)}")
        # (2) each value in its symbol's declaration and domain of discourse
        for s_, v in allb.items():
            vd = next((d for d in self.ir.vars if d.name == s_.name), None)
            dset = self._DECLARED_SETS.get(vd.domain) if vd is not None else None
            if dset is not None:
                d = in_domain(dset, v)
                if d is not True:
                    note("ir_inconsistent" if d is False else "given_binding_undecided",
                         f"{s_} = {v} (declared {vd.domain})")
            if self._dod_mentions(s_):
                try:
                    ds = self.discourse(s_)
                    # a domain of discourse that only names s_ as a parameter of another variable (x > b) is
                    # a condition (3) reads at the values, not a set of values for s_
                    d = True if ds.free_symbols - {s_} else in_domain(ds, v)
                except Exception:  # noqa: BLE001 - the domain itself is the certificates' question
                    d = True
                if d is not True:
                    note("ir_inconsistent" if d is False else "given_binding_undecided",
                         f"{s_} = {v} (domain of discourse {self.ir.domain_of_discourse})")
        # (3) every given and constraint at the values
        texts = list(self.ir.givens) + [c for v in self.ir.vars for c in v.constraints]
        dod = self.ir.domain_of_discourse
        for t in texts + ([dod] if isinstance(dod, str) and dod.strip() else []):
            try:
                rel = read_condition(t, self.ns)
            except Exception:  # noqa: BLE001 - side_conditions / unreadable_constraints abstain on it
                continue
            if rel is sp.false:
                note("ir_inconsistent", t)
                continue
            fs = getattr(rel, "free_symbols", set())
            if fs and not fs & set(allb):
                continue                        # a closed one is decided too: `pi < 3` is no instance
            try:
                # evaluated: SymPy's assumptions (x < 0 with x declared positive is false)
                if substitute_free(rel, allb) is sp.false:
                    note("ir_inconsistent", t)
                    continue
                with sp.evaluate(False):
                    r2 = substitute_free(rel, allb)
            except Exception:  # noqa: BLE001
                note("given_binding_undecided", t)
                continue
            if getattr(r2, "free_symbols", None):
                continue
            h = closed_verdict(r2)
            if h is not True:
                note("ir_inconsistent" if h is False else "given_binding_undecided", t)
        # (4) every expression of the problem, as written, at the values (never the task's own variable). The
        # symbols are read as plain reals here: a declaration (y positive) is the parameter's region in (6),
        # not a fact SymPy folds into its condition. A closed condition counts where the text holds a value a
        # given fixes (`a = 4 + log(-1) - log(-1)`, x + log(a) - log(a) with a = -1); any other is the
        # certificates' and `written_undefined`'s (an equation defined nowhere has no solution, 30 Sep 2026)
        tv = task_variables(self.ir)
        plain = {v.name: sp.Symbol(v.name, real=True) for v in self.ir.vars}
        pns = dict(self.ns, **plain)
        pins = {plain.get(s_.name, s_): v for s_, v in allb.items() if s_.name not in tv}
        params = self.ir.task.params or {}
        srcs = texts + [v for k, v in params.items() if isinstance(v, str) and k != "var"]
        conflicts: list = []
        open_conds: list = []
        for src in srcs:
            e = parse_as_written(src, self.ns)
            if e is not None:
                try:
                    with sp.evaluate(False):
                        hold_parametric(e, bind, tv)
                except PinnedBoundVariable:
                    conflicts.append(src)
                except Exception:  # noqa: BLE001 - the value parse reports it
                    pass
            ew = parse_as_written(src, pns)
            if ew is None:
                continue
            try:
                with sp.evaluate(False):
                    # read unevaluated: SymPy's free_symbols of a Sum evaluates its body, (k - a)/(k - a) is 1
                    # there, and a constraint a = 2 that makes the term 0/0 at k = 2 was read as no pin at all,
                    # so the primitive x of 1 + Σ_{k=1}^{3} (k - a)/(k - a) - 3 was certified (attack on d4e, YO-4)
                    pinned_here = bool(ew.free_symbols & set(pins))
                    e2 = substitute_free(ew, pins)
                conds = definedness_conditions(e2, None)
            except Exception:  # noqa: BLE001 - not read as written: the old reading
                continue
            for c in conds:
                if getattr(c, "free_symbols", None):
                    open_conds.append((c, src))
                    continue
                if not pinned_here:
                    continue
                h = closed_verdict(c)
                if h is not True:
                    note("problem_undefined_as_written" if h is False else "given_binding_undecided", src)
                    break
        # an IR function's call is read with its body as written (parse_as_written), so its conditions and its
        # Integrals/Limits are among the above; a body that leaks a pin fails at the namespace already
        # (5) a value a pin would put where an operator or the task binds the symbol, or a value for the
        # variable the task's operator binds (d/dx at x, the index of a series: fourth audit P1)
        for c in conflicts:
            note("given_binds_a_bound_variable", c)
        if self.ir.task.kind in self._OPERATOR_VAR_KINDS and {s_.name for s_ in bind} & tv:
            note("given_binds_a_bound_variable", f"task variable {sorted({s_.name for s_ in bind} & tv)}")
        # (6) a written condition on the parameters alone (no task variable), read on the region the
        # declarations, the domain of discourse, the constraints and the givens leave them
        if tv and self.ir.task.kind not in ("count_solutions",):     # there every variable is an unknown
            for c, src in open_conds:
                if {s_.name for s_ in c.free_symbols} & tv:
                    continue
                verdict = self._parameter_condition(c)
                if verdict is not True:
                    note("problem_undefined_as_written" if verdict is False else "parameter_condition_not_proved",
                         f"{c} ({src})")
        # (7) a variable no point is left for by its declaration, the domain of discourse, its constraints and
        # (the task's variable) the side conditions: no instance, with a value fixed or not (review of d4d, 6b)
        for v in self.ir.vars:
            reg = self._declared_region(self.sym(v.name), side=v.name in tv)
            if reg is not None and (reg is S.EmptySet or reg.is_empty is True):
                note("ir_inconsistent", f"no value of {v.name} is left")
        return self._first_issue(found)

    # the kinds whose own variable an operator binds (d/dx, lim x->, an integral's dx, a series' index): a given
    # that fixes it is no side condition (fourth audit P1)
    _OPERATOR_VAR_KINDS = {"limit", "antiderivative", "definite_integral", "derivative", "tangent_line",
                           "extremum", "series_sum", "recurrence_term", "closed_form"}

    def _declared_region(self, p: sp.Symbol, side: bool = False, givens: bool = False):
        """The reals the declaration, the domain of discourse (a set of numbers), the constraints and, with
        `side`, the side conditions (`side_conditions`), with `givens`, every given on `p` alone leave `p`, each
        other value a given fixes read as its value; None when one of them cannot be solved exactly."""
        from ..normalize.parse import read_condition
        vd = next((d for d in self.ir.vars if d.name == p.name), None)
        reg = self._DECLARED_SETS.get(vd.domain, S.Reals) if vd is not None else S.Reals
        if self._dod_mentions(p):
            try:
                ds = self.discourse(p)
            except Exception:  # noqa: BLE001
                return None
            if ds.free_symbols - {p}:
                return None
            reg = sp.Intersection(reg, ds)
        cons = list(vd.constraints) if vd is not None else []
        texts = cons + (list(self.ir.givens) if givens else [])
        bind = {s_: v for s_, v in self.bindings().items() if s_ != p}
        for t in texts:
            try:
                cond = read_condition(t, self.ns)
            except Exception:  # noqa: BLE001
                return None
            cond = cond.xreplace(bind) if bind else cond
            fs = getattr(cond, "free_symbols", set())
            if p not in fs:
                continue
            if fs != {p}:
                if t in cons:
                    return None
                continue                         # a given on several symbols says nothing of p alone
            cut = self.condition_set(cond, p)
            if cut is None:
                return None
            reg = sp.Intersection(reg, cut)
        if side:
            sets, unapplied = self.side_conditions(p)
            if unapplied:
                return None
            for st in sets:
                reg = sp.Intersection(reg, st)
        return reg

    def _parameter_condition(self, c) -> bool | None:
        """Does the definedness condition `c` on parameters hold at every point their region leaves (True),
        at none (False), or neither / undecided (None)? x + log(a) - log(a) = 2 had {2} certified with the
        given a < 0, where the equation is defined nowhere, and with a free, where the answer is the empty set
        for a <= 0 (review of d4d, B4 and 6a)."""
        fs = c.free_symbols
        if len(fs) != 1:
            return None
        (p,) = fs                                # a plain real symbol (see (4) of `_binding_issues`)
        if not any(v.name == p.name for v in self.ir.vars):
            return None
        from .domain import Convention
        reg = self._declared_region(self.sym(p.name), givens=True)
        if reg is not None and isinstance(c, sp.Contains) and isinstance(c.args[1], Convention):
            # a convention read with the region's facts: (-1)**n and (-1)**(2*n) with n declared an integer have
            # an integer exponent, no convention (round 3, RK-3: the derivative 2*x*(-1)**n of x**2*(-1)**n was
            # parameter_condition_not_proved; the condition's set hid Convention's superset test, 2*n none)
            facts = {}
            for name, st in (("integer", S.Integers), ("nonnegative", sp.Interval(0, sp.oo)),
                             ("positive", sp.Interval.open(0, sp.oo))):
                try:
                    if reg.is_subset(st) is True:
                        facts[name] = True
                except Exception:  # noqa: BLE001
                    continue
            if facts:
                d = sp.Dummy(p.name, real=True, **facts)
                if c.args[1]._contains(c.args[0].xreplace({p: d})) is sp.true:
                    return True
        cut = self.condition_set(c, p)
        if reg is None or cut is None:
            return None
        try:
            if reg.is_subset(cut) is True:
                return True
            if sp.Intersection(reg, cut).is_empty is True:
                return False
        except Exception:  # noqa: BLE001
            return None
        return None

    @staticmethod
    def _first_issue(found: dict) -> tuple[str, list[str]] | None:
        for reason in ("ir_inconsistent", "problem_undefined_as_written", "given_binds_a_bound_variable",
                       "given_binding_undecided", "parameter_condition_not_proved"):
            if reason in found:
                return reason, found[reason]
        return None

    def bindings(self) -> dict:
        """The symbols the givens fix to one real number (`normalize.parse.given_bindings`)."""
        if "bindings" not in self.cache:
            self.cache["bindings"] = given_bindings(self.ir, self.ns)
        return self.cache["bindings"]

    def pinned_values(self, var: sp.Symbol | None = None) -> dict:
        """The value of each symbol other than `var` that a given (`bindings`) or a declared constraint
        `a = c` fixes; `binding_issues` has checked them (the verifier abstains before any certificate
        otherwise). The extremum certificate read neither: with b = 3 the maximum 0 of x on [0, b] and
        with a = 3 the maximum 0 of a*x on [0, 1] were certified (fourth audit G4, TAN-02)."""
        out = dict(self._constraint_bindings()[0])
        out.update(self.bindings())
        return {s_: v for s_, v in out.items() if s_ != var}

    def task_pins(self, var: sp.Symbol, *keep: str) -> dict:
        """`pinned_values(var)` without the symbols named in `keep` (a tangent line's dependent variable): the
        values a task certificate puts in its function, its point, its interval and the claim. The calculus
        certificates read none: with a = 3 the derivative 6*x of a*x**2 was refuted (it was compared with
        2*a*x), and the written conditions of x + 0*sqrt(b - x) were dropped, so with b = 1/2 its maximum 1
        on [0, 1] and its integral 1/2 over [0, 1] were certified (fourth audit TAN-02, review of d4e)."""
        return {s_: v for s_, v in self.pinned_values(var).items() if s_.name not in keep}

    def solved_pins(self, var: sp.Symbol, *keep: str) -> dict:
        """`task_pins(var, *keep)` and each other declared parameter whose region (`_declared_region` with the
        givens: the declaration, the domain of discourse, its constraints and every given on it alone, each value a
        given fixes put in) is one real number. 2*a = 4, a - 2 = 0, a**2 = 4 with a > 0, a = b with b = 2 and the
        constraint 2*a = 4 fix a as `a = 2` does: read as a free parameter, the sum 3 of (k - a)/(k - a) over
        k = 1..3 (0/0 at k = 2) was certified and the right 12 of a*k refuted against 6*a (attack on d4e round 2,
        YO-2). A task variable is never one."""
        out = self.task_pins(var, *keep)
        names = task_variables(self.ir)
        for v in self.ir.vars:
            s_ = self.sym(v.name)
            if s_ == var or s_ in out or v.name in names or v.name in keep:
                continue
            try:
                reg = self._declared_region(s_, givens=True)
            except Exception:  # noqa: BLE001 - a region not read fixes nothing
                continue
            if isinstance(reg, sp.FiniteSet) and len(reg) == 1:
                (val,) = reg.args
                if isinstance(val, sp.Expr) and not val.free_symbols and val.is_real is True:
                    out[s_] = val
        return out

    def parameter_regions(self, params) -> tuple[list[str], dict | None]:
        """(the givens and declared constraints that name one of the parameters `params`, each other value a given
        fixes read as its value; each parameter's region, `_declared_region` with the givens, or None when one of
        those texts is not read on its parameter alone: not read, naming two free symbols (a = b, a > b), or a region
        not solved exactly). A certificate refutes a claim on such a parameter only at an allowed value of it, never
        against the general symbol: with 2*a = 4 the derivative 4*x of a*x**2 was refuted against 2*a*x (attack on
        d4e round 3, D4E3-RK-3)."""
        from ..normalize.parse import read_condition
        params = set(params)
        named: list[str] = []
        applied = True
        bind = self.bindings()
        texts = list(self.ir.givens) + [c for v in self.ir.vars if self.sym(v.name) in params for c in v.constraints]
        for t in texts:
            try:
                cond = read_condition(t, self.ns)
            except Exception:  # noqa: BLE001 - a text not read applies nothing
                named.append(t)
                applied = False
                continue
            fs = getattr(cond.xreplace({s_: v for s_, v in bind.items() if s_ not in params}), "free_symbols", set())
            if fs & params:
                named.append(t)
                if len(fs) != 1:
                    applied = False
        if not named:
            return named, {}
        if not applied:
            return named, None
        regions: dict = {}
        for p_ in params:
            try:
                reg = self._declared_region(p_, givens=True)
            except Exception:  # noqa: BLE001
                reg = None
            if reg is None or reg.free_symbols:
                return named, None
            regions[p_] = reg
        return named, regions

    def with_pins(self, e, pins: dict):
        """`e` with the values `pins` holds put in (never a bound variable: `substitute_free`), and the closed
        forms this makes (Σ_{k=1}^{n} k with n = 3: 6) by values numbers confirm (`_confirmed`, ParseError
        otherwise), as `expr` reads the problem's own: left a form, the maximum 6 of x*Σ_{k=1}^{n} k on [0, 1]
        with n = 3 was left undecided."""
        if not pins or not isinstance(e, sp.Basic) or not (e.free_symbols & set(pins)):
            return e
        return self._confirmed(None, substitute_free(e, pins))

    def on_var(self, rels, var: sp.Symbol) -> tuple[list, list]:
        """The relations `rels` read on `var` alone, each other symbol a given fixes read as its value
        (`x > b` with b = 0 is x > 0). A relation that then always holds is left out: the binding
        b = 0 itself became 0 = 0, where solveset(b = 0, x) had read it as the empty set, so any given
        binding made the solution set of an inequality system empty and a count of integers 0, and
        both were certified (part vi, 30 Sep 2026). The second item lists the relations that still
        name another symbol: the certificate cannot read them on `var` and abstains."""
        bind = {s_: v for s_, v in self.bindings().items() if s_ != var}
        kept: list = []
        unbound: list = []
        for r in rels:
            r2 = r.xreplace(bind) if bind else r
            if r2 is sp.true:
                continue
            if getattr(r2, "free_symbols", set()) - {var}:
                unbound.append(r)
            else:
                kept.append(r2)
        return kept, unbound

    def _with_bound_values(self, c, var: sp.Symbol):
        """A condition on `var` and other symbols, with each symbol a given fixes (`a = 0`) read as
        its value. A condition on two variables was dropped from the domain: log(x - a) with the
        given a = 0 is defined on x > 0, yet {-2, 2} was certified for x**2 + 1 + 0*log(x - a) = 5,
        and a constraint x > a the same (third audit of 30 Sep 2026, N5)."""
        free = getattr(c, "free_symbols", set())
        if var not in free or free == {var}:
            return c
        bind = self.bindings()
        return c.xreplace({s_: bind[s_] for s_ in free if s_ != var and s_ in bind})

    def unreadable_constraints(self) -> list[str]:
        """Declared constraints (`vars[].constraints`) that do not read as relations between
        expressions. The domain dropped them silently: `(0, oo)` (a tuple) certified {-2, 2} for
        x**2 + 1 = 5, and `x > 0 and x < 3`, `x in (0, oo)` or `[0, oo)` refuted the right {2}
        (third audit of 30 Sep 2026, N5). The verifier abstains on them."""
        out = []
        for v in self.ir.vars:
            for c in v.constraints:
                try:
                    rel = parse_relation(c, self.ns)
                    ok = all(isinstance(r, sp.core.relational.Relational) and isinstance(r.lhs, sp.Expr)
                             and isinstance(r.rhs, sp.Expr) for r in (rel.args if isinstance(rel, sp.And) else (rel,)))
                except Exception:  # noqa: BLE001
                    ok = False
                if not ok:
                    out.append(c)
        return out

    def constraints_not_applied(self) -> list[str]:
        """Declared constraints (`vars[].constraints`) that read as relations but could not be applied to their
        variable's domain: the exact intersection raised (two endpoints neither proved equal nor certainly
        ordered, too many of them) or the relation failed to solve. The domain left them out silently, and
        every certificate and the step layer read a larger domain than the problem's: {-2, 2} was certified
        for x**2 = 4 under x <= log(8)/log(2) + exp(-exp(10)), x >= 3 (round 9 of part d4b, YO-1). The
        verifier abstains on them. A domain that cannot be built at all raises for each of its readers."""
        out: list[str] = []
        for v in self.ir.vars:
            s_ = self.ns.get(v.name)
            if not v.constraints or not isinstance(s_, sp.Symbol):
                continue
            try:
                self.domain_for(s_)
            except Exception:  # noqa: BLE001 - every reader of this domain raises too: none is used
                continue
            out += [str(c) for c in self.cache.get(f"failed:{v.name}", [])]
        return out

    # Params that hold the problem's own expression, per task kind. `limit` is absent on purpose,
    # and its givens are skipped too: the point a limit approaches is typically exactly where the
    # expression is undefined (lim x→0 of x/x is 1). The calculus kinds keep their own handling.
    _WRITTEN_PARAMS = {"evaluate": ("expr",), "simplify_expression": ("expr",), "domain_of": ("expr",),
                       "solve_equation": ("equation",), "solve_inequality": ("inequality",),
                       "count_roots": ("expr",)}
    # The expression of a kind whose certificates read only its OPEN written conditions: one defined
    # nowhere as written (a closed condition that fails) or with a binder not proved to exist over its
    # range was differentiated, integrated and simplified as if it existed: the derivative 1 of
    # x + Σ_{k=-1}^{1} k/k, the antiderivative x of 1 + 0·Σ_{k=-1}^{1} k/k and x as the simplification
    # of x + sqrt(-y) - sqrt(-y) with y > 0 were certified (V16, 30 Sep 2026). Such an expression makes
    # the problem undefined as written (`written_undefined`). An equation or a domain defined nowhere
    # has an answer (no solution, the empty set) and is not listed.
    _NOWHERE_PARAMS = {"derivative": "f", "tangent_line": "f", "antiderivative": "integrand",
                       "definite_integral": "integrand", "simplify_expression": "expr", "evaluate": "expr"}

    # the task's own relation or expression, in params: a given next to it is a side condition.
    # count_roots and domain_of read no given at all before, so `x > 0` next to x² − 4 left the count
    # at 2 and the domain of √(4 − x²) at [-2, 2] (part vi, 30 Sep 2026)
    # The calculus kinds read a given on their variable as a region too: a limit, a derivative, a tangent
    # line and an antiderivative are taken on the variable's region, and the same condition gave one
    # verdict as a declaration and another as a given (fourth audit G6, G12): with the given x > 0,
    # lim_{x->0} |x|/x was certified DNE and the derivative of |x| at 0 under x >= 0 DNE, and log(-x)
    # was refuted as an antiderivative of 1/x under the given x < 0.
    _MAIN_RELATION = {"solve_equation": "equation", "solve_inequality": "inequality", "count_roots": "expr",
                      "domain_of": "expr", "limit": "expr", "derivative": "f", "tangent_line": "f",
                      "antiderivative": "integrand"}

    def side_conditions(self, var: sp.Symbol) -> tuple[list[sp.Set], list[str]]:
        """Solution sets of the given relations on `var` that are SIDE conditions (the task's own
        relation is in params), and the ones that could not be solved exactly. A side condition that
        cannot be applied leaves the certificates answering another question, so the verifier abstains
        on it (`given_not_applied`) instead of dropping it silently; so does a given that names a
        symbol the problem does not declare. A symbol another given fixes (`x > b` with b = 0) is read
        as its value; a side condition that still names another symbol is listed for
        `unapplied_conditions`. A given equation on `var` restricts it too: x³ = 8 next to x² = 4
        left {-2, 2} certified (part vi, 30 Sep 2026); the task's own relation repeated among the
        givens is no side condition."""
        key = f"side:{var.name}"
        if key in self.cache:
            return self.cache[key]
        sets: list[sp.Set] = []
        unapplied: list[str] = []
        unbound: list[str] = []
        params = self.ir.task.params or {}
        pk = self._MAIN_RELATION.get(self.ir.task.kind)
        if pk and isinstance(params.get(pk), str):
            from ..equiv.numeric import real_odd_roots
            from ..normalize.parse import read_condition
            try:
                main = parse_relation(params[pk], self.ns)
            except Exception:  # noqa: BLE001 - the certificate reports it
                main = None
            for g in self.ir.givens:
                # a chain, an And/Or, `and`/`,`/`or`, a membership `x in (0, 3)` are read too, and a given
                # that reads as no condition is never dropped: it was, and (−2, 2) was certified for
                # x² < 4 next to 0 < x < 3 (fourth audit G1)
                try:
                    rel = read_condition(g, self.ns)
                except Exception:  # noqa: BLE001 - UndeclaredSymbolError, ParseError: not applied
                    unapplied.append(g)
                    continue
                if var not in getattr(rel, "free_symbols", set()) or rel == main:
                    continue
                rel = self._with_bound_values(rel, var)
                if rel is sp.false:                     # the values the givens fix contradict it
                    sets.append(S.EmptySet)
                    continue
                if rel is sp.true:
                    continue
                if rel.free_symbols != {var}:
                    curve = self._curve_given(g, rel, var)
                    if curve is None:
                        unbound.append(g)
                    else:
                        sets.extend(curve)
                    continue
                if not isinstance(rel, sp.core.relational.Relational):
                    sol = self.condition_set(rel, var)
                    if sol is None:
                        unapplied.append(g)
                    else:
                        sets.append(sol)
                    continue
                rel_r = real_odd_roots(rel)
                if at_risk(rel_r, var):
                    # solved by domain_for on the domain the other conditions leave (one period otherwise)
                    sets.append(sp.ConditionSet(var, rel_r, S.Reals))
                    continue
                try:
                    sol = sp.solveset(rel_r, var, S.Reals)
                except Exception:  # noqa: BLE001
                    sol = None
                if sol is None or isinstance(sol, sp.ConditionSet) or sol.has(sp.ConditionSet):
                    unapplied.append(g)
                else:
                    sets.append(sol)
        self.cache[f"side_unbound:{var.name}"] = unbound
        self.cache[key] = (sets, unapplied)
        return sets, unapplied

    def _curve_given(self, g: str, rel, var: sp.Symbol) -> list | None:
        """A given `s = g(var)` that restates the curve: s a symbol declared real with no constraint, named by no
        other text of the problem (the tangent's own dependent variable excepted). It names s and says nothing of
        `var` but where g is defined as written: the sets that written domain leaves `var` (a trigonometric
        condition as a ConditionSet, solved by `domain_for`), or None. Read as a condition on two symbols it
        was `condition_not_applied`, and the tangent y = 3x - 2 of x**3 at 1 with the given y = x**3 undecided
        (review of d4e, R4); with y declared positive or y > 1 given too it says x > 0 or x > 1 and stays so."""
        import re
        from .domain import written_definedness
        if not isinstance(rel, sp.Eq):
            return None
        for s_, gx in ((rel.lhs, rel.rhs), (rel.rhs, rel.lhs)):
            if isinstance(s_, sp.Symbol) and s_ != var and getattr(gx, "free_symbols", set()) == {var}:
                break
        else:
            return None
        vd = next((d for d in self.ir.vars if d.name == s_.name), None)
        if vd is None or vd.domain != "real" or vd.constraints:
            return None
        params = self.ir.task.params or {}
        texts = [t for t in self.ir.givens if t != g] + [c for v in self.ir.vars for c in v.constraints]
        texts += [v for k, v in params.items() if isinstance(v, str)
                  and not (k == "dep" and self.ir.task.kind == "tangent_line")]
        texts += [t for f in self.ir.functions for t in (f.expr, f.domain) if isinstance(t, str)]
        texts += [o.arg for o in self.ir.operators if isinstance(o.arg, str)]
        texts += [t for t in (self.ir.domain_of_discourse, self.ir.unknown_of_interest) if isinstance(t, str)]
        name = re.compile(rf"(?<![\w.]){re.escape(s_.name)}(?!\w)")
        if any(name.search(t) for t in texts):
            return None
        conds, nowhere = written_definedness(g, self.ns)
        if var in nowhere:
            return [S.EmptySet]
        out: list = []
        for c in conds:
            if getattr(c, "free_symbols", set()) != {var}:
                return None
            if at_risk(c, var):
                out.append(sp.ConditionSet(var, c, S.Reals))
                continue
            sol = self.condition_set(c, var)
            if sol is None:
                return None
            out.append(sol)
        return out

    def written_conditions(self) -> tuple[list[Any], set]:
        """Definedness of the problem's expressions AS WRITTEN (open conditions, and symbols of an
        expression defined nowhere). SymPy's automatic simplification removes undefined points
        before any condition is read: `x/x` → 1, `sqrt(x)**2` → x, `x**2/x` → x, `log(x) − log(x)`
        → 0. Measured 23 Sep 2026: "the domain of x/x is ℝ", "x²/x = 0 has the root 0",
        "(√x)² = −1 has the root −1", "x/x > 0 on all of ℝ" and "x/x at x = 0 is 1" were all
        certified CORRECT, and the right answers to the first four were refuted. The conditions
        restrict `domain_for` (one variable) and join `var_constraints` (any number)."""
        key = "written_conditions"
        if key in self.cache:
            return self.cache[key]
        from .domain import written_definedness
        kind = self.ir.task.kind
        srcs = [] if kind == "limit" else list(self.ir.givens)
        params = self.ir.task.params or {}
        for k in self._WRITTEN_PARAMS.get(kind, ()):
            if isinstance(params.get(k), str):
                srcs.append(params[k])
        if kind == "evaluate" and not params.get("expr") and self.ir.unknown_of_interest:
            srcs.append(self.ir.unknown_of_interest)
        # the answer certificates' context of an `evaluate` with givens (`givens_ctx`, DECISIONS §111): the target's
        # conditions restrict nothing there; its convention markers stay (a point where its value is a convention is a
        # candidate neither kept nor dropped, §80: Σ_{k=1}^{n} k at n = -2 with n**2 = 4), and so does a target defined
        # nowhere
        target_src = self.target_source() if self.target_is_a_requirement() else None
        from .domain import is_convention
        conds: list[Any] = []
        nowhere: set = set()
        found: dict[str, list[str]] = {"undefined": [], "undecided": []}

        def note(src, state):
            if state is not None and src not in found[state]:
                found[state].append(src)

        # a value a given fixes is put in before the conditions are read (x**a with a = 2 is x**2, defined
        # everywhere; TAN-09); never the task's own variable, which a given only restricts
        pins = self.parameter_pins()
        for s_ in srcs:
            cs, nw = written_definedness(s_, self.ns, pins)
            nowhere |= nw
            if s_ == target_src and s_ not in self.ir.givens:
                cs = [c for c in cs if is_convention(c)]
            conds += [c for c in cs if c not in conds]
            note(s_, self._undefined_constant(s_, pins))
        # a condition on the variable restricts it as written too: the givens of a limit (its own expression stays
        # out: lim x/x at 0 is 1), every declared constraint and the domain of discourse. Read after SymPy's fold,
        # x + 0*sqrt(x - 1) > 0 was x > 0, so DNE was certified for the limit of |x - 1|/(x - 1) at 1 (x >= 1 as
        # written: 1 from the right) and {1/2} for x**2 = 1/4 under the constraint (attack on d4e round 2, YO-5)
        dod = self.ir.domain_of_discourse
        extra = (list(self.ir.givens) if kind == "limit" else []) + [c for v in self.ir.vars for c in v.constraints]
        extra += [dod] if isinstance(dod, str) and dod.strip() else []
        for s_ in extra:
            if s_ in srcs:
                continue
            cs, nw = written_definedness(s_, self.ns, pins)
            nowhere |= nw
            conds += [c for c in cs if c not in conds]
            # ... and a closed condition no exact check decides leaves them undecided, as a given's does: dropped,
            # 0*∫_x^1 dt/t >= 0 (x > 0 as written) read as no condition, and {-1/2, 1/2} was certified for
            # x**2 = 1/4 under it as a constraint; x + 0*tan(acot(2) + acot(1/2)) > 0, defined nowhere, too
            # (attack on d4e round 3, D4E3-YO-3)
            note(s_, self._undefined_constant(s_, pins))
        restricting = [t for t in srcs if t != target_src or t in self.ir.givens]
        cs, nw, calls = self._function_call_conditions(restricting)
        if target_src is not None and target_src not in restricting:
            # the target's calls of the problem's functions: their conventions only (see above)
            tcs, tnw, tcalls = self._function_call_conditions([target_src])
            cs = cs + [c for c in tcs if is_convention(c)]
            nw, calls = nw | tnw, calls + tcalls
        nowhere |= nw
        conds += [c for c in cs if c not in conds]
        for c in calls:
            note(c, "undefined")
        fsrc = params.get(self._NOWHERE_PARAMS.get(kind, ""))
        if isinstance(fsrc, str):
            note(fsrc, self._undefined_function(fsrc, kind, pins))
        # every other text of the problem (a point, a bound, an interval, a term, a constraint, a limit's
        # expression): one with a closed operation that has no value ((-1)!, Γ(0), zoo), or closed and
        # undefined itself. The point 1/(-1)! of a derivative, the bound of an integral and the interval
        # [1/(1/0), 1] of an extremum were read as SymPy's 1/zoo = 0 and certified (CAP-F1)
        others = [t for k, v in params.items() if k != "var" for t in _texts(v)]
        others += list(self.ir.givens) + [c for v in self.ir.vars for c in v.constraints]
        if isinstance(self.ir.domain_of_discourse, str):
            others.append(self.ir.domain_of_discourse)
        for t in others:
            if t not in srcs and t != fsrc:
                note(t, self._text_without_value(t, pins))
        self.cache[key] = (conds, nowhere)
        self.cache["written_undefined"] = found["undefined"]
        self.cache["written_undecided"] = [u for u in found["undecided"] if u not in found["undefined"]]
        return conds, nowhere

    def target_is_a_requirement(self) -> bool:
        """In the context `givens_ctx` gives: the target's definedness is a requirement, not a restriction (DECISIONS
        §111), and `written_conditions` leaves the target's conditions out (its convention markers apart)."""
        return self.target_as_requirement and self.ir.task.kind == "evaluate" and bool(self.ir.givens)

    def givens_ctx(self) -> "Ctx":
        """The context the ANSWER certificates of an `evaluate` with givens read the admissible solutions in
        (DECISIONS §111): the question "the value of t where the givens hold" has one answer only when t has a value
        at EVERY admissible solution of the givens. Read as a restriction (the target's written conditions in
        `domain_for`, `var_constraints`), a solution where t has no value was silently dropped: x**2 = 1 gave
        1/(x - 1) = -1/2, sin x = 1 or 1/2 on (0, pi) gave |tan x| = sqrt(3)/3 (review of §109, F2). Here
        `domain_for` and `var_constraints` hold the givens, the declarations and the givens' own definedness, and each
        certificate proves `target_conditions` at every admissible solution or abstains. The verifier's own context
        keeps the old reading: a step is refuted only at a point where everything the problem writes has a value
        (`sqrt(x - y)` with x + y = 10 keeps the step x >= 5, `test_step_refuter_k4`). Itself for any other task."""
        if not (self.ir.task.kind == "evaluate" and self.ir.givens) or self.target_as_requirement:
            return self
        key = "givens_ctx"
        g = self.cache.get(key)
        if g is None:
            g = Ctx(ir=self.ir, ns=self.ns, seed=self.seed, timeout=self.timeout, target_as_requirement=True)
            self.cache[key] = g
        return g

    def target_source(self) -> str | None:
        """The text of the `evaluate` target (`params["expr"]`, else `unknown_of_interest`)."""
        params = self.ir.task.params or {}
        src = params.get("expr") or self.ir.unknown_of_interest
        return src if isinstance(src, str) else None

    def target_conditions(self) -> list[Any] | None:
        """The `evaluate` target's definedness conditions AS WRITTEN (principle 12; `definedness_conditions` of
        `parse_as_written`), every one, the closed ones and the convention markers included; None when the target
        cannot be read that way (a caller abstains). See `target_is_a_requirement`."""
        key = "target_conditions"
        if key not in self.cache:
            from .domain import definedness_conditions
            src = self.target_source()
            e = None
            if src is not None:
                try:
                    e = parse_as_written(src, self.ns)
                except Exception:  # noqa: BLE001
                    e = None
            pins = self.parameter_pins()
            if e is not None and pins:
                # a value a given fixes is put in first, as `written_conditions` does (TAN-09): it holds at every
                # admissible point, and 1/(x**2 - a) under the integral is defined once a = -1
                try:
                    with sp.evaluate(False):
                        e = substitute_free(e, pins)
                except Exception:  # noqa: BLE001 - read without the values (stricter)
                    pass
            out = None if e is None else list(definedness_conditions(e, None))
            if out is not None and self.ir.functions:
                # its calls of the problem's functions: each body's own conditions at the call's arguments
                fc, fnw, fcalls = self._function_call_conditions([src])
                out += [c for c in fc if c not in out]
                if fnw or fcalls:
                    out.append(sp.false)
            self.cache[key] = out
        return self.cache[key]

    def written_undefined(self) -> list[str]:
        """The problem's expressions that are undefined AS WRITTEN with no variable left to choose:
        `log(-1) - log(-1) - 1`, or `f(-1)` for f(x) = log(x) − log(x) + x. The closed condition
        fails, but `nowhere` only records free symbols, so the value SymPy simplified to (−1) was
        certified (audit of 25 Sep 2026). Also any text with a closed operation that has no value
        (`certify.domain.NO_VALUE`: x + 1/(-1)! = 2 is no equation defined nowhere, CAP-F1). Over the complex
        numbers only the texts with such an operation (`_complex_states`)."""
        self.written_conditions()
        if (self.ir.domain_of_discourse or "").lower() in ("complex", "c", "ℂ"):
            return self._complex_states()[0]
        return list(self.cache.get("written_undefined", []))

    def written_undecided(self) -> list[str]:
        """The problem's expressions whose definedness AS WRITTEN rests on a closed condition no exact check
        decides: a binder not proved to exist over its range (DEFINEDNESS_UNDECIDED), a convention value
        (0**0), a comparison left standing (tan(arccot(2) + arccot(1/2))). The callers abstain as on
        `written_undefined`, but the problem is not proved undefined: Π_{k=1}^{n} Σ_{j=1}^{k} 1 with n free
        was "problem_undefined_as_written" (fourth audit, TAN-12). Over the complex numbers only the closed
        conventions (`_complex_states`)."""
        self.written_conditions()
        if (self.ir.domain_of_discourse or "").lower() in ("complex", "c", "ℂ"):
            return self._complex_states()[1]
        return list(self.cache.get("written_undecided", []))

    def _complex_states(self) -> tuple[list[str], list[str]]:
        """Over the complex numbers the real conditions drop (sqrt(-4) is 2i, log(-1) is iπ), not an operation with
        no value (Γ's pole: 1/(-1)!, 1/Γ(0); zoo; 1/(1/0)) nor a closed convention (0**0, oo**0, Mod(7, -5)): read
        as SymPy's 1/zoo = 0 and 1, they were certified over ℂ (attack on d4f round 2, A-YO-3). The texts the real
        reading found, read again: (undefined, undecided)."""
        from ..normalize.parse import parse_set_as_written
        from .domain import complex_pole, definedness_conditions, is_convention, is_no_value
        pins = self.parameter_pins()
        undefined: list[str] = []
        undecided: list[str] = []
        for src in self.cache.get("written_undefined", []) + self.cache.get("written_undecided", []):
            try:
                e = self._pinned(parse_set_as_written(src, self.ns), pins)
                conds = definedness_conditions(e, None)
            except Exception:  # noqa: BLE001 - not read as written: the real conditions it may hold drop
                continue
            # a closed division by 0 or pole has no value over ℂ either, inside any operation (SON-G3-YO-4)
            if any(is_no_value(c) for c in conds) or complex_pole(e):
                undefined.append(src)
            elif any(is_convention(c) for c in conds):
                undecided.append(src)
        return undefined, undecided

    @staticmethod
    def _pinned(e, pins: dict | None):
        """The as-written tree `e` with the values the givens fix (see `parameter_pins`), unevaluated."""
        if not pins or e is None:
            return e
        from ..normalize.parse import substitute_free
        try:
            with sp.evaluate(False):
                return substitute_free(e, pins)
        except Exception:  # noqa: BLE001 - read without the values (the old reading)
            return e

    def _undefined_constant(self, src: str, pins: dict | None = None) -> str | None:
        """"undefined" when `src`, read as written at the values the givens fix (TAN-12: Π_{k=1}^{n} Σ_{j=1}^{k}
        1 with n = 3 has every inner range forward), has no value whatever its free symbols are: a closed
        operation with none (NO_VALUE), or a condition that fails with no symbol left; "undecided" when a
        closed condition no exact check decides stands; None otherwise."""
        from ..normalize.parse import parse_set_as_written
        from .domain import closed_condition_undecided, definedness_conditions, is_no_value, tree_free_symbols
        e = self._pinned(parse_set_as_written(src, self.ns), pins)
        if e is None:
            return self._unread(src)
        conds = definedness_conditions(e, None)
        if any(is_no_value(c) for c in conds):
            return "undefined"
        if not tree_free_symbols(e) and (any(c is sp.false for c in conds) or self._undefined_term(e)):
            return "undefined"
        # a closed condition SymPy left standing is one it could not decide: it counts only when it
        # is proved. tan(arccot(2) + arccot(1/2)) is tan(pi/2); its condition cos(...) != 0 stayed
        # symbolic and the value oo was certified (-oo before V14; audit of 29 Sep 2026). Inside an
        # expression with a variable (x + tan(...) - tan(...) = 1) the condition was dropped too.
        return "undecided" if closed_condition_undecided(conds) else None

    def _undefined_function(self, src: str, kind: str, pins: dict | None = None) -> str | None:
        """Is the expression of the task (`_NOWHERE_PARAMS`), read as written, defined nowhere
        ("undefined") or undecided through a closed condition ("undecided")? The variable of a definite
        integral is read as a plain real symbol: it runs over [a, b], not over its declared domain
        (certify.calculus)."""
        from ..normalize.parse import parse_as_written
        from .domain import closed_condition_undecided, definedness_conditions, open_conditions_empty
        ns = self.ns
        v = (self.ir.task.params or {}).get("var", "x")
        if kind == "definite_integral" and isinstance(v, str) and isinstance(ns.get(v), sp.Symbol):
            ns = dict(ns, **{v: sp.Symbol(v, real=True)})
        e = self._pinned(parse_as_written(src, ns), pins)
        if e is None:
            return self._unread(src)
        conds = definedness_conditions(e, None)
        # open conditions that hold nowhere together (x > 0 and -x > 0) too: the simplification x of
        # x + log(x) - log(x) + log(-x) - log(-x) was certified (fourth audit TAN-06)
        if any(c is sp.false for c in conds) or self._undefined_term(e) \
                or open_conditions_empty(conds, timeout=self.timeout):          # NO_VALUE comes with `false`
            return "undefined"
        return "undecided" if closed_condition_undecided(conds) else None

    def _text_without_value(self, src: str, pins: dict | None = None) -> str | None:
        """Any other text of the problem, read as written: "undefined" when it holds a closed operation
        with no value (NO_VALUE) or is closed and undefined, "undecided" when it is closed and a condition
        no exact check decides stands; None otherwise (open conditions are the certificates')."""
        from ..normalize.parse import parse_set_as_written
        from .domain import closed_condition_undecided, definedness_conditions, is_no_value, tree_free_symbols
        try:
            # an interval's ends too: Interval.open(1/(-1)!, oo), [1/(1/0), 1)
            e = self._pinned(parse_set_as_written(src, self.ns), pins)
            if e is None:
                return self._unread(src)
            conds = definedness_conditions(e, None)
            if any(is_no_value(c) for c in conds):
                return "undefined"
            if tree_free_symbols(e):
                return None
        except Exception:  # noqa: BLE001 - not read as written: as above
            return self._unread(src)
        if any(c is sp.false for c in conds):
            return "undefined"
        return "undecided" if closed_condition_undecided(conds) else None

    def _unread(self, src) -> str | None:
        """A text the as-written reading does not take: "undecided" when the value reading reads it (as an
        expression, a relation, a condition or a set), None when no reading does (the certificates report it).
        The as-written reading refused Σ_{k=√1}^{3} k alone, and read as "no condition" the text around it
        lost x/x, √x², 1/(-1)!: {0} was certified for x²/x + Σ = 6 (review of d4f, YO-1)."""
        from ..normalize.parse import parse_expr_str, parse_relation, parse_set_str, read_condition
        if not isinstance(src, str) or _is_label(src):
            return None
        for read in (parse_expr_str, parse_relation, read_condition, parse_set_str):
            try:
                read(src, self.ns)
            except Exception:  # noqa: BLE001 - not this reading
                continue
            return "undecided"
        return None

    @staticmethod
    def _undefined_term(e) -> bool:
        """A finite Sum or Product (as written) with a term undefined at one of its indices:
        Σ_{k=-1}^{1} k/k = 3 was certified, because k/k read as 1 and the condition k != 0 only
        concerned the index (audit of 29 Sep 2026). The series_sum certificate checks this for its
        own term; here it is checked for a sum inside any closed expression."""
        from .domain import definedness_conditions, relation_holds_at
        for n in sp.preorder_traversal(e):
            if not isinstance(n, (sp.Sum, sp.Product)) or len(n.limits) != 1:
                continue
            k0, lo, hi = n.limits[0]
            if not (getattr(lo, "is_Integer", False) and getattr(hi, "is_Integer", False)) or hi - lo > 200:
                continue
            # the index without the declaration of its name: k declared positive made k != 0 true
            k = sp.Symbol(k0.name)
            try:
                with sp.evaluate(False):
                    body = n.function.xreplace({k0: k})
                conds = [c for c in definedness_conditions(body, None) if c.has(k)]
            except Exception:  # noqa: BLE001
                continue
            for i in range(int(lo), int(hi) + 1):
                for c in conds:
                    if c.free_symbols - {k}:
                        continue
                    try:
                        if relation_holds_at(c, k, sp.Integer(i)) is False:
                            return True
                    except Exception:  # noqa: BLE001
                        continue
        return False

    def _function_call_conditions(self, srcs: list[str]) -> tuple[list[Any], set, list[str]]:
        """The written definedness of the problem's FUNCTIONS at each point they are called. A body
        is parsed once, with simplification, into the callable the namespace holds, so `f(x) = 0`
        with f = x²/x read as x = 0 and the root 0 was certified (audit of 25 Sep 2026: every task
        kind that calls a problem function). Each call f(a) gets the body's own written conditions
        with the arguments substituted. The third item names the calls undefined at a constant
        point."""
        from sympy.core.function import AppliedUndef
        from ..normalize.parse import parse_as_written
        from .domain import written_definedness
        fdefs = {f.name: f for f in self.ir.functions}
        if not fdefs:
            return [], set(), []
        wns = dict(self.ns)
        wns.update({n: sp.Function(n) for n in fdefs})

        def real_calls(e):
            return e.replace(lambda z: isinstance(z, AppliedUndef) and z.func.__name__ in fdefs,
                             lambda z: self.ns[z.func.__name__](*z.args))

        conds: list[Any] = []
        nowhere: set = set()
        undefined: list[str] = []
        for s_ in srcs:
            tree = parse_as_written(s_, wns)
            if tree is None:
                continue
            for call in tree.atoms(AppliedUndef):
                fd = fdefs.get(call.func.__name__)
                if fd is None or len(call.args) != len(fd.args):
                    continue
                # the body's own real arguments, as the callable was built (parse._make_function)
                body_ns = dict(self.ns)
                arg_syms = [sp.Symbol(a, real=True) for a in fd.args]
                body_ns.update(zip(fd.args, arg_syms))
                cs, nw = written_definedness(fd.expr, body_ns)
                args = [real_calls(a) for a in call.args]
                sub = dict(zip(arg_syms, args))
                free = set().union(*(getattr(a, "free_symbols", set()) for a in args))
                if nw:
                    nowhere |= free
                for c in cs:
                    c2 = c.subs(sub, simultaneous=True)
                    if c2 is sp.false:
                        nowhere |= free
                        if not free:
                            undefined.append(str(call))
                    elif getattr(c2, "free_symbols", None) and c2 not in conds:
                        conds.append(c2)
                if nw and not free:
                    undefined.append(str(call))
        return conds, nowhere, undefined

    def _dod_mentions(self, var: sp.Symbol) -> bool:
        d = self.ir.domain_of_discourse
        if not d:
            return False
        d = str(d)
        if " in " in d or any(op in d for op in ("<", ">", "!=")):
            import re
            return re.search(r"\b" + re.escape(var.name) + r"\b", d) is not None
        return len(self.ir.vars) <= 1 or True   # a bare set applies to the single variable

    # ---- parsing ------------------------------------------------------------
    def rel(self, s: str):
        """A relation of the problem. A text with a variable that reads as plain true or false, or a LaTeX
        congruence, raises ParseError (`normalize.parse.not_collapsed`, review of d4d B2): `x \\notin (-3, 3)`
        read as True and dropped out of the givens."""
        from ..normalize.parse import refuse_congruence
        if isinstance(s, str):
            refuse_congruence(s)
            return self._confirmed(s, not_collapsed(parse_relation(s, self.ns), s, self.ns))
        return self._confirmed(s, parse_relation(s, self.ns))

    def expr(self, s: str):
        return self._confirmed(s, parse_expr_str(s, self.ns))

    def _confirmed(self, src, e):
        """The problem's closed integrals, sums, products and limits by values numbers confirm
        (equiv.forms), or a ParseError: the certificate then abstains. Left as forms, they reached
        solveset, z3 and simplify, which evaluated them unconfirmed (|cos x| on [-1, 1] to 0: the
        value 1 of x = 1 + integral with a given was certified) or could not solve at all (third
        audit of 30 Sep 2026)."""
        from ..equiv.forms import UnverifiedForm, checked_forms, has_closed_form
        if not has_closed_form(e):
            return e
        key = ("confirmed", src if isinstance(src, str) else sp.srepr(e))
        if key not in self.cache:
            try:
                self.cache[key] = checked_forms(e, timeout=self.timeout)
            except UnverifiedForm as ex:
                self.cache[key] = ParseError(f"a closed form with no confirmed value: {ex}")
        out = self.cache[key]
        if isinstance(out, ParseError):
            raise out
        return out

    def givens(self) -> list[Any]:
        return [self.rel(g) for g in self.ir.givens]

    def var_constraints(self) -> list[Any]:
        out = []
        for v in self.ir.vars:
            s_ = self.sym(v.name)
            # evaluate=False: with a positive symbol SymPy would collapse `s > 0` to True and
            # the constraint would vanish before reaching z3 / the samplers
            if v.domain in ("positive_integer", "natural", "positive_real"):
                out.append(sp.Gt(s_, 0, evaluate=False))
            elif v.domain in ("nonneg_integer", "nonneg_real"):
                out.append(sp.Ge(s_, 0, evaluate=False))
            for c in v.constraints:
                out.append(self.rel(c))
        out += [c for c in self.written_conditions()[0] if c not in out]
        return out

    def claim_ns(self, solution: Solution | None = None, **extra) -> dict[str, Any]:
        """Namespace for parsing a CLAIM: the problem's, minus the operators that would compute
        the answer and minus the problem's own functions (see COMPUTING_OPERATORS). Every
        certificate that reads the payload itself must use this — four of them used the full
        namespace, so `integrate(log(x), x)` still passed inside `certify.calculus`."""
        fnames = [f.name for f in self.ir.functions]
        if solution is not None:
            check_claim_is_value(solution.claimed_answer.payload, fnames)
        ns = claim_namespace(self.ns, fnames)
        ns.update(extra)
        return ns

    def claimed(self, solution: Solution):
        """The claimed answer, parsed as a VALUE (see `claim_ns`)."""
        ca = solution.claimed_answer
        v = parse_answer(ca.kind, ca.payload, self.claim_ns(solution))
        calc = (sp.Integral, sp.Derivative, sp.Limit, sp.Sum, sp.Product)
        if getattr(v, "has", None) and v.has(*calc):
            raise ClaimNotAValue(f"claimed answer {ca.payload!r} is an unevaluated computation")
        return v

    def option_value(self, letter: str, text: str | None = None):
        """The option's value, read as a claim of the answer's shape is (fourth audit D4F2B-ONCEKI-1): a condition on
        the task's variable is the set it names (`option_condition_set`). A decimal comma ('1,5') is the verifier's
        (`decimal_comma`), which abstains before any reading of it is compared. `text`: read in place of the option's
        own text (another reading of it, `verifier._mc_unit_reading`)."""
        if not self.ir.options or letter not in self.ir.options:
            return None
        named = self.option_condition_set(letter, text)
        if named is not None:
            return named
        return parse_answer(self.ir.answer_shape if self.ir.answer_shape in ("set", "interval") else "value",
                            self.plain_unit_reading(self.ir.options[letter] if text is None else text), self.ns)

    # ---- unit marks ('%', '°'; final attack G1RK-3) -------------------------------------------------------------
    def angles_in_radians(self) -> bool:
        """The answer is a radian measure: its variable (the task's `var`; evaluate's `expr` when it is a lone symbol)
        enters every trigonometric function of the IR's own relations (the task's, the givens) as k*x + c with k
        rational, at least once, so it is the radian measure SymPy's sin and cos read (30° is pi/6: {30°, 150°} for
        sin x = 1/2 in trig_solve, x = 30° for x with sin(x) = 1/2 and 0 < x < pi/2 given, SA-RK-5; a count of degrees
        would enter as pi*x/180); or evaluate's expression is an inverse trigonometric function, whose value is one
        (asin(1/2) is pi/6)."""
        p = self.ir.task.params or {}
        key = "unit_marks:radians"
        if key in self.cache:
            return self.cache[key]
        self.cache[key] = False
        try:
            if isinstance(p.get("var"), str) or self.ir.task.kind == "trig_solve":
                v = self.sym(p.get("var", "x"))
            elif self.ir.task.kind == "evaluate" and isinstance(p.get("expr"), str):
                # the shape as written: asin(1/2) is evaluated to pi/6 before any reading of it
                w = parse_as_written(p["expr"], self.ns)
                if w is not None and len(w) == 1 and isinstance(w[0], (sp.asin, sp.acos, sp.atan, sp.acot, sp.asec,
                                                                         sp.acsc)):
                    self.cache[key] = True
                    return True
                e = self.expr(p["expr"])
                if not isinstance(e, sp.Symbol):
                    return False
                v = e
            else:
                return False
            rels = list(self.givens()) + [self.rel(t) for k_, t in p.items()
                                          if k_ in ("equation", "inequality", "relation") and isinstance(t, str)]
        except LeakageError:
            raise
        except Exception:  # noqa: BLE001 - not read: nothing fixes the unit
            return False
        apps = [a for r in rels if isinstance(r, sp.Basic) for a in r.atoms(*_TRIG_FUNCS) if v in a.free_symbols]
        if not apps:
            return False
        for a in apps:
            try:
                poly = sp.Poly(a.args[0], v)
            except Exception:  # noqa: BLE001 - not a polynomial in the variable
                return False
            if poly.degree() != 1 or not poly.LC().is_Rational:
                return False
        self.cache[key] = True
        return True

    def _ir_unit_marks(self) -> frozenset:
        """The unit marks the IR's own texts write (its '30°' converts to pi/6, as the claim's does)."""
        key = "unit_marks:ir"
        if key not in self.cache:
            self.cache[key] = frozenset().union(*(unit_marks(t) for t in _ir_texts(self.ir)))
        return self.cache[key]

    def counted_unit_marks(self) -> frozenset:
        """The unit marks the IR's value is PROVED to count in, so that a claim or an option that is one number with
        that mark is the plain number (`plain_unit_reading`; final attack EK 8, which replaced the reading by the IR's
        `units`: that field is free text, the extractor writes a percentage as a fraction ('%25' -> 25/100) and SymPy's
        trigonometric values are radians, so the right '%20', '180°', '45°' were INCORRECT and the wrong '%0.2' CORRECT;
        T2-RK-2, T2-OT-1):
          '%'  evaluate's expression written as a product with the factor 100 ((p2 - p1)/p1*100);
          '°'  evaluate's expression written with the factors 180 and 1/pi (asin(1/2)*180/pi); the angle() target of
               synthetic_geometry (its certificate measures in degrees); the answer's variable entering every
               trigonometric function of the IR's relations as pi*(k*x + c)/180, k rational (deg(x), (x)°,
               cos(pi*C/180) = 1/2: a count of degrees)."""
        key = "unit_marks:counted"
        if key in self.cache:
            return self.cache[key]
        marks: set[str] = set()
        p = self.ir.task.params or {}
        if self.ir.task.kind == "synthetic_geometry" and "angle(" in str(p.get("target", "")):
            marks.add("°")
        if self.ir.task.kind == "evaluate" and isinstance(p.get("expr"), str):
            try:
                w = parse_as_written(p["expr"], self.ns)
            except LeakageError:
                raise
            except Exception:  # noqa: BLE001 - not read: nothing proved
                w = None
            if w is not None and len(w) == 1:
                f = _written_factors(w[0])
                if any(isinstance(x, sp.Integer) and x == 100 for x in f):
                    marks.add("%")
                if any(isinstance(x, sp.Integer) and x == 180 for x in f) and any(
                        isinstance(x, sp.Pow) and x.base is sp.pi and x.exp == -1 for x in f):
                    marks.add("°")
        if self._trig_measure() == "degrees":
            marks.add("°")
        self.cache[key] = frozenset(marks)
        return self.cache[key]

    def _trig_measure(self) -> str | None:
        """'degrees' when the answer's variable (the task's `var`; evaluate's `expr` when it is a lone symbol) enters
        every trigonometric function of the IR's own relations, at least one, as pi*(k*x + c)/180 with k rational."""
        p = self.ir.task.params or {}
        try:
            if isinstance(p.get("var"), str) or self.ir.task.kind == "trig_solve":
                v = self.sym(p.get("var", "x"))
            elif self.ir.task.kind == "evaluate" and isinstance(p.get("expr"), str):
                v = self.expr(p["expr"])
                if not isinstance(v, sp.Symbol):
                    return None
            else:
                return None
            rels = list(self.givens()) + [self.rel(t) for k_, t in p.items()
                                          if k_ in ("equation", "inequality", "relation") and isinstance(t, str)]
        except LeakageError:
            raise
        except Exception:  # noqa: BLE001 - not read: nothing proved
            return None
        apps = [a for r in rels if isinstance(r, sp.Basic) for a in r.atoms(*_TRIG_FUNCS) if v in a.free_symbols]
        if not apps:
            return None
        for a in apps:
            try:
                poly = sp.Poly(a.args[0], v)
            except Exception:  # noqa: BLE001 - not a polynomial in the variable
                return None
            if poly.degree() != 1 or not sp.simplify(poly.LC() * 180 / sp.pi).is_Rational:
                return None
        return "degrees"

    def open_unit_marks(self, text) -> frozenset:
        """The unit marks of `text` (a claim, an option, a step; `normalize.parse.unit_marks`) whose unit the question
        does not fix: a question may count in the unit (an angle in radians: 30° is pi/6) or in plain numbers of it
        (x + 2x + 3x = 180 is 30, (p2 - p1)/p1*100 is 20), and such a mark is read both ways (`verifier._certify`,
        `verifier._mc_unit_reading`, the steps). Not a mark the IR itself writes (its own '°' converts like the
        claim's) unless its value is proved to count in that unit (`counted_unit_marks`: sin((x)°) = 1/2 for x), not
        the degrees of synthetic_geometry's angle() (its certificate measures in degrees: 70° is 70, 25 Sep 2026), not
        the degrees of a radian measure (`angles_in_radians`). A claim or an option that is one marked number in a
        counted unit was read as that number before (`plain_unit_reading`)."""
        marks = unit_marks(text)
        if not marks:
            return marks
        marks = marks - (self._ir_unit_marks() - self.counted_unit_marks())
        if "°" in marks:
            target = str((self.ir.task.params or {}).get("target", ""))
            if (self.ir.task.kind == "synthetic_geometry" and "angle(" in target) or self.angles_in_radians():
                marks = marks - {"°"}
        return marks

    def plain_unit_reading(self, text):
        """`text` read as the plain number when it is one number with a unit mark (`normalize.parse.
        single_marked_number`: '%20', '30°', '\\boxed{30^\\circ}') in a unit the IR's value is proved to count in
        (`counted_unit_marks`): '%20' is 20 for (p2 - p1)/p1*100. Any other text as it is: a mark inside an expression
        is a factor of it, and the claim with it is read both ways (`open_unit_marks`)."""
        one = single_marked_number(text)
        return one[1] if one is not None and one[0] in self.counted_unit_marks() else text

    def option_as_claim(self, letter: str):
        """The option read by the claim's own reader, which the verifier registers (`verifier._option_claim_value`:
        notation, namespace and cleaning of the claim; final attack G1RK-1); the option's own reader (`option_value`)
        where none is registered. wordproblem's check of the options against the givens read '6 cm' with no value,
        found no option satisfiable and blocked the right letter as an inconsistent IR."""
        reader = self.cache.get(OPTION_READER)
        return reader(letter) if reader is not None else self.option_value(letter)

    def option_condition_set(self, letter: str, text: str | None = None):
        """The solution set an option of a set answer names when it is written as a condition on the task's variable
        ('x > -2', 'x ≥ 1', 'x \\geq 1', '-1 < x < 1'), as `verifier._normalize_set_notation` reads such a claim; None
        for any other text. Read as a set it was {x > -2}, and the right letter was refuted against the claim (-2, oo).
        Notation only: the variable itself against a closed bound (`_names_a_set`); x**2 < 4 is solved by nobody."""
        tvar = (self.ir.task.params or {}).get("var")
        set_task = self.ir.answer_shape in ("set", "interval") or self.ir.task.kind in (
            "solve_equation", "solve_inequality", "domain_of")
        text = self.ir.options[letter] if text is None else text
        if not (set_task and isinstance(tvar, str) and isinstance(text, str)):
            return None
        try:
            from ..normalize.parse import read_condition
            rel = read_condition(text, self.ns)          # 'x < -1 or x > 1' too
            if _names_a_set(rel, self.ns.get(tvar)):
                return rel.as_set()
        except Exception:  # noqa: BLE001 - no condition: read as the answer's shape
            pass
        return None


_TRIG_FUNCS = (sp.sin, sp.cos, sp.tan, sp.cot, sp.sec, sp.csc)



def _written_factors(e) -> list:
    """The factors of a product as written (`parse_as_written`: the nested products of `a/b*100` flattened)."""
    if isinstance(e, sp.Mul):
        return [f for a in e.args for f in _written_factors(a)]
    return [e]


def _ir_texts(ir: ProblemIR) -> list[str]:
    """The IR's own texts (task parameters, givens, functions, constraints; not its options)."""
    out: list[str] = []

    def walk(o):
        if isinstance(o, str):
            out.append(o)
        elif isinstance(o, dict):
            for v in o.values():
                walk(v)
        elif isinstance(o, (list, tuple)):
            for v in o:
                walk(v)
    walk(ir.task.params or {})
    walk(list(ir.givens))
    walk([[f.expr, f.domain] for f in ir.functions])
    walk([list(v.constraints) for v in ir.vars])
    return out


# the cache key of the verifier's option reader (`Ctx.option_as_claim`)
OPTION_READER = "verifier:option_reader"
# the cache key of a certificate's declared tolerance window: {layer: the comparison with the value it proved, a
# function of a value giving True (inside), False (outside) or None}; `verifier._options_in_tolerance` reads each
# option against it once, not through every certificate again (audit of the branch, SA-RK-6)
TOLERANCE_WINDOW = "certify:tolerance_window"


def tolerance_window(ctx: "Ctx", layer: str, compare) -> None:
    """Record `layer`'s window (`TOLERANCE_WINDOW`)."""
    ctx.cache.setdefault(TOLERANCE_WINDOW, {})[layer] = compare


def make_ctx(ir: ProblemIR, seed: int = 0, timeout: float = 8.0) -> Ctx:
    return Ctx(ir=ir, ns=build_namespace(ir), seed=seed, timeout=timeout)


class Timer:
    """Context timer; `.ms` is live inside the block and frozen after exit."""

    def __enter__(self):
        self.t0 = time.perf_counter()
        self._ms = None
        return self

    def __exit__(self, *a):
        self._ms = (time.perf_counter() - self.t0) * 1000

    @property
    def ms(self) -> float:
        if self._ms is not None:
            return self._ms
        return (time.perf_counter() - self.t0) * 1000


def result(layer: str, verdict: str, confidence: float, hard: bool, evidence: dict, ms: float,
           primary: bool = False, first_bad_step: int | None = None,
           flags: list[str] | None = None) -> LayerResult:
    return LayerResult(layer=layer, verdict=verdict, confidence=float(confidence), hard=hard,
                       evidence=evidence, latency_ms=round(ms, 2), primary=primary,
                       first_bad_step=first_bad_step, flags=list(flags or []))


def unknown(layer: str, reason: str, ms: float = 0.0, evidence: dict | None = None,
            flags: list[str] | None = None) -> LayerResult:
    ev = dict(evidence or {})
    ev["reason"] = reason
    return result(layer, "unknown", 0.0, False, ev, ms, flags=flags)


def condition_unsolved(layer: str, conds, ms: float = 0.0, evidence: dict | None = None) -> LayerResult:
    """The certificate abstains: a condition on the variable (one with a trigonometric function, see
    Ctx.unsolved_conditions) cuts its domain in no closed form, and the certificate reads that domain
    as a solved set."""
    return unknown(layer, f"condition_unsolved: {[str(c) for c in conds][:3]}", ms, evidence,
                   flags=["condition_unsolved"])


def convention_counterexample(ctx: Ctx, claimed, truth, syms, n: int = 12) -> tuple[bool, dict | None]:
    """(whether a symbol of the comparison has points where a value of the problem is another value under
    the other convention (`Ctx.value_convention_region`), a point there where the two sides differ under
    BOTH readings or None). The comparisons read the sides on `domain_for`, which leaves those points
    out, so agreement there certifies nothing: a claim equal to the problem's expression on x >= 0 only
    (Abs(x) for (x**3)**(1/3)) was CORRECT (part d4a, attack A). A point where the readings differ on
    whether the sides agree (cbrt(x) for x**(1/3) at -8) decides nothing; one where both readings
    differ (Abs(-2) = 2 against -2 and 1 + √3 i) refutes the claim."""
    from ..equiv.random_point import sample_points
    from ..equiv.sets import scalar_equal
    regions = {}
    for s_ in syms:
        if self_ok(ctx, s_):
            r = ctx.value_convention_region(s_)
            try:
                empty = r.is_empty
            except Exception:  # noqa: BLE001
                empty = None
            if empty is not True:
                regions[s_] = r
    if not regions:
        return False, None
    doms = {s_: regions.get(s_, ctx.domain_for(s_) if self_ok(ctx, s_) else S.Reals) for s_ in syms}
    pts: list[dict] = []
    for v, r in regions.items():
        for c in (-1, -2, -8, sp.Rational(-1, 2), -27, -3, 1, 2):
            try:
                if r.contains(c) is sp.true:
                    pts.append({v: sp.Integer(c) if isinstance(c, int) else c})
            except Exception:  # noqa: BLE001
                continue
    try:
        pts += sample_points(doms, n, ctx.seed)
    except Exception:  # noqa: BLE001
        pass
    for pt in pts:
        full = dict(pt)
        for s_ in syms:
            if s_ not in full:
                full[s_] = sp.Integer(1) if doms[s_].contains(1) is sp.true else None
        if any(v is None for v in full.values()):
            continue
        try:
            a, b = sp.sympify(claimed).xreplace(full), sp.sympify(truth).xreplace(full)
            if a.free_symbols or b.free_symbols or a.has(sp.nan, sp.zoo) or b.has(sp.nan, sp.zoo):
                continue
            if scalar_equal(a, b) is False:
                return True, {str(k): str(v) for k, v in full.items()}
        except Exception:  # noqa: BLE001
            continue
    return True, None


def integer_bound_regions(ctx: Ctx, syms) -> dict[str, str]:
    """The problem's symbols among `syms` with points where a Sum/Product bound is not an integer
    (`Ctx.integer_bound_region`), with those points; a region not proved empty counts."""
    out = {}
    for s_ in syms:
        if not self_ok(ctx, s_):
            continue
        r = ctx.integer_bound_region(s_)
        try:
            empty = r.is_empty
        except Exception:  # noqa: BLE001
            empty = None
        if empty is not True:
            out[str(s_)] = str(r)
    return out


def self_ok(ctx: Ctx, s_) -> bool:
    return isinstance(s_, sp.Symbol) and ctx.ns.get(s_.name) == s_


def condition_not_applied(layer: str, conds, ms: float = 0.0, evidence: dict | None = None) -> LayerResult:
    """The certificate abstains: a condition on the variable names a symbol no given fixes (see
    Ctx.unapplied_conditions and Ctx.on_var), so its answer would be read on too large a domain."""
    return unknown(layer, f"condition_not_applied: {[str(c) for c in conds][:3]}", ms, evidence,
                   flags=["condition_not_applied"])


def parse_or_unknown(layer: str, fn, *args, **kw):
    """Run a parse; on ParseError return (None, LayerResult unknown)."""
    try:
        return fn(*args, **kw), None
    except ParseError as e:
        return None, unknown(layer, f"parse_error: {e}", flags=["parse_error"])
    except Exception as e:  # noqa: BLE001
        return None, unknown(layer, f"parse_error: {type(e).__name__}: {e}", flags=["parse_error"])


_OPERATIONS = (sp.Integral, sp.Sum, sp.Product, sp.Limit, sp.Derivative, sp.Subs)


def _names_a_set(rel, v) -> bool:
    """Is `rel` a condition that names a set of the symbol `v` by notation alone: `v` itself against a bound (x > -2,
    1 <= x), or an and/or of such (-1 < x < 1)? A bound naming another symbol has no set of `v` (`as_set` refuses it)."""
    if isinstance(rel, (sp.And, sp.Or)):
        return all(_names_a_set(a, v) for a in rel.args)
    return isinstance(rel, sp.core.relational.Relational) and v in (rel.lhs, rel.rhs)


def decimal_comma(text) -> bool:
    """'1,5' with no bracket around it: 3/2 in Turkish, the pair (1, 5) in the structured syntax. Reading it either
    way would be a guess (principle 3)."""
    return isinstance(text, str) and not re.search(r"[{}\[\]()]", text) and re.search(r"\d,\d", text) is not None


def _is_label(src: str) -> bool:
    """A bare name the as-written reading does not take: one the namespace binds to a function or a class, not to a
    value (`P` the permutation count, `S` SymPy's registry, `C`, `det`, `sqrt`, `Sum`; a name bound to a value, E,
    pi, zoo or a declared symbol, is read as written and never comes here, an unknown one is read by nobody). In a
    list of points or of outcomes ('P', 'Q', 'R'; 'S', 'K') it is a label with no value, so no definedness rests on
    it; the value reading took it as that function and the problem was "undecided" (attack on d4f round 2, RK-1)."""
    return src.strip().isidentifier()


def _texts(v) -> list[str]:
    """The texts of a task parameter: itself, or those in its lists and dicts (a point, a center, the initial
    values of a recurrence, the bounds of a count: review of d4f, YO-6)."""
    if isinstance(v, str):
        return [v]
    if isinstance(v, dict):
        return [t for x in v.values() for t in _texts(x)]
    if isinstance(v, (list, tuple)):
        return [t for x in v for t in _texts(x)]
    return []


def closed_binding(rel) -> tuple[sp.Symbol, Any] | None:
    """`s = c` or `c = s`, with `c` a finite real number and no operation left in it: the relation
    pins the symbol `s` to that one value. None for any other relation (`a**2 = 16`, `a + 1 = 5`)."""
    if not isinstance(rel, sp.Eq):
        return None
    for s_, c in ((rel.lhs, rel.rhs), (rel.rhs, rel.lhs)):
        if isinstance(s_, sp.Symbol) and isinstance(c, sp.Expr) and not c.free_symbols \
                and not c.has(*_OPERATIONS) and c.is_real is True:    # a real number is finite (not oo)
            return s_, c
    return None
