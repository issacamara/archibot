"""Chromium journeys for single-run review and reporting (BR-018, BR-020, BR-021;
UX-022, UX-025, UX-027). A finished run is seeded through the real engine with a
scripted provider, so no model is called and the screens read real API data."""

import pytest
from playwright.sync_api import expect

from tests.e2e.conftest import OWNER
from tests.e2e.test_evaluations import no_overflow
from tests.e2e.test_journeys import scan
from tests.runs.engine_env import ANSWER_OK, Env
from tests.runs.test_judging import verdict


@pytest.fixture
def seeded(live):
    """A completed two-question run: Q01 passes; Q02's exact score is 79.9999999."""
    env = Env(ids=("Q01", "Q02"), docs=live.docs, answer=[ANSWER_OK])
    study = verdict("study")
    near = verdict(
        "study",
        dimensions={
            n: {"score": 79.9999999}
            for n in (
                "correctness",
                "groundedness",
                "citation_accuracy",
                "completeness",
            )
        },
    )
    env.transport.judge = [study, near]
    env.start_dispatch()
    env.drain()
    assert env.view()["state"] == "completed"
    return env


def test_report_review_and_autosave(ui, seeded):
    ui.get_by_role("link", name="Evaluations").click()
    expect(ui.get_by_text("Completed").first).to_be_visible()
    ui.get_by_role("link", name="Open").first.click()
    report = ui.get_by_role("region", name="Report")
    expect(report).to_contain_text("Pass rate")
    expect(report).to_contain_text("50.0% (1 of 2)")
    expect(report).to_contain_text("Coverage")
    expect(report).to_contain_text("100.0% (2 of 2 decided)")
    expect(report.get_by_role("list", name="By category")).to_be_visible()
    expect(report.get_by_role("list", name="By answer model")).to_be_visible()
    expect(report).to_contain_text(
        "Not available"
    )  # no owner verdict yet: no agreement
    expect(ui.get_by_role("note")).to_contain_text(
        "Q02 shows a score that rounds to 80.0"
    )
    scan(ui, "report")

    # A near-miss shows 80.0 beside Fail and the reason, in the row and in the review.
    rows = ui.get_by_role("list", name="Questions in this run")
    expect(rows).to_contain_text("Score 80.0 (exact 79.9999999)")
    expect(rows).to_contain_text("Failed: the score is below 80 before rounding.")
    ui.get_by_role("link", name="Review Q02").click()
    expect(ui.get_by_role("heading", name="Review Q02")).to_be_visible()
    assessment = ui.get_by_role("region", name="Automated assessment")
    expect(assessment).to_contain_text("Score: 80.0 (exact 79.9999999) out of 100")
    expect(assessment).to_contain_text("Overall score below 80")
    scan(ui, "review near-miss")

    # Q01: evidence, then verdict and note autosave and survive a reload.
    ui.get_by_role("link", name="Previous question Q01").click()
    expect(ui.get_by_role("heading", name="Review Q01")).to_be_visible()
    expect(ui.get_by_text("Alpha is right.")).to_be_visible()
    expect(ui.get_by_role("list", name="Citations in the answer")).to_be_visible()
    expect(
        ui.get_by_role("list", name="Retrieved passages in rank order")
    ).to_be_visible()
    scan(ui, "review")
    ui.get_by_label("Fail").check()
    expect(ui.get_by_text("Saved.", exact=True)).to_be_visible()
    ui.get_by_label("Your note").fill("Needs a second look")
    ui.get_by_label("Your note").blur()
    expect(ui.get_by_text("Saved.", exact=True)).to_be_visible()
    ui.reload()
    expect(ui.get_by_label("Fail")).to_be_checked()
    expect(ui.get_by_label("Your note")).to_have_value("Needs a second look")
    expect(ui.get_by_text("Fail from your verdict")).to_be_visible()
    expect(
        ui.get_by_text("Automated outcome: Pass").first
    ).to_be_visible()  # kept beside the override
    # Clearing the override returns to the automated outcome.
    ui.get_by_label("No verdict").check()
    expect(ui.get_by_text("Pass from automated outcome")).to_be_visible()
    # The report now has agreement data after a matching verdict.
    ui.get_by_label("Pass", exact=True).check()
    expect(ui.get_by_text("Pass from your verdict")).to_be_visible()
    ui.get_by_role("link", name="Back to the run").click()
    expect(ui.get_by_text("Judge and your verdicts agree on")).to_contain_text(
        "100.0% (1 of 1)"
    )


def test_conflict_keeps_edits_and_recovers(ui, live, seeded):
    ui.goto(f"{live.url}/evaluations/{seeded.rid}")
    ui.get_by_role("link", name="Review Q01").click()
    expect(ui.get_by_role("heading", name="Review Q01")).to_be_visible()
    # Another device saves a note first, so the page's ETag is stale.
    seeded.svc.review_item(OWNER, seeded.rid, "Q01", 0, {"note": "from elsewhere"})
    ui.get_by_label("Fail").check()
    expect(ui.get_by_text("The data changed elsewhere.")).to_be_visible()
    expect(ui.get_by_label("Fail")).to_be_checked()  # the edit is kept
    scan(ui, "conflict")
    ui.get_by_role("button", name="Keep my edits and continue").click()
    expect(ui.get_by_text("Saved.", exact=True)).to_be_visible()
    expect(ui.get_by_label("Your note")).to_have_value("from elsewhere")
    ui.reload()
    expect(ui.get_by_label("Fail")).to_be_checked()
    expect(ui.get_by_label("Your note")).to_have_value("from elsewhere")


def test_missing_question_is_a_clear_404(ui, live, seeded):
    ui.goto(f"{live.url}/evaluations/{seeded.rid}/items/Q99")
    expect(ui.get_by_role("alert")).to_contain_text("no longer exists")
    ui.goto(f"{live.url}/evaluations/nope/items/Q01")
    expect(ui.get_by_role("alert")).to_contain_text("no longer exists")


def test_keyboard_only_review_at_375px(ui, live, seeded):
    ui.set_viewport_size({"width": 375, "height": 800})
    ui.goto(f"{live.url}/evaluations/{seeded.rid}")
    expect(ui.get_by_role("heading", name="Report")).to_be_visible()
    no_overflow(ui)
    scan(ui, "report 375")
    ui.get_by_role("link", name="Review Q01").focus()
    ui.keyboard.press("Enter")
    expect(ui.get_by_role("heading", name="Review Q01")).to_be_visible()
    no_overflow(ui)
    scan(ui, "review 375")
    ui.get_by_label("Pass", exact=True).focus()
    ui.keyboard.press("ArrowDown")  # Fail
    expect(ui.get_by_text("Saved.", exact=True)).to_be_visible()
    expect(ui.get_by_label("Fail")).to_be_checked()
    ui.keyboard.press("Tab")
    expect(ui.get_by_label("Your note")).to_be_focused()
    ui.keyboard.type("keyboard note")
    ui.keyboard.press("Tab")  # leaving the note saves it
    expect(ui.get_by_text("Saved.", exact=True)).to_be_visible()
    ui.get_by_role("link", name="Next question Q02").focus()
    ui.keyboard.press("Enter")
    expect(ui.get_by_role("heading", name="Review Q02")).to_be_visible()
    no_overflow(ui)
    ui.get_by_role("link", name="Previous question Q01").focus()
    ui.keyboard.press("Enter")
    expect(ui.get_by_label("Your note")).to_have_value("keyboard note")
    no_overflow(ui)
