"""Review of the P2 argument reading (DECISIONS §103): each test pins an invariant the review found broken.

A1  a layer withdrawn as a convention keeps every flag it carried (a refuted note, an unbound symbol stay seen).
A2  `answer_only` without a step layer only on the verifier's positive word that no claim was written.
A3  the step accounts are a closed set; an unknown account, or entries that do not cover the steps, is a gap.
A4  the aside readers never write the premise pool, the definitions or the case claims (an AST guard).
A6  the harness's solution-level verdict is fail-closed.
M1  a domain reminder is read the same wherever it stands; a counterexample must be a REAL instance of the premises.
M2  `conclude NAME = v` either restates the answer or stays unread; it never defines.
M3  a name bound to two different values by the asides leaves both undecided.
M4  only a trailing degree mark of one number is read as a degree mark."""
from __future__ import annotations

import ast
import copy

import pytest

from harness.loader import load_items, split_for_verifier
from harness.metrics import solution_verdict as record_solution_verdict
from mathverify import verifier as V
from mathverify.steps.deterministic import ACCOUNTS, Account, RESTRICTION
from mathverify.types import ArgumentGap, ArgumentStatus, LayerResult
from mathverify.verifier import NO_WRITTEN_CLAIM, argument_status, verify

from conftest import ROOT

SRC = ROOT / "src" / "mathverify"


@pytest.fixture(scope="module")
def items():
    return {it["id"]: it for it in load_items(ROOT / "evalset" / "items")}


def _step(sid, kind, claim, frm=()):
    return {"id": sid, "kind": kind, "claim": claim, "from": list(frm), "text": ""}


def _run(items, iid, add=(), at=None):
    ir, sol, _labels = split_for_verifier(items[iid])
    ir, sol = copy.deepcopy(ir), copy.deepcopy(sol)
    for k, st in enumerate(add):
        if at is None:
            sol["steps"].append(st)
        else:
            sol["steps"].insert(at + k, st)
    return verify(ir, sol)


def _entry(r, sid):
    la = next(la for la in r.layers if la.layer == "steps.refute")
    return next(e for e in la.evidence["steps"] if e["id"] == sid)


# ---- A1: the arg-convention path keeps the step layer's flags ------------------------------------------------------
_PRINCIPAL = [("eq", "Abs(1 - I) = sqrt(2)"), ("eq", "arg(1 - I) = -pi/4"),
              ("eq", "(1 - I)**10 = 32*(cos(-5*pi/2) + I*sin(-5*pi/2))")]


def _complex_power(steps, run_steps=True):
    ir = {"task": {"kind": "evaluate", "params": {"expr": "(1 - I)**10"}}, "vars": [], "givens": [],
          "answer_shape": "scalar", "domain_of_discourse": "complex"}
    sol = {"claimed_answer": {"kind": "value", "payload": "-32*I"},
           "steps": [_step(f"s{i + 1}", k, c) for i, (k, c) in enumerate(steps)]}
    return verify(ir, sol, run_steps=run_steps)


def test_principal_steps_alone_stay_correct():
    # the control: the principal-argument steps fail in one arg reading only (a convention), nothing else is written
    r = _complex_power(_PRINCIPAL)
    assert r.verdict == "CORRECT"


@pytest.mark.parametrize("extra,flag", [(("note", "1 + 1 = 3"), "unchecked_claim_refuted"),
                                        (("eq", "qq + 1 = 5"), "step_symbols_unbound")])
def test_a_convention_keeps_the_step_flags(extra, flag):
    # with the convention steps, a refuted note / an unbound symbol was CORRECT (the rebuilt layer lost the flag);
    # the same addition without them is UNKNOWN: the convention must not hide it
    alone = _complex_power([extra])
    both = _complex_power(_PRINCIPAL + [extra])
    assert alone.verdict == "UNKNOWN" and flag in alone.flags
    assert both.verdict != "CORRECT" and flag in both.flags
    assert both.solution_verdict != "CORRECT"


def test_a_false_step_with_the_convention_steps_is_still_incorrect():
    assert _complex_power(_PRINCIPAL + [("eq", "1 + 1 = 3")]).verdict == "INCORRECT"


def _layer_rebuilds(tree):
    """(function name, line) of every call that builds a layer from an existing one's name (`unknown(la.layer, ...)`,
    `LayerResult(la.layer, ...)`) or replaces a layer's flags (`replace(la, flags=...)` not built from `.flags`)."""
    out, stack = [], []

    class Walk(ast.NodeVisitor):
        def visit_FunctionDef(self, node):
            stack.append(node.name)
            self.generic_visit(node)
            stack.pop()

        def visit_Call(self, node):
            f = node.func
            name = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else None
            first = node.args[0] if node.args else None
            if name in ("unknown", "LayerResult") and isinstance(first, ast.Attribute) and first.attr == "layer":
                out.append((stack[-1] if stack else None, node.lineno))
            if name == "replace":
                for kw in node.keywords:
                    if kw.arg == "flags" and not any(isinstance(x, ast.Attribute) and x.attr == "flags"
                                                     for x in ast.walk(kw.value)):
                        out.append((stack[-1] if stack else None, node.lineno))
            self.generic_visit(node)

    Walk().visit(tree)
    return out


def test_no_layer_rebuild_drops_flags():
    # every rebuild of an existing layer goes through `verifier.withdrawn`, which keeps its flags (A1)
    bad = []
    for p in sorted(SRC.rglob("*.py")):
        for fn, line in _layer_rebuilds(ast.parse(p.read_text(encoding="utf-8"))):
            if not (p.name == "verifier.py" and fn == "withdrawn"):
                bad.append(f"{p.relative_to(SRC)}:{line} in {fn}")
    assert not bad, bad
    # the guard sees a rebuild when one is written
    planted = ast.parse("def f(la):\n    return unknown(la.layer, 'x', flags=['y'])\n")
    assert _layer_rebuilds(planted) == [("f", 2)]


def test_withdrawn_keeps_every_flag_but_the_refutation():
    la = LayerResult("steps.refute", "fail", 1.0, True, {"steps": []}, 0.0,
                     flags=["step_refuted", "unchecked_claim_refuted", "step_symbols_unbound"])
    out = V.withdrawn(la, "why", extra=["arg_convention"])
    assert out.verdict == "unknown"
    assert set(out.flags) == {"unchecked_claim_refuted", "step_symbols_unbound", "arg_convention"}


# ---- A2: run_steps=False is never a silent answer_only ---------------------------------------------------------------
def test_unread_claims_are_partly_read():
    r = _complex_power([("eq", "1 + 1 = 3")], run_steps=False)
    assert r.argument == ArgumentStatus.PARTLY_READ
    assert r.argument_gaps == [ArgumentGap.STEPS_NOT_RUN.value]
    assert r.solution_verdict != "CORRECT"


def test_a_solution_without_claims_is_answer_only():
    for run_steps in (True, False):
        r = _complex_power([], run_steps=run_steps)
        assert NO_WRITTEN_CLAIM in r.flags
        assert (r.argument, r.argument_gaps) == (ArgumentStatus.ANSWER_ONLY, [ArgumentGap.NO_CLAIM.value])


@pytest.mark.parametrize("flags,extra", [([], ()), ([NO_WRITTEN_CLAIM], ("path_b_downgraded",)),
                                         (["steps_not_checked"], ())])
def test_steps_not_run_never_goes_with_another_status(flags, extra):
    status, gaps = argument_status([], flags, extra)
    if NO_WRITTEN_CLAIM in flags:
        assert ArgumentGap.STEPS_NOT_RUN.value not in gaps
    if ArgumentGap.STEPS_NOT_RUN.value in gaps or extra:
        assert status == ArgumentStatus.PARTLY_READ
    assert status != ArgumentStatus.ANSWER_ONLY or flags == [NO_WRITTEN_CLAIM] and not extra


# ---- A3: a closed set of accounts ------------------------------------------------------------------------------------
_EXPECTED = {   # account -> (status, gaps) of a solution with that one step
    "V": (ArgumentStatus.CLAIMS_VERIFIED, [ArgumentGap.NO_ANCHOR.value]),
    "V_ASIDE": (ArgumentStatus.CLAIMS_VERIFIED, [ArgumentGap.NO_ANCHOR.value]),
    "DEF": (ArgumentStatus.ANSWER_ONLY, [ArgumentGap.NO_CLAIM.value]),
    "ASSUME": (ArgumentStatus.ANSWER_ONLY, [ArgumentGap.NO_CLAIM.value]),
    "PROSE": (ArgumentStatus.ANSWER_ONLY, [ArgumentGap.NO_CLAIM.value]),
    "RESTRICT": (ArgumentStatus.ANSWER_ONLY, [ArgumentGap.NO_CLAIM.value]),
    "UNREAD": (ArgumentStatus.PARTLY_READ, [ArgumentGap.CLAIM_UNDECIDED.value]),
    "STATES_ANSWER": (ArgumentStatus.PARTLY_READ, [ArgumentGap.CLAIM_UNDECIDED.value]),
    "ASIDE_UNREAD": (ArgumentStatus.PARTLY_READ, [ArgumentGap.UNCHECKED_KIND_CLAIM_UNREAD.value]),
    "ASIDE_REFUTED": (ArgumentStatus.PARTLY_READ, [ArgumentGap.UNCHECKED_KIND_CLAIM_REFUTED.value]),
    "REFUTED": (ArgumentStatus.REFUTED, []),
    "BOGUS": (ArgumentStatus.PARTLY_READ, [ArgumentGap.CLAIM_UNDECIDED.value]),
    None: (ArgumentStatus.PARTLY_READ, [ArgumentGap.CLAIM_UNDECIDED.value]),
}


def _step_layer(entries, n_total=None, coverage=True):
    ev = {"steps": entries, "n_total": len(entries) if n_total is None else n_total}
    if coverage:
        ev["coverage"] = {}
    return LayerResult("steps.refute", "unknown", 0.5, False, ev, 0.0)


def test_the_table_covers_every_account():
    assert set(ACCOUNTS) == {a.value for a in Account} == set(_EXPECTED) - {"BOGUS", None}


@pytest.mark.parametrize("account", list(_EXPECTED))
def test_every_account_value_has_one_reading(account, monkeypatch):
    monkeypatch.setattr(V, "step_account", lambda e, certified: account)
    entry = {"id": "s1", "status": "unknown", "anchor": False, "read": None}
    assert argument_status([_step_layer([entry])], []) == _EXPECTED[account]
    # the invariant behind the table: a solution-level CORRECT only where the account read or excused the claim
    status, _ = _EXPECTED[account]
    assert (status in (ArgumentStatus.CLAIMS_VERIFIED, ArgumentStatus.ANSWER_ONLY)) == (
        account in ("V", "V_ASIDE", "DEF", "ASSUME", "PROSE", "RESTRICT"))


@pytest.mark.parametrize("n_total,coverage,entries", [(2, True, 1), (0, True, 1), (None, False, 1), (1, True, "x")])
def test_entries_that_do_not_cover_the_steps_are_not_read(n_total, coverage, entries, monkeypatch):
    monkeypatch.setattr(V, "step_account", lambda e, certified: "V")
    es = [{"id": "s1", "anchor": True}] if entries == 1 else entries
    la = _step_layer(es if isinstance(es, list) else [], n_total, coverage)
    if not isinstance(es, list):
        la.evidence["steps"] = es
    assert argument_status([la], []) == (ArgumentStatus.PARTLY_READ, [ArgumentGap.STEPS_NOT_RUN.value])


# ---- A4: the aside readers write no premise state --------------------------------------------------------------------
_READER_ROOTS = ("read_aside", "unread_conflicting_bindings")
# the shared state an aside reader may write: its abstention flags, the claim it read (for the anchor test), the
# names it bound (M3) and its own time budget. Everything else `check_steps` keeps is premise state: the parsed
# claims and their cases, the verified ids, the definitions, the tied/seen symbols, the choices, the givens, the
# restrictions, the window, the counters, the entries of the other steps. A new variable is protected by default.
_READER_WRITABLE = frozenset({"step_flags", "read_claims", "aside_bindings", "aside_spent", "started"})
_MUTATORS = frozenset({"add", "append", "extend", "insert", "update", "pop", "popitem", "setdefault", "clear",
                       "discard", "remove", "sort", "reverse", "difference_update", "intersection_update",
                       "symmetric_difference_update", "__setitem__", "__delitem__"})


def _root(node):
    while isinstance(node, (ast.Subscript, ast.Attribute, ast.Starred)):
        node = node.value
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in (
            "values", "items", "keys", "get", "copy"):
        return _root(node.func.value)
    return node.id if isinstance(node, ast.Name) else None


def _aside_reader_violations(source: str) -> list[str]:
    tree = ast.parse(source)
    cs = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "check_steps")
    body = cs.body[0].body if isinstance(cs.body[0], ast.With) else cs.body
    closures = {n.name: n for n in body if isinstance(n, ast.FunctionDef)}
    shared = set()
    for n in body:
        targets = n.targets if isinstance(n, ast.Assign) else [n.target] if isinstance(n, (ast.AnnAssign,
                                                                                         ast.AugAssign)) else []
        for t in targets:
            shared |= {x.id for x in ast.walk(t) if isinstance(x, ast.Name)}
    protected = shared - _READER_WRITABLE
    missing = [r for r in _READER_ROOTS if r not in closures]
    if missing:
        return [f"reader {r} not found" for r in missing]
    for name in ("parsed", "verified", "defs", "case_claims", "choices", "givens", "window", "per_step"):
        if name not in protected:
            return [f"premise state {name} not found among the shared variables"]
    # every closure a reader calls is a reader too
    readers, todo = set(), list(_READER_ROOTS)
    while todo:
        r = todo.pop()
        if r in readers:
            continue
        readers.add(r)
        todo += [c.func.id for c in ast.walk(closures[r]) if isinstance(c, ast.Call)
                 and isinstance(c.func, ast.Name) and c.func.id in closures]
    out = []
    for r in sorted(readers):
        f = closures[r]
        local = {a.arg for a in ast.walk(f.args) if isinstance(a, ast.arg)}
        aliases = set()
        for x in ast.walk(f):
            if isinstance(x, ast.Nonlocal):
                out += [f"{r}: nonlocal {n}" for n in x.names if n in protected]
            if isinstance(x, (ast.Assign, ast.AnnAssign, ast.AugAssign, ast.NamedExpr)) and getattr(x, "value", None):
                if _root(x.value) in protected or _root(x.value) in aliases:
                    ts = x.targets if isinstance(x, ast.Assign) else [x.target]
                    aliases |= {t.id for t in ts if isinstance(t, ast.Name)}
            if isinstance(x, (ast.For, ast.comprehension)) and (_root(x.iter) in protected or _root(x.iter) in aliases):
                aliases |= {t.id for t in ast.walk(x.target) if isinstance(t, ast.Name)}
        bad_roots = protected | aliases
        for x in ast.walk(f):
            targets = []
            if isinstance(x, (ast.Assign, ast.Delete)):
                targets = x.targets
            elif isinstance(x, (ast.AugAssign, ast.AnnAssign)):
                targets = [x.target]
            for t in targets:
                for tt in (t.elts if isinstance(t, ast.Tuple) else [t]):
                    if isinstance(tt, (ast.Subscript, ast.Attribute)) and _root(tt) in bad_roots:
                        out.append(f"{r}:{x.lineno} writes into {_root(tt)}")
                    if isinstance(tt, ast.Name) and tt.id in protected and tt.id not in local and any(
                            isinstance(n, ast.Nonlocal) and tt.id in n.names for n in ast.walk(f)):
                        out.append(f"{r}:{x.lineno} rebinds {tt.id}")
            if isinstance(x, ast.Call) and isinstance(x.func, ast.Attribute) and x.func.attr in _MUTATORS \
                    and _root(x.func.value) in bad_roots:
                out.append(f"{r}:{x.lineno} calls {_root(x.func.value)}.{x.func.attr}")
    return out


def _deterministic_source():
    return (SRC / "steps" / "deterministic.py").read_text(encoding="utf-8")


def test_aside_readers_write_no_premise_state():
    assert _aside_reader_violations(_deterministic_source()) == []


@pytest.mark.parametrize("planted", [
    "parsed[st.id] = None",
    "defs.update({})",
    "verified.add(st.id)",
    "case_claims.setdefault(st.id, None)",
    "nonlocal choices",
    "pool = givens\n            pool.append(None)",
    "for e in per_step:\n                e['account'] = 'V'",
    "del window[0]",
])
def test_the_guard_sees_a_planted_write(planted):
    src = _deterministic_source()
    anchor = "        def read_aside(st, entry: dict) -> None:\n"
    assert anchor in src
    body_start = src.index(anchor) + len(anchor)
    # after the docstring of read_aside: insert as its first statement
    doc_end = src.index('"""', src.index('"""', body_start) + 3) + 3
    lines = planted.split("\n")
    stmt = "\n".join(("            " + ln) if i == 0 else ln for i, ln in enumerate(lines))
    if planted.startswith("nonlocal"):
        stmt += "\n            choices = {}"
    mutated = src[:doc_end] + "\n" + stmt + src[doc_end:]
    assert _aside_reader_violations(mutated), planted


def test_the_guard_follows_the_readers_calls():
    # a write moved into a helper closure the readers call is still seen
    src = _deterministic_source()
    anchor = "        def answer_name(name: str) -> bool:\n"
    i = src.index(anchor) + len(anchor)
    doc_end = src.index('"""', src.index('"""', i) + 3) + 3
    mutated = src[:doc_end] + "\n            tied.add(name)" + src[doc_end:]
    assert any("tied" in v for v in _aside_reader_violations(mutated))


# ---- A6: the harness reads the solution-level verdict fail-closed ----------------------------------------------------
@pytest.mark.parametrize("verdict", ["CORRECT", "UNKNOWN", "INCORRECT", None])
@pytest.mark.parametrize("argument", [a.value for a in ArgumentStatus] + [None, "bogus"])
@pytest.mark.parametrize("stored", ["CORRECT", "UNKNOWN", "INCORRECT", None])
def test_record_solution_verdict_is_fail_closed(verdict, argument, stored):
    r = {"verdict": verdict, "argument": argument, "solution_verdict": stored, "argument_gaps": []}
    out = record_solution_verdict(r)
    ok = argument in ("reaches_answer", "claims_verified", "answer_only")
    if verdict == "INCORRECT":
        assert out == "INCORRECT"
    elif verdict == "CORRECT" and ok and stored == "CORRECT":
        assert out == "CORRECT"
    else:
        assert out == "UNKNOWN"


# ---- M1: a reminder's reading does not depend on its position --------------------------------------------------------
_REMINDERS = [("ayt-lim-006", "x > 0"), ("ayt-lim-004", "x > 3"), ("ayt-lim-001", "x != 3"),
              ("ayt-lim-001", "x < 3"), ("ayt-lim-001", "x > 0"), ("ayt-lim-001", "x**2 != 4")]


@pytest.mark.parametrize("iid,claim", _REMINDERS)
def test_a_reminder_reads_the_same_first_and_last(items, iid, claim):
    first = _run(items, iid, [_step("r1", "assert", claim)], at=0)
    last = _run(items, iid, [_step("r1", "assert", claim)])
    key = lambda r: (r.verdict, r.argument, r.solution_verdict, _entry(r, "r1")["account"])  # noqa: E731
    assert key(first) == key(last)
    assert _entry(last, "r1")["account"] == "RESTRICT"
    assert last.verdict == "CORRECT"


@pytest.mark.parametrize("claim", ["a > 17", "a < 0", "a != 16"])
def test_a_false_reminder_is_refuted_first_and_last(items, claim):
    for at in (0, None):
        r = _run(items, "tyt-prob-001", [_step("r1", "assert", claim)], at=at)
        assert _entry(r, "r1")["account"] == "ASIDE_REFUTED"
        assert r.verdict == "UNKNOWN" and "unchecked_claim_refuted" in r.flags


def test_no_refutation_at_a_point_where_the_premises_are_not_real(items):
    # x*log(x) = log(x)/(1/x) "holds" at x = -1 only as a complex equality; it refuted the right reminder `x > 0`
    r = _run(items, "ayt-lim-006", [_step("r1", "assert", "x > 0")])
    assert _entry(r, "r1")["read"] == RESTRICTION
    assert "unchecked_claim_refuted" not in r.flags


# ---- M2: a conclusion line either restates the answer or stays unread ------------------------------------------------
@pytest.mark.parametrize("iid,claim", [("ayt-tur-004", "turev = x/(x**2 + 1)"), ("ayt-int-001", "F = x*log(x) + x"),
                                       ("ayt-lim-001", "L = x + 2"), ("ayt-ana-002", "d = 7°")])
def test_a_wrong_conclusion_never_defines(items, iid, claim):
    r = _run(items, iid, [_step("c1", "conclude", claim)])
    e = _entry(r, "c1")
    assert e["account"] != "DEF" and e.get("read") != "states_the_answer"
    assert r.solution_verdict != "CORRECT"


@pytest.mark.parametrize("iid,claim", [("ayt-tur-004", "turev = 2*x/(x**2 + 1)"), ("ayt-lim-001", "L = 4"),
                                       ("ayt-ana-002", "d = 5")])
def test_a_conclusion_that_restates_the_answer_still_does(items, iid, claim):
    r = _run(items, iid, [_step("c1", "conclude", claim)])
    assert _entry(r, "c1")["read"] == "states_the_answer"
    assert r.solution_verdict == "CORRECT"


# ---- M3: one name, two values ---------------------------------------------------------------------------------------
@pytest.mark.parametrize("order", [0, 1])
def test_two_values_for_one_name_leave_both_undecided(items, order):
    steps = [_step("d1", "note", "L = 25"), _step("c1", "conclude", "L = 4")]
    r = _run(items, "ayt-lim-001", steps if order == 0 else steps[::-1])
    for sid in ("d1", "c1"):
        assert _entry(r, sid)["read_reason"] == "conflicting_bindings_of_a_name"
    assert r.solution_verdict != "CORRECT"


def test_one_value_for_one_name_is_no_conflict(items):
    r = _run(items, "ayt-lim-001", [_step("d1", "note", "L = 4"), _step("c1", "conclude", "L = 4")])
    assert r.solution_verdict == "CORRECT"
    r = _run(items, "ayt-lim-001", [_step("d1", "note", "L = 25")])
    assert _entry(r, "d1")["account"] == "DEF" and r.solution_verdict == "CORRECT"


# ---- M4: a degree mark is the trailing mark of one number ------------------------------------------------------------
@pytest.mark.parametrize("claim", ["m = 7°*10°", "m = 70*sin(90°)"])
def test_inner_degree_marks_are_not_stripped(items, claim):
    r = _run(items, "tyt-geo-002", [_step("c1", "conclude", claim)])
    assert _entry(r, "c1")["read"] != "states_the_answer"
    assert r.solution_verdict != "CORRECT"


def test_a_trailing_degree_mark_still_restates(items):
    r = _run(items, "tyt-geo-002", [_step("c1", "conclude", "m = 70°")])
    assert _entry(r, "c1")["read"] == "states_the_answer"


# ---- A5: the solver records carry the argument axis ------------------------------------------------------------------
@pytest.mark.parametrize("claims,expect", [
    ([], ("answer_only", "CORRECT")),
    ([("note", "1 + 1 = 3")], ("partly_read", "UNKNOWN")),
    ([("eq", "1 + 1 = 3 +")], ("partly_read", "UNKNOWN")),       # downgraded by the sanitiser: never solution-CORRECT
])
def test_solver_records_carry_the_argument(items, claims, expect, monkeypatch):
    from mathverify.llm.base import LLMResponse
    from mathverify.resolve import cross_family as CF
    ir, sol, _labels = split_for_verifier(items["tyt-prob-001"])
    parsed = {"claimed_answer": dict(sol["claimed_answer"]),
              "steps": [{"id": f"s{i + 1}", "kind": k, "claim": c} for i, (k, c) in enumerate(claims)]}

    class _Model:
        def complete(self, system, user, **kw):
            return LLMResponse(text="", parsed=parsed, provider="f", model="f")

    monkeypatch.setattr(CF, "get_client", lambda family, model=None: _Model())
    out = CF.solve_with_family("q", None, ir, "anthropic")
    assert (out["argument"], out["solution_verdict"]) == expect, out
    assert out["verdict"] in ("CORRECT", "UNKNOWN")
    assert bool(out["downgraded_steps"]) == (claims[:1] == [("eq", "1 + 1 = 3 +")])
    if out["downgraded_steps"]:
        assert ArgumentGap.STEPS_DOWNGRADED.value in out["argument_gaps"]
