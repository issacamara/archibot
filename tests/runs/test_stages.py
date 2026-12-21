"""Answer stage evidence, recorded failures and concurrency (issue #96)."""

import threading

import pytest

from archivist.models import ModelFailure, Rejected
from archivist.preferences import DEFAULT_ANSWER_MODEL
from tests.runs.engine_env import ANSWER_OK, BANK, FB, Env
from tests.runs.test_judging import verdict

SCENARIO = next(q.id for q in BANK.items if q.mode == "scenario")


def started(**kw):
    env = Env(**kw)
    env.start_dispatch()
    return env


def test_a_fallback_answer_records_requested_actual_and_reason_and_counts_both():
    env = started(ids=("Q01",))
    env.transport.answer = [ModelFailure("server"), ANSWER_OK]
    env.deliver(env.queue.stage_names()[0])
    att = env.item()["attempts"][0]
    assert att["requested_model"] == DEFAULT_ANSWER_MODEL
    assert att["actual_model"] == FB and att["fallback_reasons"] == ["server"]
    assert next(iter(env.usage.days.values()))["evaluation"] == 2


def test_no_retrieved_passage_is_a_refusal_without_a_model_call():
    env = started(ids=("Q01",))
    env.transport.embed = lambda m, texts, t, dims=None, task="x": [[0.0, 1.0]]
    env.transport.judge = [
        verdict(
            "study",
            response_type="refusal",
            refusal_finding="justified",
            evidence_refs=[],
        )
    ]
    env.drain()
    att = env.item()["attempts"][0]
    assert att["response_type"] == "refusal" and att["retrieved"] == []
    assert att["text"] == "[no_passage]" and att["actual_model"] is None
    assert env.transport.count("answer") == 0
    assert env.view()["state"] == "completed"


def test_clarification_is_saved_as_its_own_response_type():
    env = started(ids=(SCENARIO,))
    env.transport.answer = [
        {
            "status": "clarify",
            "clarification_question": "Which system?",
            "chunk_ids": [],
        }
    ]
    env.deliver(env.queue.stage_names()[0])
    att = env.item(SCENARIO)["attempts"][0]
    assert (att["response_type"], att["text"]) == ("clarification", "Which system?")


def test_partial_answers_keep_the_supported_and_open_parts():
    env = started(ids=("Q01",))
    env.transport.answer = [
        {
            "status": "answered_partial",
            "answer": "Part.",
            "supported": "S",
            "open": "O",
            "chunk_ids": ["c1"],
        }
    ]
    env.deliver(env.queue.stage_names()[0])
    text = env.item()["attempts"][0]["text"]
    assert "Part." in text and "Supported by the book: S" in text and "O" in text


@pytest.mark.parametrize(
    ("setup", "kind"),
    [
        ("embed", "retrieval_failed"),
        ("rejected", "generation_rejected"),
        ("all_fail", "generation_failed"),
        ("no_model", "no_eligible_model"),
        ("no_index", "missing_index"),
    ],
)
def test_answer_failures_are_recorded_by_kind_and_the_run_moves_on(setup, kind):
    env = started(ids=("Q01", "Q02"))
    if setup == "embed":
        env.transport.embed = lambda *a, **k: (_ for _ in ()).throw(
            ModelFailure("server")
        )
    elif setup == "rejected":
        env.transport.answer = [Rejected("bad")]
    elif setup == "all_fail":
        env.transport.answer = [ModelFailure("server")]
    elif setup == "no_model":
        env.run_cfg = None
        env.stages._snapshot = lambda: type(env.snap)(
            refreshed_at=env.snap.refreshed_at, models=[]
        )
    else:
        env.objects.objects.clear()
    env.drain()
    first = env.kinds("Q01")
    assert first == [("answer", kind)]
    assert env.item("Q01")["parked"] is True
    assert env.view()["state"] == "completed_with_errors"
    assert len(env.kinds("Q02")) == 1  # the second item was still attempted


def test_two_workers_racing_on_one_task_make_one_call():
    env = started(ids=("Q01",))
    name = env.queue.stage_names()[0]
    gate = threading.Event()
    env.transport.hook = lambda kind, model: gate.wait(2)
    results = []
    first = threading.Thread(target=lambda: results.append(env.deliver(name)))
    first.start()
    while not env.transport.calls:
        pass
    results.append(env.deliver(name))  # the first still holds the lease
    gate.set()
    first.join()
    assert sorted(results) == ["ack", "retry"]
    assert env.transport.count("answer") == 1
    assert len(env.kinds()) == 1
