"""Chromium journeys through the built UI, real API, and isolated Firestore project."""

import json
import re

import pytest
from playwright.sync_api import expect

from archivist.models import ModelFailure, Rejected
from tests.fakes import FALLBACK, PRIMARY

CITATION = 'DAMA-DMBOK2, Ch, section "S0", page 1-2'
MARKUP = "<b data-e2e-markup>Markup stays text</b>"
PROHIBITED = re.compile(
    r"\b(sign[ -]?in|log[ -]?in|account|shar(?:e|ing)|export)\b", re.I
)


def scan(page, state):
    # Check hidden controls too. axe scans the visible state.
    for role in ("button", "link", "menuitem"):
        expect(
            page.get_by_role(role, name=PROHIBITED, include_hidden=True)
        ).to_have_count(0)
    # Measure the rendered state after finite entrance and focus transitions finish.
    page.evaluate("""() => Promise.allSettled(document.getAnimations()
        .filter(a => Number.isFinite(a.effect.getComputedTiming().endTime))
        .map(a => a.finished))""")
    failures = page.evaluate("""async () => (await window.axe.run()).violations
        .filter(v => ['serious', 'critical'].includes(v.impact))
        .map(v => [v.id, v.nodes.map(n => [n.target, n.failureSummary])])""")
    assert not failures, f"{state}: {failures}"


def ask(page, question="How does governance work?"):
    page.get_by_role("textbox").fill(question)
    page.get_by_role("button", name="Ask", exact=True).click()


def reply(answer="A grounded answer.", **fields):
    return json.dumps(
        {"status": "answered_full", "answer": answer, "chunk_ids": ["c00000"], **fields}
    )


@pytest.mark.parametrize("form", ["explanation", "example", "reference"])
def test_study_forms_and_unsaved_reload(ui, live, form):
    # A wrong request or server form mapping must fail this journey.
    def respond(model, prompt, schema, timeout):
        assert f"Form: {form}." in prompt
        return reply(f"A grounded {form}.")

    live.transport.generate = respond
    ui.get_by_label("Form").select_option(form)
    ask(ui)
    expect(ui.get_by_text(f"A grounded {form}.", exact=True)).to_be_visible()
    expect(ui.get_by_text(CITATION)).to_be_visible()
    scan(ui, f"study {form}")
    assert list(live.entries.stream()) == []
    assert ui.evaluate("[localStorage.length, sessionStorage.length]") == [0, 0]
    ui.reload()
    expect(ui.get_by_role("heading", name="Nothing asked yet")).to_be_visible()
    expect(ui.get_by_label("Your question")).to_have_value("")
    assert ui.evaluate("[localStorage.length, sessionStorage.length]") == [0, 0]
    assert list(live.entries.stream()) == []


def test_scenario_clarifies_once_then_partial(ui, live):
    live.transport.script[PRIMARY] = [
        json.dumps({"status": "clarify", "clarification_question": "Which team?"}),
        reply(
            status="answered_partial",
            supported="Use a steward.",
            open="Who leads?",
            no_rule=True,
            not_from_book="A fictional example.",
        ),
    ]
    ui.get_by_label("Scenario", exact=True).check()
    scan(ui, "scenario")
    ask(ui, "A team has duplicate records.")
    field = ui.get_by_label("Which team?")
    expect(field).to_be_focused()
    scan(ui, "clarification")
    ui.get_by_role("button", name="Continue").click()
    expect(ui.get_by_text("Enter a reply")).to_be_visible()
    scan(ui, "clarification validation")
    field.fill("The archive team.")
    with ui.expect_request(lambda r: r.url.endswith("/api/ask")) as sent:
        ui.get_by_role("button", name="Continue").click()
    assert sent.value.post_data_json["clarification"] == {
        "question": "Which team?",
        "reply": "The archive team.",
    }
    expect(ui.get_by_text("Use a steward.")).to_be_visible()
    expect(ui.get_by_text("Who leads?", exact=True)).to_be_visible()
    expect(
        ui.get_by_text("The book gives no sequence or rule for this.")
    ).to_be_visible()
    expect(ui.get_by_text("Not from the book", exact=True)).to_be_visible()
    expect(ui.get_by_text(CITATION)).to_be_visible()
    expect(field).to_have_count(0)
    scan(ui, "partial answer")


@pytest.mark.parametrize(
    ("status", "message"),
    [
        ("out_of_scope", "Out of scope."),
        ("no_passage", "No passage found."),
    ],
)
def test_unanswered(ui, live, status, message):
    live.transport.script[PRIMARY] = [json.dumps({"status": status})]
    ask(ui)
    expect(ui.get_by_text(message, exact=True)).to_be_visible()
    expect(ui.get_by_role("button", name="Save answer")).to_have_count(0)
    expect(ui.get_by_text("Citation", exact=True)).to_have_count(0)
    scan(ui, status)


@pytest.mark.parametrize(
    ("code", "message"),
    [
        (503, "The service is busy, try later."),
        (500, "Something went wrong."),
    ],
)
def test_retry(ui, live, code, message):
    if code == 503:
        live.transport.script[PRIMARY] = [ModelFailure("server"), reply()]
        live.transport.script[FALLBACK] = [ModelFailure("server")]
    else:
        live.transport.script[PRIMARY] = [Rejected("invalid model request"), reply()]
    with ui.expect_response(lambda r: r.url.endswith("/api/ask")) as failed:
        ask(ui)
    assert failed.value.status == code
    expect(ui.get_by_role("alert")).to_contain_text(message)
    scan(ui, f"error {code}")
    expect(ui.get_by_label("Your question")).to_have_value("How does governance work?")
    live.clock.advance(3600)
    with ui.expect_response(lambda r: r.url.endswith("/api/ask")) as retried:
        ui.get_by_role("button", name="Retry").click()
    assert retried.value.status == 200
    assert retried.value.request.post_data_json == failed.value.request.post_data_json
    expect(ui.get_by_text("A grounded answer.")).to_be_visible()


def tab_to(page, target):
    expect(target).to_be_visible()
    for _ in range(30):
        if target.evaluate("el => el === document.activeElement"):
            return
        page.keyboard.press("Tab")
    pytest.fail(f"Keyboard cannot reach {target}")


def activate(page, target):
    tab_to(page, target)
    page.keyboard.press("Enter")


def test_keyboard_crud_and_markup(ui, live):
    live.transport.script[PRIMARY] = [reply(MARKUP)]
    scan(ui, "empty ask")
    tab_to(ui, ui.get_by_label("Your question"))
    ui.keyboard.type(MARKUP)
    ui.keyboard.press("Control+Enter")
    expect(ui.get_by_text(MARKUP, exact=True).last).to_be_visible()
    expect(ui.locator("[data-e2e-markup]")).to_have_count(0)
    activate(ui, ui.get_by_role("button", name="Save answer"))
    expect(ui.get_by_text("Saved to Saved answers.")).to_be_visible()
    scan(ui, "saved confirmation")
    activate(ui, ui.get_by_role("link", name="Saved answers"))
    expect(ui.get_by_role("heading", name=MARKUP)).to_be_visible()
    expect(ui.get_by_text(CITATION)).to_be_visible()
    expect(ui.locator("[data-e2e-markup]")).to_have_count(0)
    scan(ui, "saved list")
    edit = ui.get_by_role("button", name=re.compile("^Edit entry"))
    activate(ui, edit)
    scan(ui, "inline edit")
    question = ui.get_by_label("Question", exact=True)
    expect(question).to_be_focused()
    ui.keyboard.press("ControlOrMeta+a")
    ui.keyboard.press("Backspace")
    save = ui.get_by_role("button", name="Save changes")
    activate(ui, save)
    expect(ui.get_by_role("alert")).to_contain_text("cannot be empty")
    scan(ui, "edit validation")
    expect(question).to_be_focused()
    ui.keyboard.type("Edited question")
    activate(ui, save)
    expect(ui.get_by_role("heading", name="Edited question")).to_be_visible()
    docs = list(live.entries.stream())
    assert len(docs) == 1 and docs[0].get("question") == "Edited question"
    delete = ui.get_by_role("button", name=re.compile("^Delete entry"))
    activate(ui, delete)
    dialog = ui.get_by_role("dialog")
    expect(dialog.get_by_role("button", name="Cancel")).to_be_focused()
    scan(ui, "permanent delete dialog")
    ui.keyboard.press("Escape")
    expect(delete).to_be_focused()
    activate(ui, delete)
    activate(ui, dialog.get_by_role("button", name="Delete", exact=True))
    expect(ui.get_by_role("heading", name="No saved answers yet")).to_be_visible()
    scan(ui, "empty saved list")
    assert list(live.entries.stream()) == []


def test_examples_validation_loading_and_limit(ui, live):
    requests = []
    ui.on(
        "request", lambda r: requests.append(r) if r.url.endswith("/api/ask") else None
    )
    ui.get_by_role("button", name="Ask", exact=True).click()
    expect(ui.get_by_text("Enter a question", exact=True)).to_be_visible()
    scan(ui, "ask validation")
    example = ui.get_by_role("button", name=re.compile("^Scenario: a fictional team"))
    text = example.inner_text()
    example.click()
    expect(ui.get_by_label("Your scenario")).to_have_value(text)
    assert not requests
    held = []
    ui.route("**/api/ask", lambda route: held.append(route))
    ui.get_by_role("button", name="Ask", exact=True).click()
    expect(ui.get_by_text("Searching the book...")).to_be_visible()
    expect(ui.get_by_role("button", name="Ask", exact=True)).to_be_disabled()
    scan(ui, "ask loading")
    live.usage.total_limit = 0
    held.pop().continue_()
    expect(ui.get_by_role("alert")).to_contain_text("daily limit")
    scan(ui, "daily limit")


def test_saved_loading_and_request_failures(ui, live):
    # Delay real requests to inspect pending states. Disconnect selected requests to
    # exercise UI recovery, then send the retries through the real app and emulator.
    held = []
    entries = "**/api/entries"
    ui.route(entries, lambda route: held.append(route))
    ui.get_by_role("link", name="Saved answers").click()
    expect(ui.get_by_text("Loading saved answers...")).to_be_visible()
    scan(ui, "list loading")
    held.pop().abort()
    expect(ui.get_by_role("alert")).to_contain_text("Could not load saved answers.")
    scan(ui, "list failure")
    ui.unroute(entries)
    ui.get_by_role("button", name="Retry").click()
    expect(ui.get_by_role("heading", name="No saved answers yet")).to_be_visible()
    ui.get_by_role("link", name="Go to Ask").click()
    ask(ui)
    save = ui.get_by_role("button", name="Save answer")
    ui.route(entries, lambda route: held.append(route))
    save.click()
    expect(save).to_be_disabled()
    scan(ui, "save pending")
    held.pop().abort()
    expect(ui.get_by_role("alert")).to_contain_text("Could not save.")
    scan(ui, "save failure")
    ui.unroute(entries)
    save.click()
    expect(ui.get_by_text("Saved to Saved answers.")).to_be_visible()
    ask(ui, "Second question")
    save.click()
    expect(ui.get_by_text("Saved to Saved answers.")).to_be_visible()
    ui.get_by_role("link", name="Saved answers").click()
    expect(ui.get_by_role("article").get_by_role("heading")).to_have_text(
        ["Second question", "How does governance work?"]
    )
    scan(ui, "multiple entries")
    item = "**/api/entries/*"
    ui.route(item, lambda route: held.append(route))
    ui.get_by_role("button", name="Edit entry: Second question").click()
    ui.get_by_role("button", name="Save changes").click()
    expect(ui.get_by_role("button", name="Save changes")).to_be_disabled()
    scan(ui, "edit pending")
    held.pop().abort()
    expect(ui.get_by_role("alert")).to_contain_text("Could not save changes")
    scan(ui, "edit failure")
    ui.get_by_role("button", name="Cancel").click()
    ui.get_by_role("button", name="Delete entry: Second question").click()
    confirm = ui.get_by_role("dialog").get_by_role("button", name="Delete")
    confirm.click()
    expect(confirm).to_be_disabled()
    scan(ui, "delete pending")
    held.pop().abort()
    expect(ui.get_by_role("alert")).to_contain_text("Could not delete.")
    scan(ui, "delete failure")
    ui.unroute(item)
    confirm.click()
    expect(ui.get_by_role("article")).to_have_count(1)
