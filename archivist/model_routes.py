"""/api/models and /api/settings: OpenRouter catalog and owner preferences."""

import logging
import threading
from types import SimpleNamespace

from fastapi import FastAPI, Request, Response
from pydantic import ValidationError

from archivist.api import ApiError, require_owner
from archivist.catalog import (
    Catalog,
    CatalogUnavailable,
    FirestoreCatalogStore,
    Snapshot,
)
from archivist.evaluation import QuestionBank
from archivist.evaluation_routes import MAX_IF_MATCH_DIGITS
from archivist.preferences import (
    FirestorePreferenceStore,
    Preferences,
    PreferencesUpdate,
    defaults,
    stored_version,
    validate,
)

log = logging.getLogger(__name__)


def parse_if_match(header: str) -> int:
    """The settings version from a quoted If-Match; ApiError 422 when it is malformed,
    non-ASCII (str.isdigit() accepts Arabic-Indic digits) or longer than the bound."""
    digits = header.strip('"')
    if (
        not header.startswith('"')
        or not digits.isascii()
        or not digits.isdigit()
        or len(digits) > MAX_IF_MATCH_DIGITS
    ):
        raise ApiError(
            422, "validation", "If-Match with the settings ETag is required."
        )
    return int(digits)


def _etag(version: int) -> str:
    return f'"{version}"'


def install(
    app: FastAPI,
    bank: QuestionBank,
    catalog: Catalog | None,
    preference_store,
    project: str | None = None,
) -> None:
    """Stores and catalog are built on first use (Firestore) when not injected."""
    holder = {"catalog": catalog, "prefs": preference_store}
    lock = threading.Lock()
    bank_ids = {q.id for q in bank.items}

    def get_catalog() -> Catalog:
        with lock:
            if holder["catalog"] is None:
                holder["catalog"] = Catalog(FirestoreCatalogStore(project))
            return holder["catalog"]

    def get_prefs():
        with lock:
            if holder["prefs"] is None:
                holder["prefs"] = FirestorePreferenceStore(project)
            return holder["prefs"]

    def snapshot(refresh: bool = False) -> Snapshot:
        try:
            return get_catalog().snapshot(refresh)
        except CatalogUnavailable:
            raise ApiError(503, "not_ready", "The model catalog is unavailable.")
        except Exception as exc:
            log.error("catalog_error type=%s", type(exc).__name__)
            raise ApiError(500, "internal", "The model catalog is unavailable.")

    def stored(owner: str) -> Preferences:
        try:
            doc = get_prefs().get(owner)
        except Exception as exc:
            log.error("preferences_store_error type=%s", type(exc).__name__)
            raise ApiError(500, "internal", "Settings are unavailable.")
        if doc is None:
            return defaults([q.id for q in bank.items])
        try:
            return Preferences.model_validate(doc)
        except ValidationError:
            # A malformed document must not make Settings, Ask and runs unusable: serve
            # the defaults at the stored version, so the owner's next save repairs it.
            log.warning("preferences_invalid")
            fixed = defaults([q.id for q in bank.items])
            return fixed.model_copy(update={"version": stored_version(doc)})

    app.state.model_policy = SimpleNamespace(
        snapshot=snapshot, preferences=lambda owner: stored(owner)
    )

    @app.get("/api/models")
    def list_models(request: Request) -> Snapshot:
        require_owner(request)
        return snapshot()

    @app.post("/api/models/refresh")
    def refresh_models(request: Request) -> Snapshot:
        require_owner(request)
        return snapshot(refresh=True)

    @app.get("/api/settings")
    def read_settings(request: Request, response: Response) -> Preferences:
        prefs = stored(require_owner(request))
        response.headers["ETag"] = _etag(prefs.version)
        return prefs

    @app.put("/api/settings")
    def write_settings(
        body: PreferencesUpdate, request: Request, response: Response
    ) -> Preferences:
        owner = require_owner(request)
        header = request.headers.get("if-match", "").strip()
        expected = parse_if_match(header)
        problem = validate(body, snapshot(), bank_ids)
        if problem:
            raise ApiError(422, "validation", f"Invalid settings: {problem}")
        new = Preferences(**body.model_dump(), version=expected + 1)
        try:
            ok = get_prefs().put(owner, new.model_dump(), expected)
        except Exception as exc:
            log.error("preferences_store_error type=%s", type(exc).__name__)
            raise ApiError(500, "internal", "Settings are unavailable.")
        if not ok:
            raise ApiError(412, "validation", "Settings changed; reload and retry.")
        response.headers["ETag"] = _etag(new.version)
        return new
