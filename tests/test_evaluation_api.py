"""Evaluation lifecycle, review and report API (issue #97, AC-1 and AC-2).

Fixtures only: scripted provider, in-memory document store and queue, no network. Runs
are driven through the real engine and worker handler of #96, and read back through the
HTTP routes."""

import base64
import json
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from archivist import runs
from archivist.api import Settings, create_app
from archivist.docstore import CommitExhausted
from archivist.models import ModelFailure
from archivist.preferences import DEFAULT_ANSWER_MODEL, DEFAULT_JUDGE_MODEL, defaults
from tests.fake_docstore import FakeDocStore
from tests.fakes import FakeEntryStore, FakePreferenceStore
from tests.runs.engine_env import ALL, ANSWER_OK, BANK, FB, OWNER, Env, FakeQueue
from tests.runs.test_judging import V1, verdict
from tests.test_model_catalog import make_catalog

SA = "deployer@proj.iam.gserviceaccount.com"
OTHER = "other@example.com"
CONTRACT = Path("docs/architecture/contracts/openapi.yaml")


def hdr(who=OWNER):
    return {"X-Goog-Authenticated-User-Email": f"accounts.google.com:{who}"}


def make_api(env=None, who=OWNER, docs=None, queue=None, prefs=None, allowed=None):
    """An app over the env's stores (or empty ones) and a client signed in as `who`."""
    catalog, _, _ = make_catalog()
    app = create_app(
        Settings(allowed_principals=frozenset(allowed or {who, SA})),
        entry_store=FakeEntryStore(),
        catalog=catalog,
        preference_store=prefs or FakePreferenceStore(),
        doc_store=env.docs if env else docs or FakeDocStore(),
        task_queue=env.queue if env else queue or FakeQueue(),
        current_index=lambda: V1,
    )
    return TestClient(app, raise_server_exceptions=False, headers=hdr(who))


def started(**kw):
    env = Env(**kw)
    env.start_dispatch()
    return env, make_api(env)


def start_body(**over):
    return {
        "bank_version": BANK.bank_version,
        "question_ids": ["Q01", "Q02"],
        "answer_model": DEFAULT_ANSWER_MODEL,
        "judge_model": DEFAULT_JUDGE_MODEL,
        **over,
    }


def idem(key="key-1", **extra):
    return {"Idempotency-Key": key, **extra}


def post_start(c, key="key-1", **over):
    return c.post("/api/evaluations", headers=idem(key), json=start_body(**over))


def act(c, rid, action, key, **extra):
    return c.post(
        f"/api/evaluations/{rid}/actions",
        headers=idem(key),
        json={"action": action, **extra},
    )


def scripted(env, judge):
    env.transport.judge = judge


def fail_verdict(category="study"):
    v = verdict(category)
    v["dimensions"] = {n: {"score": 30} for n in v["dimensions"]}
    return v


def cursor(value):
    return base64.urlsafe_b64encode(json.dumps(value).encode()).decode()


# -- guards: owner only ------------------------------------------------------------

ROUTES = [
    ("post", "/api/evaluations"),
    ("get", "/api/evaluations"),
    ("get", "/api/evaluations/r1"),
    ("get", "/api/evaluations/r1/items/Q01"),
    ("post", "/api/evaluations/r1/actions"),
    ("patch", "/api/evaluations/r1/items/Q01/review"),
    ("delete", "/api/evaluations/r1"),
]


@pytest.mark.parametrize("method,path", ROUTES)
def test_every_route_is_owner_only(method, path):
    env, _ = started()
    body = {"json": {}} if method in ("post", "patch") else {}
    for who in (SA, None):  # deployment service account, then no identity at all
        c = make_api(env, allowed={OWNER, SA})
        headers = hdr(who) if who else {"X-Goog-Authenticated-User-Email": ""}
        r = getattr(c, method)(path, headers=headers, **body)
        assert r.status_code == 403 and r.json()["error"] == "forbidden", (who, path)


def test_another_signed_in_owner_cannot_see_or_change_a_run():
    env, _ = started()
    rid = env.rid
    intruder = make_api(env, who=OTHER)  # a different owner on the same stores
    assert intruder.get(f"/api/evaluations/{rid}").status_code == 404
    assert intruder.get(f"/api/evaluations/{rid}/items/Q01").status_code == 404
    assert intruder.get("/api/evaluations").json() == {"runs": [], "next_cursor": None}
    assert act(intruder, rid, "cancel", "k").status_code == 404
    r = intruder.patch(
        f"/api/evaluations/{rid}/items/Q01/review",
        headers={"If-Match": '"0"'},
        json={"verdict": "pass"},
    )
    assert r.status_code == 404
    assert intruder.delete(f"/api/evaluations/{rid}").status_code == 404
    assert env.view()["state"] == "queued"  # untouched
    assert env.item("Q01")["review"] is None


def test_cross_origin_and_non_json_writes_are_refused():
    _, c = started()
    r = c.post("/api/evaluations", headers=idem(Origin="https://evil.example"), json={})
    assert r.status_code == 403
    r = c.post("/api/evaluations", headers=idem(), content="x=1")
    assert r.status_code == 400


# -- POST /api/evaluations ---------------------------------------------------------


def test_start_snapshots_returns_202_and_dispatches_first_stage():
    c = make_api()
    r = post_start(c)
    assert r.status_code == 202
    run = r.json()
    assert run["state"] == "queued" and run["completed"] == 0 and run["pending"] == 2
    assert run["question_ids"] == ["Q01", "Q02"] and run["index_version"] == V1
    assert run["configuration"]["answer_model"] == DEFAULT_ANSWER_MODEL
    assert run["resume_at"] is None and run["error_code"] is None
    assert "owner" not in run and "intent" not in run and "revision" not in run
    assert r.headers["Location"] == f"/api/evaluations/{run['id']}"
    queue = c.app.state.evaluations.engine(OWNER)._queue
    assert queue.stage_names() == [f"eval-{run['id']}-1"]
    assert len(queue.reconcile_names()) == 1


def test_start_replay_returns_the_same_run_and_a_changed_body_conflicts():
    c = make_api()
    first = post_start(c).json()
    again = post_start(c)
    assert again.status_code == 202 and again.json()["id"] == first["id"]
    r = post_start(c, question_ids=["Q03"])
    assert r.status_code == 409 and r.json()["error"] == "validation"
    assert len(c.get("/api/evaluations").json()["runs"]) == 1


def test_replaying_a_key_after_its_run_was_deleted_is_not_found():
    env, c = started()
    c.post("/api/evaluations/x/actions", headers=idem())  # unrelated noise
    act(c, env.rid, "cancel", "stop")
    assert c.delete(f"/api/evaluations/{env.rid}").status_code == 204
    # the key of the deleted run is spent: 404, and no second run appears
    same = start_body(question_ids=["Q01", "Q02", "Q03"])  # the deleted run's body
    r = c.post("/api/evaluations", headers=idem("k"), json=same)
    assert r.status_code == 404 and r.json()["error"] == "not_found"
    assert c.get("/api/evaluations").json()["runs"] == []
    # a changed body is still reported as a key conflict, not as not-found
    r = c.post(
        "/api/evaluations", headers=idem("k"), json=start_body(question_ids=["Q09"])
    )
    assert r.status_code == 409
    # a fresh key starts normally
    assert post_start(c, "fresh").status_code == 202


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Idempotency-Key": ""},
        {"Idempotency-Key": "   "},
        idem("x" * 201),
        idem("a\x01b".encode("latin-1").decode("latin-1")),
    ],  # fmt: skip
)
def test_start_rejects_blank_missing_and_oversized_keys(headers):
    c = make_api()
    r = c.post("/api/evaluations", headers=headers, json=start_body())
    assert r.status_code == 422 and r.json()["error"] == "validation"
    assert c.get("/api/evaluations").json()["runs"] == []


@pytest.mark.parametrize(
    "over",
    [
        {"question_ids": []},
        {"question_ids": ["Q01", "Q01"]},
        {"question_ids": ["Q01", "Q99"]},
        {"question_ids": ["q01"]},
        {"bank_version": "0" * 64},
        {"answer_model": "no/such-model"},
        {"judge_model": "no/such-model"},
        {"answer_model": DEFAULT_ANSWER_MODEL, "judge_model": DEFAULT_ANSWER_MODEL},
        {"answer_model": "acme/big-model"},  # paid without opt-in
        {"judge_model": "acme/embedder"},  # not a listed model
    ],
)
def test_start_rejects_invalid_selection_and_models_as_422(over):
    c = make_api()
    r = post_start(c, **over)
    assert r.status_code == 422, r.text
    assert r.json()["error"] == "validation"
    assert c.get("/api/evaluations").json()["runs"] == []


@pytest.mark.parametrize(
    "body",
    [
        {**start_body(), "owner": "x"},  # unknown field
        {**start_body(), "question_ids": None},
        {k: v for k, v in start_body().items() if k != "judge_model"},
        {**start_body(), "answer_model": ""},
    ],
)
def test_start_rejects_malformed_bodies_as_400(body):
    r = make_api().post("/api/evaluations", headers=idem(), json=body)
    assert r.status_code == 400 and r.json()["error"] == "validation"


def test_a_second_start_while_a_run_is_active_conflicts():
    c = make_api()
    run = post_start(c).json()
    r = post_start(c, "other-key")
    assert r.status_code == 409 and run["id"] in r.json()["message"]


def test_all_70_questions_start_and_complete_with_a_full_report():
    env = Env(ids=tuple(ALL))
    env.start_dispatch()
    c = make_api(env)
    run = c.get(f"/api/evaluations/{env.rid}").json()["run"]
    assert run["pending"] == 70 and len(run["question_ids"]) == 70
    env.drain(limit=400)
    detail = c.get(f"/api/evaluations/{env.rid}").json()
    assert detail["run"]["state"] == "completed" and detail["run"]["completed"] == 70
    assert len(detail["items"]) == 70
    assert [i["question_id"] for i in detail["items"]] == ALL
    rep = detail["report"]
    assert rep["overall"]["selected"] == 70 and rep["overall"]["passes"] == 70
    assert rep["overall"]["pass_rate"] == 1.0 and rep["overall"]["coverage"] == 1.0
    assert sorted(rep["by_category"]) == sorted(set(q.category for q in BANK.items))
    assert all(t["selected"] == 10 for t in rep["by_category"].values())
    assert rep["usage"]["attempts"] == 140 and rep["errors"] == {}
    assert env.transport.count("answer") == 70 and env.transport.count("judge") == 70


def test_queue_failure_leaves_the_run_queued_for_reconciliation():
    queue = FakeQueue()
    queue.fail = True
    c = make_api(queue=queue)
    r = post_start(c)
    assert r.status_code == 202 and r.json()["state"] == "queued"
    queue.fail = False
    assert c.app.state.evaluations.engine(OWNER).reconcile()["dispatched"] == 1
    assert len(queue.stage_names()) == 1


def test_missing_index_is_503_not_ready():
    c = make_api()
    c.app.state.evaluations.service()._current_index = lambda: None
    r = post_start(c)
    assert r.status_code == 503 and r.json()["error"] == "not_ready"


# -- GET /api/evaluations ----------------------------------------------------------


def seed_history(env, n=5):
    """`n` extra completed runs for the owner, oldest first, via the service."""
    svc, ids = env.svc, []
    env.svc.set_state(OWNER, env.rid, "cancelled")
    for i in range(n):
        env.t = env.t.replace(minute=env.t.minute + 1)
        prefs = defaults(ALL)
        run = svc.start(
            OWNER, f"h{i}", BANK.bank_version, ["Q05"],
            prefs.answer_model, prefs.judge_model, prefs,
        )  # fmt: skip
        svc.set_state(OWNER, run["id"], "cancelled")
        ids.append(run["id"])
    return ids


def test_history_pages_newest_first_with_a_cursor():
    env, c = started()
    ids = seed_history(env)
    first = c.get("/api/evaluations", params={"limit": 4}).json()
    assert [r["id"] for r in first["runs"]] == ids[::-1][:4]
    assert first["next_cursor"]
    rest = c.get(
        "/api/evaluations", params={"limit": 4, "cursor": first["next_cursor"]}
    ).json()
    assert [r["id"] for r in rest["runs"]] == [ids[0], env.rid]
    assert rest["next_cursor"] is None


@pytest.mark.parametrize(
    "bad",
    [
        cursor(5), cursor("x"), cursor({}), cursor([]), cursor([1, 2]),
        cursor(["only-one"]), cursor(["a", "b", "c"]), cursor(None),
        cursor([["a"], "b"]),
        "!!!not-base64!!!", "", "e30", "\u00e9",
    ],
)  # fmt: skip
def test_malformed_cursors_are_422_never_500(bad):
    _, c = started()
    r = c.get("/api/evaluations", params={"cursor": bad})
    if bad == "":
        assert r.status_code == 200  # no cursor
    else:
        assert r.status_code == 422, (bad, r.text)
        assert r.json()["error"] == "validation"


@pytest.mark.parametrize("limit,status", [(0, 422), (101, 422), (-1, 422), (100, 200)])
def test_history_limit_bounds(limit, status):
    _, c = started()
    assert c.get("/api/evaluations", params={"limit": limit}).status_code == status
    assert c.get("/api/evaluations", params={"limit": "many"}).status_code == 400


def test_history_hides_deleted_and_other_owners_runs():
    env, c = started()
    seed_history(env, 1)
    other = make_api(env, who=OTHER)
    assert other.get("/api/evaluations").json()["runs"] == []
    svc_run = c.get("/api/evaluations").json()["runs"][0]["id"]
    assert c.delete(f"/api/evaluations/{svc_run}").status_code == 204
    assert svc_run not in [r["id"] for r in c.get("/api/evaluations").json()["runs"]]


# -- GET /api/evaluations/{run} and the report --------------------------------------


def test_detail_reports_breakdowns_review_overrides_and_agreement():
    ids = ("Q01", "Q02", "Q03", "Q51", "Q61")
    env, c = started(ids=ids)
    critical = verdict("adversarial", critical_flags=["fabricated citation"])
    scripted(env, [None, fail_verdict(), None, None, critical])
    env.drain()
    d = c.get(f"/api/evaluations/{env.rid}").json()
    assert d["run"]["state"] == "completed"
    assert [(i["question_id"], i["final_verdict"]) for i in d["items"]] == [
        ("Q01", "pass"), ("Q02", "fail"), ("Q03", "pass"),
        ("Q51", "pass"), ("Q61", "fail"),
    ]  # fmt: skip
    q61 = d["items"][4]
    assert q61["critical_flags"] == ["fabricated citation"] and q61["score"] is not None
    rep = d["report"]
    assert rep["overall"]["passes"] == 3 and rep["overall"]["fails"] == 2
    assert rep["overall"]["pass_rate"] == pytest.approx(0.6)
    assert rep["overall"]["coverage"] == 1.0 and rep["overall"]["scored"] == 5
    cats = {q.id: q.category for q in BANK.items}
    assert sorted(rep["by_category"]) == sorted({cats[i] for i in ids})
    first = cats["Q01"]
    assert rep["by_category"][first]["selected"] == 1
    assert rep["by_category"][cats["Q02"]]["fails"] == 1  # the failing verdict
    assert rep["by_category"]["adversarial"]["fails"] == 1
    assert list(rep["by_model"]) == [DEFAULT_ANSWER_MODEL]
    assert rep["response_types"] == {"answer": 5}
    assert rep["critical_failures"] == [
        {"item_id": "Q61", "flags": ["fabricated citation"]}
    ]
    assert rep["agreement_rate"] is None and rep["agreement_compared"] == 0
    # the owner overrides Q02 (automated fail) to pass: final changes, automated stays
    r = c.patch(
        f"/api/evaluations/{env.rid}/items/Q02/review",
        headers={"If-Match": '"0"'},
        json={"verdict": "pass"},
    )
    assert r.status_code == 200
    rep = c.get(f"/api/evaluations/{env.rid}").json()["report"]
    assert rep["overall"]["passes"] == 4 and rep["overall"]["fails"] == 1
    assert rep["agreement_rate"] == 0.0 and rep["agreement_compared"] == 1
    item = c.get(f"/api/evaluations/{env.rid}/items/Q02").json()
    assert item["automated"]["outcome"] == "fail"  # machine assessment kept


def test_fallback_events_and_actual_model_are_visible_in_the_report():
    env, c = started(ids=("Q01", "Q02"))
    env.transport.answer = [ModelFailure("server"), env_ok()]
    env.drain()
    rep = c.get(f"/api/evaluations/{env.rid}").json()["report"]
    assert FB in rep["by_model"]
    assert [e["item_id"] for e in rep["fallback_events"]] == ["Q01"]
    assert rep["fallback_events"][0]["model"] == FB
    assert rep["fallback_events"][0]["reason"]


def test_pending_and_failed_stages_stay_separate_from_verdicts():
    env, c = started(ids=("Q01", "Q02"))
    env.transport.answer = [ModelFailure("server")] * 2 + [env_ok()]
    env.drain()
    d = c.get(f"/api/evaluations/{env.rid}").json()
    by = {i["question_id"]: i for i in d["items"]}
    assert (
        by["Q01"]["status"] == "failed"
        and by["Q01"]["error_kind"] == "generation_failed"
    )
    assert by["Q01"]["final_verdict"] is None and by["Q01"]["automated"] is None
    assert by["Q02"]["status"] == "complete"
    assert d["run"]["state"] == "completed_with_errors"
    rep = d["report"]
    assert rep["errors"] == {"generation_failed": 1}
    assert rep["overall"]["pending"] == 1 and rep["overall"]["coverage"] == 0.5
    assert rep["overall"]["pass_rate"] == 1.0  # one decided item


def env_ok():
    return ANSWER_OK


def test_unknown_deleted_and_malformed_run_ids_are_not_found():
    env, c = started()
    assert c.get("/api/evaluations/nope").status_code == 404
    assert c.get(f"/api/evaluations/{env.rid}/items/Q99").status_code == 404
    assert c.get("/api/evaluations/..%2f..").status_code == 404
    act(c, env.rid, "cancel", "c1")
    c.delete(f"/api/evaluations/{env.rid}")
    for path in (
        f"/api/evaluations/{env.rid}",
        f"/api/evaluations/{env.rid}/items/Q01",
    ):
        r = c.get(path)
        assert r.status_code == 404 and r.json()["error"] == "not_found"
    r = c.patch(
        f"/api/evaluations/{env.rid}/items/Q01/review",
        headers={"If-Match": '"0"'},
        json={"note": "late"},
    )
    assert r.status_code == 404  # writes after deletion are refused


# -- items and reviews -------------------------------------------------------------


def test_item_detail_has_snapshot_attempts_evidence_assessment_and_review():
    env, c = started(ids=("Q01",))
    env.drain()
    r = c.get(f"/api/evaluations/{env.rid}/items/Q01")
    assert r.status_code == 200 and r.headers["ETag"] == '"0"'
    item = r.json()
    assert item["question"]["id"] == "Q01" and item["question"]["rubric"]
    assert item["status"] == "complete" and item["stage"] == "complete"
    assert [a["stage"] for a in item["attempts"]] == ["answer", "judge"]
    assert item["evidence"]["index_version"] == V1
    assert item["evidence"]["citations"] == ["c1"]
    assert item["evidence"]["retrieved"][0]["passage_id"] == "c1"
    assert item["automated"]["outcome"] == "pass"
    assert item["review"] == {
        "verdict": None, "note": "", "version": 0,
        "automated": "pass", "final_verdict": "pass",
    }  # fmt: skip
    assert "owner" not in item


def review(c, rid, body, etag, qid="Q01"):
    return c.patch(
        f"/api/evaluations/{rid}/items/{qid}/review",
        headers={"If-Match": etag},
        json=body,
    )


def test_review_edits_are_versioned_partial_and_clearable():
    env, c = started(ids=("Q01",))
    env.drain()
    r = review(c, env.rid, {"verdict": "fail", "note": "wrong page"}, '"0"')
    assert r.status_code == 200 and r.headers["ETag"] == '"1"'
    assert r.json() == {
        "verdict": "fail", "note": "wrong page", "version": 1,
        "automated": "pass", "final_verdict": "fail",
    }  # fmt: skip
    r = review(c, env.rid, {"note": "checked p.12"}, '"1"')  # verdict unchanged
    assert r.json()["verdict"] == "fail" and r.json()["note"] == "checked p.12"
    r = review(c, env.rid, {"verdict": None}, '"2"')  # clear: machine result applies
    assert r.json()["verdict"] is None and r.json()["final_verdict"] == "pass"
    assert r.json()["note"] == "checked p.12" and r.headers["ETag"] == '"3"'
    assert len(env.item("Q01")["attempts"]) == 2  # original attempts retained


def test_stale_and_missing_if_match_and_lost_edits():
    env, c = started(ids=("Q01",))
    env.drain()
    assert review(c, env.rid, {"verdict": "pass"}, '"0"').status_code == 200
    stale = review(c, env.rid, {"verdict": "fail"}, '"0"')  # second tab, old ETag
    assert stale.status_code == 412 and stale.json()["error"] == "validation"
    assert (
        c.get(f"/api/evaluations/{env.rid}/items/Q01").json()["review"]["verdict"]
        == "pass"
    )
    for etag in ('"7"',):  # ahead of the server is also stale
        assert review(c, env.rid, {"note": "x"}, etag).status_code == 412
    for headers in ({}, {"If-Match": "1"}, {"If-Match": '"x"'}, {"If-Match": '""'}):
        r = c.patch(
            f"/api/evaluations/{env.rid}/items/Q01/review",
            headers=headers,
            json={"note": "x"},
        )
        assert r.status_code == 422
    assert env.item("Q01")["review"]["version"] == 1  # nothing else applied


@pytest.mark.parametrize(
    "body,status",
    [
        ({}, 422),  # nothing to change
        ({"verdict": "maybe"}, 400),
        ({"note": None}, 400),
        ({"note": "x" * 10_001}, 400),
        ({"verdict": "pass", "extra": 1}, 400),
    ],
)
def test_review_validation(body, status):
    env, c = started(ids=("Q01",))
    env.drain()
    assert review(c, env.rid, body, '"0"').status_code == status
    assert env.item("Q01")["review"] is None


def test_review_is_allowed_on_a_pending_item_and_survives_the_worker():
    env, c = started(ids=("Q01", "Q02"))
    assert (
        review(
            c, env.rid, {"verdict": "pass", "note": "early"}, '"0"', "Q02"
        ).status_code
        == 200
    )
    env.drain()  # the worker writes attempts to the same item afterwards
    item = c.get(f"/api/evaluations/{env.rid}/items/Q02").json()
    assert item["review"]["verdict"] == "pass" and item["review"]["version"] == 1
    assert [a["stage"] for a in item["attempts"]] == ["answer", "judge"]


# -- actions -----------------------------------------------------------------------


def test_pause_resume_cancel_and_replay_with_the_same_key():
    env, c = started(ids=("Q01", "Q02"))
    r = act(c, env.rid, "pause", "p1")
    assert r.status_code == 202 and r.json()["state"] == "paused"
    env.drain()  # paused work is acknowledged without any provider call
    assert env.transport.calls == []
    r = act(c, env.rid, "resume", "r1")
    assert r.status_code == 202 and r.json()["state"] == "running"
    # replay of the first request does not pause the resumed run again
    r = act(c, env.rid, "pause", "p1")
    assert r.status_code == 202 and r.json()["state"] == "running"
    r = act(c, env.rid, "cancel", "x1")
    assert r.json()["state"] == "cancelled"
    assert all(
        i["status"] == "unprocessed"
        for i in c.get(f"/api/evaluations/{env.rid}").json()["items"]
    )


def test_an_action_key_cannot_be_reused_for_another_action():
    env, c = started()
    assert act(c, env.rid, "pause", "same").status_code == 202
    r = act(c, env.rid, "cancel", "same")
    assert r.status_code == 409
    assert c.get(f"/api/evaluations/{env.rid}").json()["run"]["state"] == "paused"


@pytest.mark.parametrize("key", ["", "   ", "k" * 201])
def test_actions_reject_blank_and_oversized_keys(key):
    env, c = started()
    r = act(c, env.rid, "pause", key)
    assert r.status_code == 422
    assert (
        c.post(
            f"/api/evaluations/{env.rid}/actions", json={"action": "pause"}
        ).status_code
        == 422
    )
    assert c.get(f"/api/evaluations/{env.rid}").json()["run"]["state"] == "queued"


@pytest.mark.parametrize(
    "body",
    [
        {"action": "explode"},
        {},
        {"action": "pause", "item_ids": ["Q01"]},
        {"action": "retry", "item_ids": []},
        {"action": "retry", "extra": 1},
    ],
)
def test_action_body_validation_is_400(body):
    env, c = started()
    r = c.post(f"/api/evaluations/{env.rid}/actions", headers=idem("k"), json=body)
    assert r.status_code == 400


def test_illegal_transitions_are_409_and_unknown_runs_404():
    env, c = started(ids=("Q01",))
    env.drain()
    assert env.view()["state"] == "completed"
    for action in ("pause", "resume", "cancel", "retry"):
        r = act(c, env.rid, action, f"k-{action}")
        assert r.status_code == 409 and r.json()["error"] == "validation", action
    assert act(c, "nope", "pause", "k").status_code == 404


def test_stage_retry_repeats_only_the_failed_stage():
    env, c = started(ids=("Q01", "Q02"), cfg={"free_fallbacks": []})
    env.transport.judge = ["not json", None]
    env.drain()
    assert env.view()["state"] == "completed_with_errors"
    answers = env.transport.count("answer")
    # unknown, duplicate and already-successful items are rejected before any change
    assert act(c, env.rid, "retry", "r0", item_ids=["Q99"]).status_code == 422
    assert act(c, env.rid, "retry", "r0b", item_ids=["Q01", "Q01"]).status_code == 422
    assert act(c, env.rid, "retry", "r0c", item_ids=["Q02"]).status_code == 409
    r = act(c, env.rid, "retry", "r1", item_ids=["Q01"])
    assert r.status_code == 202 and r.json()["state"] == "queued"
    env.drain()
    d = c.get(f"/api/evaluations/{env.rid}").json()
    assert d["run"]["state"] == "completed" and d["report"]["errors"] == {}
    assert env.transport.count("answer") == answers  # judge only, answer preserved
    # replaying the retry does not queue anything again
    assert (
        act(c, env.rid, "retry", "r1", item_ids=["Q01"]).json()["state"] == "completed"
    )
    assert env.transport.count("judge") == 3


def test_retry_without_a_failed_stage_is_409():
    env, c = started(ids=("Q01",))
    assert act(c, env.rid, "retry", "r").status_code == 409


# -- deletion ----------------------------------------------------------------------


def test_delete_requires_a_terminal_run_then_hides_and_purges():
    env, c = started(ids=("Q01",))
    r = c.delete(f"/api/evaluations/{env.rid}")
    assert r.status_code == 409 and env.view()["state"] == "queued"
    act(c, env.rid, "cancel", "c")
    r = c.delete(f"/api/evaluations/{env.rid}")
    assert r.status_code == 204 and r.content == b""
    assert c.get(f"/api/evaluations/{env.rid}").status_code == 404
    assert c.delete(f"/api/evaluations/{env.rid}").status_code == 404
    assert not [k for k in env.docs.docs if k[0] == "evaluation_items"]
    assert post_start(c, "after-delete").status_code == 202  # slot is free


def test_delete_waits_for_an_outstanding_response():
    env, c = started(ids=("Q01",))
    act(c, env.rid, "cancel", "c")
    key = ("evaluation_runs", env.rid)
    env.docs.docs[key]["lease"] = {"token": "t", "expires_at": "2099-01-01T00:00:00Z"}
    r = c.delete(f"/api/evaluations/{env.rid}")
    assert r.status_code == 409
    assert c.get(f"/api/evaluations/{env.rid}").status_code == 200


# -- errors never leak -------------------------------------------------------------


class Exploding(FakeDocStore):
    def transact(self, fn):
        raise RuntimeError("secret-credential-123")

    def find(self, *args):
        raise RuntimeError("secret-credential-123")


def test_store_failures_are_a_generic_500_without_details(caplog):
    c = make_api(docs=Exploding())
    for r in (
        c.get("/api/evaluations"),
        c.get("/api/evaluations/x"),
        c.delete("/api/evaluations/x"),
        post_start(c),
    ):
        assert r.status_code == 500 and r.json()["error"] == "internal"
        assert "secret" not in r.text
    assert "secret-credential" not in caplog.text and "RuntimeError" in caplog.text


# -- settings robustness -----------------------------------------------------------


@pytest.mark.parametrize(
    "doc,version",
    [
        ({"answer_model": 5}, 0),
        ({"version": 3, "answer_model": None}, 3),
        ({"version": "3"}, 0),
        ({"version": True, "favorites": "x"}, 0),
        ({"version": -4}, 0),
        ({}, 0),
    ],
)
def test_malformed_settings_document_serves_defaults_and_can_be_repaired(doc, version):
    store = FakePreferenceStore()
    store.docs[OWNER] = doc
    c = make_api(prefs=store)
    r = c.get("/api/settings")
    assert r.status_code == 200 and r.headers["ETag"] == f'"{version}"'
    assert r.json()["answer_model"] == DEFAULT_ANSWER_MODEL
    body = {k: v for k, v in r.json().items() if k != "version"}
    saved = c.put("/api/settings", json=body, headers={"If-Match": f'"{version}"'})
    assert saved.status_code == 200 and saved.json()["version"] == version + 1
    assert store.docs[OWNER]["answer_model"] == DEFAULT_ANSWER_MODEL


# -- service level: scoping and validation -----------------------------------------


def svc_env():
    env = Env(ids=("Q01",))
    return env, env.svc


def test_service_scopes_every_call_to_the_owner():
    env, svc = svc_env()
    for call in (
        lambda: svc.get(OTHER, env.rid),
        lambda: svc.get_item(OTHER, env.rid, "Q01"),
        lambda: svc.detail(OTHER, env.rid),
        lambda: svc.delete(OTHER, env.rid),
        lambda: svc.review_item(OTHER, env.rid, "Q01", 0, {"note": "x"}),
        lambda: svc.claim_action(OTHER, env.rid, "k", {"action": "pause"}),
    ):
        with pytest.raises(runs.NotFound):
            call()
    assert svc.list(OTHER) == {"runs": [], "next_cursor": None}


def test_service_cursor_shape_errors_are_invalid_input():
    env, svc = svc_env()
    for bad in (cursor(5), cursor(["a"]), cursor([1, "b"]), "%%%", cursor({"a": 1})):
        with pytest.raises(runs.InvalidInput):
            svc.list(OWNER, cursor=bad)


def test_service_rejects_blank_keys_and_empty_selection():
    env, svc = svc_env()
    p = defaults(ALL)

    def start(key, ids):
        args = (BANK.bank_version, ids, p.answer_model, p.judge_model, p)
        return svc.start(OWNER, key, *args)

    for key in ("", " ", "\t\n", "x" * 201, "bad\x00key"):
        with pytest.raises(runs.InvalidInput):
            start(key, ["Q02"])
    for ids in ([], ["Q02", "Q02"], ["Q02", "Q99"]):
        with pytest.raises(runs.InvalidInput):
            start("ok", ids)


# -- contract ----------------------------------------------------------------------


def test_every_evaluation_route_is_in_the_openapi_contract():
    spec = yaml.safe_load(CONTRACT.read_text())["paths"]
    paths = make_api().app.openapi()["paths"]
    mine = {p: ops for p, ops in paths.items() if p.startswith("/api/evaluations")}
    assert set(mine) == {
        "/api/evaluations",
        "/api/evaluations/{run_id}",
        "/api/evaluations/{run_id}/items/{item_id}",
        "/api/evaluations/{run_id}/actions",
        "/api/evaluations/{run_id}/items/{item_id}/review",
    }
    for path, ops in mine.items():
        assert path in spec, path
        assert {m for m in ops if m != "parameters"} == {
            m for m in spec[path] if m != "parameters"
        }, path
        for method, op in ops.items():
            if method == "parameters":
                continue
            documented = set(spec[path][method]["responses"])
            assert str(next(iter(op["responses"]))) in documented, (path, method)
            assert {"401", "403"} <= documented, (path, method)


def test_evaluation_schemas_match_the_contract():
    spec = yaml.safe_load(CONTRACT.read_text())["components"]["schemas"]
    gen = make_api().app.openapi()["components"]["schemas"]
    names = {
        "StartRequest": "EvaluationStart",
        "ActionRequest": "EvaluationAction",
        "ReviewPatch": "ReviewUpdate",
        "RunOut": "Run",
        "RunConfiguration": "RunConfiguration",
        "RunPage": "RunPage",
        "RunDetail": "RunDetail",
        "ItemSummary": "ItemSummary",
        "ItemOut": "EvaluationItem",
        "ReviewOut": "Review",
        "ReportOut": "Report",
        "TallyOut": "Tally",
        "UsageTotals": "UsageTotals",
        "FallbackEvent": "FallbackEvent",
        "CriticalFailure": "CriticalFailure",
        "Evidence": "Evidence",
    }
    for code, doc in names.items():
        want, got = spec[doc], gen[code]
        assert set(got["properties"]) == set(want["properties"]), doc
        assert set(got.get("required", [])) == set(want.get("required", [])), doc
        if code in ("StartRequest", "ActionRequest", "ReviewPatch"):
            assert got.get("additionalProperties") is False
            assert want.get("additionalProperties") is False


# -- QA findings on #97 (issue #114) -----------------------------------------------


@pytest.mark.parametrize(
    "method,path", [r for r in ROUTES if r[0] in ("post", "patch")]
)
def test_owner_check_runs_before_a_malformed_body_is_parsed(method, path):
    env, _ = started()
    c = make_api(env, who=SA, allowed={OWNER, SA})
    headers = {**hdr(SA), "Content-Type": "application/json", "If-Match": '"0"'}
    r = getattr(c, method)(path, headers=headers, content="{not json")
    assert r.status_code == 403 and r.json()["error"] == "forbidden"
    # the owner still gets the shape error for the same request
    owner_headers = {**headers, **hdr(OWNER)}
    r = getattr(make_api(env), method)(path, headers=owner_headers, content="{not json")
    assert r.status_code == 400


def test_an_oversized_if_match_is_422_not_500():
    env, c = started(ids=("Q01",))
    env.drain()
    for etag in ('"' + "9" * 5000 + '"', '"' + "9" * 19 + '"'):
        r = review(c, env.rid, {"note": "x"}, etag)
        assert r.status_code == 422, etag[:10]
    assert env.item("Q01")["review"] is None


def test_delete_succeeds_once_tombstoned_and_reconciliation_purges(monkeypatch):
    env, c = started(ids=("Q01",))
    act(c, env.rid, "cancel", "c")
    svc = c.app.state.evaluations.service()
    monkeypatch.setattr(svc, "purge", lambda rid: (_ for _ in ()).throw(OSError("x")))
    assert c.delete(f"/api/evaluations/{env.rid}").status_code == 204
    assert c.get(f"/api/evaluations/{env.rid}").status_code == 404
    assert [k for k in env.docs.docs if k[0] == "evaluation_items"]  # left behind
    monkeypatch.undo()
    stats = c.app.state.evaluations.engine(OWNER).reconcile()
    assert stats["purged"] == 1
    assert not [k for k in env.docs.docs if k[0] == "evaluation_items"]


def test_reconciliation_survives_a_failing_purge(monkeypatch):
    env, c = started(ids=("Q01",))
    act(c, env.rid, "cancel", "c")
    svc = c.app.state.evaluations.service()
    svc.tombstone(OWNER, env.rid)
    monkeypatch.setattr(svc, "purge", lambda rid: (_ for _ in ()).throw(OSError("x")))
    assert c.app.state.evaluations.engine(OWNER).reconcile()["purged"] == 0
    assert ("evaluation_worker", "heartbeat") in env.docs.docs


def test_start_with_more_than_70_questions_names_the_field():
    r = make_api().post(
        "/api/evaluations",
        headers=idem(),
        json=start_body(question_ids=[f"Q{i:03d}" for i in range(71)]),
    )
    assert r.status_code == 400
    assert r.json()["message"] == "Invalid request: question_ids"


def test_contract_bounds_the_question_selection():
    spec = yaml.safe_load(CONTRACT.read_text())
    ids = spec["components"]["schemas"]["EvaluationStart"]["properties"]["question_ids"]
    assert ids["maxItems"] == 70


def test_concurrent_same_key_action_is_applied_once(monkeypatch):
    env, c = started(ids=("Q01",))
    eng = c.app.state.evaluations.engine(OWNER)
    real, calls, inner = eng.pause, [], []

    def pause_with_a_racing_duplicate(run_id):
        calls.append(run_id)
        if not inner:  # the same key arrives while the first request is applying
            inner.append(act(c, env.rid, "pause", "race"))
        return real(run_id)

    monkeypatch.setattr(eng, "pause", pause_with_a_racing_duplicate)
    first = act(c, env.rid, "pause", "race")
    assert first.status_code == 202 and inner[0].status_code == 202
    assert len(calls) == 1  # the duplicate did not apply the action again


def test_a_failed_action_releases_its_key_for_a_retry():
    env, c = started(ids=("Q01",))
    bad = act(c, env.rid, "retry", "r", item_ids=["Q99"])
    assert bad.status_code == 422  # refused by the engine
    again = act(c, env.rid, "pause", "r")  # the key was not spent by the failure
    assert again.status_code == 202 and again.json()["state"] == "paused"


def test_cancel_of_a_cancelled_run_is_a_no_op_and_retry_is_refused():
    env, c = started(ids=("Q01",))
    assert act(c, env.rid, "cancel", "c1").json()["state"] == "cancelled"
    again = act(c, env.rid, "cancel", "c2")
    assert again.status_code == 202 and again.json()["state"] == "cancelled"
    assert act(c, env.rid, "retry", "t1").status_code == 409


BODY_ROUTES = [r for r in ROUTES if r[0] in ("post", "patch")]
BODIES = {
    "malformed json": {"content": "{not json", "ct": "application/json"},
    "empty json body": {"content": "", "ct": "application/json"},
    "wrong content type": {"content": "{}", "ct": "text/plain"},
    "no body": {"content": None, "ct": None},
}


def _send(c, method, path, who, case):
    headers = {"If-Match": '"0"'}
    if who:
        headers.update(hdr(who))
    if case["ct"]:
        headers["Content-Type"] = case["ct"]
    kw = {"content": case["content"]} if case["content"] is not None else {}
    c.headers.clear()
    return getattr(c, method)(path, headers=headers, **kw)


@pytest.mark.parametrize("case", BODIES)
@pytest.mark.parametrize("method,path", BODY_ROUTES)
@pytest.mark.parametrize("who", [SA, None], ids=["service-account", "no-identity"])
def test_non_owner_gets_403_for_every_body_shape(method, path, who, case):
    env, _ = started()
    c = make_api(env, allowed={OWNER, SA})
    r = _send(c, method, path, who, BODIES[case])
    assert r.status_code == 403 and r.json()["error"] == "forbidden"


@pytest.mark.parametrize("case", BODIES)
@pytest.mark.parametrize("method,path", BODY_ROUTES)
def test_owner_still_gets_400_for_every_body_shape(method, path, case):
    env, c = started()
    r = _send(c, method, path, OWNER, BODIES[case])
    expected = 400
    assert r.status_code == expected


def test_content_type_guard_still_applies_to_other_routes():
    c = make_api(allowed={OWNER, SA})
    r = c.put(
        "/api/settings",
        headers=hdr(OWNER) | {"Content-Type": "text/plain"},
        content="x",
    )
    assert r.status_code == 400


def test_an_action_failing_after_the_engine_may_have_committed_keeps_its_key():
    env, c = started(ids=("Q01",))
    eng = c.app.state.evaluations.engine(OWNER)
    real = eng.pause

    def commit_then_crash(run_id):
        real(run_id)  # the action is committed
        raise OSError("lost the response")

    eng.pause = commit_then_crash
    assert act(c, env.rid, "pause", "k").status_code == 500
    eng.pause = real
    # the key is still claimed (the pause may have been applied): another action
    # with it is a conflict, and the same action is a no-op replay
    assert act(c, env.rid, "resume", "k").status_code == 409
    assert act(c, env.rid, "pause", "k").status_code == 202


def test_a_run_error_after_the_commit_keeps_the_key_and_a_replay_does_not_reapply():
    env, c = started(ids=("Q01",))
    svc = c.app.state.evaluations.engine(OWNER)._svc
    real, calls = svc.get, []

    def get_fails_once_after_the_commit(owner, run_id):
        if not calls:
            calls.append(run_id)
            raise runs.NotFound(run_id)  # e.g. deleted concurrently
        return real(owner, run_id)

    svc.get = get_fails_once_after_the_commit
    first = act(c, env.rid, "pause", "K1")
    assert first.status_code in (202, 404)  # the pause is committed either way
    svc.get = real
    assert act(c, env.rid, "resume", "K2").json()["state"] != "paused"
    replay = act(c, env.rid, "pause", "K1")  # K1 is spent: not applied again
    assert replay.status_code == 202 and replay.json()["state"] != "paused"


# Store commit exhaustion (issue #117, defects A and B) --------------------------------


def exhaust_store(env, monkeypatch, fail_calls):
    """Make the given 1-based `transact` calls (counted from now) raise what the
    Firestore store raises after its attempts: nothing was committed."""
    real, n = env.docs.transact, [0]

    def transact(fn):
        n[0] += 1
        if n[0] in fail_calls:
            raise CommitExhausted("ValueError")
        return real(fn)

    monkeypatch.setattr(env.docs, "transact", transact)


def assert_retryable_503(r):
    assert r.status_code == 503, r.text
    assert r.json() == {
        "error": "busy",
        "message": "Evaluations are busy; retry shortly.",
    }
    assert int(r.headers["Retry-After"]) >= 1


@pytest.mark.parametrize("method,path", ROUTES)
def test_store_commit_exhaustion_is_a_retryable_503_on_every_route(
    method, path, monkeypatch
):
    env, c = started()
    path = path.replace("/r1", f"/{env.rid}")
    exhaust_store(env, monkeypatch, set(range(1, 100)))
    # a history read is not transactional: exhaustion there maps the same way
    monkeypatch.setattr(
        env.docs, "find", lambda *a: (_ for _ in ()).throw(CommitExhausted())
    )
    kw = {"headers": idem("any")} if method == "post" else {}
    if method == "patch":
        kw = {"headers": {"If-Match": '"0"'}}
    body = {
        "/api/evaluations": start_body(),
        f"/api/evaluations/{env.rid}/actions": {"action": "pause"},
    }.get(path, {"verdict": "pass"})
    if method in ("post", "patch"):
        kw["json"] = body
    assert_retryable_503(getattr(c, method)(path, **kw))


@pytest.mark.parametrize("action", ["pause", "cancel"])
def test_action_exhausted_commit_releases_its_key_and_a_retry_applies_it_once(
    action, monkeypatch
):
    """AC-1 / Defect A: the claim is made (call 1) and the action's commit exhausts
    (call 2): nothing committed, so the key is released and the same key applies."""
    env, c = started(ids=("Q01",))
    exhaust_store(env, monkeypatch, {2})
    first = act(c, env.rid, action, "k")
    assert_retryable_503(first)
    again = act(c, env.rid, action, "k")  # the same key, now applied
    assert again.status_code == 202
    assert again.json()["state"] == {"pause": "paused", "cancel": "cancelled"}[action]
    replay = act(c, env.rid, action, "k")  # and now a spent key: a no-op replay
    assert replay.status_code == 202 and replay.json() == again.json()


def test_start_exhausted_commit_is_retryable_and_creates_one_run(monkeypatch):
    docs = FakeDocStore()
    c = make_api(docs=docs)
    exhaust_store(type("E", (), {"docs": docs}), monkeypatch, {1})
    assert_retryable_503(post_start(c, "s1"))
    first = post_start(c, "s1")
    assert first.status_code == 202
    assert post_start(c, "s1").json()["id"] == first.json()["id"]
    assert len(c.get("/api/evaluations").json()["runs"]) == 1


def test_exhausted_read_after_the_commit_keeps_the_key_and_reports_the_commit(
    monkeypatch,
):
    """Call 1 claim, 2 the commit, 3 the dispatch read, 4 the post-commit read: the
    action is committed, so the key stays claimed and the response is not a 503."""
    env, c = started(ids=("Q01",))
    exhaust_store(env, monkeypatch, {4})
    first = act(c, env.rid, "pause", "k")
    assert first.status_code == 202 and first.json()["state"] == "paused"
    assert act(c, env.rid, "resume", "k").status_code == 409  # still claimed


def test_contract_declares_the_retryable_503_on_every_evaluation_operation():
    spec = yaml.safe_load(CONTRACT.read_text())
    ops = [
        (path, m)
        for path, item in spec["paths"].items()
        if path.startswith("/api/evaluations")
        for m in item
        if m != "parameters"
    ]
    assert len(ops) == 7
    for path, m in ops:
        r = spec["paths"][path][m]["responses"]["503"]
        r = spec["components"]["responses"]["StoreBusy"] if "$ref" in r else r
        assert "Retry-After" in r["headers"], (path, m)
