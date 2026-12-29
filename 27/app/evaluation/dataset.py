"""Validated JSONL evaluation datasets without prompt retention in reports."""

import json
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class EvaluationSample:
    sample_id: str
    prompt: str
    expected_keywords: tuple[str, ...] = ()
    expected_phrases: tuple[str, ...] = ()
    reference_answer: str | None = None


def _string_list(value: object, *, field: str, line_number: int) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or any(
        not isinstance(item, str) or not item.strip() for item in value
    ):
        raise ValueError(f"Line {line_number}: {field} must be an array of non-empty strings.")
    if len(value) > 50:
        raise ValueError(f"Line {line_number}: {field} cannot contain more than 50 entries.")
    return tuple(item.strip() for item in value)


def load_dataset(path: str | Path, *, max_samples: int = 100) -> list[EvaluationSample]:
    """Load bounded JSONL samples; duplicate IDs and malformed rows fail closed."""
    if not 1 <= max_samples <= 1000:
        raise ValueError("max_samples must be between 1 and 1000.")

    samples: list[EvaluationSample] = []
    seen_ids: set[str] = set()
    with Path(path).open("r", encoding="utf-8") as handle:
        for line_number, raw_line in enumerate(handle, start=1):
            if not raw_line.strip():
                continue
            try:
                row = json.loads(raw_line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"Line {line_number}: invalid JSON.") from exc
            if not isinstance(row, dict):
                raise ValueError(f"Line {line_number}: each row must be a JSON object.")

            sample_id = row.get("id")
            prompt = row.get("prompt")
            if not isinstance(sample_id, str) or not sample_id.strip() or len(sample_id) > 120:
                raise ValueError(
                    f"Line {line_number}: id must be a non-empty string up to 120 chars."
                )
            if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 12000:
                raise ValueError(
                    f"Line {line_number}: prompt must be a non-empty string up to 12000 chars."
                )
            if sample_id in seen_ids:
                raise ValueError(f"Line {line_number}: duplicate sample id {sample_id!r}.")
            seen_ids.add(sample_id)

            reference = row.get("reference_answer")
            if reference is not None and (not isinstance(reference, str) or len(reference) > 12000):
                raise ValueError(
                    f"Line {line_number}: reference_answer must be a string up to 12000 chars."
                )
            keywords = _string_list(
                row.get("expected_keywords"),
                field="expected_keywords",
                line_number=line_number,
            )
            phrases = _string_list(
                row.get("expected_phrases"),
                field="expected_phrases",
                line_number=line_number,
            )
            if not keywords and not phrases and not (reference and reference.strip()):
                raise ValueError(
                    f"Line {line_number}: provide expected_keywords, expected_phrases, "
                    "or reference_answer."
                )
            samples.append(
                EvaluationSample(
                    sample_id=sample_id,
                    prompt=prompt.strip(),
                    expected_keywords=keywords,
                    expected_phrases=phrases,
                    reference_answer=reference.strip() if reference else None,
                )
            )
            if len(samples) >= max_samples:
                break
    if not samples:
        raise ValueError("The evaluation dataset contains no usable samples.")
    return samples
