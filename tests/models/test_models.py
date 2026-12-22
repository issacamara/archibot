import logging
import threading
from datetime import timedelta
from types import SimpleNamespace

import httpx2
import pytest
from google.genai import errors
from pydantic import BaseModel

from archibot import models
from archibot.models import Busy, ConfigError, ModelFailure, Rejected
from tests.fakes import EMBED, FALLBACK, PRIMARY, FakeClock, make_client

OK = '{"text": "hi"}'


class Out(BaseModel):
    text: str


def gen(client):
    return client.generate("what is a steward?", Out)


@pytest.mark.parametrize(
    "outcome",
    [
        ModelFailure("rate"),
        ModelFailure("quota"),
        ModelFailure("server"),
        ModelFailure("timeout"),
        "not json",
        "",
        '{"wrong": 1}',
    ],
    ids=["429", "quota", "500", "timeout", "malformed", "empty", "schema"],
)
def test_ac1_trigger_causes_one_fallback_call(outcome):
    client, t = make_client({PRIMARY: [outcome], FALLBACK: [OK]})
    res = gen(client)
    assert (t.count(PRIMARY), t.count(FALLBACK)) == (1, 1)
    assert res.model == "fallback" and res.data.text == "hi"
    assert [c[2] for c in t.calls] == [20, 30]


def test_ac1_rejection_does_not_fall_back():
    client, t = make_client({PRIMARY: [Rejected("http 400")], FALLBACK: [OK]})
    with pytest.raises(Rejected):
        gen(client)
    assert t.count(FALLBACK) == 0


def test_ac4_primary_reported():
    client, _ = make_client({PRIMARY: [OK]})
    assert gen(client).model == "primary"


def test_ac2_quota_skips_primary_until_daily_reset():
    clock = FakeClock()  # 12:00 UTC
    client, t = make_client(
        {PRIMARY: [ModelFailure("quota"), OK], FALLBACK: [OK]}, clock
    )
    gen(client)
    clock.advance(3600 * 10)  # 22:00 UTC, before the next 08:00 UTC reset
    assert gen(client).model == "fallback"
    assert t.count(PRIMARY) == 1
    clock.advance(3600 * 10)  # 08:00 UTC next day = reset
    assert gen(client).model == "primary"


def test_ac2_rate_limit_skips_for_60s_only():
    clock = FakeClock()
    client, t = make_client(
        {PRIMARY: [ModelFailure("rate"), OK], FALLBACK: [OK]}, clock
    )
    gen(client)
    clock.advance(59)
    assert gen(client).model == "fallback" and t.count(PRIMARY) == 1
    clock.advance(1)
    assert gen(client).model == "primary"


def test_transient_backoff_doubles_with_cap_and_resets_on_success():
    clock = FakeClock()
    client, t = make_client(
        {PRIMARY: [ModelFailure("server")] * 6 + [OK], FALLBACK: [OK]}, clock
    )
    waits = []
    for _ in range(6):
        gen(client)
        waits.append((client._skip_until["primary"] - clock()).total_seconds())
        clock.advance(waits[-1])
    assert waits == [5, 10, 20, 40, 60, 60]  # rand()=1.0 means full delay, capped
    assert gen(client).model == "primary"
    assert "primary" not in client._failures


def test_backoff_jitter_range():
    client, _ = make_client({PRIMARY: [ModelFailure("server")], FALLBACK: [OK]})
    client.rand = lambda: 0.0
    gen(client)
    assert (client._skip_until["primary"] - client.now()).total_seconds() == 2.5


def test_ac3_both_unavailable_raises_busy_with_retry_after():
    client, _ = make_client(
        {PRIMARY: [ModelFailure("rate")], FALLBACK: [ModelFailure("server")]}
    )
    with pytest.raises(Busy) as e:
        gen(client)
    assert e.value.retry_after == 5  # soonest recovery: fallback transient 5 s
    with pytest.raises(Busy) as e:  # both skipped, no transport call
        gen(client)
    assert e.value.retry_after == 5


def test_busy_retry_after_capped_for_quota():
    client, t = make_client(
        {PRIMARY: [ModelFailure("quota")], FALLBACK: [ModelFailure("quota")]}
    )
    with pytest.raises(Busy) as e:
        gen(client)
    assert e.value.retry_after == 300
    n = len(t.calls)
    with pytest.raises(Busy):
        gen(client)
    assert len(t.calls) == n


def test_fallback_rejection_propagates_after_primary_failure():
    client, _ = make_client(
        {PRIMARY: [ModelFailure("server")], FALLBACK: [Rejected("x")]}
    )
    with pytest.raises(Rejected):
        gen(client)


def test_embed_ok_and_batches_and_empty():
    client, t = make_client()
    assert client.embed([]) == []
    assert len(client.embed(["a"] * 250)) == 250
    assert t.count(EMBED) == 3


@pytest.mark.parametrize(
    "outcome",
    [
        ModelFailure("rate"),
        ModelFailure("quota"),
        ModelFailure("server"),
        ModelFailure("timeout"),
        [],
        [[]],
    ],
)
def test_ac3_embedding_failure_raises_busy(outcome):
    client, _ = make_client({EMBED: [outcome]})
    with pytest.raises(Busy) as e:
        client.embed(["a"])
    assert e.value.retry_after >= 1


def test_embedding_has_no_second_model_and_skips_while_flagged():
    client, t = make_client({EMBED: [ModelFailure("rate")]})
    with pytest.raises(Busy):
        client.embed(["a"])
    with pytest.raises(Busy):
        client.embed(["a"])
    assert t.count(EMBED) == 1 and t.count(FALLBACK) == 0


def test_embedding_rejection_not_busy():
    client, _ = make_client({EMBED: [Rejected("http 400")]})
    with pytest.raises(Rejected):
        client.embed(["a"])


def test_ac5_no_key_or_question_in_logs_or_exceptions(caplog):
    key = "SENTINEL-KEY-123"
    question = "SENTINEL-QUESTION-xyz"
    caplog.set_level(logging.DEBUG)
    client, _ = make_client(
        {PRIMARY: [ModelFailure("rate")], FALLBACK: [ModelFailure("quota")]}
    )
    with pytest.raises(Busy) as e:
        client.generate(question, Out)
    bad, _ = make_client({EMBED: [ModelFailure("server")]})
    with pytest.raises(Busy) as e2:
        bad.embed([question])
    for blob in (caplog.text, str(e.value), repr(e.value), str(e2.value)):
        assert key not in blob and question not in blob

    caplog.clear()
    env = {
        "GEMINI_API_KEY": key,
        "PRIMARY_MODEL_ID": "p",
        "FALLBACK_MODEL_ID": "f",
        "EMBEDDING_MODEL_ID": "e",
    }
    models.from_env(env)
    assert key not in caplog.text
    with pytest.raises(ConfigError) as ce:
        models.from_env({**env, "MODEL_BACKEND": "vertex"})
    assert key not in str(ce.value)


def test_from_env_missing_names_only():
    with pytest.raises(ConfigError) as e:
        models.from_env({"GEMINI_API_KEY": "SENTINEL-KEY-123"})
    assert "SENTINEL" not in str(e.value) and "PRIMARY_MODEL_ID" in str(e.value)


def test_from_env_builds_client_with_ids():
    c = models.from_env(
        {
            "GEMINI_API_KEY": "k",
            "PRIMARY_MODEL_ID": "p",
            "FALLBACK_MODEL_ID": "f",
            "EMBEDDING_MODEL_ID": "e",
        }
    )
    assert (c.primary_model, c.fallback_model, c.embedding_model) == ("p", "f", "e")


# --- GenaiTransport against a fake google-genai client ---------------------------


class FakeGenai:
    def __init__(self, result=None, exc=None):
        self.result, self.exc = result, exc
        self.models = SimpleNamespace(
            generate_content=self._call, embed_content=self._call
        )

    def _call(self, **kw):
        self.last = kw
        if self.exc:
            raise self.exc
        return self.result


def api_error(code, status, message="x"):
    return errors.APIError(
        code, {"error": {"code": code, "status": status, "message": message}}
    )


def api_body(code, status, message="x"):
    return {"error": {"code": code, "status": status, "message": message}}


def kind_of(exc):
    t = models.GenaiTransport(FakeGenai(exc=exc))
    with pytest.raises((ModelFailure, Rejected)) as e:
        t.generate("m", "q", Out, 20)
    return getattr(e.value, "kind", "rejected")


@pytest.mark.parametrize(
    "exc,expected",
    [
        (api_error(429, "RESOURCE_EXHAUSTED", "rate limit per minute"), "rate"),
        (api_error(429, "RESOURCE_EXHAUSTED", "GenerateRequestsPerDay quota"), "quota"),
        (api_error(500, "INTERNAL"), "server"),
        (api_error(503, "UNAVAILABLE"), "server"),
        (api_error(400, "INVALID_ARGUMENT"), "rejected"),
        (api_error(403, "PERMISSION_DENIED"), "rejected"),
        # the SDK's own classes, as it raises them (ClientError 4xx, ServerError 5xx)
        (errors.ClientError(429, api_body(429, "RESOURCE_EXHAUSTED")), "rate"),
        (errors.ServerError(503, api_body(503, "UNAVAILABLE")), "server"),
        (errors.ClientError(400, api_body(400, "INVALID_ARGUMENT")), "rejected"),
        # real httpx2 classes: genai raises these, never httpx (a dev-only package)
        (httpx2.TimeoutException("t"), "timeout"),
        (httpx2.ConnectError("c"), "server"),
        (httpx2.ReadError("r"), "server"),
        (httpx2.WriteError("w"), "server"),
        (httpx2.RemoteProtocolError("p"), "server"),
        (TimeoutError("t"), "timeout"),
    ],
)
def test_transport_error_classes(exc, expected):
    assert kind_of(exc) == expected


def test_embed_translates_real_httpx2_error():
    t = models.GenaiTransport(FakeGenai(exc=httpx2.ConnectError("c")))
    with pytest.raises(ModelFailure) as e:
        t.embed("m", ["x"], 30)
    assert e.value.kind == "server"


def test_transport_does_not_carry_error_text():
    with pytest.raises(ModelFailure) as e:
        models.GenaiTransport(
            FakeGenai(exc=api_error(500, "INTERNAL", "echo SENTINEL-QUESTION-xyz"))
        ).generate("m", "SENTINEL-QUESTION-xyz", Out, 20)
    assert "SENTINEL" not in repr(e.value) and e.value.__cause__ is None


def resp(text="{}", finish="STOP", block=None):
    return SimpleNamespace(
        text=text,
        prompt_feedback=SimpleNamespace(block_reason=block) if block else None,
        candidates=[SimpleNamespace(finish_reason=SimpleNamespace(name=finish))],
    )


@pytest.mark.parametrize(
    "r",
    [resp(finish="SAFETY"), resp(finish="PROHIBITED_CONTENT"), resp(block="SAFETY")],
)
def test_transport_safety_block_is_rejected(r):
    with pytest.raises(Rejected) as e:
        models.GenaiTransport(FakeGenai(r)).generate("m", "q", Out, 20)
    assert e.value.reason == "safety"


def test_http_400_is_bad_request_not_safety():
    assert models.Rejected("http 400").reason == "bad_request"


def test_transport_returns_text_and_empty_is_malformed_through_client():
    t = models.GenaiTransport(FakeGenai(resp(text=None)))
    assert t.generate("m", "q", Out, 20) == ""
    client = models.ModelClient(t, "p", "f", "e", now=FakeClock())
    with pytest.raises(Busy):
        client.generate("q", Out)


def test_transport_embed_values():
    r = SimpleNamespace(embeddings=[SimpleNamespace(values=[1.0, 2.0])])
    assert models.GenaiTransport(FakeGenai(r)).embed("m", ["a"], 30) == [[1.0, 2.0]]


def test_from_env_backend_values():
    env = {
        "GEMINI_API_KEY": "k",
        "PRIMARY_MODEL_ID": "p",
        "FALLBACK_MODEL_ID": "f",
        "EMBEDDING_MODEL_ID": "e",
    }
    models.from_env({**env, "MODEL_BACKEND": "gemini_api"})
    models.from_env(env)  # default is gemini_api
    for bad in ("gemini", "vertex", "", "other"):
        with pytest.raises(ConfigError):
            models.from_env({**env, "MODEL_BACKEND": bad})


@pytest.mark.parametrize(
    "message,details,expected",
    [
        ("quota exceeded per\nday", None, "quota"),
        ("quota   exceeded  per \t day", None, "quota"),
        (
            "Resource exhausted",
            [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel"}],
            "quota",
        ),
        ("Resource exhausted", {"quota_id": "requests_per_day"}, "quota"),
        (
            "Resource exhausted",
            [{"quotaId": "GenerateRequestsPerMinutePerProjectPerModel"}],
            "rate",
        ),
        ("Resource exhausted", None, "rate"),
    ],
)
def test_quota_detection(message, details, expected):
    exc = api_error(429, "RESOURCE_EXHAUSTED", message)
    exc.details = details
    assert kind_of(exc) == expected


def test_late_rate_limit_does_not_shorten_quota_skip():
    clock = FakeClock()
    client, _ = make_client({}, clock)
    client._mark("primary", "quota")
    quota_until = client._skip_until["primary"]
    client._mark("primary", "rate")
    assert client._skip_until["primary"] == quota_until
    client._mark("fallback", "rate")
    client._mark("fallback", "server")  # 5 s < 60 s remaining
    assert client._skip_until["fallback"] - clock() == timedelta(seconds=60)


def test_concurrent_failures_do_not_lose_counts():
    client, _ = make_client({PRIMARY: [ModelFailure("server")]})
    barrier = threading.Barrier(64)

    def work():
        barrier.wait()
        client._mark("primary", "server")

    threads = [threading.Thread(target=work) for _ in range(64)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert client._failures["primary"] == 64


def test_embed_passes_dims_and_task_and_normalises():
    client, tr = make_client({EMBED: [[[3.0, 4.0]]]})
    assert client.embed(["a"]) == [[0.6, 0.8]]
    client.embed(["q"], task="query", dims=128)
    assert tr.embed_args == [(768, "document"), (128, "query")]


@pytest.mark.parametrize("bad", [[0.0, 0.0], [float("nan"), 1.0], [float("inf"), 1.0]])
def test_embed_rejects_unnormalisable_vectors(bad):
    client, _ = make_client({EMBED: [[bad]]})
    with pytest.raises(models.Busy):
        client.embed(["a"])


def test_genai_transport_sends_dims_and_task_type():
    r = SimpleNamespace(embeddings=[SimpleNamespace(values=[1.0])])
    fake = FakeGenai(r)
    models.GenaiTransport(fake).embed("m", ["a"], 30, 768, "query")
    cfg = fake.last["config"]
    assert cfg.output_dimensionality == 768 and cfg.task_type == "RETRIEVAL_QUERY"


def test_gemini_rejected_carries_status_and_model_not_input_key_or_body(caplog):
    leak = "SENTINEL-PROMPT SENTINEL-GEMINI-KEY"
    t = models.GenaiTransport(FakeGenai(exc=api_error(400, "INVALID_ARGUMENT", leak)))
    with caplog.at_level(logging.INFO), pytest.raises(Rejected) as e:
        t.generate("gem-m", "SENTINEL-PROMPT", Out, 20)
    assert (e.value.status, e.value.model) == (400, "gem-m")
    for blob in (caplog.text, str(e.value), repr(e.value)):
        assert "SENTINEL" not in blob
