"""Cost-capped CLI for evaluating configured provider/model candidates.

Usage:
    python -m app.evaluation.cli --dataset evaluation/datasets/smoke.jsonl \
      --candidate openai:gpt-4o-mini --max-estimated-cost-usd 0.25 --live
"""
import argparse
import asyncio
import hashlib
import json
from decimal import Decimal, InvalidOperation
from pathlib import Path

from sqlalchemy import and_, or_, select

from app.billing.models import ModelPricing
from app.config import Settings
from app.database import create_database
from app.evaluation.dataset import load_dataset
from app.evaluation.runner import EvaluationCandidate, EvaluationRunner
from app.providers.anthropic import AnthropicProvider
from app.providers.ollama import OllamaProvider
from app.providers.openai import OpenAIProvider


PROVIDER_TYPES = {
    "openai": OpenAIProvider,
    "anthropic": AnthropicProvider,
    "ollama": OllamaProvider,
}


def parse_candidate(value: str) -> tuple[str, str]:
    provider, separator, model = value.partition(":")
    if not separator or provider not in PROVIDER_TYPES or not model.strip():
        raise argparse.ArgumentTypeError(
            "candidate must be provider:model using openai, anthropic, or ollama."
        )
    return provider, model.strip()


def parse_positive_decimal(value: str) -> Decimal:
    try:
        parsed = Decimal(value)
    except InvalidOperation as exc:
        raise argparse.ArgumentTypeError("must be a decimal number") from exc
    if not parsed.is_finite() or parsed <= 0:
        raise argparse.ArgumentTypeError("must be a finite number greater than zero")
    return parsed


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run a sequential, cost-capped evaluation against configured LLM providers."
    )
    parser.add_argument("--dataset", type=Path, required=True, help="JSONL evaluation dataset.")
    parser.add_argument(
        "--candidate",
        action="append",
        type=parse_candidate,
        required=True,
        help="Provider/model pair, e.g. --candidate openai:gpt-4o-mini (repeatable).",
    )
    parser.add_argument("--output", type=Path, default=Path("evaluation/reports/latest.json"))
    parser.add_argument("--max-samples", type=int, default=20)
    parser.add_argument("--max-output-tokens", type=int, default=128)
    parser.add_argument("--max-estimated-cost-usd", type=parse_positive_decimal, required=True)
    parser.add_argument(
        "--live",
        action="store_true",
        help="Required acknowledgement that provider calls may incur charges.",
    )
    return parser


async def async_main(args: argparse.Namespace) -> int:
    if not args.live:
        raise ValueError(
            "No provider calls were made. Pass --live to explicitly authorize evaluation calls."
        )
    if not 1 <= args.max_samples <= 100:
        raise ValueError("--max-samples must be between 1 and 100.")
    if not 1 <= args.max_output_tokens <= 1024:
        raise ValueError("--max-output-tokens must be between 1 and 1024.")
    if len(set(args.candidate)) != len(args.candidate):
        raise ValueError("Duplicate provider/model candidates are not allowed.")

    samples = load_dataset(args.dataset, max_samples=args.max_samples)
    settings = Settings()
    providers = {}
    for provider_name, _ in args.candidate:
        if provider_name not in providers:
            providers[provider_name] = PROVIDER_TYPES[provider_name](settings)
    for provider_name, provider in providers.items():
        if not provider.is_configured:
            raise ValueError(f"The {provider_name} provider is not configured.")

    engine, session_factory = create_database(settings.database_url)
    try:
        predicates = [
            and_(ModelPricing.provider == provider, ModelPricing.model == model)
            for provider, model in args.candidate
        ]
        async with session_factory() as session:
            rows = await session.scalars(
                select(ModelPricing).where(ModelPricing.is_active.is_(True), or_(*predicates))
            )
            prices = {(row.provider, row.model): row for row in rows}
    finally:
        await engine.dispose()

    missing = [pair for pair in args.candidate if pair not in prices]
    if missing:
        raise ValueError(
            "Active model pricing is required before evaluation for: "
            + ", ".join(f"{provider}:{model}" for provider, model in missing)
        )

    candidates = [
        EvaluationCandidate(
            provider=provider,
            model=model,
            input_price_per_million_usd=Decimal(
                prices[(provider, model)].input_price_per_million_usd
            ),
            output_price_per_million_usd=Decimal(
                prices[(provider, model)].output_price_per_million_usd
            ),
        )
        for provider, model in args.candidate
    ]
    runner = EvaluationRunner(
        providers=providers,
        candidates=candidates,
        max_output_tokens=args.max_output_tokens,
    )

    try:
        report = await runner.run(
            samples,
            max_estimated_cost_usd=args.max_estimated_cost_usd,
        )
    finally:
        for provider in providers.values():
            await provider.aclose()

    report["dataset_sha256"] = hashlib.sha256(args.dataset.read_bytes()).hexdigest()
    report["dataset_file"] = args.dataset.name
    report["report_schema_version"] = 1
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    print(
        json.dumps(
            {
                "report": str(args.output),
                "samples": report["sample_count"],
                "candidates": report["candidate_count"],
                "estimated_worst_case_cost_usd": report["estimated_worst_case_cost_usd"],
                "report_contains_prompts_or_responses": False,
            },
            indent=2,
        )
    )
    incomplete = sum(
        item["summary"]["failure_count"] + item["summary"]["skipped_count"]
        for item in report["candidates"]
    )
    return 1 if incomplete else 0


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    try:
        exit_code = asyncio.run(async_main(args))
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
        return
    raise SystemExit(exit_code)


if __name__ == "__main__":
    main()
