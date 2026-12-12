"""Deterministic record/replay cache for LLM calls (handoff §11/13, §12).

Sampling parameters are not available on current Claude models, so determinism of the
LLM layers comes from this cache: every call is keyed by a SHA-256 of (provider, model,
request parameters, system prompt, user prompt, output schema) and the first response is
replayed on every later run. Modes (env MATHVERIFY_LLM_CACHE):
  auto   - replay when present, call and record otherwise (default)
  replay - never call the network; a miss raises CacheMiss (offline tests / CI)
  off    - always call, never record
Records never contain credentials; they contain prompts and responses only.

Terminal records (DECISIONS §110). A response that `base.cacheable` refuses (cut at max_tokens, refused, an error, or
served by another model than the one requested) is never a normal record: replaying it in `auto` would freeze it into
every later run. It is written apart, as `<key>.terminal.json`, and only `replay` reads it, and only when the same key
has no normal record. A replay of a run then reproduces that run's rejection (marked `cache: terminal`) instead of
losing the item as `not_run`; `auto` still calls the API again. A terminal record answers exactly the request whose
key it carries, never another.

A replay miss (`CacheMiss`) carries a report: the key, the call's tag, a fingerprint of each part of the request, and
the nearest record in the cache with the same provider, model and tag (which parts differ, and the template heading of
the user prompt under which it first differs). The report holds no prompt text: a real-question cache holds the
questions verbatim, and a miss report goes into a results file.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

__all__ = ["LLMCache", "CacheMiss", "default_cache"]


class CacheMiss(RuntimeError):
    """No record for a request in replay mode. `info` is the miss report (see the module docstring); callers higher up
    add where the call was made (`round`, `stage`, `family`) with `annotate`. A miss is never answered with another
    request's record."""

    def __init__(self, message: str, info: dict[str, Any] | None = None):
        super().__init__(message)
        self.info: dict[str, Any] = dict(info or {})

    def annotate(self, **kw: Any) -> "CacheMiss":
        for k, v in kw.items():
            self.info.setdefault(k, v)
        return self

    def report(self) -> dict[str, Any]:
        return dict(self.info)


def _canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)


def _sha(obj: Any) -> str:
    return hashlib.sha256((obj if isinstance(obj, str) else _canonical(obj)).encode("utf-8")).hexdigest()[:16]


def _user_text(request: dict[str, Any]) -> str:
    """The last user message of a request (Anthropic `messages`, Meta `messages` with developer blocks first)."""
    msgs = [m for m in (request.get("messages") or []) if isinstance(m, dict) and m.get("role") == "user"]
    c = msgs[-1].get("content") if msgs else ""
    return c if isinstance(c, str) else _canonical(c)


def request_parts(request: dict[str, Any]) -> dict[str, str]:
    """A fingerprint of each part of a request: the user prompt, every other message (system blocks), and each other
    top-level parameter (model, max_tokens, effort/output format, ...). Two requests with one key have equal parts;
    two keys differ in at least one part."""
    out: dict[str, str] = {}
    for k, v in sorted(request.items()):
        if k == "messages":
            out["user"] = _sha(_user_text(request))
            others = [m for m in v if not (isinstance(m, dict) and m.get("role") == "user")] if isinstance(v, list) else v
            if others:
                out["messages_other"] = _sha(others)
        else:
            out[k] = _sha(v)
    return out


# Headings and labels of this project's prompt templates (extract/prompts.py, extract/roundtrip.py): a heading names
# where two prompts differ; question text is never returned.
_LABELS = ("Level hint:", "Previous IR:", "Findings to fix:", "Unknowns:", "Functions:", "Given (all hold):",
           "Domain restriction stated by the problem:", "Task:", "Expected answer shape:", "Options:",
           "Sanity conditions on the answer:")
_HEADING = re.compile(r"^(#{1,4} [A-Za-z][A-Za-z ()]{0,58})\s*$")


def _section_at(text: str, offset: int) -> str | None:
    """The template heading ('#' line) or label (`_LABELS`) at or above `offset`: names the part of the prompt where two
    prompts first differ without quoting what they hold."""
    for line in reversed(text[:offset + 1].split("\n")):
        m = _HEADING.match(line)
        if m:
            return m.group(1).rstrip()
        for lab in _LABELS:
            if line.startswith(lab):
                return lab
    return None


class LLMCache:
    def __init__(self, root: Path | str | None = None, mode: str | None = None):
        root = root or os.environ.get("MATHVERIFY_LLM_CACHE_DIR") or (Path(__file__).resolve().parents[3] / "llm_cache")
        self.root = Path(root)
        self.mode = (mode or os.environ.get("MATHVERIFY_LLM_CACHE", "auto")).lower()
        if self.mode not in ("auto", "replay", "off"):
            raise ValueError(f"bad cache mode {self.mode!r}")
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0

    def key(self, provider: str, model: str, request: dict[str, Any]) -> str:
        h = hashlib.sha256()
        h.update(_canonical({"provider": provider, "model": model, "request": request}).encode("utf-8"))
        return h.hexdigest()

    def _path(self, key: str) -> Path:
        return self.root / key[:2] / f"{key}.json"

    def _terminal_path(self, key: str) -> Path:
        return self.root / key[:2] / f"{key}.terminal.json"

    @staticmethod
    def _read(p: Path) -> dict[str, Any] | None:
        try:
            rec = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        return rec if isinstance(rec, dict) and isinstance(rec.get("response"), dict) else None

    def get(self, key: str, *, provider: str = "", model: str = "", request: dict[str, Any] | None = None,
            tag: str = "") -> dict[str, Any] | None:
        """The record for `key`, or None (auto: call and record). In replay mode a missing or unreadable record raises
        `CacheMiss` (never None: the caller would then call the API); a terminal record is returned, marked
        `terminal: True`, only in replay mode and only when the key has no normal record. `provider`, `model`,
        `request` and `tag` only feed the miss report."""
        if self.mode == "off":
            return None
        p = self._path(key)
        unreadable = False
        if p.exists():
            rec = self._read(p)
            if rec is not None:
                with self._lock:
                    self.hits += 1
                return rec
            unreadable = True
        if self.mode == "replay":
            t = self._terminal_path(key)
            rec = self._read(t) if t.exists() else None
            if rec is not None:
                with self._lock:
                    self.hits += 1
                rec = dict(rec)
                rec["terminal"] = True
                return rec
        with self._lock:
            self.misses += 1
        if self.mode == "replay":
            info: dict[str, Any] = {"key": key, "tag": tag, "provider": provider, "model": model,
                                    "unreadable_record": unreadable}
            if request is not None:
                info["parts"] = request_parts(request)
                try:
                    info["nearest"] = self.nearest(provider, model, tag, request)
                except Exception as e:  # noqa: BLE001 - a diagnosis never hides the miss itself
                    info["nearest"] = {"error": f"{type(e).__name__}: {e}"[:200]}
            raise CacheMiss(f"no cached response for {key[:12]}… (cache mode = replay"
                            + (", record unreadable" if unreadable else "") + f", tag {tag or '?'})", info)
        return None

    def _write(self, p: Path, record: dict[str, Any]) -> None:
        p.parent.mkdir(parents=True, exist_ok=True)
        record = dict(record)
        record.setdefault("recorded_at", time.strftime("%Y-%m-%dT%H:%M:%S"))
        tmp = p.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(record, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
        os.replace(tmp, p)

    def put(self, key: str, record: dict[str, Any]) -> None:
        if self.mode == "off":
            return
        self._write(self._path(key), record)

    def put_terminal(self, key: str, record: dict[str, Any], reason: str) -> None:
        """Record a response `base.cacheable` refused, apart from the normal records (module docstring). Replay
        reproduces it; auto never reads it."""
        if self.mode == "off":
            return
        self._write(self._terminal_path(key), dict(record, terminal=True, terminal_reason=reason))

    def nearest(self, provider: str, model: str, tag: str, request: dict[str, Any],
                max_files: int = 50_000) -> dict[str, Any]:
        """The cached request closest to `request` among the records with the same provider, model and tag: which
        parts differ (`request_parts`), and for the user prompt the offset and template heading where it first
        differs. Diagnostic only: it never answers the request."""
        want = request_parts(request)
        user = _user_text(request)
        best = None
        scanned = same = 0
        for p in self.root.glob("*/*.json"):
            if scanned >= max_files:
                break
            scanned += 1
            rec = self._read(p)
            if rec is None or rec.get("provider") != provider or rec.get("model") != model \
                    or (tag and rec.get("tag") != tag) or not isinstance(rec.get("request"), dict):
                continue
            same += 1
            have = request_parts(rec["request"])
            differs = sorted(k for k in set(want) | set(have) if want.get(k) != have.get(k))
            other = _user_text(rec["request"])
            common = next((i for i, (a, b) in enumerate(zip(user, other)) if a != b), min(len(user), len(other)))
            score = (len(differs), -common)
            if best is None or score < best[0]:
                best = (score, p, differs, other, common, rec.get("terminal", False))
        out: dict[str, Any] = {"scanned": scanned, "same_provider_model_tag": same}
        if best is not None:
            _, p, differs, other, common, terminal = best
            out.update(key=p.name.split(".")[0], terminal=bool(terminal), differs_in=differs)
            if "user" in differs:
                out["user"] = {"first_diff_at": common, "len_request": len(user), "len_cached": len(other),
                               "section": _section_at(user, common)}
        return out


_DEFAULT: LLMCache | None = None
_DEFAULT_LOCK = threading.Lock()


def default_cache() -> LLMCache:
    global _DEFAULT
    with _DEFAULT_LOCK:
        if _DEFAULT is None:
            _DEFAULT = LLMCache()
        return _DEFAULT
