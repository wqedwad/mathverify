"""Items of the real-question measurement (P1, DECISIONS §102): schema, loading, validation, and the evalset adapter.

    python -m harness.p1_items FOLDER            # validate a private items folder before any measurement

One JSON file per item, named `<id>.json`, in a folder OUTSIDE this repository (the repository is public and
the questions and keys are ÖSYM's; docs/GERCEK_SORU_OLCUMU.md):

    {"id": "2025-ayt-07", "exam": "AYT", "year": 2025, "section": "Matematik", "number": 7,
     "question_tr": "...", "options": {"A": "...", "B": "...", "C": "...", "D": "...", "E": "..."},
     "answer_key": "C", "figure": false, "figure_description": ""}

The key is named `answer_key` on purpose: it is in `ir.FORBIDDEN_KEYS`, so an item handed to the verifier as an IR
by mistake raises `LeakageError` instead of leaking. `split_item` is the one place that separates what the pipeline
may see (question text, options, level) from what stays in the harness (key, figure, exam metadata).

The validator only reads the folder; it never prints question text or option text (its messages name ids and
fields), so its output may be pasted into a public issue.
"""
from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
import unicodedata
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]

LETTERS = ("A", "B", "C", "D", "E")
EXAMS = {"TYT": "Temel Matematik", "AYT": "Matematik"}
REQUIRED = ("id", "exam", "year", "section", "number", "question_tr", "options", "answer_key", "figure")
OPTIONAL = ("figure_description", "notes")
# Fields of the synthetic evaluation set that a real item must not carry: no hand IR, no solution, no gold value.
FORBIDDEN = ("problem_ir", "solution", "solution_text", "gold_answer", "solution_is_correct", "cell",
             "first_bad_step", "mutation", "derived_from")
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
# A key written into the question text or an option ("Cevap: C", "doğru seçenek D", a check mark). The pipeline sees
# both, so a key there would leak into the extraction.
_KEY_IN_TEXT = re.compile(r"(?:cevap|yan[ıi]t|do[ğg]ru\s+(?:se[çc]enek|ş[ıi]k|cevap))\s*[:=]?\s*\(?\s*[A-E]\s*\)?(?![\w])",
                          re.IGNORECASE)
_MARK_IN_OPTION = re.compile(r"[✓✔✅☑]|\(\s*do[ğg]ru\s*\)|\bdo[ğg]ru\s+cevap\b", re.IGNORECASE)
_SIMILAR = 0.92


def norm_text(text: Any) -> str:
    """Lower-case, NFKC, whitespace collapsed: the key for duplicate detection (Turkish İ/ı folded to i)."""
    t = unicodedata.normalize("NFKC", str(text or "")).replace("İ", "i").replace("I", "ı").lower()
    return re.sub(r"\s+", " ", t).strip()


def level_of(item: dict[str, Any]) -> str:
    return str(item.get("exam") or "").upper() or "unknown"


def split_item(item: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """(pipeline input, labels). The input holds only the question as printed: its text, its five options and the
    exam as a level hint. With `figure_description` in the input only when the caller asks for it
    (`with_figure_description`), never the key."""
    inp = {"question_tr": item["question_tr"], "options": {k: item["options"][k] for k in LETTERS
                                                           if k in (item.get("options") or {})},
           "level": level_of(item)}
    labels = {"id": item["id"], "answer_key": item.get("answer_key"), "figure": bool(item.get("figure")),
              "exam": level_of(item), "year": item.get("year"), "section": item.get("section"),
              "number": item.get("number"), "source": item.get("_source", "p1")}
    for k in ("answer_key",):
        assert k not in inp, "the key never enters the pipeline input"
    return inp, labels


def question_for_pipeline(item: dict[str, Any], with_figure_description: bool = False) -> str:
    q = str(item["question_tr"]).strip()
    desc = str(item.get("figure_description") or "").strip()
    if with_figure_description and item.get("figure") and desc:
        q += "\n[Şekil: " + desc + "]"
    return q


def load_folder(folder: Path) -> list[dict[str, Any]]:
    """Every `*.json` of the folder, sorted by file name. A file that is not one JSON object is returned as
    {"_error": ...} so the validator can report it instead of crashing."""
    out = []
    for f in sorted(Path(folder).glob("*.json")):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
            out.append({"_file": f.name, "_error": f"not readable as JSON: {type(e).__name__}"})
            continue
        if not isinstance(d, dict):
            out.append({"_file": f.name, "_error": "not a JSON object"})
            continue
        d["_file"] = f.name
        out.append(d)
    return out


def inside_repo(folder: Path) -> bool:
    try:
        Path(folder).resolve().relative_to(ROOT.resolve())
        return True
    except ValueError:
        return False


def validate(items: list[dict[str, Any]], folder: Path | None = None) -> tuple[list[str], list[str]]:
    """(errors, warnings). An error stops a measurement (`run_p1` refuses the folder); a warning is printed. Messages
    name files, ids and fields, never question or option text."""
    errors: list[str] = []
    warnings: list[str] = []
    if folder is not None and inside_repo(folder):
        errors.append(f"the items folder is inside the repository ({ROOT.name}/): the repository is public; keep "
                      "the real questions in a private folder outside it")
    if not items:
        errors.append("no *.json item in the folder")
    ids: Counter[str] = Counter()
    slots: Counter[tuple] = Counter()
    seen_q: dict[str, str] = {}
    texts: list[tuple[str, str]] = []
    for it in items:
        where = it.get("_file", "?")
        if "_error" in it:
            errors.append(f"{where}: {it['_error']}")
            continue
        iid = it.get("id")
        tag = f"{where} ({iid})" if isinstance(iid, str) else where
        for k in REQUIRED:
            if k not in it:
                errors.append(f"{tag}: missing field `{k}`")
        for k in FORBIDDEN:
            if k in it:
                errors.append(f"{tag}: field `{k}` does not belong in a real item (no hand IR, solution or gold value)")
        extra = sorted(set(it) - set(REQUIRED) - set(OPTIONAL) - set(FORBIDDEN) - {"_file"})
        if extra:
            warnings.append(f"{tag}: unknown field(s) {extra} (ignored)")
        if isinstance(iid, str):
            if not _ID_RE.match(iid):
                errors.append(f"{tag}: id must be 1-64 characters of letters, digits, '.', '_' or '-'")
            if where != f"{iid}.json":
                errors.append(f"{tag}: the file name must be `<id>.json`")
            ids[iid] += 1
        elif "id" in it:
            errors.append(f"{where}: id must be text")
        exam = it.get("exam")
        if "exam" in it and exam not in EXAMS:
            errors.append(f"{tag}: exam must be one of {sorted(EXAMS)}")
        elif exam in EXAMS and "section" in it and it.get("section") != EXAMS[exam]:
            errors.append(f"{tag}: section of {exam} must be {EXAMS[exam]!r}")
        year = it.get("year")
        if "year" in it and not (isinstance(year, int) and not isinstance(year, bool) and 2000 <= year <= 2100):
            errors.append(f"{tag}: year must be an integer year")
        elif isinstance(year, int) and year not in (2025, 2026):
            warnings.append(f"{tag}: year {year} is outside the planned set (2025, 2026)")
        num = it.get("number")
        if "number" in it and not (isinstance(num, int) and not isinstance(num, bool) and 1 <= num <= 80):
            errors.append(f"{tag}: number must be the question's number in its booklet (1-80)")
        elif isinstance(num, int) and exam in EXAMS and isinstance(year, int):
            slots[(exam, year, num)] += 1
        if "figure" in it and not isinstance(it.get("figure"), bool):
            errors.append(f"{tag}: figure must be true or false")
        desc = it.get("figure_description")
        if desc is not None and not isinstance(desc, str):
            errors.append(f"{tag}: figure_description must be text")
        elif desc and it.get("figure") is False:
            warnings.append(f"{tag}: figure_description given but figure is false")
        elif it.get("figure") is True and not desc:
            warnings.append(f"{tag}: figure is true and there is no figure_description (allowed; the run sends none "
                            "by default)")
        q = it.get("question_tr")
        if "question_tr" in it and not (isinstance(q, str) and q.strip()):
            errors.append(f"{tag}: question_tr must be non-empty text")
        elif isinstance(q, str):
            if _KEY_IN_TEXT.search(q):
                errors.append(f"{tag}: question_tr seems to state the answer ('cevap: X' or similar); the key goes "
                              "only in answer_key")
            if desc and _KEY_IN_TEXT.search(str(desc)):
                errors.append(f"{tag}: figure_description seems to state the answer")
        opts = it.get("options")
        if "options" in it:
            if not isinstance(opts, dict) or sorted(opts) != list(LETTERS):
                errors.append(f"{tag}: options must have exactly the keys A, B, C, D, E")
            else:
                bad = [k for k in LETTERS if not (isinstance(opts[k], str) and opts[k].strip())]
                if bad:
                    errors.append(f"{tag}: option(s) {bad} must be non-empty text")
                vals = Counter(norm_text(opts[k]) for k in LETTERS if k not in bad)
                dup = [v for v, n in vals.items() if n > 1]
                if dup:
                    errors.append(f"{tag}: two options have the same text (the key would be ambiguous)")
                marked = [k for k in LETTERS if k not in bad and _MARK_IN_OPTION.search(opts[k])]
                if marked:
                    errors.append(f"{tag}: option(s) {marked} carry a mark ('✓', '(doğru)'): the key goes only in "
                                  "answer_key")
                if isinstance(q, str) and q.strip():
                    key = norm_text(q) + " || " + " | ".join(norm_text(opts[k]) for k in LETTERS if k not in bad)
                    if key in seen_q:
                        errors.append(f"{tag}: the same question and options as {seen_q[key]}")
                    else:
                        seen_q[key] = str(iid)
                    texts.append((str(iid), norm_text(q)))
        ak = it.get("answer_key")
        if "answer_key" in it and ak not in LETTERS:
            errors.append(f"{tag}: answer_key must be one of A, B, C, D, E")
    for iid, n in ids.items():
        if n > 1:
            errors.append(f"id {iid} is used by {n} files")
    for (exam, year, num), n in slots.items():
        if n > 1:
            errors.append(f"{exam} {year} question {num} appears {n} times")
    # near duplicates: the same question text with other options, or a near copy (a transcription done twice)
    by_text: dict[str, list[str]] = {}
    for iid, t in texts:
        by_text.setdefault(t, []).append(iid)
    for t, group in by_text.items():
        if len(group) > 1:
            warnings.append(f"ids {group} have the same question text (different options)")
    uniq = sorted(by_text)
    for i, a in enumerate(uniq):
        for b in uniq[i + 1:]:
            if abs(len(a) - len(b)) > 0.1 * max(len(a), len(b)):
                continue
            r = difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()
            if r >= _SIMILAR:
                warnings.append(f"ids {by_text[a]} and {by_text[b]} have near-identical question text "
                                f"(similarity {r:.2f}): transcribed twice?")
    return errors, warnings


def census(items: list[dict[str, Any]]) -> dict[str, Any]:
    ok = [it for it in items if "_error" not in it]
    return {"items": len(ok),
            "by_exam_year": dict(sorted(Counter(f"{it.get('exam')} {it.get('year')}" for it in ok).items())),
            "figure": sum(1 for it in ok if it.get("figure") is True),
            "key_letters": dict(sorted(Counter(str(it.get("answer_key")) for it in ok).items()))}


# ------------------------------------------------------------------------------------------- the evalset adapter
def from_evalset(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The synthetic evaluation set read as if its questions were real ones, for the free dry run: one item per
    question (the four cells share it), the hand IR and every solution dropped, the key letter taken from a correct
    solution's chosen option (the set has no key letter of its own). Questions without five options or without a
    single key letter are left out. The id is the question's first item id."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for it in sorted(items, key=lambda i: i["id"]):
        groups.setdefault(norm_text(it.get("question_tr")), []).append(it)
    out = []
    for group in groups.values():
        first = group[0]
        opts = first.get("options") or (first.get("problem_ir") or {}).get("options") or {}
        if sorted(opts) != list(LETTERS):
            continue
        keys = {(it.get("solution") or {}).get("claimed_answer", {}).get("option") for it in group
                if it.get("solution_is_correct")}
        keys.discard(None)
        if len(keys) != 1:
            continue
        level = str(first.get("level") or "").upper()
        out.append({"id": first["id"], "exam": level, "year": None, "section": None, "number": None,
                    "question_tr": first["question_tr"], "options": {k: str(opts[k]) for k in LETTERS},
                    "answer_key": keys.pop(), "figure": False, "figure_description": "",
                    "_source": "evalset", "_item_ids": [it["id"] for it in group],
                    "_topic": first.get("topic"), "_hand_ir": first.get("problem_ir")})
    return out


def is_evalset_folder(raw: list[dict[str, Any]]) -> bool:
    return bool(raw) and all("problem_ir" in it for it in raw if "_error" not in it)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Validate a P1 real-question items folder (prints no question text).")
    ap.add_argument("folder")
    args = ap.parse_args(argv)
    folder = Path(args.folder)
    if not folder.is_dir():
        print(f"!! not a folder: {folder}")
        return 2
    items = load_folder(folder)
    errors, warnings = validate(items, folder)
    for w in warnings:
        print("uyarı: " + w)
    for e in errors:
        print("HATA: " + e)
    c = census(items)
    print(f"öğe {c['items']} · sınav/yıl {c['by_exam_year']} · şekilli {c['figure']} · anahtar harfleri "
          f"{c['key_letters']}")
    print("SONUÇ: " + ("GEÇTİ" if not errors else f"{len(errors)} hata, ölçüm başlamaz"))
    return 0 if not errors else 1


if __name__ == "__main__":
    sys.exit(main())
