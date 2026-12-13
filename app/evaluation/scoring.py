"""Transparent lexical scoring; these metrics are not semantic or safety judgments."""

import re
from statistics import mean

from app.evaluation.dataset import EvaluationSample


def _tokens(value: str) -> set[str]:
    return set(re.findall(r"[\w']+", value.casefold()))


def score_response(response_text: str, sample: EvaluationSample) -> dict[str, float | None]:
    """Score expected terms/phrases and optional reference-token overlap."""
    output = response_text.casefold()
    metrics: dict[str, float] = {}

    if sample.expected_keywords:
        output_tokens = _tokens(response_text)
        found = sum(
            1 for word in sample.expected_keywords if word.casefold() in output_tokens
        )
        metrics["keyword_coverage"] = found / len(sample.expected_keywords)

    if sample.expected_phrases:
        found = sum(1 for phrase in sample.expected_phrases if phrase.casefold() in output)
        metrics["phrase_coverage"] = found / len(sample.expected_phrases)

    if sample.reference_answer:
        expected = _tokens(sample.reference_answer)
        actual = _tokens(response_text)
        if not expected:
            f1 = 1.0 if not actual else 0.0
        elif not actual:
            f1 = 0.0
        else:
            overlap = len(expected & actual)
            precision = overlap / len(actual)
            recall = overlap / len(expected)
            f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
        metrics["reference_token_f1"] = f1

    quality_score = mean(metrics.values()) if metrics else None
    return {
        **{name: round(value, 4) for name, value in metrics.items()},
        "quality_score": round(quality_score, 4) if quality_score is not None else None,
    }
