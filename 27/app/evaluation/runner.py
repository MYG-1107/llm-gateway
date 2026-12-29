"""Sequential, cost-capped provider evaluation with privacy-minimal result records."""

import math
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal

from app.billing.pricing import calculate_cost, estimate_input_tokens
from app.evaluation.dataset import EvaluationSample
from app.evaluation.scoring import score_response
from app.providers.base import ChatCompletionProvider
from app.schemas import ChatCompletionRequest, ChatMessage


@dataclass(frozen=True, slots=True)
class EvaluationCandidate:
    provider: str
    model: str
    input_price_per_million_usd: Decimal
    output_price_per_million_usd: Decimal


class EvaluationRunner:
    """Compare provider/model candidates without storing prompts or model responses."""

    def __init__(
        self,
        *,
        providers: dict[str, ChatCompletionProvider],
        candidates: list[EvaluationCandidate],
        max_output_tokens: int = 128,
    ) -> None:
        if not candidates:
            raise ValueError("At least one evaluation candidate is required.")
        if not 1 <= max_output_tokens <= 1024:
            raise ValueError("max_output_tokens must be between 1 and 1024.")
        for candidate in candidates:
            provider = providers.get(candidate.provider)
            if provider is None or not provider.is_configured:
                raise ValueError(f"Provider {candidate.provider!r} is not configured.")
            if (
                candidate.input_price_per_million_usd < 0
                or candidate.output_price_per_million_usd < 0
            ):
                raise ValueError("Evaluation pricing cannot be negative.")
        self.providers = providers
        self.candidates = candidates
        self.max_output_tokens = max_output_tokens

    def estimate_upper_bound(self, samples: list[EvaluationSample]) -> Decimal:
        """Return worst-case token-envelope cost across all samples and candidates."""
        total = Decimal("0")
        for candidate in self.candidates:
            for sample in samples:
                prompt_tokens = estimate_input_tokens(
                    [ChatMessage(role="user", content=sample.prompt)]
                )
                total += calculate_cost(
                    prompt_tokens=prompt_tokens,
                    completion_tokens=self.max_output_tokens,
                    input_price_per_million_usd=candidate.input_price_per_million_usd,
                    output_price_per_million_usd=candidate.output_price_per_million_usd,
                )
        return total

    async def run(
        self,
        samples: list[EvaluationSample],
        *,
        max_estimated_cost_usd: Decimal,
    ) -> dict:
        """Run sequentially only after the aggregate worst-case estimate passes the cap."""
        if not samples:
            raise ValueError("At least one evaluation sample is required.")
        if max_estimated_cost_usd <= 0:
            raise ValueError("max_estimated_cost_usd must be greater than zero.")
        estimated_upper_bound = self.estimate_upper_bound(samples)
        if estimated_upper_bound > max_estimated_cost_usd:
            raise ValueError(
                "Estimated evaluation cost exceeds --max-estimated-cost-usd; "
                "no provider calls were made."
            )

        candidate_reports = []
        actual_spend = Decimal("0")
        budget_stopped = False
        for candidate in self.candidates:
            provider = self.providers[candidate.provider]
            sample_reports = []
            for sample in samples:
                prompt_tokens_estimate = estimate_input_tokens(
                    [ChatMessage(role="user", content=sample.prompt)]
                )
                sample_cost_estimate = calculate_cost(
                    prompt_tokens=prompt_tokens_estimate,
                    completion_tokens=self.max_output_tokens,
                    input_price_per_million_usd=candidate.input_price_per_million_usd,
                    output_price_per_million_usd=candidate.output_price_per_million_usd,
                )
                if budget_stopped or actual_spend + sample_cost_estimate > max_estimated_cost_usd:
                    budget_stopped = True
                    sample_reports.append(
                        {
                            "sample_id": sample.sample_id,
                            "status": "skipped_cost_ceiling",
                            "latency_ms": 0,
                        }
                    )
                    continue
                request = ChatCompletionRequest(
                    model=candidate.model,
                    messages=[ChatMessage(role="user", content=sample.prompt)],
                    max_tokens=self.max_output_tokens,
                )
                started = time.perf_counter()
                try:
                    response = await provider.complete(request)
                    latency_ms = max(0, int((time.perf_counter() - started) * 1000))
                    output = ""
                    if response.choices:
                        output = response.choices[0].message.content or ""
                    prompt_tokens = response.usage.prompt_tokens
                    completion_tokens = response.usage.completion_tokens
                    actual_cost = calculate_cost(
                        prompt_tokens=prompt_tokens,
                        completion_tokens=completion_tokens,
                        input_price_per_million_usd=candidate.input_price_per_million_usd,
                        output_price_per_million_usd=candidate.output_price_per_million_usd,
                    )
                    actual_spend += actual_cost
                    if actual_spend > max_estimated_cost_usd:
                        budget_stopped = True
                    scores = score_response(output, sample)
                    sample_reports.append(
                        {
                            "sample_id": sample.sample_id,
                            "status": "succeeded",
                            "latency_ms": latency_ms,
                            "prompt_tokens": prompt_tokens,
                            "completion_tokens": completion_tokens,
                            "actual_cost_usd": str(actual_cost),
                            **scores,
                        }
                    )
                except Exception as exc:
                    latency_ms = max(0, int((time.perf_counter() - started) * 1000))
                    # Persist only a bounded error code/type; never exception messages or prompts.
                    error_code = str(getattr(exc, "error_code", type(exc).__name__))[:80]
                    # An upstream error may have incurred cost without reporting token usage.
                    budget_stopped = True
                    sample_reports.append(
                        {
                            "sample_id": sample.sample_id,
                            "status": "failed",
                            "latency_ms": latency_ms,
                            "error_code": error_code,
                        }
                    )

            successes = [row for row in sample_reports if row["status"] == "succeeded"]
            quality = [
                row["quality_score"]
                for row in successes
                if row.get("quality_score") is not None
            ]
            timed_rows = [
                row for row in sample_reports if row["status"] in {"succeeded", "failed"}
            ]
            latencies = [row["latency_ms"] for row in timed_rows]
            latencies_sorted = sorted(latencies)
            p95_index = max(0, math.ceil(0.95 * len(latencies_sorted)) - 1)
            skipped_count = sum(
                1 for row in sample_reports if row["status"] == "skipped_cost_ceiling"
            )
            average_quality = (
                round(sum(quality) / len(quality), 4) if quality else None
            )
            total_actual_cost = sum(
                (Decimal(row["actual_cost_usd"]) for row in successes),
                Decimal("0"),
            )
            candidate_reports.append(
                {
                    "provider": candidate.provider,
                    "model": candidate.model,
                    "pricing_usd_per_million_tokens": {
                        "input": str(candidate.input_price_per_million_usd),
                        "output": str(candidate.output_price_per_million_usd),
                    },
                    "summary": {
                        "sample_count": len(sample_reports),
                        "success_count": len(successes),
                        "failure_count": sum(
                            1 for row in sample_reports if row["status"] == "failed"
                        ),
                        "skipped_count": skipped_count,
                        "average_latency_ms": (
                            round(sum(latencies) / len(latencies), 2) if latencies else None
                        ),
                        "p95_latency_ms": latencies_sorted[p95_index] if latencies_sorted else None,
                        "average_quality_score": average_quality,
                        "total_actual_cost_usd": str(total_actual_cost),
                        "prompt_tokens": sum(row.get("prompt_tokens", 0) for row in successes),
                        "completion_tokens": sum(
                            row.get("completion_tokens", 0) for row in successes
                        ),
                    },
                    "samples": sample_reports,
                }
            )

        return {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "sample_count": len(samples),
            "candidate_count": len(self.candidates),
            "max_output_tokens": self.max_output_tokens,
            "max_estimated_cost_usd": str(max_estimated_cost_usd),
            "estimated_worst_case_cost_usd": str(estimated_upper_bound),
            "actual_reported_cost_usd": str(actual_spend),
            "budget_stopped_early": budget_stopped,
            "scoring_note": (
                "Lexical coverage/token-overlap metrics are heuristic signals, not "
                "semantic, factuality, safety, or human-preference judgments."
            ),
            "candidates": candidate_reports,
        }
