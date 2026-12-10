"""Checks shared by the paid harnesses (`run_f3`, `run_solver`) before their first call (DECISIONS §95, milestone
panel of 10 Dec 2026 and its confirmation rounds). Each check returns a list of problems; an empty list lets the
run start. Nothing here calls an API."""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODEL_ENV = {"anthropic": "MATHVERIFY_ANTHROPIC_MODEL", "meta": "MATHVERIFY_META_MODEL"}


def may_spend() -> bool:
    """Can this process reach a paid API? Every cache mode but a pure replay can: the Anthropic SDK also signs in
    from a profile on disk (`ant auth login`, ANTHROPIC_PROFILE) with no key in the environment, so the presence of
    an API key is not the test (measurement confirmation, defect 1)."""
    return (os.environ.get("MATHVERIFY_LLM_CACHE") or "auto").strip().lower() != "replay"


def check_tag(out: Path, tag: str, overwrite: bool, names=("results.json", "progress.jsonl")) -> list[str]:
    """A run never wipes another run's files unless `--overwrite` says so, paid or not."""
    if not overwrite and any((Path(out) / f"{tag}_{x}").exists() for x in names):
        return [f"results for --tag {tag} exist in {out}: name a new tag or pass --overwrite"]
    return []


def check_models(families) -> list[str]:
    """Each family the run may call names its model, the model has a price and is in `MEASUREMENT_MODELS`."""
    from mathverify.llm.base import MEASUREMENT_MODELS, PRICING
    problems = []
    for fam in families:
        env = MODEL_ENV[fam]
        m = (os.environ.get(env) or "").strip()
        if not m:
            problems.append(f"{env} is not set: the model must be named, not taken from a default")
        elif "haiku" in m.lower():
            problems.append(f"{env}={m}: Haiku models are not used in this project's measurements")
        elif m not in PRICING:
            problems.append(f"{env}={m} has no price in llm.base.PRICING: the cap could not be kept")
        elif m not in MEASUREMENT_MODELS:
            problems.append(f"{env}={m} is not in llm.base.MEASUREMENT_MODELS")
    return problems


def check_cache(resume_cache: bool) -> list[str]:
    """A measurement uses a cache directory of its own, empty at the start. `--resume-cache` (not `--overwrite`)
    continues one on purpose: the two guards are separate, so overwriting a tag never lets another run's answers
    into the cache (measurement confirmation 2)."""
    cache = (os.environ.get("MATHVERIFY_LLM_CACHE_DIR") or "").strip()
    if not cache:
        return ["MATHVERIFY_LLM_CACHE_DIR is not set: a measurement uses a cache of its own, so an answer cached "
                "under another commit or prompt is not replayed into it"]
    cdir = Path(cache).expanduser().resolve()
    if cdir == (ROOT / "llm_cache").resolve():
        return ["MATHVERIFY_LLM_CACHE_DIR is the repository's shared llm_cache/: name a directory of this "
                "measurement's own"]
    if cdir.is_dir() and any(cdir.iterdir()) and not resume_cache:
        return [f"MATHVERIFY_LLM_CACHE_DIR {cdir} is not empty: a measurement starts from an empty cache (pass "
                "--resume-cache to continue this measurement's own cache on purpose)"]
    return []


def check_cap(max_cost) -> list[str]:
    if max_cost is None or max_cost <= 0:
        return ["--max-cost USD is required for a run that may spend"]
    return []


def provider_client(family: str):
    """The client a run would call for `family`: a pinned override if one is set, else None (the default client is
    built from the environment). Returns (pinned, is_provider). Every pinned client counts as a provider unless it
    declares itself scripted (`scripted = True`, the test-suite's stand-ins): a wrapper or a subclass of a real
    client is checked, not let by (architecture confirmation round 3, K1)."""
    from mathverify.llm import client_override
    ov = client_override(family)
    if ov is None:
        return None, True
    return ov, not getattr(ov, "scripted", False)


def check_family(family: str) -> list[str]:
    """The model check for one family, also when the model is pinned through an override (the override's own
    `model`, not the environment, is what the run would call)."""
    pinned, real = provider_client(family)
    if pinned is None:
        return check_models([family])
    if not real:
        return []
    from mathverify.llm.base import MEASUREMENT_MODELS
    m = str(getattr(pinned, "model", "") or "")
    if "haiku" in m.lower():
        return [f"pinned {family} client model {m}: Haiku models are not used in this project's measurements"]
    if m not in MEASUREMENT_MODELS:
        return [f"pinned {family} client model {m!r} is not in llm.base.MEASUREMENT_MODELS"]
    return []
