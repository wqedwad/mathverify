"""Items of the real-question measurement (P1, DECISIONS §102): schema, loading, validation, and the evalset adapter.

    python -m harness.p1_items FOLDER --keys KEYFILE     # validate a private items folder and its key file (no API)

One JSON file per item, named `<id>.json`, in a folder OUTSIDE this repository (the repository is public and
the questions and keys are ÖSYM's; docs/GERCEK_SORU_OLCUMU.md):

    {"id": "2025-ayt-07", "exam": "AYT", "year": 2025, "section": "Matematik", "number": 7,
     "question_tr": "...", "options": {"A": "...", "B": "...", "C": "...", "D": "...", "E": "..."},
     "figure": false, "figure_description": ""}

The answer keys are NOT in the question files: they live in one key file of their own, also outside the repository,
`{"2025-ayt-07": "C", ...}` (review panel of e132f67, C5). A question file that carries `answer_key` is refused. Only
the harness merges the two (`attach_keys`), after validation; the merged field is named `answer_key` on purpose: it is
in `ir.FORBIDDEN_KEYS`, so an item handed to the verifier as an IR by mistake raises `LeakageError` instead of leaking.
`split_item` is the one place that separates what the pipeline may see (question text, options, level) from what
stays in the harness (key, figure, exam metadata). With the key in a file of its own, a transcription slip can no
longer put it into a text field next to the question; the validator still scans every text the pipeline sees for
key-like writing (`key_like_problems`).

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
REQUIRED = ("id", "exam", "year", "section", "number", "question_tr", "options", "figure")
OPTIONAL = ("figure_description", "notes")
# Fields of the synthetic evaluation set that a real item must not carry: no hand IR, no solution, no gold value.
FORBIDDEN = ("problem_ir", "solution", "solution_text", "gold_answer", "solution_is_correct", "cell",
             "first_bad_step", "mutation", "derived_from")
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
# Key-like writing in a text the pipeline sees (the question, an option, the figure description). Each pattern is one
# way a key was seen to slip through a narrower check (review panel of e132f67, C5: "Cevap: 16", "CEVAP ANAHTARI: C",
# "(C)", "16 *", "16 (cevap)"). Word patterns read the folded text (`fold`: NFKC, Turkish İ/I, lower case); letter
# patterns read the text as written and take only a capital A-E, because a lower-case a-e is a variable in a question
# ("yanıtı a + b").
_KEY_WORD = r"(?:cevap|yan[ıi]t)"
_TEXT_FOLDED = [
    re.compile(_KEY_WORD + r"\w*(?:\s+\w+)?\s*[:=]"),                      # "cevap: 16", "cevap anahtarı: C"
    re.compile(r"do[ğg]ru\s+(?:cevap|yan[ıi]t|se[çc]enek|ş[ıi]k)"),          # "doğru cevap", "doğru şık"
]
_TEXT_CASED = [
    re.compile(r"(?i:cevap|yan[ıiIİ]t)\w*\s*[:=]?\s*\(?\s*[A-E]\s*\)?(?![\w])"),  # "CEVAP C", "yanıt (D)"
    re.compile(r"(?:^|\s)\(\s*[A-E]\s*\)\s*[.!]?\s*$"),                   # "... kaçtır? (C)"
]
_OPTION_FOLDED = _TEXT_FOLDED + [
    re.compile(r"[✓✔✅☑★←⇐]|<-+\s*$"),                                     # a mark or an arrow
    re.compile(r"\(\s*(?:do[ğg]ru|" + _KEY_WORD + r"\w*)\s*\)"),           # "(doğru)", "(cevap)"
    re.compile(r"(?<![\w])" + _KEY_WORD + r"\w*"),                           # the word itself in an option
    re.compile(r"^\s*\*|\*\s*$"),                                           # "16 *", "* 16": a star as a mark
]
_OPTION_CASED = _TEXT_CASED + [
    re.compile(r"^\s*\(?\s*[A-E]\s*\)"),                                    # "C) 16", "(C) 16"
]
_SIMILAR = 0.92


def norm_text(text: Any) -> str:
    """Lower-case, NFKC, whitespace collapsed: the key for duplicate detection (Turkish İ/ı folded to i)."""
    t = unicodedata.normalize("NFKC", str(text or "")).replace("İ", "i").replace("I", "ı").lower()
    return re.sub(r"\s+", " ", t).strip()


def fold(text: Any) -> str:
    """NFKC, Turkish İ/I folded, lower case: the form the key-like patterns read."""
    return unicodedata.normalize("NFKC", str(text or "")).replace("İ", "i").replace("I", "ı").lower()


def _hits(text: str, folded, cased) -> bool:
    return any(p.search(fold(text)) for p in folded) or \
        any(p.search(unicodedata.normalize("NFKC", text)) for p in cased)


def key_like_problems(item: dict[str, Any]) -> list[str]:
    """Fields of an item whose text looks like it states the answer. Names the field, never the text."""
    out = []
    for field in ("question_tr", "figure_description"):
        t = item.get(field)
        if isinstance(t, str) and _hits(t, _TEXT_FOLDED, _TEXT_CASED):
            out.append(f"{field} seems to state the answer (a key-like label, letter or mark); the key goes only in "
                       "the key file")
    opts = item.get("options")
    if isinstance(opts, dict):
        marked = [k for k in LETTERS if isinstance(opts.get(k), str) and _hits(opts[k], _OPTION_FOLDED, _OPTION_CASED)]
        if marked:
            out.append(f"option(s) {marked} carry a mark or a key-like word ('✓', '(doğru)', '(cevap)', '*', a letter "
                       "prefix): the key goes only in the key file")
    return out


def load_keys(path: Path) -> tuple[dict[str, str], list[str]]:
    """The key file: one JSON object, item id -> key letter. (keys, errors); never prints a letter."""
    errors: list[str] = []
    p = Path(path)
    if inside_repo(p):
        errors.append(f"the key file is inside the repository ({ROOT.name}/): keep it in the private folder")
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
        return {}, errors + [f"key file not readable as JSON: {type(e).__name__}"]
    if not isinstance(d, dict):
        return {}, errors + ["the key file must be one JSON object: id -> letter"]
    bad = sorted(k for k, v in d.items() if v not in LETTERS)
    if bad:
        errors.append(f"key file: the key of {bad[:10]}{' …' if len(bad) > 10 else ''} must be one of A, B, C, D, E")
    return {str(k): v for k, v in d.items() if v in LETTERS}, errors


def attach_keys(items: list[dict[str, Any]], keys: dict[str, str]) -> list[dict[str, Any]]:
    """The harness's merge of a validated folder and its key file (copies; the files are not touched)."""
    return [dict(it, answer_key=keys.get(it.get("id"))) for it in items]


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


def validate(items: list[dict[str, Any]], folder: Path | None = None, keys: dict[str, str] | None = None,
             key_errors: list[str] | None = None) -> tuple[list[str], list[str]]:
    """(errors, warnings). An error stops a measurement (`run_p1` refuses the folder); a warning is printed. Messages
    name files, ids and fields, never question or option text or a key letter. `keys` (from `load_keys`, with its
    `key_errors`) is checked against the folder: every item has a key; a key without an item is a warning."""
    errors: list[str] = list(key_errors or [])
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
                if isinstance(q, str) and q.strip():
                    key = norm_text(q) + " || " + " | ".join(norm_text(opts[k]) for k in LETTERS if k not in bad)
                    if key in seen_q:
                        errors.append(f"{tag}: the same question and options as {seen_q[key]}")
                    else:
                        seen_q[key] = str(iid)
                    texts.append((str(iid), norm_text(q)))
        if "answer_key" in it:
            errors.append(f"{tag}: the question file carries `answer_key`: keys go only in the key file (--keys)")
        errors += [f"{tag}: {p}" for p in key_like_problems(it)]
        if keys is not None and isinstance(iid, str) and iid not in keys:
            errors.append(f"{tag}: no key for this id in the key file")
    for iid, n in ids.items():
        if n > 1:
            errors.append(f"id {iid} is used by {n} files")
    if keys is not None:
        extra_keys = sorted(set(keys) - set(ids))
        if extra_keys:
            warnings.append(f"the key file has {len(extra_keys)} id(s) with no question file: {extra_keys[:10]}")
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


def census(items: list[dict[str, Any]], keys: dict[str, str] | None = None) -> dict[str, Any]:
    ok = [it for it in items if "_error" not in it]
    return {"items": len(ok),
            "by_exam_year": dict(sorted(Counter(f"{it.get('exam')} {it.get('year')}" for it in ok).items())),
            "figure": sum(1 for it in ok if it.get("figure") is True),
            "key_letters": dict(sorted(Counter(str((keys or {}).get(it.get("id"))) for it in ok).items()))}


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


def folder_fingerprint(items: list[dict[str, Any]]) -> str:
    """SHA-256 over the folder's items (ids and contents, file names and load errors aside), id order: a calibration
    names the folder it was made on, and a run on another folder or an edited one does not take it (C3)."""
    import hashlib
    rows = sorted(({k: v for k, v in it.items() if not k.startswith("_")} for it in items),
                  key=lambda d: str(d.get("id")))
    return hashlib.sha256(json.dumps(rows, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def is_evalset_folder(raw: list[dict[str, Any]]) -> bool:
    return bool(raw) and all("problem_ir" in it for it in raw if "_error" not in it)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Validate a P1 real-question items folder and its key file (prints no "
                                             "question text and no key letter of an item).")
    ap.add_argument("folder")
    ap.add_argument("--keys", required=True, help="key file: one JSON object, item id -> letter (outside the repo)")
    args = ap.parse_args(argv)
    folder = Path(args.folder)
    if not folder.is_dir():
        print(f"!! not a folder: {folder}")
        return 2
    items = load_folder(folder)
    keys, key_errors = load_keys(Path(args.keys))
    errors, warnings = validate(items, folder, keys, key_errors)
    for w in warnings:
        print("uyarı: " + w)
    for e in errors:
        print("HATA: " + e)
    c = census(items, keys)
    print(f"öğe {c['items']} · sınav/yıl {c['by_exam_year']} · şekilli {c['figure']} · anahtar harfleri "
          f"{c['key_letters']} · parmak izi {folder_fingerprint(items)[:12]}")
    print("SONUÇ: " + ("GEÇTİ" if not errors else f"{len(errors)} hata, ölçüm başlamaz"))
    return 0 if not errors else 1


if __name__ == "__main__":
    sys.exit(main())
