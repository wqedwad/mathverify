"""What an `evaluate` question asks of its target beyond "the value" (DECISIONS §113).

Three exam forms ask something other than the single value of a target:
  * an AGGREGATE over the set of values the target takes on the admissible solutions: "the product of the values m can
    take", "the sum of all possible values of a + b", "how many different values", "the largest possible value";
  * a PROPERTY of each option: "which of the following CANNOT be a + b" (unattainable), "which COULD be x"
    (attainable), "which MUST be true" (must_hold), "which can be true" (may_hold);
  * neither, but the IR carries a trace of such a form that the verifier cannot represent ("which is false", "need
    not", a form on a task kind that has no reading of it): the question is then not the one the certificates would
    answer, and the option is UNKNOWN.

Two sources, read independently and required to agree:
  * explicit task params `aggregate` (product | sum | count | max | min) and `option_property` (attainable |
    unattainable | must_hold | may_hold), which the extraction prompt documents since §113 (layer (b));
  * the IR's own English restatement `question_en`, which the extractor writes for every question (layer (a): IRs
    extracted before §113 carry the form only there). Only the asking sentence is read, and only fixed phrases.

A form read from the restatement is never a reason to certify by itself: the certificate `certify.value_set` proves
the form's statement (a witness for "can be", an unsatisfiable system or a complete value set for "cannot be", a
complete value set for an aggregate) and checks the option pattern a single-answer question implies only as a
condition that BLOCKS a CORRECT, never as evidence for one (elimination alone is never CORRECT).
"""
from __future__ import annotations

import re
from dataclasses import dataclass

AGGREGATES = ("product", "sum", "count", "max", "min")
PROPERTIES = ("attainable", "unattainable", "must_hold", "may_hold")

# the task kinds that themselves represent a form the restatement may name: a count kind is a count, an extremum a max
# or min. A trace on any other kind than these and `evaluate` is not represented (UNKNOWN).
_REPRESENTED_BY_KIND = {
    "count_integers": {"count"}, "count_roots": {"count"}, "count_solutions": {"count"},
    "count_structures": {"count"}, "extremum": {"max", "min"},
}


@dataclass(frozen=True)
class QuestionForm:
    kind: str                 # "aggregate" | "property" | "unrepresented"
    op: str = ""              # an AGGREGATES or PROPERTIES member
    noun: str = "values"      # aggregate: "values" (distinct values of the target) or "roots" (solutions counted)
    obj: str = ""             # aggregate: the object named in the restatement ("m", "a + b"), "" if not named
    source: str = ""          # "params" | "question_en" | "both"
    reason: str = ""          # unrepresented: why
    trace: str = ""           # the words read

    def to_dict(self) -> dict:
        return {k: getattr(self, k) for k in ("kind", "op", "noun", "obj", "source", "reason", "trace") if getattr(self, k)}


# ------------------------------------------------------------------------------------------------ the restatement
_WHICH = re.compile(
    r"\bwhich\s+(?:one\s+)?of\s+the\s+(?:following|options|choices|given\s+\w+)|\bwhich\s+(?:values?|numbers?|"
    r"statements?|one|option)\b", re.IGNORECASE)
# a truth that is negated or weakened: no reading (UNKNOWN). "Which is false" is either "not necessarily true" or "never
# true"; the exam's convention decides, not the verifier
_NEG_TRUTH = re.compile(
    r"\b(?:is|are)\s+(?:not\s+)?(?:false|incorrect|wrong)\b|\b(?:is|are)\s+not\s+(?:always\s+)?(?:true|correct)\b"
    r"|\bneed\s+not\b|\bnot\s+necessarily\b|\bnot\s+always\b|\bnever\s+true\b", re.IGNORECASE)
_UNATTAINABLE = re.compile(
    r"\b(?:cannot|can\s*not|can't|could\s+not|couldn't|can\s+never|could\s+never|is\s+never|are\s+never"
    r"|(?:is|are)\s+not\s+(?:a\s+|one\s+of\s+the\s+)?possible|(?:is|are)\s+impossible|impossible\s+(?:value|for)"
    r"|(?:can|could)\s+(?:\S+\s+){1,3}?not\b)", re.IGNORECASE)
_MUST = re.compile(
    r"\b(?:must|necessarily|(?:is|are)\s+always|always\s+(?:true|holds?|correct)|definitely|certainly|surely)\b",
    re.IGNORECASE)
_MAY = re.compile(r"\b(?:could|can|may|might|possibly|(?:is|are)\s+(?:a\s+)?possible)\b", re.IGNORECASE)
_PLAIN_TRUTH = re.compile(r"\b(?:is|are)\s+(?:true|correct)\b", re.IGNORECASE)

_ADJ = r"(?:(?:all|the|possible|different|distinct|real|integer|integral|whole|natural|positive|negative)\s+){0,4}"
_NOUN = r"(?P<noun>values?|roots?|solutions?|elements?)"
# the object the aggregate ranges over: "values of m", "values of a + b", "values that m can take"
_OBJ = (r"(?:\s+of\s+(?P<obj>[^?,;]+?)|\s+(?:that|which)\s+(?P<obj2>[A-Za-z_]\w*)\s+(?:can|could|may)\b[^?,;]*?"
        r"|\s+(?P<obj3>[A-Za-z_]\w*)\s+(?:can|could|may)\s+(?:take|have|be|assume|get)\b[^?,;]*?"
        r"|\s+(?:can|could|may)\s+(?P<obj4>[^?,;]+?)\s+(?:take|have|be|assume|get|equal)\b[^?,;]*?)?")
_END = r"(?=\s*(?:\?|,|;|\.(?:\s|$)|$|\s+(?:is|are|equals?|if|given|when|where|for|satisfying|such)\b))"
_AGG_OF = re.compile(r"\b(?P<op>product|sum|total)\s+of\s+" + _ADJ + _NOUN + _OBJ + _END, re.IGNORECASE)
_COUNT = re.compile(r"\b(?:how\s+many\s+" + _ADJ + r"|(?:the\s+)?number\s+of\s+" + _ADJ + r")" + _NOUN + _OBJ + _END,
                    re.IGNORECASE)
_EXTREME = re.compile(r"\b(?P<op>largest|greatest|maximum|biggest|smallest|least|minimum)\s+(?:possible\s+)?"
                      r"(?:integer\s+|real\s+)?(?P<noun>value|root|solution)" + _OBJ + _END, re.IGNORECASE)
_OP = {"product": "product", "sum": "sum", "total": "sum", "largest": "max", "greatest": "max", "maximum": "max",
       "biggest": "max", "smallest": "min", "least": "min", "minimum": "min"}
# an aggregate phrase that is a condition, not the question: "the sum of the roots is 5"
_STATED = re.compile(r"^\s*(?:is|are|equals?|=)\s*(?:[-+(\d]|\w+\s*[=<>])", re.IGNORECASE)
_OBJ_LEAD = re.compile(r"^(?:the\s+)?(?:expression|number|quantity|value|variable|parameter|real\s+number)\s+",
                       re.IGNORECASE)


def _asking_sentences(text: str) -> str:
    """The sentences that ask: those with a question mark, 'which', 'what', 'how many' or 'find'; the last sentence when
    none does. Statements of the problem ('x cannot be 0', 'the sum of the roots is 5') stay out of what is read."""
    sents = [s.strip() for s in re.split(r"(?<=[.?!])\s+", text.strip()) if s.strip()]
    asks = [s for s in sents if "?" in s or re.search(r"\b(?:which|what|how\s+many|find|determine|compute|calculate)\b",
                                                     s, re.IGNORECASE)]
    return " ".join(asks or sents[-1:])


def _property_from(text: str) -> tuple[str, str] | None:
    """(property or "unrepresented", the words) for a 'which of the following ...' question; None when none asks."""
    m = _WHICH.search(text)
    if m is None:
        return None
    clause = re.split(r"[?;]", text[m.start():], maxsplit=1)[0]
    # the asking head only: a modal inside a condition clause ("for which the equation can have a double root") belongs
    # to the givens (`_head`)
    clause = clause[:m.end() - m.start()] + _head(clause, m.end() - m.start())
    neg = _NEG_TRUTH.search(clause)
    if neg:
        return "unrepresented", neg.group(0)
    for prop, rx in (("unattainable", _UNATTAINABLE), ("must_hold", _MUST), ("may_hold", _MAY)):
        hit = rx.search(clause)
        if hit:
            return prop, hit.group(0)
    hit = _PLAIN_TRUTH.search(clause)
    if hit:
        # "which of the following is true": a statement that follows from the givens (exam usage "hangisi doğrudur")
        return "must_hold", hit.group(0)
    return None


def _aggregate_from(text: str) -> list[tuple[str, str, str, str]]:
    """Every aggregate phrase that asks (not a stated condition): (op, noun, obj, words)."""
    out = []
    for rx, fixed in ((_AGG_OF, None), (_COUNT, "count"), (_EXTREME, None)):
        for m in rx.finditer(text):
            if _STATED.match(text[m.end():]):
                continue
            op = fixed or _OP[m.group("op").lower()]
            noun = m.group("noun").lower()
            noun = "roots" if noun.startswith(("root", "solution", "element")) else "values"
            obj = (m.group("obj") or m.group("obj2") or m.group("obj3") or m.group("obj4") or "").strip()
            obj = _OBJ_LEAD.sub("", obj).strip()
            if re.search(r"\b(?:the|this|that|equation|given|following|above|inequality|system)\b", obj, re.IGNORECASE):
                obj = ""                    # 'of the equation', 'of the following': no object named
            out.append((op, noun, obj, m.group(0)))
    return out


# words that make an asking sentence a candidate form: with one of them, a negation the reading does not account for
# is a form the verifier cannot represent ("the sum of the integer values x cannot take": no phrase above reads it, and
# read without the negation it is another question)
_MARKERS = re.compile(r"\b(?:product|sum|total|how\s+many|number\s+of|largest|greatest|maximum|biggest|smallest|least|"
                      r"minimum|could|can|cannot|may|might|must|possible|possibly|impossible|necessarily|always)\b",
                      re.IGNORECASE)
_NEGATION = re.compile(r"\b(?:not|never|no|none|neither|nor|cannot|impossible)\b|n't\b", re.IGNORECASE)


# a clause that states a condition of the question ("for which the equation has no real roots", "such that x is not
# 0"): a negation there belongs to the givens, which the IR encodes, not to what is asked
_CONDITION = re.compile(r"\b(?:for\s+which|for\s+all|for|such\s+that|if|when|whenever|where|whose|given|satisfying|"
                        r"provided)\b", re.IGNORECASE)


def _head(text: str, start: int) -> str:
    """The part of `text` from `start` to the first condition clause after it (`_CONDITION`)."""
    m = _CONDITION.search(text, start)
    return text[start:m.start()] if m else text[start:]


def _unread_negation(ask: str, prop: tuple[str, str] | None, aggs: list) -> str | None:
    """A negation in what a candidate form asks that the property read does not consist of, or None. Read in the head of
    the asking phrase only: from 'which of the following', from the aggregate word, or from the start of the sentence
    when only a marker word ('can', 'must', 'possible') makes it a candidate, up to the first condition clause."""
    w = _WHICH.search(ask)
    if w is not None:
        head = _head(ask, w.end())
    elif aggs:
        k = re.search(re.escape(aggs[0][3]), ask)
        head = _head(ask, (k.start() if k else 0) + 1)
    elif _MARKERS.search(ask):
        head = _head(ask, 0)
    else:
        return None
    if prop is not None and prop[0] == "unattainable":
        head = head.replace(prop[1], " ", 1)        # the negation the reading consists of
    m = _NEGATION.search(head)
    return m.group(0) if m else None


def read_restatement(text: str | None) -> QuestionForm | None:
    """The form the restatement's asking sentence names, or None."""
    if not isinstance(text, str) or not text.strip():
        return None
    ask = _asking_sentences(text)
    prop = _property_from(ask)
    aggs = _aggregate_from(ask)
    if prop is not None and prop[0] == "unrepresented":
        return QuestionForm("unrepresented", source="question_en", reason="negated_or_weakened_truth", trace=prop[1])
    neg = _unread_negation(ask, prop, aggs)
    if neg is not None:
        return QuestionForm("unrepresented", source="question_en", reason="negation_not_read", trace=neg)
    if aggs:
        ops = {a[0] for a in aggs}
        if len(ops) > 1 or (prop is not None and prop[0] in ("unattainable", "must_hold")):
            return QuestionForm("unrepresented", source="question_en", reason="several_forms",
                                trace="; ".join(a[3] for a in aggs) + (f"; {prop[1]}" if prop else ""))
        op, noun, obj, words = aggs[0]
        nouns = {a[1] for a in aggs}
        objs = {a[2] for a in aggs if a[2]}
        if len(nouns) > 1 or len(objs) > 1:
            return QuestionForm("unrepresented", source="question_en", reason="several_objects",
                                trace="; ".join(a[3] for a in aggs))
        return QuestionForm("aggregate", op, noun=noun, obj=next(iter(objs), ""), source="question_en", trace=words)
    if prop is not None:
        return QuestionForm("property", prop[0], source="question_en", trace=prop[1])
    return None


# ------------------------------------------------------------------------------------------------ the IR
def _explicit(params: dict) -> QuestionForm | None:
    agg = params.get("aggregate")
    prop = params.get("option_property")
    agg = agg.strip().lower() if isinstance(agg, str) and agg.strip() else agg
    prop = prop.strip().lower() if isinstance(prop, str) and prop.strip() else prop
    if agg in (None, "", "none") and prop in (None, "", "none"):
        return None
    if agg not in (None, "", "none") and prop not in (None, "", "none"):
        return QuestionForm("unrepresented", source="params", reason="aggregate_and_option_property",
                            trace=f"aggregate={agg}; option_property={prop}")
    if agg not in (None, "", "none"):
        if agg not in AGGREGATES:
            return QuestionForm("unrepresented", source="params", reason="unknown_aggregate", trace=str(agg))
        return QuestionForm("aggregate", agg, source="params", trace=f"aggregate={agg}")
    if prop not in PROPERTIES:
        return QuestionForm("unrepresented", source="params", reason="unknown_option_property", trace=str(prop))
    return QuestionForm("property", prop, source="params", trace=f"option_property={prop}")


def read_form(ir) -> QuestionForm | None:
    """The question's form (see the module), or None for a plain question. `ir` is a ProblemIR."""
    params = ir.task.params or {}
    exp = _explicit(params)
    said = read_restatement(getattr(ir, "question_en", None))
    if exp is not None and exp.kind == "unrepresented":
        return exp
    if said is not None and said.kind == "unrepresented":
        return said
    if exp is not None and said is not None:
        # "could be" names a value the target takes: for value options attainable and may_hold are one property (the
        # certificate refuses attainability of a relation option)
        same = {"attainable": "may_hold"}
        if (exp.kind, same.get(exp.op, exp.op)) != (said.kind, same.get(said.op, said.op)):
            return QuestionForm("unrepresented", source="both", reason="params_and_restatement_disagree",
                                trace=f"{exp.trace} | {said.trace}")
        form = QuestionForm(exp.kind, exp.op, noun=said.noun, obj=said.obj, source="both",
                            trace=f"{exp.trace} | {said.trace}")
    else:
        form = exp or said
    if form is None:
        return None
    kind = ir.task.kind
    if kind == "evaluate":
        return form
    if form.kind == "aggregate" and form.op in _REPRESENTED_BY_KIND.get(kind, set()) and form.source == "question_en":
        return None                 # the task kind itself is the form (a count kind counts, an extremum maximizes)
    return QuestionForm("unrepresented", form.op, source=form.source, reason=f"form_not_read_for_task_kind_{kind}",
                        trace=form.trace)
