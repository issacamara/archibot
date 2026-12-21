"""Chromium journeys for evaluation setup, progress and history (BR-017, BR-019, BR-020,
BR-022; UX-021, UX-023, UX-024, UX-027). Runs stay queued: the queue is a fake and no
worker runs, so no model is called."""

import pytest
from playwright.sync_api import expect

from tests.e2e.test_journeys import scan
from tests.test_model_catalog import listing


@pytest.fixture
def catalog_listing():
    return listing()


def no_overflow(page):
    assert page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    ), "horizontal scrolling"


def new_run(ui, category="Adversarial"):
    ui.get_by_role("link", name="Evaluations").click()
    expect(ui.get_by_role("heading", name="Evaluations", level=1)).to_be_visible()
    ui.get_by_role("link", name="New run").first.click()
    expect(ui.get_by_role("heading", name="New evaluation run")).to_be_visible()
    expect(ui.get_by_label("Answer model")).to_be_visible()
    ui.get_by_label("Select all 70 questions").uncheck()
    ui.get_by_label(f"Select all in {category}", exact=False).check()


def start(ui):
    ui.get_by_role("button", name="Run 10 questions").click()
    expect(ui.get_by_role("heading", name="Status: Queued")).to_be_visible()


def test_select_start_and_progress(ui, live):
    ui.get_by_role("link", name="Evaluations").click()
    expect(ui.get_by_text("No evaluation runs yet")).to_be_visible()
    scan(ui, "history empty")
    new_run(ui)
    expect(ui.get_by_text("10 of 70 questions selected")).to_be_visible()
    expect(ui.get_by_label("Judge model")).not_to_have_value(
        ui.get_by_label("Answer model").input_value()
    )
    scan(ui, "setup")
    start(ui)
    expect(ui.get_by_text("0 of 10 questions complete, 10 pending")).to_be_visible()
    assert len(live.queue.stage_names()) == 1  # the first stage was dispatched
    scan(ui, "progress queued")
    # Reload (reconnect): the same run and progress are shown from the server.
    ui.reload()
    expect(ui.get_by_role("heading", name="Status: Queued")).to_be_visible()
    ui.get_by_role("link", name="All runs").click()
    expect(ui.get_by_text("Watch progress")).to_be_visible()
    scan(ui, "history with active run")


def test_second_active_run_is_refused(ui, live):
    new_run(ui)
    start(ui)
    ui.get_by_role("link", name="Evaluations").click()
    ui.get_by_role("link", name="New run").first.click()
    ui.get_by_label("Select all 70 questions").check()
    ui.get_by_role("button", name="Run 70 questions").click()
    expect(ui.get_by_role("alert")).to_contain_text("not in a state that allows this")
    expect(ui.get_by_text("70 of 70 questions selected")).to_be_visible()
    scan(ui, "start conflict")


def test_pause_resume_cancel_delete(ui, live):
    new_run(ui)
    start(ui)
    ui.get_by_role("button", name="Pause").click()
    expect(ui.get_by_role("heading", name="Status: Paused")).to_be_visible()
    scan(ui, "paused")
    ui.get_by_role("button", name="Resume").click()
    expect(ui.get_by_role("button", name="Pause")).to_be_visible()
    # Cancel needs confirmation; Keep running changes nothing and returns focus.
    ui.get_by_role("button", name="Cancel run").click()
    dialog = ui.get_by_role("dialog", name="Cancel this run?")
    expect(dialog.get_by_role("button", name="Keep running")).to_be_focused()
    scan(ui, "cancel dialog")
    dialog.get_by_role("button", name="Keep running").click()
    expect(ui.get_by_role("button", name="Cancel run")).to_be_focused()
    ui.get_by_role("button", name="Cancel run").click()
    ui.get_by_role("dialog").get_by_role("button", name="Cancel run").click()
    expect(ui.get_by_role("heading", name="Status: Cancelled")).to_be_visible()
    expect(ui.get_by_text("Not processed (run cancelled)").first).to_be_visible()
    scan(ui, "cancelled")
    # Deleting: Cancel retains the run, confirming removes it.
    ui.get_by_role("link", name="All runs").click()
    delete = ui.get_by_role("button", name="Delete", exact=False)
    delete.click()
    ui.get_by_role("dialog").get_by_role("button", name="Cancel").click()
    expect(delete).to_be_focused()
    expect(ui.get_by_role("list", name="Evaluation runs")).to_be_visible()
    delete.click()
    scan(ui, "delete dialog")
    ui.get_by_role("button", name="Delete run", exact=True).click()
    expect(ui.get_by_text("No evaluation runs yet")).to_be_visible()
    # The deleted run is gone: its address is a clear 404 message.
    ui.go_back()
    expect(ui.get_by_role("alert")).to_contain_text("no longer exists")


def test_keyboard_only_at_375px(ui, live):
    ui.set_viewport_size({"width": 375, "height": 800})
    ui.get_by_role("link", name="Evaluations").focus()
    ui.keyboard.press("Enter")
    ui.get_by_role("link", name="New run").first.focus()
    ui.keyboard.press("Enter")
    expect(ui.get_by_label("Answer model")).to_be_visible()
    no_overflow(ui)
    scan(ui, "setup 375")
    ui.get_by_label("Select all 70 questions").focus()
    ui.keyboard.press("Space")  # unchecks the preselected bank selection
    ui.get_by_label("Select all in Adversarial", exact=False).focus()
    ui.keyboard.press("Space")
    ui.get_by_text("Show Adversarial").focus()
    ui.keyboard.press("Enter")  # opens the category
    expect(ui.get_by_role("group", name="Adversarial")).to_be_visible()
    expect(ui.get_by_text("10 of 70 questions selected")).to_be_visible()
    no_overflow(ui)
    ui.get_by_role("button", name="Run 10 questions").focus()
    ui.keyboard.press("Enter")
    expect(ui.get_by_role("heading", name="Status: Queued")).to_be_visible()
    no_overflow(ui)
    scan(ui, "progress 375")
    ui.get_by_role("button", name="Pause").focus()
    ui.keyboard.press("Enter")
    expect(ui.get_by_role("heading", name="Status: Paused")).to_be_visible()
    ui.get_by_role("button", name="Cancel run").focus()
    ui.keyboard.press("Enter")
    dialog = ui.get_by_role("dialog")
    expect(dialog.get_by_role("button", name="Keep running")).to_be_focused()
    ui.keyboard.press("Escape")
    expect(ui.get_by_role("button", name="Cancel run")).to_be_focused()
    no_overflow(ui)
