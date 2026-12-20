"""Validated release bank for recurring evaluations, independent of BR-010."""

import hashlib
import json
from collections import Counter
from pathlib import Path
from typing import Annotated, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, TypeAdapter

Category = Literal[
    "study",
    "comparisons",
    "definitions",
    "explanations",
    "scenarios",
    "reliability",
    "adversarial",
]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class EvaluationQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    category: Category
    mode: Literal["study", "scenario"]
    question: Annotated[Text, Field(max_length=2000)]
    rubric: Text
    printed_pages: tuple[Annotated[int, Field(strict=True, ge=1, le=624)], ...]
    case_type: Text | None = None
    expected_outcome: Text | None = None


class QuestionBank(BaseModel):
    model_config = ConfigDict(frozen=True)

    bank_version: str
    items: tuple[EvaluationQuestion, ...]

    def select(self, ids: list[str]) -> tuple[EvaluationQuestion, ...]:
        """Resolve the owner's selection in order, without silently dropping IDs."""
        by_id = {item.id: item for item in self.items}
        if not ids or len(set(ids)) != len(ids) or not set(ids) <= by_id.keys():
            raise ValueError("Select one or more distinct bank IDs")
        return tuple(by_id[key] for key in ids)


def load_bank() -> QuestionBank:
    data = Path(__file__).with_name("evaluation_questions.json").read_bytes()
    return parse_bank(data)


def parse_bank(data: bytes) -> QuestionBank:
    items = TypeAdapter(tuple[EvaluationQuestion, ...]).validate_json(data)
    if Counter(q.category for q in items) != dict.fromkeys(get_args(Category), 10):
        raise ValueError("Expected ten questions per category")
    if len({q.question for q in items}) != len(items):
        raise ValueError("Duplicate prompt")
    for i, item in enumerate(items, 1):
        if item.id != f"Q{i:02d}":
            raise ValueError("Expected ordered IDs Q01 through Q70")
        if i <= 50:
            if (
                item.category in ("reliability", "adversarial")
                or not item.printed_pages
            ):
                raise ValueError("Expected original category and page references")
        else:
            expected = "reliability" if i <= 60 else "adversarial"
            if (
                item.category != expected
                or not item.case_type
                or not item.expected_outcome
            ):
                raise ValueError("Expected extended category and case metadata")

    payload = [item.model_dump(exclude_none=True) for item in items]
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return QuestionBank(bank_version=hashlib.sha256(canonical).hexdigest(), items=items)
