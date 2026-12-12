"""A target-value certificate that needs no complete solution set (DECISIONS §109).

`evaluate` with givens asks for the value of a target t at the solutions of the givens. The algebra route solves the
system and proves the solution list complete; when it cannot (a periodic equation, a positive-dimensional system, a
function SymPy does not solve), no layer certified that t takes ONE value at every admissible solution. This module
certifies that without listing the solutions:

1. Relaxation. Every given equation and the target are rewritten into rational functions of the unknowns and of
   fresh "atom" symbols, by rewrites that are exact at every admissible point (where the problem's expressions are
   real and defined): tan = sin/cos (same argument, so the denominator is the original's definedness), the trig
   expansion of sin/cos (identities), factorial(m + j) = factorial(m + j0)·(m + j0 + 1)···(m + j) (j ≥ j0, the
   smallest offset written), binomial(n, k) with a literal k as its polynomial, b**e with a positive rational base as a
   power of p**(m/L) per prime p of b, an even root u**(1/q) as r with r**q = u, |u| as a with a**2 = u**2, the
   polynomial held integral as P(b) - P(a). A remaining function of the unknowns is an opaque atom (no relation), a
   closed constant that is not rational is a free symbol (a radical of a positive rational with its defining
   polynomial). Each atom stands for a real number at an admissible point and satisfies the relations added, so every
   admissible point maps to a point of the relaxed variety: what holds on the whole (complex) relaxed variety holds at
   every admissible point. A free symbol for pi holds for every value of it, the true one included.
2. Existence. A witness: an exact point SymPy finds (a parametric solution instantiated, a periodic one shifted by a
   period), checked exactly at the ORIGINAL givens, inequalities, domains and written conditions. Without one the
   givens may have no real instance, and a value "certified" on an empty set is vacuous (sin x + cos x = 2 makes
   sin x·cos x = 3/2 on the complex variety): no witness, no verdict. The witness gives the candidate value c0.
3. Uniqueness, two routes (each a proof, the first that succeeds decides):
   - radical membership: D·(P - c0·Q) in the radical of the ideal of the relaxed equations (Rabinowitsch: 1 in
     <I, 1 - z·D·(P - c0·Q)>), D the product of the denominators and atoms nonzero at admissible points, t = P/Q;
   - elimination: the ideal <I, T·Q - P, 1 - z·D> meets Q[T] in a nonzero m(T); every admissible value of t is a real
     root of m; each real root other than c0 is excluded by a sign of t on the admissible region (signs of the
     unknowns from their domains, of the atoms from their kind: sin x > 0 on 0 < x < pi, exp > 0, ...) or, for a
     target linear in one unknown, by that unknown's domain. Any root left that is not c0: no verdict.
   Both also need Q nonzero at every admissible point (each irreducible factor of Q signed, or with no common zero
   with the relaxed variety off D = 0): a target undefined at an admissible point has no single value.
Everything algebraic runs in the sandbox worker under a time limit; a time-out is an abstention. Inexact input
(a Float), an odd root of a base that may be negative (a convention), a held form other than a polynomial integral,
a symbol the IR does not declare, and a target atom that needs a definedness condition the givens do not carry:
abstention.

The review of §109 (DECISIONS §111): (F1) a binomial/factorial-family term with a symbol whose convention region
(§80) is not empty is an abstention (`_convention_rewrite`): the factorial ratio of binomial(n, k) holds only for
0 <= k <= n, not where C(n, k) is read as 0; a literal k over a symbol whose domain and convention region are natural
numbers is exact under every reading and stays (`_exact_on_conventions`). (F2) The admissible set is the givens' own
(`Ctx.target_is_a_requirement`: the target's written conditions are not in `domain_for`), and every written
definedness condition of the target (`Ctx.target_conditions`, as written, inside sin/cos arguments too) is proved at
every admissible point (`_target_conditions`, then `_definedness_proved` on the givens' relaxation without the
relations and signs only the target's root and |u| atoms carry), else `target_undefined_somewhere`. (F3) The witness
search stops at a deadline of `_WITNESS_DEADLINE_TIMEOUTS` sandbox time limits and after `_MAX_UNDECIDED_STREAK`
candidates in a row that no exact check decided."""
from __future__ import annotations

import itertools
import time
from math import lcm
from typing import Any

import sympy as sp
from sympy import S
from sympy.functions.elementary.trigonometric import TrigonometricFunction

from ..sandbox import run as sb_run


class Abstain(Exception):
    pass


# functions of the unknowns that are real and defined at every real argument: an atom of these in the target needs
# no condition from the givens
_TOTAL = (sp.sin, sp.cos, sp.exp, sp.Abs, sp.atan, sp.sinh, sp.cosh, sp.tanh, sp.floor, sp.ceiling)
_MAX_WITNESS_TRIES = 40
# the witness search (DECISIONS §111): a total deadline of this many sandbox time limits, and a stop after this many
# candidates in a row that no exact check decided (one candidate's checks are sequential sandbox calls in the main
# process: 40 of them took 525 s on sec(x)**2 = 7/5 and found no witness)
_WITNESS_DEADLINE_TIMEOUTS = 3
_MAX_UNDECIDED_STREAK = 4
_SMALL_VALUES = [S(1), S(2), S(3), S(1) / 2, S(5), S(-1), S(-2), S(1) / 3, S(7), S(10)]


# ---------------------------------------------------------------------------
# relaxation (pure; called inside the sandbox worker)
# ---------------------------------------------------------------------------
class _Relaxer:
    def __init__(self, unknowns, domains: dict):
        self.unknowns = set(unknowns)
        self.domains = domains
        self.atoms: dict[Any, sp.Symbol] = {}
        self.kind: dict[sp.Symbol, str] = {}          # 'unknown'-free atom kinds: sin cos exp fact root abs fn const rad
        self.arg: dict[sp.Symbol, Any] = {}            # sin/cos atom -> its argument
        self.value: dict[sp.Symbol, Any] = {}          # const atom -> its true value
        self.rels: list = []                           # relations (expressions = 0) the atoms satisfy
        self.nonzero: list = []                        # atoms nonzero at every admissible point
        self.partial: set = set()                      # atoms that carry a definedness condition
        self.exp_den: dict[tuple, int] = {}            # (prime, m) -> lcm of exponent denominators
        self.fact_min: dict[Any, int] = {}             # factorial family m -> smallest offset
        # the target's phase (DECISIONS §111): a root or |u| atom first written by the target or by one of its
        # definedness conditions holds its relation (r**q*den = num, a**2*den**2 = num**2) and its sign only where
        # the target is defined, so the proofs of the target's definedness do not read either
        self.unsafe = False
        self.unsafe_rels: list = []
        self.unsafe_atoms: set = set()
        self._n = 0

    def _new(self, key, kind: str, name: str):
        if key in self.atoms:
            return self.atoms[key]
        self._n += 1
        a = sp.Dummy(f"{name}{self._n}")
        self.atoms[key] = a
        self.kind[a] = kind
        return a

    # --- exact rewrites in the original symbols -----------------------------------
    def rewrite(self, e):
        from ..normalize.parse import HELD_FORMS, HeldIntegral
        from ._z3bridge import Unsupported, polynomial_integral
        if e.has(sp.Float):
            raise Abstain("inexact_number")
        if e.has(sp.I) or e.has(sp.zoo, sp.oo, -sp.oo, sp.nan):
            raise Abstain("non_real_or_infinite_constant")
        if e.has(*HELD_FORMS):
            def held(h):
                try:
                    return polynomial_integral(h)
                except Unsupported as ex:
                    raise Abstain(f"held_form: {ex}")
            e = e.replace(lambda n: isinstance(n, HeldIntegral), held)
            if e.has(*HELD_FORMS):
                raise Abstain("held_form")
        e = e.replace(sp.tan, lambda a: sp.sin(a) / sp.cos(a)).replace(sp.cot, lambda a: sp.cos(a) / sp.sin(a))
        e = e.replace(sp.sec, lambda a: 1 / sp.cos(a)).replace(sp.csc, lambda a: 1 / sp.sin(a))
        e = sp.expand_trig(e)

        def binom(n, k):
            if k.is_Integer and k >= 0:
                return sp.expand_func(sp.binomial(n, k))
            return sp.factorial(n) / (sp.factorial(k) * sp.factorial(n - k))
        e = e.replace(sp.binomial, binom)
        return e

    @staticmethod
    def invert_log(e):
        """An equation e = 0 whose numerator is a*log(R) + b once its logarithms are combined (a, b closed, a != 0):
        R - exp(-b/a). Exact at an admissible point: every logarithm written there has a positive argument (a real
        logarithm is defined nowhere else), so the combined one is their sum and R > 0, and log is injective."""
        if not any(isinstance(n, sp.log) and n.free_symbols for n in sp.preorder_traversal(e)):
            return e
        num, den = sp.fraction(sp.together(e))
        # no expand afterwards: with positive symbols it would split log(x*y/32) again
        c = sp.logcombine(num, force=True)
        logs = [n for n in c.atoms(sp.log) if n.free_symbols]
        if len(logs) != 1:
            return e
        L = logs[0]
        terms = sp.Add.make_args(c)
        a = sp.Add(*[t / L for t in terms if t.has(L)])
        b = sp.Add(*[t for t in terms if not t.has(L)])
        if a.has(L) or a.free_symbols or b.free_symbols or a == 0:
            return e
        from ..equiv.numeric import certified_sign
        if certified_sign(a) not in (1, -1):
            return e
        return L.args[0] - sp.exp(-b / a)

    def scan(self, e, givens: bool):
        """Exponent denominators per (prime, direction) and the smallest written factorial offset per family."""
        for n in sp.preorder_traversal(e):
            if isinstance(n, sp.factorial) and n.args[0].free_symbols:
                j, m = _int_offset(n.args[0])
                if givens:
                    self.fact_min[m] = min(self.fact_min.get(m, j), j)
                elif m not in self.fact_min or j < self.fact_min[m]:
                    # a factorial of the target below every one the givens write: its definedness is not theirs
                    raise Abstain("target_factorial_not_in_givens")
            b = _exp_parts(n)
            if b is not None:
                base, ex = b
                for p, r in _exp_factors(base, ex):
                    key = (p, r[1])
                    self.exp_den[key] = lcm(self.exp_den.get(key, 1), int(sp.Rational(r[0]).q))

    # --- the walk ------------------------------------------------------------------
    def walk(self, e):
        if e.is_Rational:
            return e
        if isinstance(e, sp.Symbol):
            if e in self.unknowns:
                return e
            raise Abstain(f"undeclared_symbol: {e}")
        if not e.free_symbols:
            return self._const(e)
        if isinstance(e, sp.Add):
            return sp.Add(*[self.walk(a) for a in e.args])
        if isinstance(e, sp.Mul):
            return sp.Mul(*[self.walk(a) for a in e.args])
        b = _exp_parts(e)
        if b is not None:
            base, ex = b
            out = S.One
            for p, (k, m) in _exp_factors(base, ex):
                L = self.exp_den[(p, m)]
                w = self._new(("exp", p, m), "exp", "w")
                self.nonzero.append(w)
                out *= w ** int(k * L)
            const = _exp_const(base, ex)
            return out * (self.walk(const) if const is not None else S.One)
        if isinstance(e, sp.Pow):
            base, ex = e.args
            if ex.is_Integer:
                return self.walk(base) ** ex
            if ex.is_Rational:
                if ex.q % 2 == 1 and base.is_nonnegative is not True:
                    raise Abstain(f"odd_root_convention: {e}")
                r = self._new(("root", base, ex.q), "root", "r")
                if r not in self.partial:
                    self.partial.add(r)
                    num, den = sp.fraction(sp.together(self.walk(base)))
                    self._rel(sp.expand(r ** ex.q * den - num), r)
                return r ** ex.p
            a = self._new(("fn", e), "fn", "f")
            self.partial.add(a)
            return a
        if isinstance(e, (sp.sin, sp.cos)):
            arg = e.args[0]
            s = self._new(("sin", arg), "sin", "s")
            c = self._new(("cos", arg), "cos", "c")
            if s not in self.arg:
                self.arg[s] = self.arg[c] = arg
                self.rels.append(s ** 2 + c ** 2 - 1)
            return s if isinstance(e, sp.sin) else c
        if isinstance(e, sp.Abs):
            a = self._new(("abs", e.args[0]), "abs", "a")
            if a not in self.arg:
                self.arg[a] = e.args[0]
                num, den = sp.fraction(sp.together(self.walk(e.args[0])))
                self._rel(sp.expand(a ** 2 * den ** 2 - num ** 2), a)
            return a
        if isinstance(e, sp.factorial):
            j, m = _int_offset(e.args[0])
            j0 = self.fact_min.get(m)
            if j0 is None or j < j0:
                raise Abstain("factorial_family_unscanned")
            f = self._new(("fact", m), "fact", "F")
            self.nonzero.append(f)
            self.partial.add(f)
            return f * sp.Mul(*[self.walk(m + i) for i in range(j0 + 1, j + 1)])
        if isinstance(e, sp.Piecewise) or isinstance(e, sp.core.relational.Relational) or isinstance(e, sp.Set):
            raise Abstain(f"unsupported_form: {type(e).__name__}")
        a = self._new(("fn", e), "fn", "f")
        if not isinstance(e, _TOTAL):
            self.partial.add(a)
        return a

    def _rel(self, r, atom):
        """A relation of a root or |u| atom: valid where its argument is defined (see `unsafe`)."""
        self.rels.append(r)
        if self.unsafe:
            self.unsafe_rels.append(r)
            self.unsafe_atoms.add(atom)

    def _const(self, e):
        if e.is_Rational:
            return e
        if isinstance(e, (sp.Add, sp.Mul)):
            return e.func(*[self._const(a) for a in e.args])
        if isinstance(e, sp.Pow) and e.exp.is_Integer:
            return self._const(e.base) ** e.exp
        if isinstance(e, sp.Pow) and e.base.is_Rational and e.base > 0 and e.exp.is_Rational:
            w = self._new(("rad", e.base, e.exp.q), "rad", "q")
            if w not in self.value:
                self.value[w] = sp.Pow(e.base, sp.Rational(1, e.exp.q))
                self.rels.append(w ** e.exp.q - e.base)
                self.nonzero.append(w)
            return w ** e.exp.p
        if isinstance(e, sp.exp) and e.args[0].is_Integer:
            return self._const(S.Exp1) ** e.args[0]
        if e.has(sp.I) or (isinstance(e, sp.Pow) and not e.exp.is_Integer and e.base.is_negative):
            # (-8)**(1/3): the real root or the principal value, a convention
            raise Abstain("non_real_or_convention_constant")
        key = ("const", e)
        if key not in self.atoms:
            from ..equiv.numeric import certified_sign
            if certified_sign(e) not in (1, -1, 0):
                raise Abstain(f"constant_not_certified_real: {e}")
        a = self._new(key, "const", "k")
        self.value[a] = e
        return a

    # --- signs on the admissible region -----------------------------------------------
    def sign_of_defined(self, v) -> str | None:
        """`sign_of_symbol` for the proofs of the target's definedness: no sign for an atom only the target writes."""
        return None if v in self.unsafe_atoms else self.sign_of_symbol(v)

    def sign_of_symbol(self, v) -> str | None:
        """'+' (> 0), '0+' (>= 0), '-', '0-' at every admissible point, or None."""
        if v in self.unknowns:
            return _set_sign(self.domains.get(v))
        k = self.kind.get(v)
        if k in ("exp", "fact"):
            return "+"
        if k in ("root", "abs"):
            return "0+"
        if k in ("rad", "const"):
            from ..equiv.numeric import certified_sign
            s = certified_sign(self.value[v])
            return {1: "+", -1: "-"}.get(s)
        if k in ("sin", "cos"):
            arg = self.arg[v]
            if arg in self.unknowns:
                return _trig_sign(k, self.domains.get(arg))
        return None


def _int_offset(arg):
    """arg = m + j with j an integer constant: (j, m)."""
    c, m = sp.sympify(arg).as_coeff_Add()
    if c.is_Integer:
        return int(c), m
    return 0, arg


def _exp_parts(e):
    """(base, exponent) of an exponential with a positive constant base and an exponent in the unknowns, or None."""
    if isinstance(e, sp.exp) and e.args[0].free_symbols:
        return S.Exp1, e.args[0]
    if isinstance(e, sp.Pow) and e.exp.free_symbols and not e.base.free_symbols:
        if e.base is S.Exp1 or (e.base.is_Rational and e.base > 0 and e.base != 1):
            return e.base, e.exp
    return None


def _exp_split(ex):
    """exponent = k*m + c with m primitive in the unknowns (sign normalised) and c closed: (k, m, c)."""
    var = sp.Add(*[a for a in sp.Add.make_args(sp.expand(ex)) if a.free_symbols])
    const = sp.expand(ex) - var
    k, m = var.as_content_primitive()
    if m.could_extract_minus_sign():
        k, m = -k, -m
    return k, m, const


def _exp_factors(base, ex):
    """[(prime, (rational exponent coefficient, direction m))] of base**(k*m)."""
    k, m, _ = _exp_split(ex)
    if base is S.Exp1:
        return [(S.Exp1, (sp.Rational(k), m))]
    out = []
    for p, a in sp.factorint(base.p).items():
        out.append((sp.Integer(p), (sp.Rational(k) * a, m)))
    for p, a in sp.factorint(base.q).items():
        out.append((sp.Integer(p), (-sp.Rational(k) * a, m)))
    return out


def _exp_const(base, ex):
    _, _, c = _exp_split(ex)
    if c == 0:
        return None
    return sp.Pow(base, c)


def _set_sign(dom) -> str | None:
    if dom is None:
        return None
    try:
        for s, iv in (("+", sp.Interval.open(0, sp.oo)), ("0+", sp.Interval(0, sp.oo)),
                      ("-", sp.Interval.open(-sp.oo, 0)), ("0-", sp.Interval(-sp.oo, 0))):
            if dom.is_subset(iv) is True:
                return s
    except Exception:  # noqa: BLE001
        return None
    return None


def _trig_sign(kind: str, dom) -> str | None:
    """sin/cos of an unknown whose domain lies in one half-period where the function keeps its sign."""
    if dom is None:
        return None
    pi = sp.pi
    spans = {"sin": [("+", 0, pi), ("-", pi, 2 * pi), ("-", -pi, 0)],
             "cos": [("+", -pi / 2, pi / 2), ("-", pi / 2, 3 * pi / 2), ("+", 3 * pi / 2, 5 * pi / 2)]}[kind]
    try:
        for s, lo, hi in spans:
            if dom.is_subset(sp.Interval.open(lo, hi)) is True:
                return s
    except Exception:  # noqa: BLE001
        return None
    return None


_MUL = {("+", "+"): "+", ("+", "0+"): "0+", ("0+", "0+"): "0+", ("-", "-"): "+", ("-", "0-"): "0+",
        ("0-", "0-"): "0+", ("+", "-"): "-", ("+", "0-"): "0-", ("0+", "-"): "0-", ("0+", "0-"): "0-"}


def _mul(a, b):
    if a is None or b is None:
        return None
    return _MUL.get((a, b)) or _MUL.get((b, a))


def _poly_sign(expr, gens, sign_of) -> str | None:
    """Sign of a polynomial on the admissible region from the signs of its variables, term by term: every term >= 0
    and one > 0 gives '+', and so on. None when the terms do not share a sign."""
    try:
        p = sp.Poly(sp.expand(expr), *gens)
    except Exception:  # noqa: BLE001
        return None
    if p.is_zero:
        return None
    signs = []
    for mon, c in p.terms():
        s = "+" if c > 0 else "-"
        for v, k in zip(gens, mon):
            if k == 0:
                continue
            sv = sign_of(v)
            if k % 2 == 0:
                sv = "+" if sv in ("+", "-") else "0+"
            s = _mul(s, sv)
            if s is None:
                return None
        signs.append(s)
    if all(s in ("+", "0+") for s in signs):
        return "+" if "+" in signs else "0+"
    if all(s in ("-", "0-") for s in signs):
        return "-" if "-" in signs else "0-"
    return None


def _const_or_poly_sign(e, ring, sign_of):
    if not e.free_symbols:
        return "+" if e > 0 else "-" if e < 0 else None
    return _poly_sign(e, ring, sign_of)


def _ratio_sign(p_sign, q_sign):
    if q_sign not in ("+", "-"):
        return None
    return _mul(p_sign, q_sign)


def _num_den(e):
    num, den = sp.fraction(sp.together(e))
    return sp.expand(num), sp.expand(den)


def _is_one(G) -> bool:
    return list(G.exprs) == [1]


def _empty(polys, ring, consts, values) -> bool:
    """No common zero of `polys` whose constant symbols take their true values. Without constants: the Groebner basis
    is [1]. With them, a basis element in the constants alone that is certified nonzero at their true values also
    proves it (the fibre over the true constants is empty): tan x = pi makes sin x - cos x = cos x*(pi - 1) nonzero,
    though it vanishes where the free symbol is 1."""
    others = [v for v in ring if v not in consts]
    if not consts:
        return _is_one(sp.groebner(polys, *ring, order="grevlex", domain=sp.QQ))
    G = sp.groebner(polys, *others, *consts, order="lex", domain=sp.QQ)
    if _is_one(G):
        return True
    from ..equiv.numeric import certified_sign
    for g in G.exprs:
        if g.free_symbols and g.free_symbols <= set(consts) and certified_sign(g.xreplace(values)) in (1, -1):
            return True
    return False


def _proved_nonzero(f, gens, ring_gens, D, sign_of, consts=(), values=None) -> bool:
    """f nonzero at every admissible point: every irreducible factor signed strictly (or a constant certified
    nonzero), or with no common zero with the relaxed variety off D = 0 at the true constants."""
    from ..equiv.numeric import certified_sign
    _, facs = sp.factor_list(f, *ring_gens)
    z = sp.Dummy("z")
    for q, _m in facs:
        if not q.free_symbols & set(ring_gens):
            continue
        if _poly_sign(q, ring_gens, sign_of) in ("+", "-"):
            continue
        if q.free_symbols <= set(consts) and certified_sign(q.xreplace(values or {})) in (1, -1):
            continue
        if not _empty(gens + [q, 1 - z * D], [*ring_gens, z], list(consts), values or {}):
            return False
    return True


def certify_worker(eqs, target, value, unknowns, domains, conds=()):
    """Sandbox worker: is `value` the only value of `target` at the admissible points of `eqs`? Returns
    (True, route, evidence) when proved, (False, reason, evidence) otherwise. `value` is the target at an exact
    admissible witness the caller checked. `conds`: the target's definedness conditions as written that the caller
    left to the algebra; each must be proved at every admissible point (`_definedness_proved`), else
    `target_undefined_somewhere` (DECISIONS §111). Pure algebra on the relaxation (module docstring)."""
    ev: dict[str, Any] = {}
    R = _Relaxer(unknowns, domains)
    try:
        written = set()
        for e in eqs:
            written |= {n for n in sp.preorder_traversal(e) if isinstance(n, sp.binomial) and n.free_symbols}
        if any(isinstance(n, sp.binomial) and n.free_symbols and n not in written
               for n in sp.preorder_traversal(sp.sympify(target))):
            # its polynomial would drop the condition 0 <= k <= n the givens do not carry
            raise Abstain("target_binomial_not_in_givens")
        g_rw = [R.invert_log(R.rewrite(sp.expand(e.lhs - e.rhs))) for e in eqs]
        t_rw = R.rewrite(sp.sympify(target))
        v_rw = R.rewrite(sp.sympify(value))
        for e in g_rw:
            R.scan(e, givens=True)
        R.scan(t_rw, givens=False)
        c_pre = [_rewrite_condition(R, c) for c in conds]
        gens, dens = [], []
        for e in g_rw:
            num, den = _num_den(R.walk(e))
            if num != 0:
                gens.append(num)
            dens.append(den)
        given_atoms = set(R.atoms.values())
        n_given_rels = len(R.rels)
        # the target's phase: its definedness conditions, then the target (see _Relaxer.unsafe)
        R.unsafe = True
        c_rw = [_walk_condition(R, cr) for cr in c_pre]
        tr = R.walk(t_rw)
        target_partial = {a for a in R.partial if a not in given_atoms}
        if target_partial:
            # an atom with a definedness condition (an even root, log, ...) only the target writes: the givens do
            # not make it defined at every admissible point
            raise Abstain("target_atom_not_defined_by_givens")
        vr = R.walk(v_rw)
        if vr.free_symbols & (R.unknowns | {a for a, k in R.kind.items() if k not in ("const", "rad")}):
            raise Abstain("value_not_closed")
    except Abstain as ex:
        return False, f"relaxation: {ex}", ev
    gens = [g for g in gens + [sp.expand(r) for r in R.rels] if g != 0]
    consts = sorted([a for a, k in R.kind.items() if k == "const"], key=str)
    others = sorted([a for a in R.atoms.values() if a not in consts], key=str)
    ring = sorted(R.unknowns, key=str) + others + consts
    # every ring variable nonzero at the admissible points saturates too (a positive unknown, an unknown whose domain
    # leaves out 0, pi): otherwise the component y = 0 of pi*x**2 = 4*pi*y**2 (y > 0) projects onto every value of x/y
    nz = list(R.nonzero)
    for v in ring:
        if v in nz:
            continue
        if R.sign_of_symbol(v) in ("+", "-"):
            nz.append(v)
        elif v in R.unknowns and domains.get(v) is not None:
            from .domain import in_domain
            if in_domain(domains[v], 0) is False:
                nz.append(v)
    D = sp.expand(sp.Mul(*dens) * sp.Mul(*nz))
    P, Q = _num_den(tr)
    ev["relaxed_equations"] = [str(g) for g in gens]
    ev["relaxed_target"] = f"({P})/({Q})"
    if not gens:
        return False, "no_relaxed_equation", ev
    z = sp.Dummy("z")
    sign_of = R.sign_of_symbol
    if _empty(gens + [1 - z * D], [*ring, z], consts, R.value):
        return False, "relaxed_system_inconsistent", ev
    # the target defined at EVERY admissible point (DECISIONS §111): each condition proved on the givens' relaxation
    # alone (the relations of the givens' atoms and the total ones, never a relation or a sign only the target's
    # atoms carry: |tan x| as a**2*cos**2 = sin**2 has no point where cos x = 0, and would hide that pole)
    unsafe = {sp.expand(r) for r in R.unsafe_rels} - {sp.expand(r) for r in R.rels[:n_given_rels]}
    gens_def = [g for g in gens if g not in unsafe]
    for c, cw in zip(conds, c_rw):
        if not _definedness_proved(cw, gens_def, ring, D, R.sign_of_defined, consts, R.value):
            ev["target_condition_not_proved"] = str(c)
            return False, f"target_undefined_somewhere: {c}", ev
    if not _proved_nonzero(Q, gens, ring, D, sign_of, consts, R.value):
        return False, "target_denominator_may_vanish", ev
    vn, vd = _num_den(vr)
    if vd.free_symbols:
        from ..equiv.numeric import certified_sign
        if certified_sign(vd.xreplace(R.value)) not in (1, -1):
            return False, "value_denominator_undecided", ev
    f = sp.expand(P * vd - vn * Q)
    if f == 0:
        ev["route"] = "identity"
        return True, "target_identically_value", ev
    if _empty(gens + [1 - z * D * f], [*ring, z], consts, R.value):
        ev["route"] = "radical_membership"
        return True, "radical_membership", ev
    # elimination: the values of the target at the relaxed points are roots of m(T)
    T = sp.Dummy("T")
    G2 = sp.groebner(gens + [T * Q - P, 1 - z * D], z, *(sorted(R.unknowns, key=str) + others), T, *consts,
                     order="lex", domain=sp.QQ)
    cands = [g for g in G2.exprs if T in g.free_symbols and not (g.free_symbols - {T} - set(consts))]
    if not cands:
        return False, "target_not_determined_by_relaxed_equations", ev
    m = min(cands, key=lambda g: (sp.degree(g, T), sp.count_ops(g)))
    ev["elimination_polynomial"] = str(m)
    roots = _real_roots(m, T, R.value)
    if roots is None:
        return False, "elimination_roots_undecided", ev
    ev["elimination_real_roots"] = [str(r) for r in roots]
    from ..equiv.numeric import exact_equal, certified_sign
    t_sign = _ratio_sign(_const_or_poly_sign(P, ring, sign_of), _const_or_poly_sign(Q, ring, sign_of))
    lin = _linear_in_one_unknown(tr, R.unknowns)
    found = False
    for r in roots:
        eq = exact_equal(r, value)
        if eq is True:
            found = True
            continue
        if eq is None:
            return False, f"root_undecided_against_value: {r}", ev
        if t_sign is not None:
            s = certified_sign(r)
            if s is not None and ((t_sign == "+" and s <= 0) or (t_sign == "0+" and s < 0)
                                  or (t_sign == "-" and s >= 0) or (t_sign == "0-" and s > 0)):
                continue
        if lin is not None:
            from .domain import in_domain
            v_, a_, b_ = lin
            if in_domain(domains.get(v_, S.Reals), (r - b_) / a_) is False:
                continue
        return False, f"other_value_not_excluded: {r}", ev
    if not found:
        return False, "value_not_a_root", ev
    ev["route"] = "elimination"
    ev["target_sign"] = t_sign
    return True, "elimination", ev


# ---------------------------------------------------------------------------
# the target's definedness (DECISIONS §111)
# ---------------------------------------------------------------------------
_REL_FLIP = {sp.StrictLessThan: sp.StrictGreaterThan, sp.LessThan: sp.GreaterThan}


def _rewrite_condition(R, c):
    """A definedness condition rewritten and scanned (before any walk: the scan fixes the exponent denominators the
    walk reads): ('and'|'or', parts) or (op, g) with op one of '!=', '>', '>=' for g op 0. Raises Abstain on a form
    it does not read."""
    if isinstance(c, (sp.And, sp.Or)):
        return ("and" if isinstance(c, sp.And) else "or", [_rewrite_condition(R, a) for a in c.args])
    if isinstance(c, (sp.StrictLessThan, sp.LessThan)):
        c = _REL_FLIP[type(c)](c.rhs, c.lhs, evaluate=False)
    op = {sp.Ne: "!=", sp.StrictGreaterThan: ">", sp.GreaterThan: ">="}.get(type(c))
    if op is None:
        raise Abstain(f"definedness_condition_unread: {c}")
    g = R.rewrite(sp.expand(c.lhs - c.rhs))
    R.scan(g, givens=False)
    return (op, g)


def _walk_condition(R, cr):
    """The rewritten condition in relaxed form: ('and'|'or', parts) or (op, N, Dn) for N/Dn op 0."""
    if cr[0] in ("and", "or"):
        return (cr[0], [_walk_condition(R, a) for a in cr[1]])
    N, Dn = _num_den(R.walk(cr[1]))
    return (cr[0], N, Dn)


def _definedness_proved(cw, gens, ring, D, sign_of, consts, values) -> bool:
    """The relaxed condition holds at every point of the relaxed variety of `gens` off D = 0 that comes from an
    admissible point where the condition's own subexpressions are defined (their conditions are proved apart):
    a sign from the signs of the variables, no common zero (!=), or every real value of N/Dn on the variety (the
    real roots of the elimination polynomial m(T), each a real value an admissible point can give) satisfies it."""
    from ..equiv.numeric import certified_sign
    if cw[0] in ("and", "or"):
        parts = [_definedness_proved(p, gens, ring, D, sign_of, consts, values) for p in cw[1]]
        return all(parts) if cw[0] == "and" else any(parts)
    op, N, Dn = cw
    if N == 0:
        return op == ">="
    if not (N.free_symbols & set(ring)) and not (Dn.free_symbols & set(ring)):
        s = certified_sign((N / Dn).xreplace(values))
        return s in ((1, -1) if op == "!=" else (1,) if op == ">" else (1, 0))
    sn = _const_or_poly_sign(N, ring, sign_of)
    sd = _const_or_poly_sign(Dn, ring, sign_of)
    s = _ratio_sign(sn, sd)
    if op == "!=" and s in ("+", "-"):
        return True
    if op == ">" and s == "+":
        return True
    if op == ">=" and s in ("+", "0+"):
        return True
    if op == "!=" and _proved_nonzero(N, gens, ring, D, sign_of, consts, values):
        return True
    # elimination: every real value of the condition's expression on the variety
    T, z = sp.Dummy("T"), sp.Dummy("z")
    try:
        G = sp.groebner(gens + [T * Dn - N, 1 - z * D * Dn], z, *[v for v in ring if v not in consts], T, *consts,
                        order="lex", domain=sp.QQ)
    except Exception:  # noqa: BLE001
        return False
    if _is_one(G):
        return True
    cands = [g for g in G.exprs if T in g.free_symbols and not (g.free_symbols - {T} - set(consts))]
    if not cands:
        return False
    m = min(cands, key=lambda g: (sp.degree(g, T), sp.count_ops(g)))
    roots = _real_roots(m, T, values)
    if roots is None:
        return False
    for r in roots:
        sr = certified_sign(r)
        if sr not in ((1, -1) if op == "!=" else (1,) if op == ">" else (1, 0)):
            return False
    return True


def _linear_in_one_unknown(tr, unknowns):
    """(v, a, b) when the relaxed target is a*v + b, v an unknown, a, b rational."""
    fs = tr.free_symbols
    if len(fs) != 1:
        return None
    v = next(iter(fs))
    if v not in unknowns:
        return None
    try:
        p = sp.Poly(tr, v)
    except Exception:  # noqa: BLE001
        return None
    if p.degree() != 1 or not all(c.is_Rational for c in p.all_coeffs()):
        return None
    a, b = p.all_coeffs()
    return v, a, b


def _real_roots(m, T, values):
    """Every real root of m(T, constants) at the constants' true values, exactly; None when not proved complete."""
    from ..equiv.numeric import certified_sign, NONREAL
    mt = sp.expand(m.xreplace(values))
    p = sp.Poly(mt, T)
    if p.degree() < 1:
        return None
    if certified_sign(p.LC()) not in (1, -1):
        return None
    if p.domain.is_Exact and (p.domain.is_ZZ or p.domain.is_QQ):
        return list(dict.fromkeys(p.real_roots()))
    rts = sp.roots(p)
    if sum(rts.values()) != p.degree():
        return None
    out = []
    for r in rts:
        s = certified_sign(sp.im(r))
        if s == 0:
            out.append(sp.re(r) if sp.im(r) != 0 else r)
        elif s in (1, -1, NONREAL):
            continue
        else:
            return None
    return out


# ---------------------------------------------------------------------------
# the caller side (main process): the witness, then the worker
# ---------------------------------------------------------------------------
def _witness_candidates(ctx, eqs, syms, timeout, ev) -> list[dict]:
    """Exact candidate points: SymPy's solutions of the givens (and of their exact rewrite when it cannot solve
    them), free parameters and unknowns no solution names filled with small values, and points of a variable that
    occurs only inside trigonometric functions shifted by multiples of pi. Every candidate is checked by the caller:
    a wrong one costs time, never a verdict."""
    sols = []
    cached = ctx.cache.get("target_value:givens_solve")
    if cached is not None:
        ok, value, _flags = cached
    else:
        r = sb_run("mathverify.sandbox.ops:solve_system", eqs, syms, True, timeout=timeout)
        ok, value = r.ok, r.value
        if not ok:
            ev["witness_solve"] = str(r.error)[:200]
    if ok:
        sols = [s_ for s_ in (value if isinstance(value, list) else [value]) if isinstance(s_, dict)]
    if not sols:
        rw = sb_run("mathverify.certify.target_value:rewritten_solve_worker", eqs, syms, timeout=timeout)
        if rw.ok and rw.value:
            sols = rw.value
            ev["witness_from"] = "rewritten_givens"
    out: list[dict] = []
    for s_ in sols:
        free = sorted({f for v in s_.values() for f in getattr(v, "free_symbols", set())} |
                      {v for v in syms if v not in s_}, key=str)
        if len(free) > 3:
            continue
        for vals in itertools.islice(itertools.product(_SMALL_VALUES, repeat=len(free)), 12):
            fill = dict(zip(free, vals))
            pt = {k: sp.sympify(v).xreplace(fill) for k, v in s_.items()}
            pt.update({k: v for k, v in fill.items() if k in syms})
            out.append(pt)
            if not free:
                break
    trig_only = [v for v in syms if _only_in_trig(eqs, v)]
    shifted = []
    for pt in out:
        for v in trig_only:
            if v in pt and not pt[v].free_symbols:
                for k in (1, -1, 2, -2, 3, -3, 4, -4):
                    q = dict(pt)
                    q[v] = pt[v] + k * sp.pi
                    shifted.append(q)
    return out + shifted


def rewritten_solve_worker(eqs, syms):
    """Worker: SymPy's solutions of the givens after the exact rewrites that keep the unknowns (binomial with a
    literal k, factorial ratios of one family cancelled, polynomial held integrals). Candidates only."""
    R = _Relaxer(syms, {})
    out = []
    try:
        rw = []
        for e in eqs:
            x = R.rewrite(sp.expand(e.lhs - e.rhs))
            fams: dict = {}
            for n in sp.preorder_traversal(x):
                if isinstance(n, sp.factorial) and n.args[0].free_symbols:
                    j, m = _int_offset(n.args[0])
                    fams[m] = min(fams.get(m, j), j)

            def fact(a, fams=fams):
                if not a.free_symbols:
                    return sp.factorial(a)
                j, m = _int_offset(a)
                j0 = fams[m]
                return sp.factorial(m + j0) * sp.Mul(*[m + i for i in range(j0 + 1, j + 1)])
            x = sp.cancel(sp.together(x.replace(sp.factorial, fact)))
            rw.append(sp.fraction(x)[0])
        res = sp.solve(rw, list(syms), dict=True)
    except Exception:  # noqa: BLE001
        return out
    return [s_ for s_ in res if isinstance(s_, dict)]


def _only_in_trig(eqs, v) -> bool:
    found = False
    for e in eqs:
        stripped = e.replace(lambda n: isinstance(n, TrigonometricFunction) and v in n.free_symbols,
                             lambda n: sp.Dummy())
        if v in stripped.free_symbols:
            return False
        if v in e.free_symbols:
            found = True
    return found


def _at(c, pt):
    """The condition `c` at the point, its relations rebuilt unevaluated: SymPy's own evaluation of a numeric relation
    is not read as a proof (certify.domain.relation_holds_at decides it exactly)."""
    from ..equiv.numeric import _evaluated
    if isinstance(c, sp.core.relational.Relational):
        return c.func(_evaluated(c.lhs.xreplace(pt)), _evaluated(c.rhs.xreplace(pt)), evaluate=False)
    if isinstance(c, (sp.And, sp.Or)):
        return c.func(*[_at(a, pt) for a in c.args], evaluate=False)
    if isinstance(c, sp.Not):
        return sp.Not(_at(c.args[0], pt), evaluate=False)
    if isinstance(c, sp.Contains):
        return sp.Contains(_evaluated(c.args[0].xreplace(pt)), c.args[1], evaluate=False)
    return c.xreplace(pt)


def _closed_truth(h) -> bool | None:
    """A closed condition decided exactly (certify.domain), None when undecided."""
    from .domain import decide_membership, relation_holds_at
    if h is sp.true or h is True:
        return True
    if h is sp.false or h is False:
        return False
    if getattr(h, "free_symbols", None):
        return None
    if isinstance(h, sp.Contains):
        return decide_membership(*h.args)
    if isinstance(h, (sp.core.relational.Relational, sp.And, sp.Or)):
        return relation_holds_at(h, sp.Dummy("_c"), 0)
    if isinstance(h, sp.Not):
        r = _closed_truth(h.args[0])
        return None if r is None else not r
    return None


def _member(dom, val) -> bool | None:
    """Membership of a constant in a domain, a ConditionSet read as its base set and its condition decided exactly at
    the point (certify.domain.in_domain leaves every ConditionSet to certified comparisons and so cannot place 5 in
    {n in N : n - 1 in N0})."""
    from .domain import in_domain
    if isinstance(dom, sp.Intersection):
        parts = [_member(d, val) for d in dom.args]
        return False if False in parts else True if all(p is True for p in parts) else None
    if isinstance(dom, sp.Union):
        parts = [_member(d, val) for d in dom.args]
        return True if True in parts else False if all(p is False for p in parts) else None
    if isinstance(dom, sp.ConditionSet):
        b = _member(dom.base_set, val)
        if b is not True:
            return b
        try:
            return _closed_truth(dom.condition.xreplace({dom.sym: val}))
        except Exception:  # noqa: BLE001
            return None
    return in_domain(dom, val)


def _admissible_point(ctx, pt) -> bool | None:
    """Every variable of the point in its domain of discourse and outside the regions where a value of the problem is
    a convention (§80), every declared and written condition decided true there. Only a proof admits the point:
    True, False (a check decided against it) or None (a check left undecided)."""
    for v in ctx.syms():
        if v not in pt:
            continue
        m = _member(ctx.domain_for(v), pt[v])
        if m is not True:
            return m
        conv = ctx.convention_region(v)
        if conv.is_empty is not True:
            m = _member(conv, pt[v])
            if m is not False:
                return None if m is None else False
    for c in ctx.var_constraints():
        try:
            h = _at(c, pt)
        except Exception:  # noqa: BLE001
            return None
        t = _closed_truth(h)
        if t is not True:
            return t
    return True


def _check_witness(ctx, pt, eqs, ineqs, target) -> tuple[Any, str, bool]:
    """(target value, "", False) at an exact admissible point, or (None, why, undecided): `undecided` when an exact
    check gave no answer (a time-out, a sign not certified), not a disproof. Every given, inequality, domain and
    written condition is decided exactly at the point (certify.domain.relation_holds_at, algebra._filter_solutions)."""
    from .domain import relation_holds_at
    from ..equiv.numeric import exact_equal
    d = sp.Dummy("_w")
    if any(getattr(v, "free_symbols", None) or sp.sympify(v).has(sp.Float) for v in pt.values()):
        return None, "point_not_closed", False
    for e in eqs:
        h = relation_holds_at(_at(e, pt), d, 0)
        if h is not True:
            return None, "given_not_proved_at_point", h is None
    for iq in ineqs:
        h = _closed_truth(_at(iq, pt))
        if h is not True:
            return None, "inequality_not_proved_at_point", h is None
    h = _admissible_point(ctx, pt)
    if h is not True:
        return None, "domain_not_proved_at_point", h is None
    try:
        v = sp.simplify(target.xreplace(pt))
    except Exception:  # noqa: BLE001
        return None, "target_not_evaluated", True
    if v.free_symbols or v.has(sp.oo, -sp.oo, sp.zoo, sp.nan) or v.has(sp.Float):
        return None, "target_not_closed_at_point", False
    if v.is_real is not True and exact_equal(sp.im(v), 0) is not True:
        return None, "target_not_real_at_point", False
    return v, "", False


def certify_target(ctx, target, ev: dict) -> tuple[Any, str]:
    """(the certified single value of `target` over the admissible solutions of the givens, "") or (None, why).
    The caller compares the claim with it (CORRECT when proved equal, INCORRECT when proved different). An error of
    its own is an abstention, never a verdict. It runs only after the algebra route abstained, with its own time
    budget, so its sandbox calls are an optional attempt (`sandbox.pool.optional_attempt`, DECISIONS §112): a time-out
    here is the measured abstention `certificate_timeout`, not an infrastructure failure of the check; a worker that
    did not start or died stays one."""
    from ..sandbox.pool import optional_attempt
    try:
        with optional_attempt("target_value"):
            return _certify_target(ctx, target, ev)
    except Exception as ex:  # noqa: BLE001
        ev["target_value_error"] = f"{type(ex).__name__}: {str(ex)[:160]}"
        return None, "target_value_error"


# the binomial/factorial family: the relaxation's rewrites of these (the polynomial of binomial(n, k), the factorial
# ratio of binomial(n, k), a factorial family's product) hold only where 0 <= k <= n (or the argument is a natural
# number), not on the points where C(n, k) is read as 0 or as undefined (DECISIONS §80)
_COMB = (sp.binomial, sp.factorial, sp.factorial2, sp.subfactorial, sp.FallingFactorial, sp.RisingFactorial)


def _exact_on_conventions(n, ctxs) -> bool:
    """binomial(t, k) with a literal k >= 0 and t = s + c (c an integer), s ranging over integers with t >= 0 on its
    domain and convention region in every context: its polynomial t(t - 1)...(t - k + 1)/k! is C(t, k) for t >= k and
    0 (the convention's value) for 0 <= t < k, and the reading "undefined" only takes those points out. Exact under
    every reading, so C(n, 2) = 10 with n a positive integer keeps its certificate (the convention point n = 1 is no
    solution under any reading)."""
    if not isinstance(n, sp.binomial):
        return False
    t, k = n.args
    if not (k.is_Integer and k >= 0):
        return False
    c, rest = sp.sympify(t).as_coeff_Add()
    if not (c.is_Integer and isinstance(rest, sp.Symbol)):
        return False
    for cx in ctxs:
        for u in (cx.domain_for(rest), cx.convention_region(rest)):
            if not _integers_at_least(u, -c):
                return False
    return True


def _integers_at_least(u, lo) -> bool:
    """Every element of the set `u` an integer >= lo, proved part by part (SymPy leaves Complement(N, Range(2, oo))
    undecided against an interval)."""
    try:
        if u.is_empty is True:
            return True
        if isinstance(u, sp.Union):
            return all(_integers_at_least(a, lo) for a in u.args)
        if isinstance(u, sp.Complement):
            return _integers_at_least(u.args[0], lo)
        if isinstance(u, sp.Intersection):
            return any(_integers_at_least(a, lo) for a in u.args)
        return u.is_subset(S.Integers) is True and u.is_subset(sp.Interval(lo, sp.oo)) is True
    except Exception:  # noqa: BLE001
        return False


def _convention_rewrite(ctxs, exprs) -> str | None:
    """A binomial/factorial-family term with a symbol whose convention region is not empty (F1 of the review of §109,
    DECISIONS §111): the description of the first one, None when there is none. binomial(10, r) = binomial(10, r + 2)
    with r a natural number was certified r = 4 through the factorial ratio, though r = 11, 12, ... solve it where
    C(10, r) is read as 0."""
    for e in exprs:
        for n in sp.preorder_traversal(e):
            if not (isinstance(n, _COMB) and n.free_symbols):
                continue
            if _exact_on_conventions(n, ctxs):
                continue
            for s_ in sorted(n.free_symbols, key=str):
                for cx in ctxs:
                    if cx.convention_region(s_).is_empty is not True:
                        return f"{n} ({s_})"
    return None


def _norm_condition(c):
    """A definedness condition with its unevaluated arithmetic evaluated (`x - 1*1 > 0` as written)."""
    with sp.evaluate(True):
        if isinstance(c, (sp.And, sp.Or)):
            return c.func(*[_norm_condition(a) for a in c.args])
        if isinstance(c, sp.core.relational.Relational):
            return c.func(sp.expand(c.lhs), sp.expand(c.rhs))
        if isinstance(c, sp.Contains):
            return sp.Contains(sp.expand(c.args[0]), c.args[1], evaluate=False)
        return c


def _contains_proved(c, gctx, given_conds) -> bool:
    """A membership condition of the target (a factorial's argument a natural number, ...) proved at every admissible
    point: the givens write it; a factorial of the target above the smallest one of its family the givens write; its
    argument's image over the domain of its one symbol lies in the set."""
    arg, S_ = c.args
    if S_ == S.Naturals0:
        j, m = _int_offset(arg)
        for g in given_conds:
            if isinstance(g, sp.Contains) and g.args[1] == S.Naturals0:
                j0, m0 = _int_offset(g.args[0])
                if m0 == m and j0 <= j:
                    return True
    fs = arg.free_symbols
    if len(fs) == 1:
        v = next(iter(fs))
        try:
            return sp.imageset(sp.Lambda(v, arg), gctx.domain_for(v)).is_subset(S_) is True
        except Exception:  # noqa: BLE001
            return False
    return False


def _target_conditions(ctx) -> tuple[list | None, str]:
    """The target's definedness conditions AS WRITTEN (principle 12, `Ctx.target_conditions`) that are not yet proved
    at every admissible point, for the worker; (None, why) when one is closed and not true, is a convention of a point
    the admissible set may hold, or cannot be read. Proved here: a condition the givens write themselves (the
    admissible set keeps only points where it holds), a membership (`_contains_proved`), a condition on one symbol
    whose solution set holds that symbol's admissible domain. `ctx.domain_for` is the givens' own here
    (`Ctx.target_is_a_requirement`)."""
    from ..sandbox.exactsets import at_risk
    from .domain import is_convention, DEFINEDNESS_UNDECIDED, NO_VALUE
    gctx = ctx
    raw = ctx.target_conditions()
    if raw is None:
        return None, "target_definedness_unread"
    if any(c in (DEFINEDNESS_UNDECIDED, NO_VALUE) for c in raw):
        return None, "target_undefined_somewhere: definedness_undecided"
    given_conds = {_norm_condition(c) for c in gctx.written_conditions()[0]}
    left = []
    for c0 in raw:
        c = _norm_condition(c0)
        if c is sp.true or c is True:
            continue
        if not getattr(c, "free_symbols", None):
            if _closed_truth(c) is True:
                continue
            return None, f"target_undefined_somewhere: {c0}"
        if is_convention(c):
            # the target's value is a convention at a point the admissible set may hold (0**0, C(n, k) outside
            # 0 <= k <= n, an odd root of a negative base): two readings, no single value
            if len(c.free_symbols) > 1 or any(ctx.convention_region(s_).is_empty is not True
                                              for s_ in c.free_symbols):
                return None, f"target_convention_point: {c0}"
            continue
        if c in given_conds:
            # the givens write it themselves: no admissible point fails it (the target's own conditions are not in
            # `written_conditions` here, its convention markers apart, read above)
            continue
        if isinstance(c, sp.Contains):
            if _contains_proved(c, gctx, given_conds):
                continue
            return None, f"target_undefined_somewhere: {c0}"
        if len(c.free_symbols) == 1 and isinstance(c, sp.core.relational.Relational):
            v = next(iter(c.free_symbols))
            try:
                if not at_risk(c, v):
                    sol = sp.solveset(c, v, S.Reals)
                    if not sol.has(sp.ConditionSet) and gctx.domain_for(v).is_subset(sol) is True:
                        continue
            except Exception:  # noqa: BLE001
                pass
        left.append(c)
    return left, ""


def _certify_target(ctx, target, ev: dict) -> tuple[Any, str]:
    rels = ctx.givens()
    eqs = [r for r in rels if isinstance(r, sp.Eq)]
    ineqs = [r for r in rels if not isinstance(r, sp.Eq)]
    if not eqs:
        return None, "no_equations"
    declared = set(ctx.syms())
    used = set().union(*[r.free_symbols for r in rels]) | target.free_symbols
    if used - declared:
        return None, "undeclared_symbols"
    syms = sorted({s_ for s_ in declared if any(s_ in e.free_symbols for e in eqs)}, key=str)
    if target.free_symbols - set(syms):
        return None, "target_symbol_not_in_equations"
    # the admissible set: the givens, the declarations and the givens' own definedness, never the target's
    # (DECISIONS §111): `ctx.domain_for` leaves the target out for `evaluate` with givens
    if not ctx.target_is_a_requirement():
        return None, "target_not_a_requirement"
    for s_ in syms:
        if ctx.domain_for(s_).is_subset(S.Reals) is not True:
            # the elimination route reads only the real roots of m(T): a complex unknown takes the others
            return None, "unknown_not_real"
    conv = _convention_rewrite((ctx,), [*rels, target])
    if conv is not None:
        ev["flags"] = ["binomial_convention_region"]
        return None, f"binomial_convention_region: {conv}"
    conds, why = _target_conditions(ctx)
    if conds is None:
        ev["flags"] = ["target_undefined_somewhere"]
        return None, why
    ev["target_conditions_to_prove"] = [str(c) for c in conds]
    timeout = ctx.timeout
    deadline = time.monotonic() + _WITNESS_DEADLINE_TIMEOUTS * timeout
    w = None
    value = None
    tried = 0
    streak = 0
    last = ""
    for pt in _witness_candidates(ctx, eqs, syms, timeout, ev):
        if tried >= _MAX_WITNESS_TRIES:
            break
        if time.monotonic() > deadline:
            ev["witness_tries"] = tried
            return None, f"witness_deadline{': ' + last if last else ''}"
        tried += 1
        v, why, undecided = _check_witness(ctx, pt, eqs, ineqs, target)
        if v is not None:
            w, value = pt, v
            break
        last = why
        streak = streak + 1 if undecided else 0
        if streak >= _MAX_UNDECIDED_STREAK:
            ev["witness_tries"] = tried
            return None, f"witness_undecided_streak: {last}"
    if w is None:
        ev["witness_tries"] = tried
        return None, f"no_admissible_witness{': ' + last if last else ''}"
    ev["witness"] = {str(k): str(v) for k, v in w.items()}
    ev["witness_value"] = str(value)
    # the signs and domains the elimination route excludes values with, from the givens alone: a point where a value
    # of the problem is a convention (C(-2, 2) = 3 or undefined, §80) stays in, so an exclusion holds under every
    # reading, and so does a point where the target has no value (§111)
    domains = {}
    for s_ in syms:
        dom = ctx.domain_for(s_)
        conv_r = ctx.convention_region(s_)
        if conv_r.is_empty is not True:
            dom = sp.Union(dom, conv_r)
        single = [g for g in ineqs if g.free_symbols == {s_}]
        if single:
            cut = ctx.cut_by(s_, dom, single)
            dom = cut if cut is not None else dom
        domains[s_] = dom
    r = sb_run("mathverify.certify.target_value:certify_worker", eqs, target, value, syms, domains, conds,
               timeout=timeout)
    if not r.ok:
        ev["certificate_error"] = str(r.error)[:200]
        return None, "certificate_timeout" if r.flags and "cas_timeout" in r.flags else "certificate_failed"
    ok, how, cev = r.value
    ev["certificate"] = {k: v for k, v in cev.items()}
    if not ok:
        if how.startswith("target_undefined_somewhere"):
            ev["flags"] = ["target_undefined_somewhere"]
        return None, how
    ev["method"] = f"target_value_{how}"
    return value, ""
