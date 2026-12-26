from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from archibot.api import Settings, create_app
from archibot.catalog import CATALOG_TTL, Catalog, CatalogUnavailable
from archibot.evaluation import load_bank
from archibot.models import ModelClient
from archibot.preferences import (
    DEFAULT_ANSWER_MODEL,
    DEFAULT_JUDGE_MODEL,
    Preferences,
    defaults,
)
from archibot.selection import NoEligibleModel, plan
from tests.fakes import (
    FakeCatalogStore,
    FakeClock,
    FakeEntryStore,
    FakePreferenceStore,
    FakeTransport,
)

OWNER = "owner@example.com"
SA = "deployer@proj.iam.gserviceaccount.com"
HEADERS = {"X-Goog-Authenticated-User-Email": f"accounts.google.com:{OWNER}"}
FALLBACK = "prime-intellect/intellect-4:free"
PAID = "acme/big-model"


def row(model_id, prompt="0", completion="0", params=("response_format",), **extra):
    return {
        "id": model_id,
        "name": model_id,
        "context_length": 32000,
        "pricing": {"prompt": prompt, "completion": completion},
        "architecture": {"output_modalities": ["text"]},
        "supported_parameters": list(params),
        **extra,
    }


def listing(*extra, drop=()):
    rows = [
        row(DEFAULT_ANSWER_MODEL),
        row(DEFAULT_JUDGE_MODEL),
        row(FALLBACK),
        row(PAID, "0.000001", "0.000002"),
        row("acme/mystery", prompt="-1", completion="-1"),
        row("acme/no-json:free", params=()),
        row("acme/embedder", **{"architecture": {"output_modalities": ["embeddings"]}}),
    ]
    return {"data": [r for r in rows if r["id"] not in drop] + list(extra)}


class Fetcher:
    def __init__(self, payload):
        self.payload, self.calls = payload, 0

    def __call__(self, url, timeout):
        self.calls += 1
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload


def make_catalog(payload=None, clock=None):
    fetch = Fetcher(payload or listing())
    clock = clock or FakeClock()
    return Catalog(FakeCatalogStore(), fetch, clock), fetch, clock


def prefs(**kw):
    base = defaults(["Q01"]).model_dump() | {"free_fallbacks": [FALLBACK]} | kw
    return Preferences(**base)


def test_catalog_filters_prices_and_roles():
    catalog, _, _ = make_catalog()
    snap = catalog.snapshot()
    by_id = {m.id: m for m in snap.models}
    assert "acme/embedder" not in by_id  # embedding stays tied to the index
    assert by_id[DEFAULT_ANSWER_MODEL].free and by_id[DEFAULT_ANSWER_MODEL].roles == [
        "answer",
        "judge",
    ]
    assert by_id["acme/no-json:free"].roles == ["answer"]
    assert not by_id[PAID].free and by_id[PAID].prompt_price == 0.000001
    mystery = by_id["acme/mystery"]
    assert mystery.prompt_price is None and not mystery.free  # unknown is never free
    assert by_id[PAID].provider == "acme" and snap.refreshed_at.endswith("Z")


def test_cache_for_24_hours_then_refetch_and_manual_refresh():
    catalog, fetch, clock = make_catalog()
    catalog.snapshot()
    clock.advance(CATALOG_TTL.total_seconds() - 60)
    catalog.snapshot()
    assert fetch.calls == 1
    catalog.snapshot(refresh=True)
    assert fetch.calls == 2
    clock.advance(CATALOG_TTL.total_seconds() + 1)
    catalog.snapshot()
    assert fetch.calls == 3


def test_cache_is_shared_through_the_store():
    catalog, fetch, clock = make_catalog()
    catalog.snapshot()
    other = Catalog(catalog._store, Fetcher(OSError()), clock)
    assert other.snapshot().models and other._fetch.calls == 0


def test_retired_new_and_price_changes_detected():
    catalog, fetch, clock = make_catalog()
    catalog.snapshot()
    first = {m.id: m for m in catalog.snapshot().models}
    assert not any(m.new for m in first.values())  # first listing is the baseline
    fetch.payload = listing(row("acme/fresh:free"), drop=(FALLBACK, PAID)) | {}
    fetch.payload["data"].append(row(PAID, "0.000009", "0.000002"))
    snap = catalog.snapshot(refresh=True)
    by_id = {m.id: m for m in snap.models}
    assert by_id[FALLBACK].available is False  # retired, retained
    assert by_id["acme/fresh:free"].new
    assert by_id[PAID].price_changed and by_id[PAID].prompt_price == 0.000009
    assert not by_id[DEFAULT_ANSWER_MODEL].price_changed


def test_failed_refresh_keeps_last_good_snapshot_or_raises():
    catalog, fetch, clock = make_catalog()
    with pytest.raises(CatalogUnavailable):
        Catalog(FakeCatalogStore(), Fetcher(OSError()), clock).snapshot()
    good = catalog.snapshot()
    fetch.payload = {"unexpected": True}
    clock.advance(CATALOG_TTL.total_seconds() + 1)
    assert catalog.snapshot().refreshed_at == good.refreshed_at


def test_defaults_are_the_approved_named_models():
    p = defaults(["Q01"])
    assert (p.answer_model, p.judge_model) == (
        "nvidia/nemotron-3.5-super-vl:free",
        "particle-ai/particle-1:free",
    )
    assert p.free_fallbacks == [] and not p.paid_opt_in and p.version == 0


# selection policy
def snap(**kw):
    return make_catalog(**kw)[0].snapshot()


def test_free_selection_uses_free_fallback_after_retirement():
    catalog, fetch, _ = make_catalog()
    catalog.snapshot()
    fetch.payload = listing(drop=(DEFAULT_ANSWER_MODEL,))
    result = plan("answer", catalog.snapshot(refresh=True), prefs())
    assert [(c.model_id, c.fallback, c.skip_reason) for c in result.candidates] == [
        (FALLBACK, True, "retired")
    ]
    assert result.skipped == {DEFAULT_ANSWER_MODEL: "retired"}


def test_paid_requires_explicit_selection_and_opt_in():
    s = snap()
    with pytest.raises(NoEligibleModel) as e:
        plan("answer", s, prefs(answer_model=PAID, free_fallbacks=[]))
    assert e.value.skipped == {PAID: "paid_not_allowed"}
    ok = plan("answer", s, prefs(answer_model=PAID, paid_opt_in=True))
    assert ok.candidates[0] == ok.candidates[0].__class__(PAID, False, None)
    # an explicit request for a paid model also needs the opt-in
    unopted = plan("answer", s, prefs(), requested=PAID)
    assert [(c.model_id, c.fallback, c.skip_reason) for c in unopted.candidates] == [
        (FALLBACK, True, "paid_not_allowed")
    ]
    # paid models are never automatic fallbacks, even when opted in
    only = plan("answer", s, prefs(free_fallbacks=[], paid_opt_in=True))
    assert [c.model_id for c in only.candidates] == [DEFAULT_ANSWER_MODEL]


def test_price_change_makes_free_fallback_ineligible():
    catalog, fetch, _ = make_catalog()
    catalog.snapshot()
    fetch.payload = listing()
    fetch.payload["data"] = [
        row(FALLBACK, "0.000001", "0.000001") if r["id"] == FALLBACK else r
        for r in fetch.payload["data"]
    ]
    result = plan("answer", catalog.snapshot(refresh=True), prefs())
    assert [c.model_id for c in result.candidates] == [DEFAULT_ANSWER_MODEL]
    assert result.skipped == {FALLBACK: "paid_not_allowed"}


def test_unknown_price_never_qualifies_for_fallback():
    with pytest.raises(NoEligibleModel):
        plan(
            "answer",
            snap(),
            prefs(answer_model="acme/gone", free_fallbacks=["acme/mystery"]),
        )


def test_judge_excludes_answer_model_and_aliases():
    s = snap()
    result = plan(
        "judge",
        s,
        prefs(free_fallbacks=[FALLBACK]),
        exclude=(
            DEFAULT_JUDGE_MODEL.removesuffix(":free"),
        ),  # alias of the :free judge default
    )
    assert [c.model_id for c in result.candidates] == [FALLBACK]
    assert result.skipped[DEFAULT_JUDGE_MODEL] == "not_independent"
    with pytest.raises(NoEligibleModel):
        plan("judge", s, prefs(free_fallbacks=[]), exclude=(DEFAULT_JUDGE_MODEL,))


def test_judge_requires_structured_output_support():
    with pytest.raises(NoEligibleModel) as e:
        plan("judge", snap(), prefs(judge_model="acme/no-json:free", free_fallbacks=[]))
    assert e.value.skipped == {"acme/no-json:free": "incompatible"}


def test_selection_never_returns_the_embedding_model_and_client_is_unchanged():
    s = snap()
    names = {
        c.model_id for r in ("answer", "judge") for c in plan(r, s, prefs()).candidates
    }
    assert "acme/embedder" not in names
    client = ModelClient(FakeTransport(), "p", "f", "embed-model")
    plan("answer", s, prefs(answer_model=PAID, paid_opt_in=True))
    assert client.embedding_model == "embed-model"
    client.embed(["x"])
    assert client.transport.calls[-1][:2] == ("embed", "embed-model")


# API
def make_client(catalog=None, store=None):
    catalog = catalog or make_catalog()[0]
    app = create_app(
        Settings(frozenset({OWNER, SA})),
        entry_store=FakeEntryStore(),
        catalog=catalog,
        preference_store=store or FakePreferenceStore(),
    )
    return TestClient(app), catalog


def valid_body(**kw):
    body = defaults([q.id for q in load_bank().items]).model_dump(exclude={"version"})
    return body | kw


def test_models_endpoints_are_owner_only_and_refresh_on_demand():
    client, catalog = make_client()
    for url, method in (("/api/models", "get"), ("/api/models/refresh", "post")):
        kw = {"json": {}} if method == "post" else {}
        assert getattr(client, method)(url, **kw).status_code == 403
        sa = {"X-Goog-Authenticated-User-Email": f"accounts.google.com:{SA}"}
        assert getattr(client, method)(url, headers=sa, **kw).status_code == 403
    fetch = catalog._fetch
    assert client.get("/api/models", headers=HEADERS).json()["models"]
    assert fetch.calls == 1
    client.get("/api/models", headers=HEADERS)
    assert fetch.calls == 1
    assert (
        client.post("/api/models/refresh", headers=HEADERS, json={}).status_code == 200
    )
    assert fetch.calls == 2


def test_models_unavailable_without_cache_is_503():
    catalog = Catalog(FakeCatalogStore(), Fetcher(OSError()), FakeClock())
    client, _ = make_client(catalog)
    r = client.get("/api/models", headers=HEADERS)
    assert r.status_code == 503 and r.json()["error"] == "not_ready"


def test_settings_default_then_versioned_update():
    client, _ = make_client()
    r = client.get("/api/settings", headers=HEADERS)
    assert r.status_code == 200 and r.headers["etag"] == '"0"'
    assert r.json()["answer_model"] == DEFAULT_ANSWER_MODEL
    assert len(r.json()["question_ids"]) == 70
    body = valid_body(favorites=[FALLBACK], question_ids=["Q03", "Q01"])
    put = client.put("/api/settings", json=body, headers=HEADERS | {"If-Match": '"0"'})
    assert put.status_code == 200 and put.headers["etag"] == '"1"'
    assert put.json()["version"] == 1
    again = client.get("/api/settings", headers=HEADERS).json()
    assert again["favorites"] == [FALLBACK] and again["question_ids"] == ["Q03", "Q01"]
    stale = client.put(
        "/api/settings", json=body, headers=HEADERS | {"If-Match": '"0"'}
    )
    assert stale.status_code == 412
    assert client.put("/api/settings", json=body, headers=HEADERS).status_code == 422


@pytest.mark.parametrize(
    "etag",
    [
        '"' + "9" * 5000 + '"',
        '"' + "9" * 19 + '"',
    ],
)
def test_settings_rejects_oversized_or_non_ascii_if_match(etag):
    client, _ = make_client()
    r = client.put(
        "/api/settings",
        json=valid_body(),
        headers=HEADERS | {"If-Match": etag.encode("latin-1")},
    )
    assert r.status_code == 422 and r.json()["error"] == "validation"


@pytest.mark.parametrize(
    "header", ['"\u0661\u0662\u0663"', '"\u06f1"', '"\u00b2"', '"\uff11"']
)
def test_parse_if_match_rejects_non_ascii_digits(header):
    # str.isdigit() accepts these and int() converts most of them, so only the
    # isascii() check rejects them
    from archibot.api import ApiError
    from archibot.model_routes import parse_if_match

    with pytest.raises(ApiError) as e:
        parse_if_match(header)
    assert e.value.status == 422
    assert parse_if_match('"12"') == 12


@pytest.mark.parametrize(
    "patch",
    [
        {"answer_model": PAID},  # paid without opt-in
        {"answer_model": "acme/unknown"},
        {"judge_model": DEFAULT_ANSWER_MODEL.removesuffix(":free")},  # same as answer
        {"free_fallbacks": [PAID]},
        {"free_fallbacks": ["acme/mystery"]},
        {"judge_model": "acme/no-json:free"},
        {"favorites": [FALLBACK, FALLBACK]},
        {"question_ids": ["Q01", "Q01"]},
        {"question_ids": ["Q99"]},
        {"question_ids": []},
        {"extra": 1},
    ],
)
def test_settings_reject_invalid(patch):
    client, _ = make_client()
    r = client.put(
        "/api/settings",
        json=valid_body() | patch,
        headers=HEADERS | {"If-Match": '"0"'},
    )
    assert r.status_code in (400, 422), r.text


def test_paid_selection_accepted_only_with_opt_in():
    client, _ = make_client()
    body = valid_body(answer_model=PAID, paid_opt_in=True)
    r = client.put("/api/settings", json=body, headers=HEADERS | {"If-Match": '"0"'})
    assert r.status_code == 200 and r.json()["paid_opt_in"] is True


def test_preferences_are_isolated_per_owner():
    store = FakePreferenceStore()
    first, _ = make_client(store=store)
    first.put(
        "/api/settings",
        json=valid_body(favorites=[FALLBACK]),
        headers=HEADERS | {"If-Match": '"0"'},
    )
    assert store.get(OWNER)["favorites"] == [FALLBACK]
    assert store.get("other@example.com") is None
    assert store.put("other@example.com", {"version": 1}, 0)
    assert store.get(OWNER)["version"] == 1 and store.get(OWNER)["favorites"] == [
        FALLBACK
    ]


def test_catalog_and_settings_in_openapi_contract():
    from pathlib import Path

    import yaml

    paths = yaml.safe_load(
        Path("docs/architecture/contracts/openapi.yaml").read_text()
    )["paths"]
    for p in ("/api/models", "/api/models/refresh", "/api/settings"):
        assert p in paths
    assert timedelta(hours=24) == CATALOG_TTL
