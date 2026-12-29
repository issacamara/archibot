"""OpenRouter transport (ADR-008): request shape, error mapping, no leakage."""

import logging
import urllib.error

import pytest
from pydantic import BaseModel

from archibot import models
from archibot.models import (
    ConfigError,
    ModelClient,
    ModelFailure,
    OpenRouterTransport,
    Rejected,
)

KEY = "SENTINEL-OR-KEY"
PROMPT = "SENTINEL-PROMPT about stewardship"


class Out(BaseModel):
    text: str


class FakePost:
    def __init__(self, *results):
        self.results = list(results)
        self.calls = []

    def __call__(self, url, key, body, timeout):
        self.calls.append((url, key, body, timeout))
        r = self.results.pop(0)
        if isinstance(r, Exception):
            raise r
        return r if len(r) == 3 else (*r, None)  # most replies carry no Retry-After


def chat(text):
    return 200, {"choices": [{"message": {"content": text}}]}


def transport(*results):
    post = FakePost(*results)
    return OpenRouterTransport(KEY, post), post


def test_generate_request_and_reply():
    t, post = transport(chat('{"text": "hi"}'))
    assert t.generate("m", PROMPT, Out, 20) == '{"text": "hi"}'
    url, key, body, timeout = post.calls[0]
    assert url == "https://openrouter.ai/api/v1/chat/completions"
    assert key == KEY and timeout == 20
    assert body["model"] == "m"
    assert body["response_format"] == {"type": "json_object"}
    content = body["messages"][0]["content"]
    assert PROMPT in content and '"text"' in content  # schema is in the prompt


def test_generate_strips_code_fence():
    t, _ = transport(chat('```json\n{"text": "hi"}\n```'))
    assert t.generate("m", "q", Out, 20) == '{"text": "hi"}'


@pytest.mark.parametrize(
    "reply", [(200, {}), (200, {"choices": []}), (200, {"choices": [None]})]
)
def test_generate_malformed_shapes(reply):
    t, _ = transport(reply)
    with pytest.raises(ModelFailure) as e:
        t.generate("m", "q", Out, 20)
    assert e.value.kind == "malformed"


def test_embed_request_sorts_by_index_and_ignores_task():
    t, post = transport(
        (
            200,
            {
                "data": [
                    {"index": 1, "embedding": [3, 4]},
                    {"index": 0, "embedding": [1, 2]},
                ]
            },
        )
    )
    assert t.embed("e", ["a", "b"], 30, 768, "query") == [[1.0, 2.0], [3.0, 4.0]]
    url, _, body, _ = post.calls[0]
    assert url == "https://openrouter.ai/api/v1/embeddings"
    assert body == {
        "model": "e",
        "input": ["a", "b"],
        "encoding_format": "float",
        "dimensions": 768,
    }


def test_embed_without_dims_omits_parameter():
    t, post = transport((200, {"data": [{"index": 0, "embedding": [1]}]}))
    t.embed("e", ["a"], 30)
    assert "dimensions" not in post.calls[0][2]


@pytest.mark.parametrize("reply", [(200, {}), (200, {"data": [{"index": 0}]})])
def test_embed_malformed_shapes(reply):
    t, _ = transport(reply)
    with pytest.raises(ModelFailure) as e:
        t.embed("e", ["a"], 30)
    assert e.value.kind == "malformed"


@pytest.mark.parametrize(
    ("header", "seconds"),
    [("42", 42), (" 7 ", 7), (None, None), ("", None), ("-5", None), ("soon", None)],
)
def test_rate_limit_carries_retry_after_seconds(header, seconds):
    t, _ = transport((429, err("rate limited"), header))
    with pytest.raises(ModelFailure) as e:
        t.generate("m", "q", Out, 20)
    assert (e.value.kind, e.value.retry_after) == ("rate", seconds)


@pytest.mark.parametrize(
    ("error", "source"),
    [
        ({"message": PROMPT, "metadata": {"provider_name": "P"}}, "provider"),
        ({"message": PROMPT, "metadata": None}, "openrouter"),
    ],
)
def test_rate_limit_logs_its_source_but_never_the_message(caplog, error, source):
    t, _ = transport((429, {"error": error}, "9"))
    with caplog.at_level(logging.WARNING), pytest.raises(ModelFailure):
        t.generate("m", PROMPT, Out, 20)
    assert f"rate_limited model=m source={source} retry_after=9" in caplog.text
    assert "SENTINEL" not in caplog.text


def err(msg=""):
    return {"error": {"message": msg}}


@pytest.mark.parametrize(
    ("reply", "status"),
    [
        ((503, None), 503),
        ((504, None), 504),
        ((200, {"error": {"code": 502, "message": "SENTINEL"}}), 502),
        ((200, {"error": {"message": "odd"}}), 200),
        (TimeoutError(), None),
        (urllib.error.URLError("down"), None),
    ],
)
def test_failures_carry_the_http_status(reply, status):
    t, _ = transport(reply)
    with pytest.raises(ModelFailure) as e:
        t.generate("m", "q", Out, 20)
    assert e.value.status == status


@pytest.mark.parametrize(
    ("reply", "kind"),
    [
        ((429, err("rate limited")), "rate"),
        ((429, err("free-models-per-day limit exceeded")), "quota"),
        ((500, None), "server"),
        ((502, err()), "server"),
        ((503, err()), "server"),
        ((504, None), "timeout"),
        ((408, None), "timeout"),
        ((200, {"error": {"code": 502, "message": "Provider error"}}), "server"),
        ((200, {"error": {"message": "odd"}}), "server"),
        (TimeoutError(), "timeout"),
        (urllib.error.URLError("down"), "server"),
        (ConnectionResetError(), "server"),
    ],
)
def test_retryable_failures_map_to_kinds(reply, kind):
    t, _ = transport(reply)
    with pytest.raises(ModelFailure) as e:
        t.generate("m", "q", Out, 20)
    assert e.value.kind == kind
    t, _ = transport(reply)
    with pytest.raises(ModelFailure) as e:
        t.embed("e", ["a"], 30)
    assert e.value.kind == kind


@pytest.mark.parametrize("code", [400, 401, 402, 403, 404, 410, 422])
def test_client_errors_are_rejected_not_retried(code):
    t, _ = transport((code, err("detail")))
    with pytest.raises(Rejected) as e:
        t.generate("m", "q", Out, 20)
    assert str(code) in str(e.value)


def test_withdrawn_model_is_logged_without_input_or_key(caplog):
    t, _ = transport((410, err(f"gone {PROMPT} {KEY}")))
    with caplog.at_level(logging.INFO), pytest.raises(Rejected) as e:
        t.embed("nvidia/old:free", [PROMPT], 30)
    assert "model_withdrawn" in caplog.text and "nvidia/old:free" in caplog.text
    for blob in (caplog.text, str(e.value), repr(e.value)):
        assert KEY not in blob and PROMPT not in blob


def test_model_client_falls_back_on_malformed_primary():
    t, post = transport(chat("not json"), chat('{"text": "ok"}'))
    c = ModelClient(t, "primary", "fallback", "emb")
    got = c.generate(PROMPT, Out)
    assert got.model == "fallback" and got.data.text == "ok"
    assert [call[2]["model"] for call in post.calls] == ["primary", "fallback"]


def test_model_client_embed_normalises_and_busy_on_429(caplog):
    t, _ = transport((200, {"data": [{"index": 0, "embedding": [3, 4]}]}))
    c = ModelClient(t, "p", "f", "e")
    assert c.embed(["a"]) == [[0.6, 0.8]]
    t, _ = transport((429, err()))
    with caplog.at_level(logging.INFO), pytest.raises(models.Busy):
        ModelClient(t, "p", "f", "e").embed([PROMPT])
    assert KEY not in caplog.text and PROMPT not in caplog.text


ENV = {
    "MODEL_BACKEND": "openrouter",
    "OPENROUTER_API_KEY": KEY,
    "PRIMARY_MODEL_ID": "p",
    "FALLBACK_MODEL_ID": "f",
    "EMBEDDING_MODEL_ID": "e",
}


def test_from_env_openrouter_builds_client():
    c = models.from_env(ENV)
    assert isinstance(c.transport, OpenRouterTransport)
    assert (c.primary_model, c.fallback_model, c.embedding_model) == ("p", "f", "e")


def test_from_env_openrouter_needs_its_own_key_names_only():
    env = {k: v for k, v in ENV.items() if k != "OPENROUTER_API_KEY"}
    env["GEMINI_API_KEY"] = "other-key"  # the Gemini key does not satisfy openrouter
    with pytest.raises(ConfigError) as e:
        models.from_env(env)
    assert "OPENROUTER_API_KEY" in str(e.value) and "other-key" not in str(e.value)


@pytest.mark.parametrize("code", [402, 422])
def test_rejected_carries_status_and_model_not_input_key_or_body(code):
    t, _ = transport((code, err(f"body {PROMPT} {KEY}")))
    with pytest.raises(Rejected) as e:
        t.embed("baai/bge-m3", [PROMPT], 30)
    assert (e.value.status, e.value.model) == (code, "baai/bge-m3")
    assert KEY not in repr(e.value) and PROMPT not in repr(e.value)
