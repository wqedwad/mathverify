"""Which expressions are continuous wherever they are real-valued: one allow list for the whole verifier.

A certificate that reads a sign, a limit or a classification at one point and carries it to a neighbourhood
of that point presumes continuity there. Three places did this with three lists of their own (the
first-derivative test of `certify.extremum`, the arg branch of `normalize.parse`, `strict_at` and its
neighbours in `certify.calculus`), and the lists had drifted apart (DECISIONS §95, review of the
architecture panel F11). This module is the one list and the one test.

The test is an allow list over the WHOLE expression tree, not over its function nodes only: a node that is
not listed (an unknown function, a Derivative, an Integral, a Sum, a Subs, a Piecewise, floor, sign) makes
it fail, so a newly added construct abstains instead of being presumed continuous.

A power b**e is continuous where it is real-valued when its exponent is a constant (x**2, x**(1/3), 1/x).
With a variable exponent it is exp(e*log(b)), continuous only where b > 0; at b = 0 SymPy gives
0**0 = 1 and 0**t = 0 for t > 0, so 0**(x**2) is 1 at 0 and 0 around it, a jump at a point where it is
defined. A variable exponent is accepted only over a base that is a positive constant (2**x, E**x).
I, zoo and nan are never part of a real-valued continuous expression.
"""
from __future__ import annotations

import sympy as sp

# functions continuous on the interior of their real domain. Not acot: SymPy's acot(0) = pi/2 lies between
# its limits -pi/2 (from the left) and pi/2 (from the right), a jump. Not sign, Heaviside, floor, ceiling,
# frac, atan2 (cut on y = 0 < -x), arg, re, im, Piecewise: each jumps somewhere it is defined.
CONTINUOUS_FUNCS = (
    sp.exp, sp.log,
    sp.sin, sp.cos, sp.tan, sp.cot, sp.sec, sp.csc,
    sp.asin, sp.acos, sp.atan, sp.asec, sp.acsc,
    sp.sinh, sp.cosh, sp.tanh, sp.coth, sp.sech, sp.csch,
    sp.asinh, sp.acosh, sp.atanh, sp.acoth,
    sp.Abs, sp.Max, sp.Min,
)

_NOT_REAL_ATOMS = (sp.I, sp.zoo, sp.nan)


def _power_continuous(p: sp.Pow) -> bool:
    """b**e with a constant exponent, or a variable exponent over a positive constant base."""
    b, e = p.args
    if not e.free_symbols:
        return True
    return not b.free_symbols and b.is_positive is True


def continuous_where_real(e, extra: tuple = ()) -> bool:
    """Is every node of `e` an atom other than I, zoo, nan, an Add, a Mul, a power `_power_continuous`
    accepts, or a function of `CONTINUOUS_FUNCS` (or of `extra`, a caller's own nodes whose
    discontinuities it handles itself)? Then `e` is continuous at every interior point of the set where it
    is real-valued."""
    allowed = CONTINUOUS_FUNCS + tuple(extra)
    for n in sp.preorder_traversal(sp.sympify(e)):
        if n.is_Atom:
            if any(n == a for a in _NOT_REAL_ATOMS):
                return False
            continue
        if isinstance(n, (sp.Add, sp.Mul)):
            continue
        if isinstance(n, sp.Pow):
            if not _power_continuous(n):
                return False
            continue
        if isinstance(n, allowed):
            continue
        return False
    return True


def discontinuous_nodes(e, extra: tuple = ()) -> list[str]:
    """The names of the node types of `e` that `continuous_where_real` refuses (for a certificate's
    evidence): an unlisted function or construct, a power with a variable exponent over a base that is not
    a positive constant, I, zoo, nan."""
    allowed = CONTINUOUS_FUNCS + tuple(extra)
    bad = set()
    for n in sp.preorder_traversal(sp.sympify(e)):
        if n.is_Atom:
            if any(n == a for a in _NOT_REAL_ATOMS):
                bad.add(str(n))
        elif isinstance(n, sp.Pow):
            if not _power_continuous(n):
                bad.add("Pow(variable exponent)")
        elif not isinstance(n, (sp.Add, sp.Mul) + allowed):
            bad.add(type(n).__name__)
    return sorted(bad)
