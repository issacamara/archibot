import json
import logging
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from fastapi import Depends
from fastapi.testclient import TestClient

from archivist.api import (
    AskRequest,
    EntryUpdate,
    Settings,
    create_app,
    enforce_ask_cap,
)
from archivist.index import IndexState, Passage
from tests.fakes import FakeEntryStore

OWNER = "owner@example.com"
SA = "deployer@proj.iam.gserviceaccount.com"
IAP = {"X-Goog-Authenticated-User-Email": f"accounts.google.com:{OWNER}"}
P = Passage(id="c1", chapter="C", section="S", page_start="1", page_end="1", text="t")
R = SimpleNamespace(
    get_many=lambda ids: [P],
    version="v",
    manifest=SimpleNamespace(edition="e", chunk_count=1, embedding_model="m"),
)
CONTRACT = Path("docs/architecture/contracts/openapi.yaml")


def make_app(limit=200):
    app = create_app(
        Settings(allowed_principals=frozenset({OWNER, SA}), ask_daily_limit=limit),
        entry_store=FakeEntryStore(),
    )
    app.state.index = IndexState("loaded", "", R)
    # these tests exercise the guards with a stub; the real route is in tests/answer
    app.router.routes = [r for r in app.router.routes if r.path != "/api/ask"]

    @app.post("/api/ask")
    def ask(body: AskRequest, _=Depends(enforce_ask_cap)):
        return {"status": "no_passage"}

    @app.get("/health")
    def healthz():
        return {"status": "ok"}

    return app


def saved(c):
    return c.post(
        "/api/entries",
        headers=IAP,
        json={"question": "q", "answer": "a", "citation_ids": ["c1"]},
    ).json()["id"]


@pytest.fixture
def client():
    return TestClient(make_app())


def ask_body(**kw):
    return {
        "mode": "study",
        "form": "explanation",
        "question": "What is data governance?",
        **kw,
    }


# AC-1 identity
@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"X-Goog-Authenticated-User-Email": ""},
        {"X-Goog-Authenticated-User-Email": "accounts.google.com:evil@example.com"},
        {"X-Goog-Authenticated-User-Email": "owner@example.com.evil.org"},
    ],
)
def test_missing_or_unlisted_principal_gets_403_envelope(client, headers):
    for method, path in [
        ("get", "/api/entries"),
        ("post", "/api/ask"),
        ("get", "/api/nope"),
    ]:
        r = getattr(client, method)(path, headers=headers)
        assert r.status_code == 403
        assert r.json()["error"] == "forbidden" and r.json()["message"]


@pytest.mark.parametrize(
    "value",
    [f"accounts.google.com:{OWNER}", OWNER, OWNER.upper(), f"accounts.google.com:{SA}"],
)
def test_listed_principal_passes(client, value):
    r = client.get("/api/entries", headers={"X-Goog-Authenticated-User-Email": value})
    assert r.status_code == 200


def test_empty_allowlist_fails_closed():
    c = TestClient(
        create_app(Settings(allowed_principals=frozenset(), ask_daily_limit=1))
    )
    assert c.get("/api/entries", headers=IAP).status_code == 403


def test_healthz_exempt(client):
    # no IAP header and not 403 (the fake index here is loaded)
    assert client.get("/health").status_code == 200


def test_settings_from_env():
    s = Settings.from_env(
        {"ALLOWED_PRINCIPALS": f" {OWNER} , {SA},", "ASK_DAILY_LIMIT": "7"}
    )
    assert s.allowed_principals == {OWNER, SA} and s.ask_daily_limit == 7
    d = Settings.from_env({})
    assert d.allowed_principals == frozenset() and d.ask_daily_limit == 200


# AC-2 JSON and Origin
def test_form_encoded_post_rejected(client):
    r = client.post("/api/ask", headers=IAP, data={"mode": "study", "question": "x"})
    assert r.status_code == 400 and r.json()["error"] == "validation"


def test_missing_content_type_rejected(client):
    r = client.post("/api/ask", headers=IAP, content=json.dumps(ask_body()))
    assert r.status_code == 400


def test_json_with_charset_accepted(client):
    r = client.post(
        "/api/ask",
        headers={**IAP, "Content-Type": "application/json; charset=utf-8"},
        content=json.dumps(ask_body()),
    )
    assert r.status_code == 200


@pytest.mark.parametrize(
    "method,path",
    [("post", "/api/ask"), ("patch", "/api/entries/1"), ("delete", "/api/entries/1")],
)
def test_foreign_origin_rejected(client, method, path):
    kw = {} if method == "delete" else {"json": ask_body()}
    r = getattr(client, method)(
        path, headers={**IAP, "Origin": "https://evil.example"}, **kw
    )
    assert r.status_code == 403 and r.json()["error"] == "forbidden"


def test_same_origin_and_no_origin_accepted(client):
    assert (
        client.post(
            "/api/ask", headers={**IAP, "Origin": "http://testserver"}, json=ask_body()
        ).status_code
        == 200
    )
    assert client.post("/api/ask", headers=IAP, json=ask_body()).status_code == 200
    assert (
        client.delete(f"/api/entries/{saved(client)}", headers=IAP).status_code == 204
    )


def test_malformed_json_is_400_envelope(client):
    r = client.post(
        "/api/ask", headers={**IAP, "Content-Type": "application/json"}, content="{nope"
    )
    assert r.status_code == 400 and r.json()["error"] == "validation"


def test_origin_check_precedes_nothing_for_get(client):
    r = client.get("/api/entries", headers={**IAP, "Origin": "https://evil.example"})
    assert r.status_code == 200


# AC-3 limits
@pytest.mark.parametrize(
    "path,make,field,limit",
    [
        ("/api/ask", lambda v: ask_body(question=v), "question", 2000),
        (
            "/api/ask",
            lambda v: ask_body(clarification={"question": "q", "reply": v}),
            "reply",
            1000,
        ),
        (
            "/api/ask",
            lambda v: ask_body(clarification={"question": v, "reply": "r"}),
            "cq",
            1000,
        ),
        (
            "/api/entries",
            lambda v: {"question": "q", "answer": v, "citation_ids": ["c1"]},
            "answer",
            20000,
        ),
        (
            "/api/entries",
            lambda v: {"question": v, "answer": "a", "citation_ids": ["c1"]},
            "eq",
            2000,
        ),
    ],
)
def test_limit_boundaries(client, path, make, field, limit):
    assert client.post(path, headers=IAP, json=make("a" * limit)).status_code in (
        200,
        201,
    )
    r = client.post(path, headers=IAP, json=make("a" * (limit + 1)))
    assert r.status_code == 400 and r.json()["error"] == "validation"


@pytest.mark.parametrize("blank", ["", " ", "  \n\t "])
def test_blank_after_trim_rejected(client, blank):
    assert (
        client.post("/api/ask", headers=IAP, json=ask_body(question=blank)).status_code
        == 400
    )
    assert (
        client.post(
            "/api/ask",
            headers=IAP,
            json=ask_body(clarification={"question": "q", "reply": blank}),
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/entries",
            headers=IAP,
            json={"question": "q", "answer": blank, "citation_ids": ["c"]},
        ).status_code
        == 400
    )
    assert (
        client.patch("/api/entries/1", headers=IAP, json={"answer": blank}).status_code
        == 400
    )


def test_padding_is_trimmed_before_length_check(client):
    r = client.post(
        "/api/ask", headers=IAP, json=ask_body(question="  " + "a" * 2000 + "  ")
    )
    assert r.status_code == 200


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"mode": "bad", "question": "x"},
        {"mode": "study", "question": 5},
        ask_body(extra="x"),
        {"mode": "study"},
        ask_body(form="bad"),
        [],
    ],
)
def test_malformed_ask_inputs_400(client, body):
    assert client.post("/api/ask", headers=IAP, json=body).status_code == 400


@pytest.mark.parametrize(
    "body",
    [{}, {"question": "q"}, {"question": "q", "answer": "a", "citation_ids": []}],
)
def test_malformed_entry_inputs_400(client, body):
    assert client.post("/api/entries", headers=IAP, json=body).status_code == 400


def test_entry_update_needs_a_field_and_forbids_citation(client):
    assert client.patch("/api/entries/1", headers=IAP, json={}).status_code == 400
    assert (
        client.patch("/api/entries/1", headers=IAP, json={"citation": []}).status_code
        == 400
    )
    assert (
        client.patch(
            f"/api/entries/{saved(client)}", headers=IAP, json={"answer": "ok"}
        ).status_code
        == 200
    )


# AC-4 daily cap
def test_daily_cap_429_on_n_plus_1():
    c = TestClient(make_app(limit=3))
    assert [
        c.post("/api/ask", headers=IAP, json=ask_body()).status_code for _ in range(3)
    ] == [200] * 3
    r = c.post("/api/ask", headers=IAP, json=ask_body())
    assert r.status_code == 429 and r.json()["error"] == "daily_limit"


def test_daily_cap_resets_next_utc_day(monkeypatch):
    from datetime import UTC, datetime

    day = [datetime(2026, 12, 1, 23, 59, tzinfo=UTC)]
    c = TestClient(make_app(limit=1))
    c.app.state.usage.now = lambda: day[0]
    assert c.post("/api/ask", headers=IAP, json=ask_body()).status_code == 200
    assert c.post("/api/ask", headers=IAP, json=ask_body()).status_code == 429
    day[0] = datetime(2026, 12, 2, 0, 0, tzinfo=UTC)
    assert c.post("/api/ask", headers=IAP, json=ask_body()).status_code == 200


def test_cap_zero_blocks_all():
    c = TestClient(make_app(limit=0))
    assert c.post("/api/ask", headers=IAP, json=ask_body()).status_code == 429


# AC-5 logging
def test_no_log_line_contains_request_text(client, capfd, caplog):
    sentinel = "SENTINEL-QUESTION-9f3a"
    caplog.set_level(logging.DEBUG)
    r = client.post("/api/ask", headers=IAP, json=ask_body(question=sentinel))
    assert r.status_code == 200
    bad = client.post(
        "/api/ask", headers=IAP, json=ask_body(question=sentinel, extra=sentinel)
    )
    assert bad.status_code == 400 and sentinel not in bad.text
    client.post("/api/ask", headers={}, json=ask_body(question=sentinel))
    out, err = capfd.readouterr()
    assert out.strip(), "expected metadata log lines on stdout"
    assert sentinel not in out + err + caplog.text
    for line in out.strip().splitlines():
        rec = json.loads(line)
        assert {"method", "path", "status", "latency_ms"} <= rec.keys()


def test_app_logs_info_in_a_fresh_process_like_uvicorn_factory():
    # Production condition: new interpreter, root logger at its WARNING default.
    code = (
        "from archivist.api import Settings, create_app;"
        "from tests.fakes import FakeEntryStore;"
        "create_app(Settings(frozenset(), 5), entry_store=FakeEntryStore())"
    )
    r = subprocess.run(  # noqa: S603 - fixed argv, no shell
        [sys.executable, "-c", code],
        capture_output=True, text=True, check=True,
        env={"PATH": "", "ASK_TOP_K": "7", "ASK_MIN_SCORE": "0.4"},
    )  # fmt: skip
    assert "INFO archivist.api ask_tuning min_score=0.4 top_k=7" in r.stderr


# contract: the Error envelope for every error the app returns (#47 D5)
SENTINEL = "SENTINEL-PATH-5c1e"


@pytest.mark.parametrize(
    "method,path,status,error",
    [
        ("GET", f"/api/{SENTINEL}", 404, "not_found"),
        ("GET", f"/{SENTINEL}", 404, "not_found"),
        ("GET", "/assets/missing.js", 404, "not_found"),
        ("PATCH", "/api/entries/a%2Fb", 404, "not_found"),
        ("DELETE", "/api/entries/a%2Fb", 404, "not_found"),
        ("DELETE", "/api/entries/bad-id", 404, "not_found"),
        ("PUT", "/api/ask", 405, "validation"),
        ("GET", "/api/ask", 405, "validation"),
    ],
)
def test_router_level_errors_are_the_envelope(tmp_path, method, path, status, error):
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<html></html>")
    app = create_app(
        Settings(allowed_principals=frozenset({OWNER}), ask_daily_limit=5),
        static_dir=tmp_path,
        entry_store=FakeEntryStore(),
    )
    r = TestClient(app).request(
        method, path, headers={**IAP, "content-type": "application/json"}
    )
    assert r.status_code == status
    body = r.json()
    assert set(body) == {"error", "message"} and body["error"] == error
    assert SENTINEL not in r.text and "detail" not in body
    assert r.headers["content-security-policy"]
    if status == 405:
        assert "POST" in r.headers["allow"]


@pytest.mark.parametrize(
    "raw,fields",
    [
        ('{"mode": "study", "question": ', "body"),
        ("not json", "body"),
        ('{"mode": "x", "question": "q"}', "mode"),
    ],
)
def test_malformed_json_and_validation_name_fields_only(client, raw, fields):
    r = client.post(
        "/api/ask", headers={**IAP, "content-type": "application/json"}, content=raw
    )
    assert r.status_code == 400
    assert r.json() == {"error": "validation", "message": f"Invalid request: {fields}"}


def test_unknown_path_without_principal_is_403_envelope(client):
    r = client.get("/api/nope")
    assert r.status_code == 403 and r.json()["error"] == "forbidden"


def test_contract_documents_403_for_missing_principal_and_no_app_401():
    spec = yaml.safe_load(CONTRACT.read_text())
    unauth = spec["components"]["responses"]["Unauthorized"]["description"]
    forbidden = spec["components"]["responses"]["Forbidden"]["description"]
    assert "never returns 401" in unauth and "IAP" in unauth
    assert "missing" in forbidden and "every /api path" in forbidden


# contract
def test_models_match_contract():
    spec = yaml.safe_load(CONTRACT.read_text())["components"]["schemas"]
    gen = make_app().openapi()["components"]["schemas"]

    def norm(prop):
        assert "anyOf" not in prop, prop  # contract fields are non-nullable
        return {
            k: prop[k]
            for k in ("type", "enum", "minLength", "maxLength", "minItems")
            if k in prop
        }

    for name in ("AskRequest", "EntryCreate", "EntryUpdate"):
        want, got = spec[name], gen[name]
        assert set(got["properties"]) == set(want["properties"]), name
        assert set(got.get("required", [])) == set(want.get("required", [])), name
        assert got.get("additionalProperties") is False
        for p, v in want["properties"].items():
            if "type" in v and v["type"] != "object":
                assert norm(got["properties"][p]) == norm(v), (name, p)
    want = spec["AskRequest"]["properties"]["clarification"]["properties"]
    got = gen["Clarification"]["properties"]
    for p in want:
        assert norm(got[p]) == norm(want[p]), p
    assert set(gen["Clarification"]["required"]) == {"question", "reply"}


def test_error_codes_match_contract():
    from archivist.api import ERROR_CODES

    spec = yaml.safe_load(CONTRACT.read_text())["components"]["schemas"]["Error"]
    assert set(ERROR_CODES) == set(spec["properties"]["error"]["enum"])


def test_routes_present_in_contract_match_methods():
    paths = yaml.safe_load(CONTRACT.read_text())["paths"]
    for path, ops in make_app().openapi()["paths"].items():
        if path.startswith("/api/entries/"):
            path = "/api/entries/{id}"
        assert path in paths
        assert set(ops) <= set(paths[path]) | {"parameters"}


@pytest.mark.parametrize(
    "body",
    [
        {"question": None},
        {"answer": None},
        {"question": None, "answer": None},
        {"question": "q", "answer": None},
        {"question": "", "answer": "a"},
        {"question": " \n", "answer": None},
    ],
)
def test_entry_update_rejects_null_empty_whitespace(client, body):
    assert client.patch("/api/entries/1", headers=IAP, json=body).status_code == 400


@pytest.mark.parametrize(
    "body", [{"question": "q"}, {"answer": "a"}, {"question": "q", "answer": "a"}]
)
def test_entry_update_accepts_either_or_both(client, body):
    assert (
        client.patch(
            f"/api/entries/{saved(client)}", headers=IAP, json=body
        ).status_code
        == 200
    )


@pytest.mark.parametrize("extra", [{"form": None}, {"clarification": None}])
def test_ask_rejects_null_optionals(client, extra):
    assert (
        client.post("/api/ask", headers=IAP, json=ask_body(**extra)).status_code == 400
    )


def test_ask_optionals_may_be_omitted(client):
    body = {"mode": "scenario", "question": "q"}
    assert client.post("/api/ask", headers=IAP, json=body).status_code == 200


def test_models_direct_null_rejected():
    with pytest.raises(ValueError):
        EntryUpdate(question=None)
    assert EntryUpdate(answer="a").question is None
