"""Chromium journey over the whole evaluation workflow (issue #102; BR-017..BR-022,
UX-021..UX-027). The owner starts all 70 questions from the UI; the real engine does the
work through the same stores and queue as the API (no live model, no GCP). The run is
paused and resumed from the UI, stops at the shared 150-call evaluation allowance and
shows the UTC reset, then finishes after the clock passes midnight and shows the report
and a near-miss review. Every state is scanned with axe."""

import pytest
from playwright.sync_api import expect

from archivist import judging
from archivist.engine import Engine
from archivist.models import ModelClient
from archivist.preferences import DEFAULT_ANSWER_MODEL
from archivist.runs import RunService
from archivist.stages import Stages
from tests.e2e.conftest import OWNER
from tests.e2e.test_evaluations import no_overflow
from tests.e2e.test_journeys import scan
from tests.fakes import FakeStore
from tests.runs.engine_env import BANK, FB, JUDGE, Router
from tests.runs.test_judging import V1, make_index, snapshot, verdict
from tests.test_model_catalog import listing


@pytest.fixture
def catalog_listing():
    return listing()


class Worker:
    """The queue's side: the real engine over the app's own stores and clock."""

    def __init__(self, live):
        self.live, self.delivered = live, set()
        self.transport = Router()
        live.usage.now = live.clock  # Ask and the worker share the fake UTC clock
        svc = RunService(live.docs, BANK, lambda: V1, live.clock)
        client = ModelClient(
            self.transport, "p", "f", "e", now=live.clock, rand=lambda: 1.0
        )
        snap = snapshot(DEFAULT_ANSWER_MODEL, JUDGE, FB)
        objects = FakeStore(make_index(V1, ["alpha passage", "beta passage"]))
        stages = Stages(client, lambda: snap, judging.pinned_retriever_loader(objects))
        self.engine = Engine(svc, live.queue, OWNER, stages, live.usage, now=live.clock)

    def due(self):
        q, now = self.live.queue, self.live.clock()
        return [
            n
            for n in q.stage_names()
            if n not in self.delivered
            and (q.tasks[n]["at"] is None or q.tasks[n]["at"] <= now)
        ]

    def pump(self, limit=1000):
        done = 0
        for _ in range(limit):
            names = self.due()
            if not names:
                break
            p = self.live.queue.tasks[names[0]]["payload"]
            out = self.engine.handle_stage(
                p["run_id"], p["item_id"], p["stage"], p["revision"]
            )
            if out != "ack":
                break
            self.delivered.add(names[0])
            done += 1
        return done


def test_all_70_questions_from_the_ui_through_quota_wait_to_the_report(ui, live):
    worker = Worker(live)
    dims = {
        n: {"score": 79.9999999}
        for n in ("correctness", "groundedness", "citation_accuracy", "completeness")
    }
    # judge calls arrive in question order: Q01 passes, Q02 is the near miss, then pass
    worker.transport.judge = [None, verdict("study", dimensions=dims), None]
    for _ in range(100):  # earlier evaluation use today: the run will hit 150
        live.usage.reserve("evaluation")

    ui.get_by_role("link", name="Evaluations").click()
    ui.get_by_role("link", name="New run").first.click()
    expect(ui.get_by_text("70 of 70 questions selected")).to_be_visible()
    scan(ui, "setup all 70")
    ui.get_by_role("button", name="Run 70 questions").click()
    expect(ui.get_by_role("heading", name="Status: Queued")).to_be_visible()

    # progress is saved server-side: some questions finish, then the owner pauses
    worker.pump(limit=20)
    ui.reload()
    expect(ui.get_by_text("10 of 70 questions complete, 60 pending")).to_be_visible()
    ui.get_by_role("button", name="Pause").click()
    expect(ui.get_by_role("heading", name="Status: Paused")).to_be_visible()
    scan(ui, "paused")
    calls = len(worker.transport.calls)
    worker.pump()
    assert len(worker.transport.calls) == calls  # paused: nothing new, nothing lost
    ui.get_by_role("button", name="Resume").click()
    expect(ui.get_by_role("button", name="Pause")).to_be_visible()

    # the shared allowance (150 evaluation calls) stops the run; it waits for 00:00 UTC
    worker.pump()
    expect(
        ui.get_by_role("heading", name="Status: Waiting for quota reset")
    ).to_be_visible(timeout=15000)
    expect(
        ui.get_by_text("Waiting for the shared daily model allowance")
    ).to_be_visible()
    assert live.usage.used()["evaluation"] == 150  # never above the cap
    assert live.usage.used()["total"] == 150  # 50 calls stay reserved for Ask
    scan(ui, "waiting for quota reset")
    no_overflow(ui)
    assert len(worker.transport.calls) == 50  # 100 of the 150 were spent earlier

    live.clock.advance(15 * 3600)  # 2026-12-02 03:00 UTC
    worker.pump()
    expect(ui.get_by_role("heading", name="Status: Completed")).to_be_visible(
        timeout=15000
    )
    # 50 calls before the stop and 90 after: 140 provider calls, none repeated
    assert len(worker.transport.calls) == 140
    assert worker.transport.count("answer") == 70
    assert worker.transport.count("judge") == 70
    expect(ui.get_by_text("70 of 70 questions complete")).to_be_visible()
    report = ui.get_by_role("region", name="Report")
    expect(report).to_contain_text("69 of 70")  # Q02 is the near miss below 80
    expect(report.get_by_role("list", name="By category")).to_be_visible()
    scan(ui, "report 70")

    rows = ui.get_by_role("list", name="Questions in this run")
    expect(rows).to_contain_text("Score 80.0 (exact 79.9999999)")
    ui.get_by_role("link", name="Review Q02").click()
    expect(ui.get_by_role("heading", name="Review Q02")).to_be_visible()
    expect(ui.get_by_role("region", name="Automated assessment")).to_contain_text(
        "Score: 80.0 (exact 79.9999999) out of 100"
    )
    scan(ui, "review near miss")
    # the owner overrides; the automated outcome stays visible beside it
    ui.get_by_label("Pass", exact=True).check()
    expect(ui.get_by_text("Saved.", exact=True)).to_be_visible()
    expect(ui.get_by_text("Automated outcome: Fail").first).to_be_visible()
    ui.get_by_role("link", name="Back to the run").click()
    expect(ui.get_by_role("region", name="Report")).to_contain_text("70 of 70")
    scan(ui, "report after override")
