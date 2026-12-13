"""Deterministic tests for dataset validation, scoring, and cost-capped evaluation."""

import asyncio
import json
from decimal import Decimal

import pytest

from app.evaluation.dataset import EvaluationSample, load_dataset
from app.evaluation.runner import EvaluationCandidate, EvaluationRunner
from app.evaluation.scoring import score_response
from tests.fakes import FakeProvider


def test_keyword_phrase_and_reference_scoring_are_transparent() -> None:
    sample = EvaluationSample(
        sample_id="scoring",
        prompt="Explain the gateway.",
        expected_keywords=("gateway", "requests"),
        expected_phrases=("single entry point",),
        reference_answer="A gateway receives requests for services.",
    )

    result = score_response(
        "The gateway is a single entry point for requests to services.",
        sample,
    )

    assert result["keyword_coverage"] == 1.0
    assert result["phrase_coverage"] == 1.0
    assert 0 < result["reference_token_f1"] <= 1.0
    assert result["quality_score"] is not None


def test_scoring_returns_none_when_response_has_no_matching_content() -> None:
    sample = EvaluationSample(
        sample_id="empty",
        prompt="Define latency.",
        expected_keywords=("latency", "response"),
    )
    result = score_response("", sample)
    assert result["keyword_coverage"] == 0.0
    assert result["quality_score"] == 0.0


def test_dataset_loader_validates_jsonl_and_duplicate_ids(tmp_path) -> None:
    dataset = tmp_path / "samples.jsonl"
    dataset.write_text(
        json.dumps({"id": "one", "prompt": "A prompt", "expected_keywords": ["answer"]})
        + "\n"
        + json.dumps({"id": "one", "prompt": "Another prompt", "expected_phrases": ["answer"]})
        + "\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="duplicate sample id"):
        load_dataset(dataset)


def test_dataset_requires_a_scoring_expectation(tmp_path) -> None:
    dataset = tmp_path / "empty-eval.jsonl"
    dataset.write_text(json.dumps({"id": "one", "prompt": "A prompt"}), encoding="utf-8")
    with pytest.raises(ValueError, match="provide expected_keywords"):
        load_dataset(dataset)


def test_evaluation_runner_reports_metrics_without_prompts_or_responses() -> None:
    provider = FakeProvider()
    candidate = EvaluationCandidate(
        provider="openai",
        model="test-model",
        input_price_per_million_usd=Decimal("1.0"),
        output_price_per_million_usd=Decimal("2.0"),
    )
    runner = EvaluationRunner(
        providers={"openai": provider},
        candidates=[candidate],
        max_output_tokens=32,
    )
    sample = EvaluationSample(
        sample_id="sample-1",
        prompt="Private prompt text.",
        expected_keywords=("deterministic", "response"),
        expected_phrases=("test response",),
    )

    report = asyncio.run(
        runner.run([sample], max_estimated_cost_usd=Decimal("1.00"))
    )

    candidate_report = report["candidates"][0]
    assert candidate_report["summary"]["success_count"] == 1
    assert candidate_report["summary"]["average_quality_score"] == 1.0
    assert candidate_report["summary"]["total_actual_cost_usd"] == "0.00002600"
    assert "Private prompt text" not in json.dumps(report)
    assert "deterministic test response" not in json.dumps(report)


def test_reported_overrun_stops_later_provider_calls() -> None:
    from tests.fakes import FakeProvider
    from app.schemas import TokenUsage

    class HighUsageProvider(FakeProvider):
        def __init__(self) -> None:
            super().__init__()
            self.calls = 0

        async def complete(self, request):
            self.calls += 1
            response = await super().complete(request)
            return response.model_copy(
                update={
                    "usage": TokenUsage(
                        prompt_tokens=1_000_000,
                        completion_tokens=1_000_000,
                        total_tokens=2_000_000,
                    )
                }
            )

    provider = HighUsageProvider()
    candidates = [
        EvaluationCandidate(
            provider="openai",
            model="first-model",
            input_price_per_million_usd=Decimal("1"),
            output_price_per_million_usd=Decimal("1"),
        ),
        EvaluationCandidate(
            provider="openai",
            model="second-model",
            input_price_per_million_usd=Decimal("1"),
            output_price_per_million_usd=Decimal("1"),
        ),
    ]
    runner = EvaluationRunner(
        providers={"openai": provider},
        candidates=candidates,
        max_output_tokens=1,
    )
    sample = EvaluationSample(
        sample_id="sample-1",
        prompt="A tiny prompt.",
        expected_keywords=("deterministic",),
    )

    report = asyncio.run(
        runner.run([sample], max_estimated_cost_usd=Decimal("0.001"))
    )

    assert provider.calls == 1
    assert report["budget_stopped_early"] is True
    assert report["candidates"][1]["summary"]["skipped_count"] == 1
    assert Decimal(report["actual_reported_cost_usd"]) > Decimal("0.001")


def test_cost_ceiling_is_checked_before_any_provider_call() -> None:
    provider = FakeProvider()
    candidate = EvaluationCandidate(
        provider="openai",
        model="test-model",
        input_price_per_million_usd=Decimal("100"),
        output_price_per_million_usd=Decimal("100"),
    )
    runner = EvaluationRunner(
        providers={"openai": provider},
        candidates=[candidate],
        max_output_tokens=128,
    )
    sample = EvaluationSample(
        sample_id="sample-1",
        prompt="A prompt that must not be sent.",
        expected_keywords=("answer",),
    )

    with pytest.raises(ValueError, match="no provider calls were made"):
        asyncio.run(runner.run([sample], max_estimated_cost_usd=Decimal("0.00000001")))
    assert provider.last_request is None
