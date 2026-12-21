"""Owner preferences for answer and judge models (evaluation v2, decisions 16, 20).

One versioned document per owner in Firestore `evaluation_preferences/{sha256(owner)}`.
Writes are compare-and-set on the version, which is also the ETag. Paid models can only
be selected deliberately: opt-in is required and fallbacks must be known-free.
"""

from __future__ import annotations

import hashlib
from typing import Annotated, Protocol

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from archivist.catalog import ModelInfo, Role, Snapshot

DEFAULT_ANSWER_MODEL = "nvidia/nemotron-3.5-super-vl:free"
DEFAULT_JUDGE_MODEL = "z-ai/glm-5.3:free"
DEFAULT_FREE_FALLBACKS = ("prime-intellect/intellect-4:free",)
MAX_LIST = 50
ModelId = Annotated[str, StringConstraints(min_length=1, max_length=200)]


class PreferencesUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    answer_model: ModelId
    judge_model: ModelId
    favorites: Annotated[list[ModelId], Field(max_length=MAX_LIST)]
    free_fallbacks: Annotated[list[ModelId], Field(max_length=MAX_LIST)]
    paid_opt_in: bool
    question_ids: Annotated[list[str], Field(min_length=1, max_length=70)]


class Preferences(PreferencesUpdate):
    version: int


def defaults(question_ids: list[str]) -> Preferences:
    return Preferences(
        answer_model=DEFAULT_ANSWER_MODEL,
        judge_model=DEFAULT_JUDGE_MODEL,
        favorites=[],
        free_fallbacks=list(DEFAULT_FREE_FALLBACKS),
        paid_opt_in=False,
        question_ids=question_ids,
        version=0,
    )


class PreferenceStore(Protocol):
    def get(self, owner: str) -> dict | None: ...

    def put(self, owner: str, doc: dict, expected_version: int) -> bool:
        """Atomically store `doc` if the stored version is `expected_version`
        (0 when absent); False on a version conflict."""
        ...


def stored_version(doc: object) -> int:
    """The version of a stored document; anything malformed counts as 0 (never saved),
    so a damaged document can be replaced by the owner's next compare-and-set save."""
    v = doc.get("version") if isinstance(doc, dict) else None
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else 0


def _doc_id(owner: str) -> str:
    return hashlib.sha256(owner.strip().lower().encode()).hexdigest()


class FirestorePreferenceStore:
    def __init__(self, project: str | None = None):
        from google.cloud import firestore  # runtime dependency, imported lazily

        self._fs = firestore
        self._client = firestore.Client(project=project)
        self._col = self._client.collection("evaluation_preferences")

    def get(self, owner):
        snap = self._col.document(_doc_id(owner)).get()
        return snap.to_dict() if snap.exists else None

    def put(self, owner, doc, expected_version):
        ref = self._col.document(_doc_id(owner))

        @self._fs.transactional
        def run(tx) -> bool:
            snap = ref.get(transaction=tx)
            current = stored_version(snap.to_dict()) if snap.exists else 0
            if current != expected_version:
                return False
            tx.set(ref, doc)
            return True

        return run(self._client.transaction())


def canonical(model_id: str) -> str:
    """Alias-insensitive identity: `:free`, `:nitro` etc. variants are one model."""
    return model_id.strip().lower().split(":", 1)[0]


def validate(prefs: PreferencesUpdate, snapshot: Snapshot, bank_ids: set[str]) -> str:
    """Empty string when acceptable, otherwise a message naming the offending field."""

    def usable(model_id: str, role: Role) -> ModelInfo | None:
        info = snapshot.get(model_id)
        return info if info and info.available and role in info.roles else None

    for field, role in (("answer_model", "answer"), ("judge_model", "judge")):
        model_id = getattr(prefs, field)
        info = usable(model_id, role)
        if info is None:
            return f"{field}: not an available compatible model"
        if not info.free and not prefs.paid_opt_in:
            return f"{field}: paid models require paid_opt_in"
    if canonical(prefs.answer_model) == canonical(prefs.judge_model):
        return "judge_model: must differ from answer_model"
    if len(set(prefs.favorites)) != len(prefs.favorites):
        return "favorites: duplicates"
    if len(set(prefs.free_fallbacks)) != len(prefs.free_fallbacks):
        return "free_fallbacks: duplicates"
    for model_id in prefs.free_fallbacks:
        info = snapshot.get(model_id)
        if info is None or not info.available or not info.free:
            return "free_fallbacks: only available models with known zero price"
    if (
        len(set(prefs.question_ids)) != len(prefs.question_ids)
        or not set(prefs.question_ids) <= bank_ids
    ):
        return "question_ids: unknown or duplicate"
    return ""
