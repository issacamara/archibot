import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from archivist.api import Settings, create_app

OWNER = "owner@example.com"
IAP = {"X-Goog-Authenticated-User-Email": f"accounts.google.com:{OWNER}"}
CSP = "default-src 'self'; frame-ancestors 'none'"  # SAD T4, issue #19 AC-2
INDEX = (
    '<!doctype html><div id="root"></div>'
    '<script type="module" src="/assets/app-1.js"></script>'
)
DOCKERFILE = Path("Dockerfile")


@pytest.fixture
def dist(tmp_path):
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text(INDEX)
    (tmp_path / "assets" / "app-1.js").write_text("console.log(1)")
    return tmp_path


def make_client(dist, **kw):
    s = Settings(allowed_principals=frozenset({OWNER}))
    return TestClient(create_app(s, static_dir=dist), **kw)


@pytest.mark.parametrize(
    "path",
    [
        "/",
        "/saved",
        "/settings",
        "/evaluations",
        "/evaluations/new",
        "/evaluations/run-abc123",
        "/evaluations/run-abc123/items/Q01",
    ],
)
def test_client_routes_return_index_html_without_identity(dist, path):
    r = make_client(dist).get(path)
    assert r.status_code == 200 and r.text == INDEX
    assert r.headers["content-type"].startswith("text/html")
    assert r.headers["cache-control"] == "no-cache"


def test_head_allowed_on_client_routes(dist):
    c = make_client(dist)
    for path in (
        "/",
        "/saved",
        "/settings",
        "/evaluations",
        "/evaluations/abc",
        "/evaluations/abc/items/Q01",
    ):
        r = c.head(path)
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("text/html")


def test_hashed_asset_served(dist):
    r = make_client(dist).get("/assets/app-1.js")
    assert r.status_code == 200 and r.text == "console.log(1)"


def test_exact_security_headers_on_every_kind_of_response(dist):
    c = make_client(dist)
    for r in [
        c.get("/"),
        c.get("/assets/app-1.js"),
        c.get("/assets/missing.js"),
        c.get("/api/entries"),  # 403 from the guard
        c.get("/api/entries", headers=IAP),  # 404, no route
    ]:
        assert r.headers["content-security-policy"] == CSP
        assert r.headers["x-content-type-options"] == "nosniff"
        assert r.headers["referrer-policy"] == "no-referrer"


def test_api_and_unknown_paths_never_fall_through_to_index(dist):
    c = make_client(dist)
    assert c.get("/api/nope", headers=IAP).status_code == 404
    assert c.get("/api/nope").status_code == 403
    assert c.get("/api").status_code == 403
    assert c.get("/nope").status_code == 404
    assert INDEX not in c.get("/api/nope", headers=IAP).text


def test_no_static_dir_means_no_ui_routes(tmp_path):
    c = make_client(tmp_path / "absent")
    assert c.get("/").status_code == 404


def test_unhandled_error_is_generic_envelope_and_prints_nothing_sensitive(dist, capfd):
    app = create_app(Settings(allowed_principals=frozenset({OWNER})), static_dir=dist)

    @app.get("/api/boom")
    def boom():
        raise RuntimeError("secret-detail-xyz")

    r = TestClient(app).get("/api/boom?q=private-question", headers=IAP)
    assert r.status_code == 500
    assert set(r.json()) == {"error", "message"} and r.json()["error"] == "internal"
    assert "secret-detail-xyz" not in r.text
    assert r.headers["content-security-policy"] == CSP
    out = capfd.readouterr()
    for stream in (out.out, out.err):
        assert "secret-detail-xyz" not in stream and "private-question" not in stream
        assert "Traceback" not in stream and "RuntimeError" not in stream
    assert '"status": 500' in out.out


# Dockerfile policy (AC-3/AC-4): checked statically because CI builds the image.
def test_dockerfile_pins_digests_runs_non_root_without_dev_deps():
    text = DOCKERFILE.read_text()
    for ref in re.findall(r"^FROM (\S+)|--from=(\S+)", text, re.M):
        image = "".join(ref)
        if image not in {"web", "deps"}:
            assert "@sha256:" in image, image
    assert "uv sync --frozen --no-dev" in text
    assert re.search(r"^USER (?!root\b)\S+", text, re.M)
    assert "--no-access-log" in text and "${PORT}" in text
    assert not re.search(r"(?i)(api_key|secret|password)\s*=", text)


def test_built_index_has_no_inline_script():
    index = Path("web/dist/index.html")
    if not index.exists():
        pytest.skip("web/dist not built")
    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", index.read_text())
