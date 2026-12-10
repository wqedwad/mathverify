"""Pricing table and the spending cap (DECISIONS §95, item 6).

`cost_usd` priced a model missing from `PRICING` at 0, so `--max-cost` in harness/run_f3.py and
harness/run_solver.py never fired for claude-opus-5-5 or claude-fable-5-2. These tests pin the
current list prices and the fail-closed rule for unknown models."""
from mathverify.llm.base import PRICING, cost_usd


def test_current_anthropic_models_are_priced():
    assert PRICING["claude-opus-5-5"] == (4.0, 20.0)
    assert PRICING["claude-fable-5-2"] == (8.0, 40.0)
    assert PRICING["claude-sonnet-5-5"] == (2.0, 10.0)


def test_known_model_cost():
    assert cost_usd("claude-opus-5-5", 1_000_000, 1_000_000) == 24.0
    assert cost_usd("claude-opus-5", 2_000_000, 0) == 10.0


def test_unknown_model_is_charged_at_the_highest_rates():
    top_in = max(v[0] for v in PRICING.values())
    top_out = max(v[1] for v in PRICING.values())
    assert cost_usd("claude-unlisted-9", 1_000_000, 1_000_000) == top_in + top_out
    assert cost_usd("claude-unlisted-9", 1000, 1000) > 0


def test_unknown_model_is_never_cheaper_than_any_listed_model():
    for name in PRICING:
        assert cost_usd("model-not-in-table", 12_345, 6_789) >= cost_usd(name, 12_345, 6_789)
