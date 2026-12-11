"""LLM layer (F3+). Two model families, strictly separated roles (handoff §3 rule 3, §11/9):

  family "anthropic"  — Claude (claude-opus-5 by default; MATHVERIFY_ANTHROPIC_MODEL overrides)
  family "meta"       — Muse Spark (muse-spark-1.3; MATHVERIFY_META_MODEL overrides)
  family "anthropic_b" — a second Anthropic model in a slot of its own (MATHVERIFY_ANTHROPIC_B_MODEL, no default);
                         used only under the profile MATHVERIFY_FAMILY_PROFILE=anthropic_only (DECISIONS §96)

Profiles (MATHVERIFY_FAMILY_PROFILE): "cross_vendor" (default) pairs anthropic with meta; "anthropic_only" pairs
anthropic with anthropic_b for a deployment with no Meta access. The second profile is a weaker audit — both judges
come from one vendor, so their errors can be correlated — and every caller that reports results must say so
(`same_vendor_pairing`). There is no silent fallback from one profile to the other.

Roles:
  extractor      NL question -> Problem IR                       (anthropic)
  judges         IR round-trip fidelity, BOTH families must agree (anthropic + meta)
  solver         the app's own solver, path (a)                  (meta by default)
  resolver(fam)  L4 cross-family re-solve: the family that is NOT `fam`
  critic(fam)    F4 step critic: the family that is NOT `fam`
Credentials come from the environment / a git-ignored .env file and are never logged.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from .base import (LLMResponse, LLMClient, LLMError, LLMFatalError, LLMCreditError, LLMAuthError,
                   extract_json, PRICING, cost_usd)
from .cache import LLMCache, CacheMiss, default_cache

__all__ = ["LLMResponse", "LLMClient", "LLMError", "LLMFatalError", "LLMCreditError", "LLMAuthError",
           "extract_json",
           "PRICING", "cost_usd", "LLMCache", "CacheMiss", "default_cache", "load_env", "get_client",
           "other_family", "available_families", "FAMILIES", "ROLE_FAMILY", "JUDGE_ROLES",
           "client_for_role", "judge_families", "llm_versions",
           "set_client_override", "clear_client_overrides", "client_override",
           "family_profile", "role_family", "vendor_of", "same_vendor_pairing", "PROFILES", "B_MODEL_ENV"]

FAMILIES = ("anthropic", "meta", "anthropic_b")
PROFILES = ("cross_vendor", "anthropic_only")
PROFILE_ENV = "MATHVERIFY_FAMILY_PROFILE"
B_MODEL_ENV = "MATHVERIFY_ANTHROPIC_B_MODEL"
_VENDOR = {"anthropic": "anthropic", "anthropic_b": "anthropic", "meta": "meta"}
# The second family of each profile: the one paired with "anthropic" by `other_family`.
_PARTNER = {"cross_vendor": "meta", "anthropic_only": "anthropic_b"}
# Which family serves which fixed role (docs/LLM_LAYERS.md). Roles whose family depends on the
# solver — L4 re-solver, L6' critic, meta-verifier, Lean prover — are NOT here: they are derived
# from `solver_family` with `other_family`. Use `client_for_role` so this table is the single
# place the mapping lives; it used to be duplicated as string literals at each call site, which
# is how it became a constant nothing read.
ROLE_FAMILY = {"extractor": "anthropic", "judge_a": "anthropic", "judge_b": "meta", "solver": "meta"}
_ROLE_FAMILY_BY_PROFILE = {
    "cross_vendor": ROLE_FAMILY,
    "anthropic_only": {"extractor": "anthropic", "judge_a": "anthropic", "judge_b": "anthropic_b",
                       "solver": "anthropic_b"},
}
JUDGE_ROLES = ("judge_a", "judge_b")

_ENV_LOADED = False
_CLIENTS: dict[str, Any] = {}
_OVERRIDES: dict[str, Any] = {}


def set_client_override(family: str, client: Any) -> None:
    """Force `get_client(family)` to return `client`. Used to pin a specific model in
    production and to run the LLM layers against scripted clients in the test-suite."""
    if family not in FAMILIES:
        raise ValueError(f"unknown family {family!r}")
    _OVERRIDES[family] = client


def clear_client_overrides() -> None:
    _OVERRIDES.clear()


def client_override(family: str) -> Any:
    """The client `set_client_override` pinned for `family`, or None. A harness reads it before a run to tell a
    scripted client (no API) from a provider client that may spend."""
    return _OVERRIDES.get(family)


def load_env() -> None:
    """Load a project-root .env once (python-dotenv); silently no-op when absent."""
    global _ENV_LOADED
    if _ENV_LOADED:
        return
    _ENV_LOADED = True
    try:
        from dotenv import load_dotenv
    except ImportError:  # pragma: no cover
        return
    root = Path(__file__).resolve().parents[3]
    load_dotenv(root / ".env", override=False)
    load_dotenv(override=False)


def family_profile() -> str:
    """The active family profile. An unknown value raises: a typo must not quietly select a profile."""
    load_env()
    p = (os.environ.get(PROFILE_ENV) or "cross_vendor").strip().lower()
    if p not in PROFILES:
        raise ValueError(f"{PROFILE_ENV}={p!r}: expected one of {PROFILES}")
    return p


def _profile_families(profile: str) -> tuple[str, str]:
    return ("anthropic", _PARTNER[profile])


def vendor_of(family: str) -> str:
    """The company behind a family. Two families with one vendor share credentials and can share failure modes."""
    if family not in _VENDOR:
        raise ValueError(f"unknown family {family!r}")
    return _VENDOR[family]


def same_vendor_pairing() -> bool:
    """True when the round-trip judges (and so every other_family pair) come from one vendor: the audit is then
    weaker than the design's cross-family rule, and a report must say so."""
    fams = judge_families()
    return len({vendor_of(f) for f in fams}) < len(fams)


def available_families() -> list[str]:
    """Families whose credentials are in the environment. anthropic_b uses the Anthropic credentials and is listed
    only under the anthropic_only profile, where it is a role's family."""
    load_env()
    out = []
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        out.append("anthropic")
        if family_profile() == "anthropic_only":
            out.append("anthropic_b")
    if os.environ.get("META_MODEL_API_KEY"):
        out.append("meta")
    return out


def other_family(family: str) -> str:
    """The family paired with `family` in the active profile. A family outside the profile raises rather than
    mapping somewhere: under anthropic_only, a role that asked for Meta would otherwise fail on a missing key in the
    middle of a paid run, and under cross_vendor anthropic_b has no partner."""
    if family not in FAMILIES:
        raise ValueError(f"unknown family {family!r}")
    profile = family_profile()
    a, b = _profile_families(profile)
    if family == a:
        return b
    if family == b:
        return a
    raise ValueError(f"family {family!r} is not used under the {profile} profile ({a}, {b})")


def role_family(role: str) -> str:
    table = _ROLE_FAMILY_BY_PROFILE[family_profile()]
    if role not in table:
        raise ValueError(f"unknown role {role!r}; fixed roles are {sorted(table)}")
    return table[role]


def get_client(family: str, model: str | None = None):
    if family in _OVERRIDES:
        return _OVERRIDES[family]
    load_env()
    key = f"{family}:{model or ''}"
    if key in _CLIENTS:
        return _CLIENTS[key]
    if family == "anthropic":
        from .anthropic_client import AnthropicClient
        c = AnthropicClient(model=model)
    elif family == "anthropic_b":
        from .anthropic_client import AnthropicClient
        m = model or (os.environ.get(B_MODEL_ENV) or "").strip()
        if not m:
            # No default on purpose: a default would let the second judge become the extractor's own model.
            raise ValueError(f"{B_MODEL_ENV} is not set: the anthropic_b family has no default model")
        c = AnthropicClient(model=m, family="anthropic_b")
    elif family == "meta":
        from .meta_client import MetaClient
        c = MetaClient(model=model)
    else:
        raise ValueError(f"unknown family {family!r}")
    _CLIENTS[key] = c
    return c


def client_for_role(role: str, model: str | None = None):
    """Client for a fixed role, via ROLE_FAMILY. Raises on an unknown role rather than
    silently falling back to a default family — a wrong family here breaks the §3 rule 3
    separation without any visible symptom."""
    return get_client(role_family(role), model)


def judge_families() -> tuple[str, ...]:
    """The two families that must both accept an extracted IR (§5). Deduplicated, because a
    configuration that pins both judges to one family would silently make the round-trip a
    single-family check."""
    out: list[str] = []
    for role in JUDGE_ROLES:
        fam = role_family(role)
        if fam not in out:
            out.append(fam)
    return tuple(out)


def llm_versions() -> dict[str, str]:
    """Model identifiers written into VerificationResult.versions (§11/13)."""
    load_env()
    return {"llm.anthropic": os.environ.get("MATHVERIFY_ANTHROPIC_MODEL", "claude-opus-5"),
            "llm.meta": os.environ.get("MATHVERIFY_META_MODEL", "muse-spark-1.3"),
            "llm.anthropic_b": os.environ.get(B_MODEL_ENV, ""),
            "llm.family_profile": family_profile(),
            "llm.cache_mode": os.environ.get("MATHVERIFY_LLM_CACHE", "auto")}
