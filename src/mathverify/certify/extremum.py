"""Two-sided extremum certificates (E5): attained AND nothing better exists.

Audit of 25 Sep 2026 (each item was measured as a false verdict before the change):
  * kinks where f' is nonzero on both sides (|x - 1| plus a slope) were never candidates, and the
    closed-interval route still called the candidate set complete: the maximum of
    e^x/100 - |x-1| on [0, 5] was certified as the endpoint value -99/100 (it is e/100 at x = 1);
  * "a better value exists" was measured against the best CANDIDATE, not against the claim, so an
    incomplete candidate set refuted true maxima (max of e^(-x²)cos(50x) on [-1, 1] is 1);
  * argmax/argmin must be unique: argmin of floor(x) on [1/2, 3] was certified as 1/2;
  * an unknown `which` fell into the argmin branch;
  * the numeric scan ran in the main process without a timeout.
"""
from __future__ import annotations

from itertools import combinations
from typing import Any

import mpmath as mp
import sympy as sp
from sympy import S, Interval, FiniteSet, ConditionSet, oo

from ..continuity import discontinuous_nodes
from ..equiv import answers_equivalent
from ..equiv.numeric import certified_sign, num_equal, to_mp
from ..equiv.sets import scalar_equal
from ..sandbox import run as sb_run
from ..sandbox.pool import CasResult
from ..sandbox.exactsets import at_risk, exact_solveset
from .base import Ctx, Timer, result, unknown, parse_or_unknown, condition_not_applied
from .limits import one_sided_limit

LAYER = "certify.extremum"

WHICH = ("max", "min", "argmax", "argmin", "local_max", "local_min", "local_argmax", "local_argmin")
# nodes whose non-differentiable points are enumerated below; anything else non-smooth makes the
# candidate set incomplete
_KINKED = (sp.Abs, sp.sign, sp.Heaviside, sp.Max, sp.Min)
_UNENUMERATED = (sp.floor, sp.ceiling, sp.frac, sp.Piecewise, sp.Mod, sp.re, sp.im, sp.arg,
                 sp.DiracDelta)


def _num(v):
    try:
        r = to_mp(v, 40)
        return None if isinstance(r, mp.mpc) else r
    except Exception:
        return None


def _strictly_better(fa, na, fb, nb, is_max: bool) -> bool | None:
    """Does fa beat fb? True or False when certain, None when undecided (a candidate that may beat the
    claim). Equality is decided by num_equal, the direction by a CERTIFIED sign of fa - fb, never by the
    40-digit values: 1 + 10^-50 and 1 agree to 40 digits, "not better" was read, and the maximum 1 of
    1 + x/10^50 on [0, 1] was certified next to the true 1 + 10^-50 (attack on d4c round 2, YO-1)."""
    if na is None or nb is None:
        return None
    try:
        eq, _ = num_equal(fa, fb)
    except Exception:  # noqa: BLE001
        return None
    if eq is True:
        return False
    if eq is None:
        return None
    try:
        s_ = certified_sign(sp.sympify(fa) - sp.sympify(fb))
    except Exception:  # noqa: BLE001
        return None
    if s_ not in (1, -1):
        return None
    return (s_ == 1) == is_max


def _classical(e):
    from .calculus import classical
    return classical(e)


def _kinks(f, var, region, timeout) -> tuple[list, bool]:
    """Points of `region` where f may not be differentiable although f' is not singular there:
    zeros of Abs/sign/Heaviside arguments and switching points of Max/Min. The bool says whether
    that list is complete (False when f has floor, Piecewise, ... or a zero set is not finite)."""
    if f.has(*_UNENUMERATED):
        return [], False
    pts: list = []
    complete = True
    for node in sp.preorder_traversal(f):
        if isinstance(node, (sp.Abs, sp.sign, sp.Heaviside)):
            eqs = [node.args[0]]
        elif isinstance(node, (sp.Max, sp.Min)):
            eqs = [a - b for a, b in combinations(node.args, 2)]
        else:
            continue
        for u in eqs:
            if not u.has(var):
                continue
            r = sb_run("mathverify.sandbox.ops:solveset_in", sp.Eq(u, 0), var, region, timeout=timeout)
            if r.ok and (r.value is S.EmptySet or isinstance(r.value, FiniteSet)):
                pts += [p for p in r.value if p.is_number and p.is_real]
                # a point of undecided realness is not dropped from a complete list (SS-YO-1)
                complete = complete and all(p.is_number and p.is_real is True for p in r.value)
            else:
                complete = False
    return list(dict.fromkeys(pts)), complete


# the first-derivative test is applied only to an f continuous wherever it is real-valued
# (`continuity.continuous_where_real`, the verifier's one allow list, over the whole tree) apart from the
# nodes of `_JUMPING`, whose possible jumps are enumerated and classified by one-sided limits. Anything else
# (an unknown or newly added function, a Derivative, a power with a variable exponent such as 0**(x**2))
# makes the classification abstain rather than presume continuity (SS2-YO-1 review, DECISIONS §95)
# nodes that jump although they are defined at the point (sign(0) = 0, Heaviside(0) = 1/2, atan2 on its
# cut y = 0 < -x, acot(0) = pi/2 between -pi/2 and pi/2): the first-derivative test presumes continuity there
_JUMPING = (sp.sign, sp.Heaviside, sp.atan2, sp.acot)


def _jump_points(f, var, region, timeout) -> tuple[list, bool]:
    """Points of `region` where f may be discontinuous although defined: the zeros of the argument of
    sign/Heaviside/acot and of the first argument (y) of atan2 (a superset of its cut). The bool says
    whether the list is complete (False when a zero set is not a finite set of real numbers)."""
    pts: list = []
    for node in sp.preorder_traversal(f):
        if not isinstance(node, _JUMPING):
            continue
        u = node.args[0]
        if not u.has(var):
            continue
        r = sb_run("mathverify.sandbox.ops:solveset_in", sp.Eq(u, 0), var, region, timeout=timeout)
        if not (r.ok and (r.value is S.EmptySet or isinstance(r.value, FiniteSet))):
            return [], False
        if not all(p.is_number and p.is_real is True for p in r.value):
            return [], False
        pts += list(r.value)
    return list(dict.fromkeys(pts)), True


def _cmp(a, b) -> int | None:
    """-1, 0 or 1 for a < b, a = b, a > b when CERTIFIED (`certified_sign` of a - b), else None."""
    try:
        s_ = certified_sign(sp.sympify(a) - sp.sympify(b))
    except Exception:  # noqa: BLE001
        return None
    return s_ if s_ in (-1, 0, 1) else None


def _one_sided_test(f, var, c, fc, sl, sr, is_max, timeout) -> tuple[bool | None, dict[str, Any]]:
    """Is c a local extremum of the requested type when f may jump at c? f is monotone on each side of c
    near it (the sign of f' there is sl on the left, sr on the right), so its one-sided limits L-, L+ exist,
    and the values on a small left neighbourhood lie strictly between f(c - delta) and L-, approaching L-.
    Local minimum (f(c) <= f(x) near c): on the left, f(c) <= L- when f decreases there, f(c) < L- when it
    increases; on the right, f(c) <= L+ when f increases, f(c) < L+ when it decreases. Local maximum: the
    mirror. With L- = L+ = f(c) this is the first-derivative test. None when a limit or a comparison is not
    decided exactly (SS2-YO-1: x**2 + sign(x) had its "local minimum" 0 at 0 certified; f(0-) = -1)."""
    ev: dict[str, Any] = {"point": str(c), "value": str(fc)}
    lims = []
    for d in ("-", "+"):
        k, v, lev = one_sided_limit(f, var, c, d, timeout)
        ev["limit" + d] = str(v)
        if k != "VAR":
            ev["reason"] = "one_sided_limit_undecided"
            return None, ev
        lims.append(v)
    cl, cr = _cmp(fc, lims[0]), _cmp(fc, lims[1])
    if cl is None or cr is None:
        ev["reason"] = "jump_comparison_undecided"
        return None, ev
    if is_max:
        left_ok = (sl > 0 and cl >= 0) or (sl < 0 and cl > 0)
        right_ok = (sr < 0 and cr >= 0) or (sr > 0 and cr > 0)
    else:
        left_ok = (sl < 0 and cl <= 0) or (sl > 0 and cl < 0)
        right_ok = (sr > 0 and cr <= 0) or (sr < 0 and cr < 0)
    return left_ok and right_ok, ev


def _scan_better(f, var, lo, hi, cval, is_max, n=2000):
    """Worker: a grid point of [lo, hi] where f is better than cval by > 1e-12 (evidence; the
    caller re-evaluates the point exactly before using it)."""
    fn = sp.lambdify(var, f, "mpmath")
    with mp.workdps(30):
        c = mp.mpf(str(cval))
        lo_, hi_ = mp.mpf(str(lo)), mp.mpf(str(hi))
        for k in range(1, n):
            xk = lo_ + (hi_ - lo_) * k / n
            try:
                v = fn(xk)
            except Exception:  # noqa: BLE001
                continue
            if isinstance(v, mp.mpc):
                continue
            if (is_max and v > c + mp.mpf("1e-12")) or ((not is_max) and v < c - mp.mpf("1e-12")):
                return sp.Rational(mp.nstr(xk, 20))
    return None


def _strictly_monotone(f, var, lo, hi, depth: int = 6) -> int | None:
    """+1 (-1) when f is analytic on [lo, hi] and f' > 0 (< 0) there, PROVED by interval arithmetic
    (`enclosure.iv_eval` with analytic=True: f and f' read as written, every operation inside the open set where it
    is analytic, so SymPy's f' is f's derivative there) on a bisection of at most 2**depth cells of a box holding
    [lo, hi]; None otherwise. The extremum of f on [lo, hi] is then at its ends: pi*x**(pi - 1) = 0 is solved by no
    exact class, and the maximum 2**pi of x**pi on [1, 2] was UNKNOWN (son saldırı G2RK-15)."""
    from .enclosure import iv_eval
    try:
        a_, b_ = iv_eval(sp.sympify(lo), {}), iv_eval(sp.sympify(hi), {})
        box = mp.iv.mpf([a_.a, b_.b])
        d = sp.diff(f, var)
        cells, signs = [box], set()
        for _ in range(depth + 1):
            split = []
            for cell in cells:
                iv_eval(f, {var: cell}, analytic=True)
                v = iv_eval(d, {var: cell}, analytic=True)
                if v.a > 0:
                    signs.add(1)
                elif v.b < 0:
                    signs.add(-1)
                else:
                    m = cell.mid
                    split += [mp.iv.mpf([cell.a, m.b]), mp.iv.mpf([m.a, cell.b])]
            if len(signs) > 1:
                return None
            if not split:
                return next(iter(signs)) if signs else None
            if len(split) > 2 ** depth:
                return None
            cells = split                     # the cells of one sign are settled; the others are read again
    except Exception:  # noqa: BLE001 - not proved: no monotonicity, as before
        return None
    return None


def certify_extremum(f, var, interval: Interval, which: str, claimed, timeout: float = 8.0
                     ) -> tuple[bool | None, dict[str, Any]]:
    """which: max | min | argmax | argmin. Returns (True|False|None, evidence).

    False only with a witness against the CLAIM (a point with a better value, an open end whose
    limit is better, or an upper bound that is never attained). True needs: nothing better than
    the claim ({f better than c} is empty, or f is continuous on a closed bounded interval and the
    candidate set is complete), attainment, and — for argmax/argmin — uniqueness."""
    ev: dict[str, Any] = {"which": which, "interval": str(interval), "claimed": str(claimed)}
    f = sp.sympify(f)
    is_max = which in ("max", "argmax")
    r = sb_run("mathverify.sandbox.ops:critical_points", f, var, interval, timeout=timeout)
    if r.ok and r.value is None:
        # not found whole: never complete. The zeros are rd's very set (`ops.critical_points`), not a raw solveset's
        # partial list beside it (SS-YO-1)
        r = CasResult(ok=False, error="critical points not found whole")
    cands = list(r.value) if r.ok else []
    rd = sb_run("mathverify.sandbox.ops:solveset_in", _classical(sp.diff(f, var)), var, interval, timeout=timeout)
    kinks, kinks_complete = _kinks(f, var, interval, timeout)
    cands += kinks
    closed = (not interval.left_open and not interval.right_open and interval.inf != -oo and interval.sup != oo)
    if not interval.left_open and interval.inf != -oo:
        cands.append(interval.inf)
    if not interval.right_open and interval.sup != oo:
        cands.append(interval.sup)
    cands = list(dict.fromkeys(cands))
    rc = sb_run("mathverify.sandbox.ops:continuous_domain", f, var, interval, timeout=timeout)
    complete = bool(r.ok and rd.ok and (rd.value is S.EmptySet or isinstance(rd.value, FiniteSet))
                    and kinks_complete and rc.ok and rc.value == interval)
    if not complete and closed:
        # f strictly monotone on [a, b], proved by intervals: its ends are the only candidates (son saldırı G2RK-15)
        mono = _strictly_monotone(f, var, interval.inf, interval.sup)
        if mono is not None:
            complete = True
            ev["monotone"] = "increasing" if mono == 1 else "decreasing"
    ev["complete_candidates"] = complete
    vals = []
    for c in cands:
        fc = sp.simplify(f.subs(var, c))
        vals.append((c, fc, _num(fc)))
    ev["candidates"] = [(str(c), str(fc)) for c, fc, _ in vals]
    if any(v[2] is None for v in vals):
        # a candidate whose value is no real number (a symbol a given fixes, b in [0, b], or a*1 with a
        # free) was dropped, and the rest called the candidate set complete: the maximum 0 of x on
        # [0, b] with b = 3 was certified and 3 refuted (fourth audit G4, TAN-02). It decides nothing.
        ev["reason"] = "candidate_value_not_comparable"
        ev["not_comparable"] = [str(c) for c, _, n in vals if n is None]
        return None, ev

    # the value the claim stands for
    if which in ("max", "min"):
        cval = sp.sympify(claimed)
        xs = None
    else:
        xs = sp.sympify(claimed)
        inside = interval.contains(xs)
        if inside is sp.false:
            ev["reason"] = "argument_outside_interval"
            return False, ev
        if inside is not sp.true:
            ev["reason"] = "argument_membership_undecided"
            return None, ev
        cval = sp.simplify(f.subs(var, xs))
    cn = _num(cval)
    if cn is None:
        ev["reason"] = "claimed_value_not_real"
        return (False if getattr(cval, "is_number", False) and cval.is_real is False else None), ev
    wrong = "better_value_exists" if which in ("max", "min") else "argument_does_not_attain_extremum"

    # 1. a candidate point beats the claim; one that may (undecided) leaves the EVT route closed
    undecided = []
    for c, fc, fn_ in vals:
        better = _strictly_better(fc, fn_, cval, cn, is_max)
        if better is True:
            ev["reason"] = wrong
            ev["witness"] = (str(c), str(fc))
            return False, ev
        if better is None:
            undecided.append(str(c))
    if undecided:
        ev["candidates_undecided"] = undecided
    # 2. an open end whose limit beats the claim: points near it do too
    for end, is_open in ((interval.inf, interval.left_open), (interval.sup, interval.right_open)):
        if not is_open:
            continue
        rl = sb_run("mathverify.sandbox.ops:limit_default", f, var, end, timeout=timeout) if end in (oo, -oo) \
            else sb_run("mathverify.certify.limits:_limit_dir", f, var, end, "+" if end == interval.inf else "-",
                        timeout=timeout)
        if not rl.ok:
            continue
        lv = rl.value
        ev.setdefault("open_end_limits", []).append((str(end), str(lv)))
        if lv in (oo, -oo):
            if (lv == oo) == is_max:
                ev["reason"] = "better_value_near_open_endpoint"
                return False, ev
            continue
        ln = _num(lv)
        if ln is not None and _strictly_better(lv, ln, cval, cn, is_max) is True:
            ev["reason"] = "better_value_near_open_endpoint"
            return False, ev
    # 3. nothing beats the claim
    strict_rel = (f > cval) if is_max else (f < cval)
    rs = sb_run("mathverify.sandbox.ops:solveset_in", strict_rel, var, interval, timeout=timeout)
    bound = None
    superlevel = False             # an exact set of points better than the claim, not proved empty
    if rs.ok and not rs.value.has(ConditionSet):
        ev["superlevel_set"] = str(rs.value)
        if rs.value is S.EmptySet:
            bound = True
        else:
            superlevel = rs.value.is_empty is not True
            from .calculus import _points_of
            for p_ in _points_of(rs.value):
                fp = sp.simplify(f.subs(var, p_))
                if _strictly_better(fp, _num(fp), cval, cn, is_max) is True:
                    ev["reason"] = "better_value_exists_symbolic"
                    ev["witness"] = (str(p_), str(fp))
                    return False, ev
    if bound is None and complete and closed and not undecided and not superlevel:
        # EVT: f continuous on [a, b] attains its extremum at a candidate, none of which beats c (each
        # one PROVED not to), and SymPy found no point that does: a non-empty superlevel set, or a
        # candidate whose comparison is undecided, closed this route (YO-1)
        bound = True
        ev["proof"] = "EVT+complete_critical_set"
    if bound is None and interval.inf.is_number and interval.sup.is_number:
        lo = interval.inf if interval.inf != -oo else -1000
        hi = interval.sup if interval.sup != oo else 1000
        rn = sb_run("mathverify.certify.extremum:_scan_better", f, var, sp.N(lo, 30), sp.N(hi, 30), sp.N(cval, 30),
                    is_max, timeout=timeout)
        if rn.ok and rn.value is not None and interval.contains(rn.value) is sp.true:
            fp = sp.simplify(f.subs(var, rn.value))
            if _strictly_better(fp, _num(fp), cval, cn, is_max) is True:
                ev["reason"] = "better_value_found_numerically"
                ev["numeric_better_point"] = (str(rn.value), str(sp.N(fp, 12)))
                return False, ev
    ev["superlevel_empty"] = bound is True
    if bound is not True:
        ev["reason"] = "upper_bound_unproven" if is_max else "lower_bound_unproven"
        return None, ev

    # 4. attained (and, for argmax/argmin, uniquely)
    eqs = [(c, scalar_equal(fc, cval)) for c, fc, _ in vals]
    hits = [c for c, e in eqs if e is True]
    ev["attained_at"] = hits
    if which in ("max", "min"):
        if hits:
            return True, ev
        if complete and closed and all(e is False for _, e in eqs):
            ev["reason"] = "not_attained"      # the extremum is attained at a candidate, none equals c
            return False, ev
        ra = sb_run("mathverify.sandbox.ops:solveset_in", sp.Eq(f, cval), var, interval, timeout=timeout)
        if ra.ok and ra.value is S.EmptySet:
            ev["reason"] = "not_attained"
            return False, ev
        if ra.ok and isinstance(ra.value, FiniteSet):
            for p_ in ra.value:
                if p_.is_number and scalar_equal(sp.simplify(f.subs(var, p_)), cval) is True:
                    ev["attained_at"] = [p_]
                    return True, ev
        ev["reason"] = "attainment_undecided"
        return None, ev
    # argmax / argmin: every point where f is at least as good as c must be xs itself
    weak_rel = (f >= cval) if is_max else (f <= cval)
    rw = sb_run("mathverify.sandbox.ops:solveset_in", weak_rel, var, interval, timeout=timeout)
    if rw.ok and isinstance(rw.value, FiniteSet) and len(rw.value) == 1 \
            and scalar_equal(list(rw.value)[0], xs) is True:
        ev["unique"] = "solveset"
        return True, ev
    if rw.ok and not rw.value.has(ConditionSet) and rw.value != FiniteSet(xs):
        ev["reason"] = "multiple_extremizers"
        ev["extremizers"] = str(rw.value)
        return None, ev
    if complete and closed and len(hits) == 1 and scalar_equal(hits[0], xs) is True:
        ev["unique"] = "EVT+complete_critical_set"
        return True, ev
    ev["reason"] = "multiple_extremizers" if len(hits) > 1 else "uniqueness_undecided"
    return None, ev


def certify_local_extremum(f, var, domain: sp.Set, which: str, claimed, timeout: float = 8.0
                           ) -> tuple[bool | None, dict[str, Any]]:
    """which: local_max | local_min | local_argmax | local_argmin.

    Certificate: critical points of f (f' = 0 as a complete FiniteSet, points where f' is
    undefined, and the kinks of Abs/Max/Min/sign) classified by the sign change of f' between
    consecutive points (first-derivative test). The claim must match the (unique) local extremum
    of the requested type; several distinct values => ill-posed question => None. Without the
    kinks, x² - 4|x - 1| had its local minimum at 2 and its local maximum at 1 misread (measured)."""
    ev: dict[str, Any] = {"which": which, "claimed": str(claimed), "domain": str(domain)}
    f = sp.sympify(f)
    is_max = which in ("local_max", "local_argmax")
    region = domain if isinstance(domain, Interval) else None
    if region is None:
        ev["reason"] = "domain_not_an_interval"
        return None, ev
    df = _classical(sp.diff(f, var))
    rd = sb_run("mathverify.sandbox.ops:solveset_in", df, var, region, timeout=timeout)
    if not rd.ok or not (rd.value is S.EmptySet or isinstance(rd.value, FiniteSet)):
        ev["reason"] = "critical_points_not_finite"
        return None, ev
    kinks, kc = _kinks(f, var, region, timeout)
    if not kc:
        ev["reason"] = "non_differentiable_points_not_enumerated"
        return None, ev
    rs = sb_run("mathverify.sandbox.ops:critical_points", f, var, region, timeout=timeout)
    if not rs.ok or rs.value is None:
        ev["reason"] = "critical_points_failed"
        return None, ev
    if not all(c.is_number and c.is_real is True for c in list(rd.value) + list(rs.value)):
        ev["reason"] = "critical_point_realness_undecided"     # not dropped from a complete list (SS-YO-1)
        return None, ev
    # a point where f may jump is a candidate too, classified by its one-sided limits: the first-derivative
    # test presumes continuity, and x**2 + sign(x) had the "local minimum" 0 at 0 certified (SS2-YO-1)
    unknown = discontinuous_nodes(f, extra=_JUMPING)
    if unknown:
        ev["reason"] = "continuity_not_established"
        ev["functions"] = unknown
        return None, ev
    jumps, jc = _jump_points(f, var, region, timeout) if f.has(*_JUMPING) else ([], True)
    if not jc:
        ev["reason"] = "discontinuity_points_not_enumerated"
        return None, ev
    cps = list(rd.value) + kinks + jumps + list(rs.value)
    cps = sorted(dict.fromkeys(cps), key=lambda c: float(c))
    ev["critical_points"] = [str(c) for c in cps]
    if jumps:
        ev["possible_jumps"] = [str(c) for c in jumps]
    lo = region.inf if region.inf != -oo else None
    hi = region.sup if region.sup != oo else None
    extrema = []           # (point, value) of the requested type
    for i, c in enumerate(cps):
        left = (cps[i - 1] + c) / 2 if i > 0 else (c - 1 if lo is None else (lo + c) / 2)
        right = (c + cps[i + 1]) / 2 if i + 1 < len(cps) else (c + 1 if hi is None else (c + hi) / 2)
        if (lo is not None and c == lo) or (hi is not None and c == hi):
            continue                            # an end of the region is not an interior extremum
        try:
            sl = sp.sign(sp.N(df.subs(var, left), 30))
            sr = sp.sign(sp.N(df.subs(var, right), 30))
        except Exception:  # noqa: BLE001
            sl = sr = None
        if sl not in (-1, 0, 1) or sr not in (-1, 0, 1) or sl == 0 or sr == 0:
            ev["reason"] = "classification_undecided"
            return None, ev
        if any(scalar_equal(c, j) is True for j in jumps):
            fc = sp.simplify(f.subs(var, c))
            if _num(fc) is None:
                ev["reason"] = "value_at_jump_point_not_real"
                return None, ev
            hit, jev = _one_sided_test(f, var, c, fc, sl, sr, is_max, timeout)
            ev.setdefault("jump_tests", []).append(jev)
            if hit is None:
                ev["reason"] = jev.get("reason", "jump_test_undecided")
                return None, ev
            if hit:
                extrema.append((c, fc))
            continue
        if is_max and sl > 0 and sr < 0:
            extrema.append((c, sp.simplify(f.subs(var, c))))
        if (not is_max) and sl < 0 and sr > 0:
            extrema.append((c, sp.simplify(f.subs(var, c))))
    ev["local_extrema"] = [(str(c), str(v)) for c, v in extrema]
    if not extrema:
        ev["reason"] = "no_local_extremum_of_requested_type"
        return False, ev
    if which in ("local_max", "local_min"):
        vals = []
        for _, v in extrema:
            if not any(scalar_equal(v, u) is True for u in vals):
                vals.append(v)
        if len(vals) > 1:
            ev["reason"] = "several_distinct_local_extremum_values"
            return None, ev
        ok, cev = answers_equivalent(claimed, vals[0], shape="scalar")
        ev["compare"] = cev
        return ok, ev
    pts = [c for c, _ in extrema]
    if len(pts) > 1:
        ev["reason"] = "several_local_extremizers"
        return None, ev
    ok, cev = answers_equivalent(claimed, pts[0], shape="scalar")
    ev["compare"] = cev
    return ok, ev


def _conditions_on(ctx: Ctx, var, with_interval: bool, region=None) -> tuple[list[sp.Set] | None, list]:
    """What the problem says of `var` besides the task, as sets that cut the region the extremum is
    taken over: the given relations that name it and, when the task writes its own interval, the
    variable's declared constraints and the domain of discourse (`Ctx.domain_for` holds these two
    otherwise). An explicit interval was read alone: the maximum 3 of x on [-2, 3] was certified with
    x < 1 as a constraint, a given or the domain of discourse (V18, 30 Sep 2026). A symbol a given fixes
    is read as its value (`Ctx.on_var`); the second item lists what still names a free symbol (the
    certificate abstains, part vi). None instead of the sets when a relation cannot be solved exactly.
    A relation with a trigonometric function is solved on `region` (the task's interval), not on ℝ,
    where SymPy returned one period: sin(x) > 0 was (0, pi), and the maximum 0 of -(x - 7)**2 under it
    was refuted (fourth audit G2, sandbox.exactsets)."""
    from ..normalize.parse import read_condition
    srcs = list(ctx.ir.givens)
    if with_interval:
        vd = next((v for v in ctx.ir.vars if v.name == var.name), None)
        srcs = (list(vd.constraints) if vd is not None else []) + srcs
    rels: list = []
    compound: list = []
    unread: list = []
    for s_ in srcs:
        # an Or, `x < -3 or x > 1`, `x in (0, 3)`, `x > 0 and x < 3` are read too, and a given read as no
        # condition is not dropped: Or(x < -3, x > 1) was, and the maximum 0 of -x² on [-5, 5] was
        # certified (its supremum -1 is not attained; fourth audit G1)
        try:
            rel = read_condition(s_, ctx.ns)
        except Exception:  # noqa: BLE001 - UndeclaredSymbolError, ParseError: the certificate abstains
            unread.append(s_)
            continue
        for r in (rel.args if isinstance(rel, sp.And) else (rel,)):
            # parse_relation leaves relations unevaluated: x < 0 with x declared positive is solved to
            # the empty set below
            if var not in getattr(r, "free_symbols", set()):
                continue
            (rels if isinstance(r, sp.core.relational.Relational) else compound).append(r)
    # ... and each of them AS WRITTEN (`written_definedness`, the domain of discourse's too with an interval), as
    # `Ctx.domain_for` reads them without one: x**2 + 0*sqrt(x - 1/2) >= 0 is x**2 >= 0 after SymPy's fold, and on
    # [-1, 1] under it the minimum 0 of x**2 was certified and the right 1/4 refuted; under 0*log(x) >= 0 the minimum
    # -1 of x (attack on d4e round 3, D4E3-YO-5, YO-3-EK1). f's own conditions stay `written_undefined_in`'s.
    from .domain import written_definedness
    dod = ctx.ir.domain_of_discourse
    wsrcs = list(srcs) + ([dod] if with_interval and isinstance(dod, str) and dod.strip() else [])
    pins = ctx.parameter_pins()
    nowhere_here = False
    for s_ in wsrcs:
        try:
            wconds, nowhere = written_definedness(s_, ctx.ns, pins)
        except Exception:  # noqa: BLE001 - not read as written: the certificate abstains
            unread.append(s_)
            continue
        nowhere_here = nowhere_here or var in nowhere
        for c in wconds:
            if var in getattr(c, "free_symbols", set()) and c not in rels and c not in compound:
                (rels if isinstance(c, sp.core.relational.Relational) else compound).append(c)
    kept, unbound = ctx.on_var(rels, var)
    sets: list[sp.Set] = [S.EmptySet] if nowhere_here else []
    ckept, cunbound = ctx.on_var(compound, var)
    unbound += cunbound
    for r in ckept:
        sol = ctx.condition_set(r, var)
        if sol is None:
            return None, unbound + unread
        sets.append(sol)
    if with_interval:
        try:
            ds = ctx.discourse(var)
        except Exception:  # noqa: BLE001
            return None, unbound + unread
        if ds.free_symbols - {var}:
            unbound.append(str(ctx.ir.domain_of_discourse))
        else:
            sets.append(ds)
    for r in kept:
        try:
            sol = exact_solveset(r, var, region if region is not None and at_risk(r, var) else S.Reals)
        except Exception:  # noqa: BLE001
            return None, unbound + unread
        if isinstance(sol, ConditionSet) or sol.has(ConditionSet):
            return None, unbound + unread
        sets.append(sol)
    return sets, unbound + unread


_REAL_DOMAINS = {"real": None, "positive_real": "pos", "nonneg_real": "nonneg"}


def _verify_two_variables(ir, solution, ctx: Ctx, t, names, which: str):
    """`extremum` over two real variables tied by ONE equation of the givens (or of their constraints) that is linear in
    one of them with a constant nonzero coefficient: x + y = 10 gives y = 10 - x. The feasible set
    {(x, y): g(x, y) = 0, the constraints} is then the graph of y = h(x) over the set R of x where the substituted
    constraints hold, so the extremum of f over it is that of f(x, h(x)) over R, which `certify_extremum` decides
    (two-sided: attained, nothing better). Exact, no sampling: the reduction is a bijection, and R is solved by
    `exact_solveset`. Everything else abstains with a reason: a third variable, an argmax (a point, not a value), an
    interval or a domain of discourse (no reading for two variables), an integer, rational or complex variable, a
    non-polynomial f or relation (definedness and conventions are read for one variable only), no equation or two of
    them, an equation not linear in a variable with a constant coefficient, an R that is not one interval
    (DECISIONS §108)."""
    from .base import parse_or_unknown as _pu
    p = ir.task.params
    ev: dict[str, Any] = {"var": [str(v)[:40] for v in names][:4]}
    if len(names) != 2 or not all(isinstance(v, str) and v.strip() for v in names) or names[0] == names[1]:
        return unknown(LAYER, "multivariable_extremum_unsupported", t.ms, ev, flags=["multivariable_extremum"])
    if which not in ("max", "min"):
        return unknown(LAYER, "multivariable_argument_or_local_unsupported", t.ms, ev, flags=["multivariable_extremum"])
    if p.get("interval") or ctx.ir.domain_of_discourse:
        return unknown(LAYER, "multivariable_interval_unsupported", t.ms, ev, flags=["multivariable_extremum"])
    if not isinstance(p.get("f"), str):
        return unknown(LAYER, "no_function_to_optimize", t.ms, flags=["malformed_params"])
    decl = {v.name: v for v in ir.vars}
    if any(n not in decl for n in names):
        return unknown(LAYER, "multivariable_variable_not_declared", t.ms, ev, flags=["multivariable_extremum"])
    if any(decl[n].domain not in _REAL_DOMAINS for n in names):
        return unknown(LAYER, "multivariable_variable_not_real", t.ms, ev, flags=["multivariable_extremum"])
    xs = [ctx.sym(n) for n in names]
    # plain real symbols: a positive symbol would fold `x > 0` to True before it is solved
    plain = {x_: sp.Symbol(f"_mv{i}", real=True) for i, x_ in enumerate(xs)}
    f, err = _pu(LAYER, ctx.expr, p["f"])
    if err:
        return err
    rels: list = []
    srcs = list(ir.givens) + [c for n in names for c in decl[n].constraints]
    for src in srcs:
        r, err = _pu(LAYER, ctx.rel, src)
        if err:
            return err
        rels.append(r)
    for x_, n in zip(xs, names):
        kind = _REAL_DOMAINS[decl[n].domain]
        if kind == "pos":
            rels.append(sp.Gt(x_, 0, evaluate=False))
        elif kind == "nonneg":
            rels.append(sp.Ge(x_, 0, evaluate=False))
    f = f.xreplace(plain) if isinstance(f, sp.Basic) else f
    rels = [r.xreplace(plain) if isinstance(r, sp.Basic) else r for r in rels]
    ps = list(plain.values())
    allowed = set(ps)
    if not isinstance(f, sp.Expr) or (f.free_symbols - allowed) or not f.is_polynomial(*ps):
        return unknown(LAYER, "multivariable_function_not_a_polynomial_in_the_variables", t.ms, ev,
                       flags=["multivariable_extremum"])
    eqs, ineqs = [], []
    for r in rels:
        if r is sp.true:
            continue
        if not isinstance(r, sp.core.relational.Relational) or isinstance(r, sp.Ne) or (r.free_symbols - allowed) \
                or not (r.lhs - r.rhs).is_polynomial(*ps):
            return unknown(LAYER, "multivariable_condition_unsupported", t.ms, {**ev, "condition": str(r)[:120]},
                           flags=["multivariable_extremum"])
        (eqs if isinstance(r, sp.Eq) else ineqs).append(r)
    if len(eqs) != 1:
        return unknown(LAYER, f"multivariable_needs_one_equation_has_{len(eqs)}", t.ms, ev,
                       flags=["multivariable_extremum"])
    g = sp.expand(eqs[0].lhs - eqs[0].rhs)
    elim = None
    for u in reversed(ps):                        # y = h(x) first, as the variables are listed
        w = ps[0] if u is ps[1] else ps[1]
        pg = sp.Poly(g, u)
        if pg.degree() == 1:
            a = pg.coeff_monomial(u)
            if a.is_number and a.is_zero is False:
                elim = (u, w, sp.expand(-(g - a * u) / a))
                break
    if elim is None:
        return unknown(LAYER, "multivariable_equation_not_linear_in_a_variable", t.ms, {**ev, "equation": str(eqs[0])},
                       flags=["multivariable_extremum"])
    u, w, h = elim
    F = sp.expand(f.xreplace({u: h}))
    region: sp.Set = S.Reals
    for r in ineqs:
        rr = r.func(sp.expand(r.lhs.xreplace({u: h}) - r.rhs.xreplace({u: h})), 0)
        if rr is sp.true:
            continue
        if rr is sp.false:
            region = S.EmptySet
            break
        try:
            sol = exact_solveset(rr, w, S.Reals)
        except Exception:  # noqa: BLE001
            return unknown(LAYER, "condition_unsolved", t.ms, ev)
        if isinstance(sol, ConditionSet) or sol.has(ConditionSet):
            return unknown(LAYER, "condition_unsolved", t.ms, ev)
        region = sp.Intersection(region, sol)
    ev.update({"reduced_f": str(F), "eliminated": f"{u} = {h}", "region": str(region)})
    if region is S.EmptySet or region.is_empty is True:
        return unknown(LAYER, "interval_empty_under_the_conditions", t.ms, ev)
    if not isinstance(region, Interval):
        return unknown(LAYER, "multivariable_region_not_one_interval", t.ms, ev, flags=["multivariable_extremum"])
    claimed, err = _pu(LAYER, ctx.claimed, solution)
    if err:
        return err
    if isinstance(claimed, sp.Set) or not getattr(claimed, "is_number", False):
        return unknown(LAYER, "claim_is_not_a_number", t.ms, ev)
    ok, cev = certify_extremum(F, w, region, which, claimed, timeout=ctx.timeout)
    ev.update(cev)
    ev["method"] = "two_variables_by_elimination"
    if ok is True:
        return result(LAYER, "pass", 0.99, True, ev, t.ms, primary=True)
    if ok is False:
        return result(LAYER, "fail", 0.99, True, ev, t.ms, primary=True)
    return unknown(LAYER, ev.get("reason", "undecided"), t.ms, ev)



def verify(ir, solution, ctx: Ctx):
    """Task `extremum`: params {"f": str, "var": str, "interval": str,
    "which": max|min|argmax|argmin|local_max|local_min|local_argmax|local_argmin}."""
    if ir.task.kind != "extremum":
        return unknown(LAYER, "not_applicable")
    with Timer() as t:
        p = ir.task.params
        which = p.get("which", "max")
        if which not in WHICH:
            # "maximum" used to fall through to the argmin branch (audit of 25 Sep 2026)
            return unknown(LAYER, f"unknown_which:{which}")
        raw_var = p.get("var", "x")
        if isinstance(raw_var, (list, tuple)) and len(raw_var) == 1:
            raw_var = raw_var[0]
        if isinstance(raw_var, (list, tuple)):
            # several variables (maximise x*y under x + y = 10): `ctx.sym` took the list as a name and the layer
            # crashed (DECISIONS §108)
            return _verify_two_variables(ir, solution, ctx, t, raw_var, which)
        if not isinstance(raw_var, str) or not raw_var.strip():
            return unknown(LAYER, "malformed_variable", t.ms, {"var": str(raw_var)[:80]}, flags=["malformed_params"])
        if not isinstance(p.get("f"), str):
            return unknown(LAYER, "no_function_to_optimize", t.ms, flags=["malformed_params"])
        var = ctx.sym(raw_var)
        if getattr(var, "is_integer", None):
            # the certificate ranges over a real interval: with n a positive integer the maximum of
            # -(n - 3/2)**2 on [0, 3] was certified 0 (the integers give -1/4), 30 Sep 2026
            return unknown(LAYER, "variable_declared_integer", t.ms, {"var": str(var)},
                           flags=["variable_declared_integer"])
        f, err = parse_or_unknown(LAYER, ctx.expr, p["f"])
        if err:
            return err
        # a symbol a given or a declared constraint fixes is read as its value, in f and in the interval
        # (`Ctx.solved_pins`, checked by `Ctx.binding_issues`); one nothing fixes leaves the extremum
        # without a value: with a = 3 the maximum 0 of a*x on [0, 1], with b = 3 the maximum 0 of x on
        # [0, b] were certified (fourth audit TAN-02, G4)
        pins = ctx.solved_pins(var)
        f, err = parse_or_unknown(LAYER, ctx.with_pins, f, pins)
        if err:
            return err
        from .limits import membership_conditions, membership_holds_on, written_undefined_everywhere
        if written_undefined_everywhere(p["f"], ctx.ns):
            # log(-1) - log(-1) + 2 is 2 after parsing: its maximum 2 on [0, 1] was certified
            return unknown(LAYER, "f_undefined_as_written", t.ms, {"f": p["f"]}, flags=["written_domain"])
        from ..normalize.parse import parse_set_str
        iv = parse_set_str(p.get("interval", "Reals"), ctx.ns) if p.get("interval") else ctx.domain_for(var)
        iv, err = parse_or_unknown(LAYER, ctx.with_pins, iv, pins)
        if err:
            return err
        # read at the values the givens fix; the origin convention of atan2/arg on the interval (atan2(x, y) with
        # y = 1 on [0, 1]: its operand x**2 + 1 is never 0; round 9 of part d4b, RK-5), the base of a power
        # x**x or x**sqrt(2) away from 0 and the negative numbers (round 9 attack, RK-1), and an odd root's base
        # not negative (x**(1/3) on [0, 8]: son saldırı G2RK-15)
        from .domain import Convention
        members = [c for c in membership_conditions(p["f"], f, var, ctx.ns, pins)
                   if not (isinstance(iv, sp.Set) and isinstance(c.args[1], Convention)
                           and c.args[1].kind in ("origin", "zero_power", "real_power", "odd_root")
                           and membership_holds_on(c, var, [iv]))]
        if members:
            # x + x! - x! is x after parsing: its maximum -1 on [-3, -1] was certified (30 Sep 2026)
            return unknown(LAYER, "membership_condition_on_variable", t.ms,
                           {"conditions": [str(c) for c in members]}, flags=["membership_condition"])
        free = sorted({str(s_) for e in [f, iv] for s_ in getattr(e, "free_symbols", set())} - {str(var)})
        if free:
            # [0, b] or a*x with b, a free (declared positive, or under b > 5): no value to compare. One in a written
            # condition alone (x + 0*sqrt(b - x) is x after parsing, review of d4e) leaves the definedness undecided
            # (`written_undefined_in` None) and the certificate abstains below
            return condition_not_applied(LAYER, free, t.ms)
        if not p.get("interval") and ctx.unapplied_conditions(var):
            # read on ℝ, the minimum 0 of (x − 1)² was certified under x ≥ b with b free (part vi)
            return condition_not_applied(LAYER, ctx.unapplied_conditions(var), t.ms)
        cut, unbound = _conditions_on(ctx, var, bool(p.get("interval")), iv if isinstance(iv, sp.Set) else None)
        if unbound:
            return condition_not_applied(LAYER, unbound, t.ms)
        if cut is None:
            return unknown(LAYER, "condition_unsolved", t.ms)
        if isinstance(iv, sp.Set):
            iv = sp.Intersection(iv, *cut) if cut else iv
            if iv is S.EmptySet:
                return unknown(LAYER, "interval_empty_under_the_conditions", t.ms, {"f": p["f"]})
        claimed, err = parse_or_unknown(LAYER, ctx.claimed, solution)
        if err:
            return err
        claimed, err = parse_or_unknown(LAYER, ctx.with_pins, claimed, pins)    # `a` for a*x on [0, 1], a = 3
        if err:
            return err
        if isinstance(claimed, sp.Set) or not getattr(claimed, "is_number", False):
            return unknown(LAYER, "claim_is_not_a_number", t.ms)
        # f as written must be defined on the whole interval: x/x − x² parses to 1 − x², whose
        # maximum 1 sits exactly at the point x/x excludes (measured: certified CORRECT)
        from .domain import written_undefined_in
        und = written_undefined_in(p["f"], ctx.ns, var, iv, pins) if isinstance(iv, sp.Set) else False
        if und is True:
            return unknown(LAYER, "f_undefined_on_interval_as_written", t.ms, {"f": p["f"]},
                           flags=["written_domain"])
        if und is None:
            # not decided is not defined: 2**x + x - 3 >= 0 of sqrt(2**x + x - 3) is solved by no exact class, and
            # the minimum 0 of x**2 + sqrt(2**x + x - 3) - sqrt(2**x + x - 3) was certified on all of ℝ (attack on
            # d4b round 8, YO-2; the same root as d4e round 3, YO-2)
            return unknown(LAYER, "f_definedness_undecided_as_written", t.ms, {"f": p["f"]},
                           flags=["written_domain"])
        if which.startswith("local_"):
            ok, ev = certify_local_extremum(f, var, iv, which, claimed, timeout=ctx.timeout)
        else:
            if not isinstance(iv, Interval):
                return unknown(LAYER, "interval_required", 0)
            ok, ev = certify_extremum(f, var, iv, which, claimed, timeout=ctx.timeout)
    if ok is True:
        return result(LAYER, "pass", 0.99, True, ev, t.ms, primary=True)
    if ok is False:
        return result(LAYER, "fail", 0.99, True, ev, t.ms, primary=True)
    return unknown(LAYER, ev.get("reason", "undecided"), t.ms, ev)
