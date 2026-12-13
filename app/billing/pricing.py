"""Provider-neutral token cost calculations."""

from decimal import Decimal, ROUND_HALF_UP

USD_QUANTUM = Decimal("0.00000001")
TOKENS_PER_MILLION = Decimal("1000000")


def estimate_input_tokens(messages: list, *, additional_prompt_bytes: int = 0) -> int:
    """Reserve UTF-8 prompt/schema bytes plus message overhead as an upper-bound estimate.

    This is intentionally more conservative than a tokenizer approximation. Actual
    provider-reported token counts are used during settlement and unused budget is refunded.
    """
    if additional_prompt_bytes < 0:
        raise ValueError("additional_prompt_bytes must be zero or greater.")
    prompt_bytes = sum(len(message.content.encode("utf-8")) for message in messages)
    message_overhead = 4 * len(messages)
    return max(1, prompt_bytes + additional_prompt_bytes + message_overhead)


def calculate_cost(
    *,
    prompt_tokens: int,
    completion_tokens: int,
    input_price_per_million_usd: Decimal,
    output_price_per_million_usd: Decimal,
) -> Decimal:
    """Calculate USD cost from provider usage and the pricing snapshot."""
    input_cost = (
        Decimal(prompt_tokens) * input_price_per_million_usd / TOKENS_PER_MILLION
    )
    output_cost = (
        Decimal(completion_tokens) * output_price_per_million_usd / TOKENS_PER_MILLION
    )
    return (input_cost + output_cost).quantize(USD_QUANTUM, rounding=ROUND_HALF_UP)
