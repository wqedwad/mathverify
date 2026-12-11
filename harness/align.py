"""Match the hand IR's variable names to an extracted IR's, from the two problems alone (DECISIONS §99.5).

A measurement that verifies the hand-structured steps against the IR the extractor wrote compares two
texts that may name the same quantity differently: the hand IR's `n` (the smallest of three even
numbers) is the extractor's `a`, and its `c` is the largest. Read with the extractor's namespace, a
hand step about `n` names nothing, so the step layer abstains and the run reports a lost approval that
the verifier never had a chance to give (prob-007, say-004, say-009 in stage 2).

The aligner renames the hand solution only when the problems force one renaming. A map σ from the hand
IR's variables to the extracted IR's is accepted when

1. it is injective and the task kinds are equal;
2. the extracted givens (with the variables' domains) have a finite, non-empty set of models, found by
   solving their equations and checking every given and domain on each solution;
3. every hand given and hand domain, read through σ, holds on every one of those models;
4. every task parameter of the hand IR, read through σ, equals the extracted one: identically, or on
   every model;

and σ is the only map that passes. With no givens on either side, 2-3 are replaced by equal domains and
4 must hold identically (a limit of sin(x)/x at 0 against one of sin(t)/t at 0).

The solution's steps are never consulted: a map chosen because it made the steps pass would make the
measurement approve what the steps say, which is the thing it measures. Statuses:

- `unique`: exactly one map passes (`map`);
- `ambiguous`: more than one does (`candidates`); a symmetric problem such as x + y = 10, xy = 21;
- `none`: no map does (`reason`);
- `rejected`: the check cannot be made (`reason`: `no_model`, `models_not_finite`, `undecided`,
  `solve_timeout`, `too_many_vars`, `unreadable`).

`identity` is `holds` / `fails` when every hand name is also an extracted name (the identity map is one
of the candidates or not), else None: a record whose names coincide can still name different things.
"""
from __future__ import annotations

import copy
import itertools
import re
import signal
from contextlib import contextmanager
from typing import Any

import sympy as sp

_INT_DOMAINS = {"integer", "positive_integer", "nonneg_integer", "natural"}
_MAX_VARS = 7          # 7!/(7-k)! maps at most; above that the search is not attempted


class _Timeout(Exception):
    pass


@contextmanager
def _deadline(seconds: float):
    """SIGALRM where the platform has it (Linux, macOS); no limit elsewhere (Windows)."""
    if not hasattr(signal, "SIGALRM") or seconds <= 0:
        yield
        return

    def _raise(*_):
        raise _Timeout()
    old = signal.signal(signal.SIGALRM, _raise)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old)


def _ctx(ir: dict):
    from mathverify.certify.base import make_ctx
    from mathverify.intake.structured import load_problem_ir
    return make_ctx(load_problem_ir(copy.deepcopy(ir)))


def _truth(rel, vals: dict) -> bool | None:
    try:
        v = rel.subs(vals) if hasattr(rel, "subs") else rel
        if v in (sp.true, True):
            return True
        if v in (sp.false, False):
            return False
        v = sp.simplify(v)
        if v in (sp.true, True):
            return True
        if v in (sp.false, False):
            return False
    except Exception:  # noqa: BLE001 - an expression SymPy cannot evaluate is undecided
        return None
    return None


def _domain_ok(value, domain: str) -> bool | None:
    if domain == "complex":
        return True
    if value.is_real is False:
        return False
    if domain in _INT_DOMAINS:
        return value.is_integer
    return value.is_real


def _has_piecewise_part(e) -> bool:
    return any(e.has(f) for f in (sp.Mod, sp.floor, sp.ceiling, sp.Abs, sp.Piecewise, sp.sign))


def _models(ctx) -> tuple[list[dict] | None, str | None]:
    """The extracted IR's models as {Symbol: value} dicts, or (None, reason)."""
    syms = ctx.syms()
    rels = ctx.givens() + ctx.var_constraints()
    eqs = [r for r in rels if isinstance(r, sp.Equality) and not _has_piecewise_part(r)]
    if not eqs:
        return None, "models_not_finite"
    sols = sp.solve([r.lhs - r.rhs for r in eqs], syms, dict=True)
    if not sols:
        return [], "no_model"
    domains = {ctx.sym(v.name): v.domain for v in ctx.ir.vars}
    out = []
    for s in sols:
        if any(x not in s or s[x].free_symbols for x in syms):
            return None, "models_not_finite"
        vals = {x: sp.nsimplify(s[x]) if s[x].is_Float else s[x] for x in syms}
        ok = True
        for x, d in domains.items():
            t = _domain_ok(vals[x], d)
            if t is None:
                return None, "undecided"
            ok = ok and t
        for r in rels:
            t = _truth(r, vals)
            if t is None:
                return None, "undecided"
            ok = ok and t
        if ok:
            out.append(vals)
    if not out:
        return [], "no_model"
    return out, None


def _param_exprs(ctx, value):
    """A task parameter read as an expression, or the value itself when it does not read as one."""
    if isinstance(value, str):
        try:
            return ctx.expr(value)
        except Exception:  # noqa: BLE001 - a non-mathematical parameter (a mode, a label)
            return value
    if isinstance(value, (list, tuple)):
        return [_param_exprs(ctx, v) for v in value]
    if isinstance(value, dict):
        return {k: _param_exprs(ctx, v) for k, v in value.items()}
    return value


def _equal(h, x, sub: dict, models: list[dict] | None) -> bool:
    if isinstance(h, dict) or isinstance(x, dict):
        return (isinstance(h, dict) and isinstance(x, dict) and h.keys() == x.keys()
                and all(_equal(h[k], x[k], sub, models) for k in h))
    if isinstance(h, list) or isinstance(x, list):
        return (isinstance(h, list) and isinstance(x, list) and len(h) == len(x)
                and all(_equal(a, b, sub, models) for a, b in zip(h, x)))
    if isinstance(h, sp.Basic) and isinstance(x, sp.Basic):
        hr = h.xreplace(sub)
        try:
            if hr == x or sp.simplify(hr - x) == 0:
                return True
        except Exception:  # noqa: BLE001 - relations, sets: fall through to the models
            pass
        if not models:
            return False
        for m in models:
            try:
                d = sp.simplify((hr - x).subs(m))
            except Exception:  # noqa: BLE001
                return False
            if d != 0:
                return False
        return True
    if isinstance(h, sp.Basic) or isinstance(x, sp.Basic):
        return False
    return h == x


def align(hand_ir: dict, ext_ir: dict, timeout: float = 20.0) -> dict[str, Any]:
    h_names = [v["name"] if isinstance(v, dict) else str(v) for v in hand_ir.get("vars") or []]
    x_names = [v["name"] if isinstance(v, dict) else str(v) for v in ext_ir.get("vars") or []]
    out: dict[str, Any] = {"status": None, "map": None, "candidates": [], "reason": None,
                           "identity": "pending" if set(h_names) <= set(x_names) else None}

    def done(status, reason=None):
        out["status"], out["reason"] = status, reason
        if out["identity"] == "pending":
            ident = {n: n for n in h_names}
            out["identity"] = "holds" if ident in out["candidates"] else "fails"
        if status == "unique":
            out["map"] = out["candidates"][0]
        return out

    def kind(ir):
        t = ir.get("task") or {}
        return t if isinstance(t, str) else t.get("kind")
    if kind(hand_ir) != kind(ext_ir):
        return done("none", "task_kind_differs")
    if len(h_names) > len(x_names):
        return done("none", "fewer_extracted_vars")
    if len(x_names) > _MAX_VARS:
        return done("rejected", "too_many_vars")
    try:
        with _deadline(timeout):
            ch, cx = _ctx(hand_ir), _ctx(ext_ir)
            h_rels = ch.givens() + ch.var_constraints()
            h_dom = {v.name: v.domain for v in ch.ir.vars}
            x_dom = {v.name: v.domain for v in cx.ir.vars}
            x_params = _param_exprs(cx, (ext_ir.get("task") or {}).get("params", {}) if isinstance(ext_ir.get("task"), dict) else {})
            h_params = _param_exprs(ch, (hand_ir.get("task") or {}).get("params", {}) if isinstance(hand_ir.get("task"), dict) else {})
            if not ext_ir.get("givens"):
                if hand_ir.get("givens"):
                    return done("rejected", "models_not_finite")
                models = None
            else:
                models, why = _models(cx)
                if why:
                    return done("rejected", why)
            for perm in itertools.permutations(x_names, len(h_names)):
                sigma = dict(zip(h_names, perm))
                sub = {ch.sym(h): cx.sym(x) for h, x in sigma.items()}
                if models is None:
                    if any(h_dom[h] != x_dom[x] for h, x in sigma.items()):
                        continue
                else:
                    ok = True
                    for m in models:
                        vals = {ch.sym(h): m[cx.sym(x)] for h, x in sigma.items()}
                        if any(not _domain_ok(vals[ch.sym(h)], h_dom[h]) for h in h_names):
                            ok = False
                            break
                        if any(_truth(r, vals) is not True for r in h_rels):
                            ok = False
                            break
                    if not ok:
                        continue
                if _equal(h_params, x_params, sub, models):
                    out["candidates"].append(sigma)
    except _Timeout:
        return done("rejected", "solve_timeout")
    except Exception as e:  # noqa: BLE001 - an IR this harness cannot read is reported, not guessed
        out["error"] = f"{type(e).__name__}: {e}"[:300]
        return done("rejected", "unreadable")
    n = len(out["candidates"])
    return done("unique" if n == 1 else "ambiguous" if n > 1 else "none",
                None if n else "no_map_passes")


def rename_solution(solution: dict, sigma: dict[str, str]) -> dict:
    """The solution with every hand name replaced by its image, all at once, as whole identifiers."""
    sol = copy.deepcopy(solution)
    moved = {h: x for h, x in sigma.items() if h != x}
    if not moved:
        return sol
    pat = re.compile(r"(?<![A-Za-z_0-9.])(" + "|".join(sorted(map(re.escape, moved), key=len, reverse=True))
                     + r")(?![A-Za-z_0-9])")

    def ren(s):
        return pat.sub(lambda m: moved[m.group(1)], s) if isinstance(s, str) else s
    for st in sol.get("steps") or []:
        if isinstance(st, dict) and "claim" in st:
            st["claim"] = ren(st["claim"])
    ca = sol.get("claimed_answer")
    if isinstance(ca, dict) and isinstance(ca.get("payload"), str):
        ca["payload"] = ren(ca["payload"])
    return sol
