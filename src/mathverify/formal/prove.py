"""L7: prove the deterministically generated statement in Lean 4 + Mathlib, then audit.

Order (positive evidence only — handoff §3 rule 4):
  1. statement from the IR (deterministic; no model involved)          formal/statement.py
     every command sent for it (proof attempts, both probes) has autoImplicit off
  2. tactic ladder: cheap Mathlib automation first, no model at all
  3. if that fails, a cross-family model writes a proof, with a bounded repair loop fed the
     real Lean error messages
  4. audits before any `pass`: no `sorry`, axioms ⊆ {propext, Classical.choice, Quot.sound},
     hypotheses not contradictory (vacuity probe), hypotheses actually used (no-hyp probe),
     hypotheses SATISFIABLE (sat probe: Lean proves `∃ …, hyps` at the template's witness);
     a probe Lean never answered (timeout, dead REPL) fails the audit
A failed proof is NEVER evidence against the claim ("kanıtlayamadım" ≠ "yanlış").
"""
from __future__ import annotations

import re
import time
from typing import Any

from ..certify.base import Timer, result, unknown
from ..llm import get_client, other_family, LLMError
from ..llm.schemas import _obj, _s
from .lean_client import LeanClient, LeanResult, get_lean, LeanUnavailable
from .statement import AUTOIMPLICIT_OFF, LeanStatement, build_statement

__all__ = ["prove_statement", "l7_layer", "TACTIC_LADDER", "IFF_LADDER", "ladder_for", "PROOF_SCHEMA",
           "SAFE_AXIOMS", "NO_VERDICT", "lean_judged"]

LAYER = "formal.lean"

SAFE_AXIOMS = {"propext", "Classical.choice", "Quot.sound"}

# LeanClient._send_raw's own errors: Lean gave no verdict on the code because the call timed out
# (REPL killed), the REPL died, the pipe broke, or the reply was not JSON. harness/run_lean.py keeps
# no copy: it imports NO_VERDICT and lean_judged from here (a test checks they are these objects).
NO_VERDICT = ("lean timeout after", "empty reply (REPL died)", "write failed", "bad JSON from REPL")


def lean_judged(r: LeanResult) -> bool:
    """Did Lean itself judge this code? It did when the code compiled clean, or when it failed
    with at least one Lean error that is not a transport failure (NO_VERDICT). A timeout, a dead
    REPL, or a failure with no error at all is no verdict: fail closed. harness.run_lean's
    attempt_answered applies this function to a ladder attempt as prove_statement stored it
    (`ok` = the result's `clean`, its first two errors)."""
    if r.timed_out:
        return False
    if r.clean:
        return True
    return any(not str(e).startswith(NO_VERDICT) for e in r.errors)


TACTIC_LADDER = [
    "  norm_num",
    "  omega",
    "  linarith",
    "  nlinarith",
    "  nlinarith [sq_nonneg (a - b), sq_nonneg (a + b)]",
    "  field_simp at *; linarith",
    "  field_simp at *; nlinarith",
    "  norm_num; linarith",
    "  simp_all; linarith",
    "  decide",
]

# solution-set goals: (∀ x, conds → (eq ↔ x = r ∨ ...)) ∧ conds[r] ∧ eq[r] ∧ ...
IFF_LADDER = [
    "  refine ⟨fun x hx => ?_, by norm_num⟩ <;> constructor <;> intro h <;> [linarith; linarith]",
    "  refine ⟨fun x hx => ?_, ?_, ?_⟩ <;> [skip; norm_num; norm_num] <;>\n"
    "    rw [div_eq_iff hx] <;> constructor <;> intro h <;> linarith",
    "  constructor\n"
    "  · intro x hx\n"
    "    rw [div_eq_iff hx]\n"
    "    constructor <;> intro h <;> linarith\n"
    "  · norm_num",
    "  refine ⟨fun x hx => ?_, by norm_num, by norm_num⟩\n"
    "  field_simp\n"
    "  constructor <;> intro h <;> linarith",
    "  refine ⟨fun x => ?_, by norm_num⟩\n"
    "  constructor <;> intro h <;> [linarith; linarith]",
    "  norm_num\n"
    "  intro x\n"
    "  constructor <;> intro h <;> linarith",
    "  constructor <;> intro x <;> norm_num <;> intro h <;> linarith",
    "  refine ⟨fun x hx => ?_, ?_⟩ <;> norm_num <;> intro h <;> nlinarith",
]


# ∀ x y, (claimed curve equation) ↔ (the one the conditions determine)
EQUATION_OF_LADDER = [
    "  intro x y\n  constructor <;> intro h <;> linarith",
    "  intro x y\n  constructor <;> intro h <;> nlinarith [h, sq_nonneg x, sq_nonneg y]",
    "  intro x y\n  constructor <;> intro h <;> ring_nf at h ⊢ <;> linarith",
    "  intro x y\n  constructor <;> intro h <;> ring_nf at h ⊢ <;> nlinarith [h]",
]

# ∀ x, (inequality) ↔ (a < x ∧ x < b), and the rational case ∀ x, d ≠ 0 → (p/d ≥ 0 ↔ ...)
INEQ_LADDER = [
    "  intro x\n  constructor\n  · intro h\n    constructor <;> nlinarith\n  · rintro ⟨h1, h2⟩\n    nlinarith",
    "  intro x\n  constructor\n  · intro h\n    refine ⟨by nlinarith, by nlinarith⟩\n  · rintro ⟨h1, h2⟩\n    nlinarith [h1, h2, mul_pos (sub_pos.mpr h1) (sub_pos.mpr h2)]",
    "  intro x hx\n  rw [ge_iff_le, div_nonneg_iff]\n  constructor\n"
    "  · rintro (⟨h1, h2⟩ | ⟨h1, h2⟩)\n    · right; linarith\n"
    "    · left\n      rcases lt_or_eq_of_le h2 with h3 | h3\n      · linarith\n      · exact absurd h3 hx\n"
    "  · rintro (h | h)\n    · right; constructor <;> linarith\n    · left; constructor <;> linarith",
    "  intro x hx\n  rw [ge_iff_le, div_nonneg_iff]\n  constructor\n"
    "  · rintro (⟨h1, h2⟩ | ⟨h1, h2⟩)\n    · left; linarith\n"
    "    · right\n      rcases lt_or_eq_of_le h2 with h3 | h3\n      · linarith\n      · exact absurd h3 hx\n"
    "  · rintro (h | h)\n    · left; constructor <;> linarith\n    · right; constructor <;> linarith",
    "  intro x\n  constructor <;> intro h <;> [skip; skip] <;> nlinarith",
]

# matrix goals over Fin n: entry-wise after `ext` / `funext`. Measured in this toolchain:
# `dotProduct` lives at the root (not `Matrix.dotProduct`), and every matrix literal needs its
# element type ascribed or it elaborates as ℕ.
MATRIX_LADDER = [
    "  constructor <;>\n    (ext i j; fin_cases i <;> fin_cases j <;>\n"
    "      norm_num [Matrix.mul_apply, Matrix.one_apply, Fin.sum_univ_succ])",
    "  ext i j\n  fin_cases i <;> fin_cases j <;>\n"
    "    norm_num [Matrix.mul_apply, Matrix.one_apply, Fin.sum_univ_succ, pow_succ]",
    "  refine ⟨?_, ?_⟩\n"
    "  · funext i\n    fin_cases i <;> norm_num [Matrix.mulVec, dotProduct, Fin.sum_univ_succ]\n"
    "  · intro h\n    have h0 := congrFun h 0\n    norm_num at h0",
    "  refine ⟨?_, by norm_num [Matrix.det_fin_two]⟩\n"
    "  funext i\n  fin_cases i <;> norm_num [Matrix.mulVec, dotProduct, Fin.sum_univ_succ]",
    "  norm_num [Matrix.det_fin_two, Matrix.mul_fin_two, Matrix.one_fin_two]",
]

COUNT_LADDER = [
    "  refine ⟨fun x hx => ?_, by decide⟩\n  simp only [Finset.mem_Icc, abs_lt] at *\n  omega",
    "  refine ⟨fun x hx => ?_, by decide⟩\n  simp only [Finset.mem_Icc] at *\n  nlinarith [hx]",
    "  refine ⟨fun x hx => ?_, by decide⟩\n  simp only [Finset.mem_Icc]\n  constructor <;> nlinarith [hx]",
]

SUM_LADDER = ["  decide", "  norm_num [Finset.sum_Icc_succ_top]", "  simp [Finset.sum_Icc_succ_top]; norm_num"]

# ∫ x in a..b, f x = v — Mathlib's interval integral, with the closed-form lemmas
_INT_LEMMAS = ("integral_pow, integral_id, intervalIntegral.integral_const, integral_sin, integral_cos, "
               "integral_exp, integral_one_div, intervalIntegral.integral_const_mul, "
               "intervalIntegral.integral_add, intervalIntegral.integral_sub, "
               "intervalIntegral.integral_smul")
INTEGRAL_LADDER = [
    f"  norm_num [{_INT_LEMMAS}]",
    f"  simp [{_INT_LEMMAS}]\n  norm_num",
    f"  rw [intervalIntegral.integral_add (by fun_prop) (by fun_prop)]\n  norm_num [{_INT_LEMMAS}]",
    f"  norm_num [{_INT_LEMMAS}, mul_comm, mul_assoc]",
]

EXTREMUM_LADDER = [
    "  constructor\n  · norm_num\n  · intro x hx\n    obtain ⟨h1, h2⟩ := hx\n    nlinarith [h1, h2, sq_nonneg x]",
]

_BY_KIND = {
    "solve_equation_set": IFF_LADDER,
    "solve_equation_iff": IFF_LADDER,
    "solve_inequality_iff": INEQ_LADDER,
    "equation_of_iff": EQUATION_OF_LADDER,
    "linalg_inverse": MATRIX_LADDER,
    "linalg_matrix_expr": MATRIX_LADDER,
    "linalg_eigenvector": MATRIX_LADDER,
    "linalg_solve_system": MATRIX_LADDER,
    "linalg_eigenvalues": MATRIX_LADDER,
    "count_integers_finset": COUNT_LADDER,
    "series_sum_finite": SUM_LADDER,
    "definite_integral": INTEGRAL_LADDER,
    "extremum_max": EXTREMUM_LADDER,
    "extremum_min": EXTREMUM_LADDER,
}


def ladder_for(kind: str, hints: tuple[str, ...] = ()) -> list[str]:
    """Statement-specific hints first, then the ladder for that template, then the generic one."""
    return list(hints) + _BY_KIND.get(kind, []) + TACTIC_LADDER

PROOF_SCHEMA = _obj({
    "proof": _s("Lean 4 tactic block, each line indented by two spaces, no 'theorem' header, no sorry"),
    "explanation": _s(),
})

PROOF_SYSTEM = """You write Lean 4 (Mathlib, recent toolchain) tactic proofs. You are given a complete theorem statement — do NOT restate or change it, and do not introduce new hypotheses. Return only the tactic block that goes after `:= by`, with every line indented by two spaces.

Rules: Mathlib 4 syntax only (`Real.sqrt`, `Real.log`, `Nat.choose`, `Int.gcd`, `omega`, `linarith`, `nlinarith`, `norm_num`, `field_simp`, `ring_nf`, `positivity`, `decide`, `constructor`, `rcases`, `intro`). Never write `sorry`, `admit`, `native_decide`, or an `axiom`. Prefer short robust proofs: for linear arithmetic over ℝ use `linarith` (over ℤ `omega`), for numeric goals `norm_num`, for iff goals `constructor <;> intro h` then close each side. If a hypothesis is named h1, h2, ... use those names. Reply in JSON."""


# A model-written proof is pasted after `:= by` as raw text, so the old screen (a regex for
# sorry/admit/native_decide/axiom) left three ways out of the theorem being checked:
#   1. a line at column 0 ends the tactic block and starts a new command (`#eval` with IO,
#      another declaration, `set_option` for the rest of the file);
#   2. metaprogramming inside the block (`run_tac`, `elab`, `Lean.`/`Meta.`/`Elab.` calls) can
#      change the environment or the checker's options;
#   3. native evaluation (`decide +native`, `bv_decide`, `ofReduceBool`) adds axioms that only the
#      axiom audit would see.
# The screen below is a whitelist in spirit: a math proof is a plain tactic block over Mathlib, so
# everything that is not that is refused before Lean sees it. The axiom audit and the probes still
# run on what passes; this screen is not the soundness argument, it shrinks what reaches it.
# Review M5 (DECISIONS §103) tightened it: words that reach `sorryAx` or the evaluator are refused
# wherever they stand, keywords are refused only as keywords (never as a component of a dotted name:
# `simp [Nat.def]`, `h.partial`, `Function.Injective.section` are plain lemma names), `open` only
# for namespaces on a short list, and every line must stay inside the block (a line less indented
# than the first one ends it).
# Review of §103 (DECISIONS §106): the screen reads the proof as Lean's lexer does, not with Python's
# `\w`. Comments are taken out first (`native /- -/ := true`, `/- x -/ universe u`), string literals
# are refused, and words are split by Lean's identifier classes (`_lean_tokens`): `sorryᵀ` is `sorry`
# followed by the transpose notation, `0sorry` and `h.2sorry` a number then `sorry`, `..theorem` the
# token `..` then a keyword. A command word is refused wherever it stands (`simp universe u`: the tactic
# block ends at the command keyword and the command runs). The `open` and `set_option` forms are still read
# by regexes, so each such word the lexer sees must be one the regex sees too. No Lean runs here: what the screen lets
# through is still unconfirmed against the REPL (HANDOFF §2).
# Refused wherever they stand, a dotted name included (`Lean.ofReduceBool`, `exact sorryAx _ false`).
_ALWAYS_WORDS = (
    "sorry", "sorryAx", "admit", "native_decide", "axiom", "bv_decide", "ofReduceBool", "ofReduceNat",
    "trustCompiler", "implemented_by", "skipKernelTC", "addDecl", "addDeclWithoutChecking", "modifyEnv",
    "setEnv", "by_elab", "run_tac", "run_cmd", "run_elab", "run_meta",
    # §106: the evaluator's other entry points and the compiler's own axioms
    "reduceBool", "reduceNat", "lcProof", "lcUnreachable",
)
# Keywords: refused unless they are a component of a dotted name (`Foo.def`).
_FORBIDDEN_WORDS = (
    "extern", "unsafe", "opaque", "partial", "elab", "elab_rules", "macro", "macro_rules",
    "syntax", "notation", "notation3", "infix", "infixl", "infixr", "prefix", "postfix", "attribute",
    "instance", "import", "initialize", "builtin_initialize",
    "theorem", "lemma", "def", "abbrev", "example", "namespace", "section", "structure", "class",
    "inductive", "mutual",
    # tactics that close a goal with `sorry` or a testing oracle, not a proof
    "stop", "plausible", "slim_check",
    # trailing clauses that attach declarations or termination proofs to the theorem itself
    "where", "termination_by", "decreasing_by",
)
# Commands: refused wherever they stand as a word (§106; §103 refused them only at a statement start), except
# `scoped` right after `open` (`open scoped Real in`, checked by `_open_refused`).
_COMMAND_WORDS = (
    "alias", "export", "universe", "universes", "variable", "variables", "local", "scoped", "end", "unseal",
    "seal", "proof_wanted", "noncomputable", "private", "protected", "nonrec", "add_decl_doc", "deriving",
    "omit", "include", "sudo", "irreducible_def", "mk_iff_of_inductive_prop", "compile_inductive",
    "compile_def", "library_note", "register_option", "declare_aesop_rule_sets", "add_aesop_rules",
    "erase_aesop_rules", "simproc", "dsimproc", "simproc_decl", "dsimproc_decl", "assert_not_exists",
    "assert_not_imported", "register_simp_attr", "initialize_simps_projections", "declare_syntax_cat",
    "add_tactic_doc", "unif_hint", "binder_predicate", "declare_config_elab", "register_label_attr",
    "prelude", "with_weak_namespace", "suppress_compilation", "unsuppress_compilation",
)
_META_NAMESPACES = frozenset({"Lean", "Meta", "Elab", "IO", "System"})
# term elaborators written `name%` that run code at elaboration time
_PERCENT_ELABS = frozenset({"eval", "compile_inductive", "compile_def"})
_STATEMENT_START = r"(?:^|;|·|(?<![\w.])in(?!\w))[^\S\n]*"
_HASH_AT_START_RE = re.compile(r"(?m)" + _STATEMENT_START + r"(#[A-Za-z_]\w*)")
_ATTRIBUTE_RE = re.compile(r"@\[")
# `open NS ... in` (or `open scoped NS ... in`), the names split by whitespace or newlines, every one
# rooted in a namespace of this list; any other `open` (a bare one, `hiding`, `renaming`, `(...)`,
# a metaprogramming namespace such as Lean, Qq, Mathlib.Tactic) is refused.
_OPEN_OK = frozenset({
    "Real", "Nat", "Int", "Rat", "Complex", "Finset", "Set", "BigOperators", "Function", "Polynomial",
    "Matrix", "Classical", "Topology", "Filter", "NNReal", "ENNReal", "Finsupp", "List", "Multiset",
    "MeasureTheory", "intervalIntegral", "Pointwise", "ComplexConjugate", "Fin", "ZMod", "EuclideanGeometry",
    "InnerProductSpace", "Asymptotics", "Metric",
})
_OPEN_RE = re.compile(r"(?<![\w.])open(?!\w)")
_OPEN_FORM_RE = re.compile(r"open\s+(?:scoped\s+)?((?:[A-Za-z_][\w.]*\s+)+?)in(?!\w)")
# `#s` is Mathlib's notation for Finset.card, so a bare `#` stays allowed; the commands are named.
_HASH_COMMANDS = frozenset((
    "eval|exit|print|reduce|check|synth|guard_msgs|guard_expr|guard|help|find|simp|norm_num|conv|lint|where|"
    "version|time|count_heartbeats|loogle|leansearch|explode|widget|html|"
    # §106: elaboration-time runners of Mathlib and Plausible
    "sample|test|check_failure|min_imports").split("|"))
_SET_OPTION_RE = re.compile(r"\bset_option\b")
_SET_OPTION_OK_RE = re.compile(r"\bset_option\s+(maxHeartbeats|maxRecDepth)\s+\d+\s+in\b")


def _letter_like(c: str) -> bool:
    """Lean 4's `isLetterLike` (Init/Meta.lean): Greek except λ, Π, Σ; Coptic; polytonic Greek; the
    letter-like block (ℝ, ℕ); mathematical script, double-struck and Fraktur letters."""
    v = ord(c)
    return ((0x3B1 <= v <= 0x3C9 and v != 0x3BB) or (0x391 <= v <= 0x3A9 and v not in (0x3A0, 0x3A3))
            or 0x3CA <= v <= 0x3FB or 0x1F00 <= v <= 0x1FFE or 0x2100 <= v <= 0x214F
            or 0x1D49C <= v <= 0x1D59F)


def _subscript_alnum(c: str) -> bool:
    """Lean 4's `isSubScriptAlnum`: subscript digits and the subscript letters (`h₁`, `xᵢ`)."""
    v = ord(c)
    return 0x2080 <= v <= 0x2089 or 0x2090 <= v <= 0x209C or 0x1D62 <= v <= 0x1D6A


def _id_first(c: str) -> bool:
    """Lean's `isIdFirst`: an ASCII letter (Lean's `Char.isAlpha` is ASCII only), `_`, letter-like."""
    return (c.isascii() and c.isalpha()) or c == "_" or _letter_like(c)


def _id_rest(c: str) -> bool:
    r"""Lean's `isIdRest`, narrowed to fail closed: `!` and `?` (which Lean also takes) are left out, so a
    forbidden word after them is read as standing alone. A wider class than Lean's would hide a word that
    Lean reads alone (`sorryᵀ`: Python's `\w` takes `ᵀ`, Lean's lexer does not); a narrower one only
    refuses more."""
    return (c.isascii() and c.isalnum()) or c in "_'" or _letter_like(c) or _subscript_alnum(c)


_CHAR_LITERAL_RE = re.compile(r"'(?:\\[^\n]{1,8}?|[^'\\\n])'")


def _without_comments(proof: str) -> tuple[str | None, bool, str | None]:
    """(the proof with every comment replaced by spaces and every string literal's content blanked, newlines
    kept; whether it holds a string literal; None) or (None, False, why it is refused). Lean's comments: `--` to
    the end of the line, `/- ... -/` nested (doc comments `/--`, `/-!` too). A string literal is refused by the
    caller (`s!"{sorry}"` runs code), and a `--` inside one is no comment; a character literal is kept as it
    stands (`'-'` opens no comment)."""
    out, i, n, strings = [], 0, len(proof), False
    while i < n:
        c = proof[i]
        if c == '"':
            j = i + 1
            while j < n and proof[j] != '"':
                j += 2 if proof[j] == "\\" else 1
            if j >= n:
                return None, False, "an unterminated string literal"
            out.append('"' + "".join("\n" if ch == "\n" else " " for ch in proof[i + 1:j]) + '"')
            strings, i = True, j + 1
            continue
        if c == "'" and not (i and _id_rest(proof[i - 1])):
            m = _CHAR_LITERAL_RE.match(proof, i)
            if m:
                out.append(m.group(0))
                i = m.end()
                continue
        if proof.startswith("--", i):
            j = proof.find("\n", i)
            j = n if j < 0 else j
            out.append(" " * (j - i))
            i = j
            continue
        if proof.startswith("/-", i):
            depth, j = 1, i + 2
            while j < n and depth:
                if proof.startswith("/-", j):
                    depth, j = depth + 1, j + 2
                elif proof.startswith("-/", j):
                    depth, j = depth - 1, j + 2
                else:
                    j += 1
            if depth:
                return None, False, "an unterminated comment"
            out.append("".join("\n" if ch == "\n" else " " for ch in proof[i:j]))
            i = j
            continue
        out.append(c)
        i += 1
    return "".join(out), strings, None


def _lean_tokens(text: str) -> list[tuple[str, Any, int]]:
    """The proof (comments out) as Lean's lexer splits it, as far as the screen needs: ('ident', [components],
    start) for an identifier, dotted names joined (`a.b` only where the character after `.` starts an
    identifier), ('number', text, start), ('hash', name, start) for `#name`, ('sym', char or `..`, start)
    for anything else. A number takes its digits (and a fraction or exponent), never the letters after it,
    so `0sorry` is `0` then `sorry`."""
    toks: list[tuple[str, Any, int]] = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c.isspace():
            i += 1
            continue
        if _id_first(c):
            parts, j = [], i
            while True:
                k = j + 1
                while k < n and _id_rest(text[k]):
                    k += 1
                parts.append(text[j:k])
                if k + 1 < n and text[k] == "." and _id_first(text[k + 1]):
                    j = k + 1
                    continue
                break
            toks.append(("ident", parts, i))
            i = k
            continue
        if c.isascii() and c.isdigit():
            m = re.compile(r"0[xX][0-9a-fA-F_]+|0[bB][01_]+|0[oO][0-7_]+|\d[\d_]*(?:\.\d+)?(?:[eE][+-]?\d+)?") \
                .match(text, i)
            toks.append(("number", m.group(0), i))
            i = m.end()
            continue
        if c == "#" and i + 1 < n and _id_first(text[i + 1]):
            k = i + 2
            while k < n and _id_rest(text[k]):
                k += 1
            toks.append(("hash", text[i + 1:k], i))
            i = k
            continue
        if text.startswith("..", i):
            toks.append(("sym", "..", i))
            i += 2
            continue
        toks.append(("sym", c, i))
        i += 1
    return toks


def _token_refused(toks: list) -> str | None:
    """The first refusal in the order the reasons are reported: a word refused everywhere, a keyword, a
    metaprogramming namespace, a # command, a command word, an elaboration-time evaluation."""
    always, forbidden, commands = set(_ALWAYS_WORDS), set(_FORBIDDEN_WORDS), set(_COMMAND_WORDS)
    idents = [(k, val, pos) for k, (kind, val, pos) in enumerate(toks) if kind == "ident"]
    for _k, val, _pos in idents:
        hit = next((p for p in val if p in always), None)
        if hit:
            return f"forbidden word `{hit}`"
    for _k, val, _pos in idents:
        if len(val) == 1 and val[0] in forbidden:
            return f"forbidden word `{val[0]}`"
    for _k, val, _pos in idents:
        rooted = val[0] == "_root_" and len(val) > 1
        first = val[1] if rooted else val[0]
        if first in _META_NAMESPACES and len(val) > (2 if rooted else 1):
            return f"metaprogramming namespace `{first}.`"
    for k, (kind, val, _pos) in enumerate(toks):
        if kind == "hash" and val in _HASH_COMMANDS:
            return f"a # command `#{val}`"
        if kind == "sym" and val == "#" and k + 1 < len(toks) and toks[k + 1][0] == "ident" \
                and len(toks[k + 1][1]) == 1 and toks[k + 1][1][0] in _HASH_COMMANDS:
            return f"a # command `# {toks[k + 1][1][0]}`"
    for k, val, _pos in idents:
        if len(val) == 1 and val[0] in commands:
            prev = toks[k - 1] if k else None
            if val[0] == "scoped" and prev is not None and prev[0] == "ident" and prev[1] == ["open"]:
                continue
            return f"a command `{val[0]}`"
    for k, val, pos in idents:
        nxt = toks[k + 1] if k + 1 < len(toks) else None
        if len(val) == 1 and val[0] in _PERCENT_ELABS and nxt is not None and nxt[:2] == ("sym", "%") \
                and nxt[2] == pos + len(val[0]):
            return f"an elaboration-time evaluation `{val[0]}%`"
    return None


def _native_refused(toks: list, code: str) -> str | None:
    """Native evaluation: `+native`, a `native := ...` field, or a configuration given other than as a
    `{ field := value }` structure instance (`(config := ⟨false, true, true, false⟩)`, `(config := .mk ..)`,
    `(config := c)`: positional fields can set `native`)."""
    for k, (kind, val, pos) in enumerate(toks):
        if kind != "ident" or len(val) != 1:
            continue
        nxt = toks[k + 1] if k + 1 < len(toks) else None
        after = toks[k + 2] if k + 2 < len(toks) else None
        assigns = nxt is not None and nxt[:2] == ("sym", ":") and after is not None \
            and after[:2] == ("sym", "=") and after[2] == nxt[2] + 1
        if val[0] == "native":
            prev = toks[k - 1] if k else None
            if assigns:
                return f"native evaluation `{' '.join(code[pos:after[2] + 1].split())}`"
            if prev is not None and prev[:2] == ("sym", "+"):
                return f"native evaluation `{''.join(code[prev[2]:pos + 6].split())}`"
        if val[0] == "config" and assigns:
            value = toks[k + 3] if k + 3 < len(toks) else None
            if value is None or value[:2] != ("sym", "{"):
                return "a configuration not written as `{ field := value }`"
    return None


def _invisible(proof: str) -> str | None:
    """The first character the screen does not read as Lean reads it: a format character (a zero-width
    joiner splits `sorry` for the regexes, not for Lean), a line or paragraph separator, a control
    character other than a newline (a lone carriage return, a tab, which Lean refuses anyway), a space
    other than the plain one."""
    import unicodedata
    for i, ch in enumerate(proof):
        if ch == "\n" or ch == " " or (ch == "\r" and proof[i + 1:i + 2] == "\n"):
            continue
        if unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp", "Zs", "Co", "Cs", "Cn"):
            return f"U+{ord(ch):04X}"
    return None


def _open_refused(proof: str) -> str | None:
    for m in _OPEN_RE.finditer(proof):
        f = _OPEN_FORM_RE.match(proof, m.start())
        names = f.group(1).split() if f else []
        if not f or not all(n.split(".")[0] in _OPEN_OK for n in names):
            shown = f.group(0) if f else proof[m.start():m.start() + 60]
            return f"opening a namespace off the list `{' '.join(shown.split())}`"
    return None


def screen_model_proof(proof: str) -> tuple[str | None, str | None]:
    """(proof as it will be pasted, None) or (None, reason it is refused).

    Read as Lean's lexer reads it (DECISIONS §106): comments out first, then words split by Lean's
    identifier classes. A proof with a non-blank line at column 0 is indented by two spaces as a whole,
    so that every line stays inside the tactic block (the relative indentation, which Lean reads, is
    kept). A line less indented than the first non-blank one would end the block there: refused."""
    if "«" in proof or "»" in proof:                 # «…» quoted names hide keywords
        return None, "quoted names («…») are not allowed"
    bad = _invisible(proof)
    if bad:
        return None, f"a character the screen cannot read as Lean does ({bad})"
    code, strings, why = _without_comments(proof)
    if code is None:
        return None, why
    toks = _lean_tokens(code)
    why = _token_refused(toks) or _native_refused(toks, code)
    if why:
        return None, why
    if strings:
        return None, "a string literal"
    for rx, what, g in ((_HASH_AT_START_RE, "a # command", 1), (_ATTRIBUTE_RE, "an attribute", 0)):
        m = rx.search(code)
        if m:
            return None, f"{what} `{' '.join(m.group(g).split())}`"
    # the `open` and `set_option` forms are read by regexes over the text: every such word Lean's lexer sees must
    # be one the regex sees too (`openᵀ`: Python's `\w` takes `ᵀ`, so the regex would not see the `open`)
    for word, rx in (("open", _OPEN_RE), ("set_option", _SET_OPTION_RE)):
        lexed = sorted(pos for kind, val, pos in toks if kind == "ident" and val == [word])
        if lexed != sorted(m.start() for m in rx.finditer(code)):
            return None, f"a `{word}` the screen cannot read"
    why = _open_refused(code)
    if why:
        return None, why
    n_set = len(_SET_OPTION_RE.findall(code))
    if n_set and n_set != len(_SET_OPTION_OK_RE.findall(code)):
        return None, "set_option other than `maxHeartbeats N in` / `maxRecDepth N in`"
    lines = proof.splitlines()
    indents = [len(ln) - len(ln.lstrip(" ")) for ln in lines if ln.strip()]
    if indents and min(indents) < indents[0]:
        return None, "a line less indented than the first one ends the tactic block"
    if any(ln and not ln[0].isspace() for ln in lines):
        proof = "\n".join(("  " + ln) if ln.strip() else ln for ln in lines)
    return proof, None


def _mk_proof_user(stmt_text: str, previous: str | None, errors: list[str] | None) -> str:
    parts = [f"## Theorem to prove\n```lean\n{stmt_text}\n```"]
    if previous:
        parts.append(f"## Your previous proof (rejected)\n```lean\n{previous}\n```\n## Lean errors\n"
                     + "\n".join(f"- {e}" for e in (errors or [])[:6]))
        parts.append("Fix the proof. Keep the statement untouched.")
    parts.append("## Tactic block (JSON)")
    return "\n\n".join(parts)


def _shown(code: str) -> str:
    """A rendered command as the record (`statement`) and the proof model show it: without the
    compile option every command carries (AUTOIMPLICIT_OFF). What Lean compiles keeps it."""
    return code.removeprefix(AUTOIMPLICIT_OFF)


def _axioms_of(lean: LeanClient, name: str, env: int | None, timeout: float) -> tuple[set[str], str]:
    r = lean.run(f"#print axioms {name}", timeout=timeout, env=env)
    txt = " ".join(r.infos) or " ".join(r.errors)
    m = re.search(r"depends on axioms: \[(.*?)\]", txt, re.DOTALL)
    if not m:
        if "does not depend on any axioms" in txt:
            return set(), txt.strip()
        return {"<unknown>"}, txt.strip()
    return {a.strip() for a in m.group(1).split(",") if a.strip()}, txt.strip()


def prove_statement(stmt: LeanStatement, *, solver_family: str | None = None, lean: LeanClient | None = None,
                    tactic_timeout: float = 60.0, model_attempts: int = 3, effort: str = "xhigh",
                    use_model: bool = True) -> dict[str, Any]:
    """Return a full record: proof found?, audits, cost. Never raises for Lean failures."""
    out: dict[str, Any] = {"statement": None, "kind": stmt.kind, "proved": False, "proof": None,
                           "source": None, "attempts": [], "audit": {}, "calls": 0, "cost_usd": 0.0,
                           "errors": [], "ms": 0.0}
    t0 = time.perf_counter()
    try:
        lean = lean or get_lean()
    except Exception as e:  # noqa: BLE001
        out["errors"].append(f"lean_unavailable: {type(e).__name__}: {e}")
        return out
    # 1/2 deterministic tactic ladder
    for tac in ladder_for(stmt.kind, getattr(stmt, "hints", ())):
        code = stmt.theorem(tac)
        out["statement"] = _shown(code).split(":= by")[0].strip()
        try:
            r = lean.run(code, timeout=tactic_timeout)
        except LeanUnavailable as e:
            out["errors"].append(f"lean_unavailable: {e}")
            out["ms"] = (time.perf_counter() - t0) * 1000
            return out
        out["attempts"].append({"source": "tactic", "proof": tac, "ok": r.clean,
                                "errors": r.errors[:2], "ms": round(r.ms)})
        if r.clean:
            out.update({"proved": True, "proof": tac, "source": "tactic_ladder", "env": r.env})
            break
    # 3 model-written proof with repair loop
    if not out["proved"] and use_model:
        family = other_family(solver_family) if solver_family else "anthropic"
        client = get_client(family)
        prev, errs = None, None
        for attempt in range(model_attempts):
            try:
                resp = client.complete(PROOF_SYSTEM, _mk_proof_user(_shown(stmt.theorem("  sorry")).replace("  sorry", "  <your proof here>"), prev, errs),
                                       schema=PROOF_SCHEMA, effort=effort, max_tokens=6000, tag="lean_proof")
            except LLMError as e:
                out["errors"].append(f"llm: {str(e)[:150]}")
                break
            out["calls"] += 1
            out["cost_usd"] += resp.cost_usd
            proof = (resp.parsed or {}).get("proof") if isinstance(resp.parsed, dict) else None
            if not proof:
                errs = ["no proof returned"]
                continue
            screened, why = screen_model_proof(proof)
            if screened is None:
                out["attempts"].append({"source": "model", "proof": proof[:200], "ok": False,
                                        "errors": [f"refused before Lean: {why}"]})
                prev, errs = proof, [f"the proof must be a plain tactic block over Mathlib; refused: {why}"]
                continue
            proof = screened
            code = stmt.theorem(proof)
            r = lean.run(code, timeout=tactic_timeout * 2)
            out["attempts"].append({"source": "model", "proof": proof[:300], "ok": r.clean,
                                    "errors": r.errors[:2], "ms": round(r.ms)})
            if r.clean:
                out.update({"proved": True, "proof": proof, "source": f"model:{family}", "env": r.env})
                break
            prev, errs = proof, r.errors or ["unknown failure"]
    # 4 audits
    if out["proved"]:
        out["audit"] = _audit(stmt, out, lean, tactic_timeout)
    out["ms"] = (time.perf_counter() - t0) * 1000
    return out


def _audit(stmt: LeanStatement, out: dict[str, Any], lean: LeanClient, timeout: float) -> dict[str, Any]:
    """Axiom, vacuity and no-hypothesis audits of a compiled proof. Each probe needs a real Lean
    verdict: a probe Lean never judged (timeout, dead REPL, broken pipe, bad JSON, Lean gone for
    good) is listed in `unanswered` and the audit is not clean. Reading a timed-out probe as
    "did not compile" once gave the vacuous junk statement `x = 2 from 1/(x-2) = 0` a clean
    certificate: both probes timed out, so its hypotheses counted as consistent and used."""
    audit: dict[str, Any] = {}
    unanswered: list[str] = []

    def probe(code: str) -> tuple[bool, LeanResult]:
        """(did Lean judge it?, result). Lean gone for good (LeanUnavailable) is no verdict, and
        is recorded in out["errors"] so that run_lean's lean_reached sees it."""
        try:
            r = lean.run(code, timeout=timeout)
        except LeanUnavailable as e:
            msg = f"lean_unavailable: {e}"
            out["errors"].append(msg)
            return False, LeanResult(ok=False, errors=[msg])
        return lean_judged(r), r

    try:
        ax, ax_txt = _axioms_of(lean, stmt.name, out.get("env"), timeout)
    except LeanUnavailable as e:
        ax_txt = f"lean_unavailable: {e}"
        out["errors"].append(ax_txt)
        ax = {"<unknown>"}
    audit["axioms"] = sorted(ax)
    audit["axioms_raw"] = ax_txt[:300]
    audit["axioms_ok"] = bool(ax <= SAFE_AXIOMS)       # "<unknown>" (no verdict) is never safe
    audit["sorry_free"] = "sorryAx" not in ax
    vp = stmt.vacuity_probe()
    if vp:
        judged, rv = probe(vp)
        if judged:
            audit["hypotheses_contradictory"] = bool(rv.clean)
        else:
            audit["hypotheses_contradictory"] = None
            unanswered.append("vacuity")
        audit["vacuity_probe_errors"] = rv.errors[:1]
    else:
        audit["hypotheses_contradictory"] = False
    nh = stmt.no_hyp_probe(out["proof"])
    if nh:
        judged, rn = probe(nh)
        if judged:
            audit["provable_without_hypotheses"] = bool(rn.clean)
        else:
            audit["provable_without_hypotheses"] = None
            unanswered.append("no_hyp")
        audit["no_hyp_probe_errors"] = rn.errors[:1]
    else:
        audit["provable_without_hypotheses"] = None
    # Satisfiability (audit 25 Sep 2026, C6). The vacuity probe can only show hypotheses ARE
    # contradictory; any proof search stronger than it — the ladder's nlinarith hints, a
    # model-written proof — could use a contradiction it misses ("a + b = 42 from a² + b² < 2ab",
    # and "x = 5 from √x = −1" with a model proof, were certified). So hypotheses must be shown
    # to HOLD somewhere: Lean proves `∃ binders, h1 ∧ … ∧ hn` at the template's witness. No
    # witness, a failed or an unanswered proof: no certificate. Same gate for every proof source.
    if stmt.hypotheses:
        if getattr(stmt, "sat_by_construction", False):
            audit["satisfiable"] = True
            audit["satisfiable_how"] = "construction"
        else:
            sp_code = stmt.sat_probe() if hasattr(stmt, "sat_probe") else None
            if sp_code is None:
                audit["satisfiable"] = False
                audit["satisfiable_how"] = "no witness"
            else:
                judged, rs = probe(sp_code)
                audit["sat_probe_errors"] = rs.errors[:1]
                if judged:
                    audit["satisfiable"] = bool(rs.clean)
                    audit["satisfiable_how"] = "witness"
                else:
                    audit["satisfiable"] = None
                    unanswered.append("sat")
    else:
        audit["satisfiable"] = None                   # no hypotheses: nothing to satisfy
    audit["unanswered"] = unanswered
    audit["clean"] = bool(audit["axioms_ok"] and audit["sorry_free"] and not unanswered
                          and not audit["hypotheses_contradictory"]
                          and audit.get("provable_without_hypotheses") is not True
                          and (not stmt.hypotheses or audit["satisfiable"] is True))
    return audit


def l7_layer(ir: dict[str, Any], solution: dict[str, Any], solver_family: str | None = None, *,
             use_model: bool = True, tactic_timeout: float = 60.0):
    """Positive-only formal layer. Returns (LayerResult, record)."""
    with Timer() as t:
        stmt = build_statement(ir, solution["claimed_answer"])
        if stmt is None:
            return unknown(LAYER, "no_deterministic_lean_statement_for_this_task", t.ms,
                           {"reason": "out_of_scope"}), {"cost_usd": 0.0, "calls": 0}
        rec = prove_statement(stmt, solver_family=solver_family, use_model=use_model,
                              tactic_timeout=tactic_timeout)
        ev: dict[str, Any] = {"kind": stmt.kind, "statement": rec.get("statement"), "proved": rec["proved"],
                              "source": rec.get("source"), "audit": rec.get("audit"),
                              "attempts": len(rec.get("attempts") or []), "errors": rec.get("errors"),
                              "lean_ms": round(rec.get("ms", 0))}
    if rec["proved"] and rec.get("audit", {}).get("clean"):
        return result(LAYER, "pass", 0.995, True, ev, t.ms, primary=True, flags=["lean_proved"]), rec
    if rec["proved"]:
        ev["reason"] = "audit_failed"
        return result(LAYER, "unknown", 0.0, False, ev, t.ms, flags=["lean_audit_failed"]), rec
    ev["reason"] = "not_proved"
    return unknown(LAYER, "lean_could_not_prove", t.ms, ev, flags=["lean_unproved"]), rec
