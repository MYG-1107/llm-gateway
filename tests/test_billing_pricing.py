"""Unit tests for usage estimate and provider-neutral cost arithmetic."""

from decimal import Decimal

from app.billing.pricing import calculate_cost, estimate_input_tokens


def test_estimate_input_tokens_is_positive_and_conservative() -> None:
    estimate = estimate_input_tokens(
        [
            type("Message", (), {"content": "Hello"})(),
            type("Message", (), {"content": "A longer prompt"})(),
        ]
    )

    assert estimate >= 8


def test_calculate_cost_uses_input_and_output_rates_per_million() -> None:
    actual = calculate_cost(
        prompt_tokens=1000,
        completion_tokens=500,
        input_price_per_million_usd=Decimal("2.00"),
        output_price_per_million_usd=Decimal("8.00"),
    )

    assert actual == Decimal("0.00600000")


def test_zero_priced_local_model_has_zero_provider_cost() -> None:
    actual = calculate_cost(
        prompt_tokens=120,
        completion_tokens=80,
        input_price_per_million_usd=Decimal("0"),
        output_price_per_million_usd=Decimal("0"),
    )

    assert actual == Decimal("0E-8")
