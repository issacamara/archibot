"""Chromium journeys for Settings and the Ask model controls (BR-017, UX-021..027)."""

import pytest
from playwright.sync_api import expect

from archivist.preferences import DEFAULT_ANSWER_MODEL
from tests.e2e.test_journeys import scan
from tests.test_model_catalog import FALLBACK, PAID, listing, row

OTHER = "acme/other:free"


@pytest.fixture
def catalog_listing():
    return listing(row(OTHER), row("old/retired:free"))


def settings_page(ui, live):
    ui.get_by_role("link", name="Settings").click()
    expect(ui.get_by_role("heading", name="Settings", level=1)).to_be_visible()
    expect(ui.get_by_role("list", name="Models")).to_be_visible()


def model_row(ui, model_id):
    return ui.get_by_role("listitem").filter(has_text=model_id)


def test_settings_save_and_persist_across_devices(ui, live):
    settings_page(ui, live)
    scan(ui, "settings")
    ui.get_by_label("Search by provider or model").fill("other")
    model_row(ui, OTHER).get_by_role("checkbox", name="Favorite", exact=False).check()
    ui.get_by_role("checkbox", name="Allow paid models").check()
    ui.get_by_label("Search by provider or model").fill("")
    ui.get_by_role("button", name="Save settings").click()
    expect(
        ui.get_by_text("Saved. Other devices see this on their next load.")
    ).to_be_visible()
    stored = next(iter(live.preferences.docs.values()))
    assert stored["favorites"] == [OTHER] and stored["paid_opt_in"] is True
    assert stored["version"] == 1
    # A new page load (another device) shows the saved choices.
    ui.reload()
    ui.get_by_role("link", name="Settings").click()
    expect(ui.get_by_role("checkbox", name="Allow paid models")).to_be_checked()
    expect(
        model_row(ui, OTHER).get_by_role("checkbox", name="Favorite", exact=False)
    ).to_be_checked()


def test_paid_requires_opt_in_and_filters(ui, live):
    settings_page(ui, live)
    ui.get_by_role("radio", name="Paid").check(force=True)
    paid = model_row(ui, PAID)
    expect(paid).to_have_count(1)
    expect(paid.get_by_text("Paid", exact=True)).to_be_visible()
    button = paid.get_by_role("button", name="Use as answer model", exact=False)
    expect(button).to_have_attribute("aria-disabled", "true")
    ui.get_by_role("checkbox", name="Allow paid models").check()
    paid.get_by_role("button", name="Use as answer model", exact=False).click()
    expect(ui.get_by_label("Default answer model")).to_have_value(PAID)
    scan(ui, "settings paid")


def test_stale_version_keeps_edits_and_offers_recovery(ui, live):
    settings_page(ui, live)
    ui.get_by_label("Search by provider or model").fill("other")
    model_row(ui, OTHER).get_by_role("checkbox", name="Favorite", exact=False).check()
    # Another device saves first.
    headers = {
        "X-Goog-Authenticated-User-Email": "accounts.google.com:owner@example.com"
    }
    current = ui.request.get(f"{live.url}/api/settings", headers=headers).json()
    current.pop("version")
    other = ui.request.put(
        f"{live.url}/api/settings",
        headers=headers | {"If-Match": '"0"'},
        data={**current, "favorites": [FALLBACK]},
    )
    assert other.status == 200
    ui.get_by_role("button", name="Save settings").click()
    expect(ui.get_by_text("Settings changed on another device.")).to_be_visible()
    scan(ui, "settings conflict")
    expect(
        model_row(ui, OTHER).get_by_role("checkbox", name="Favorite", exact=False)
    ).to_be_checked()
    ui.get_by_role("button", name="Keep my edits and continue").click()
    expect(ui.get_by_text("Settings changed on another device.")).to_have_count(0)
    ui.get_by_role("button", name="Save settings").click()
    expect(
        ui.get_by_text("Saved. Other devices see this on their next load.")
    ).to_be_visible()
    assert live.preferences.docs["owner@example.com"]["version"] == 2


def test_manual_refresh_updates_the_list(ui, live):
    settings_page(ui, live)
    ui.get_by_role("button", name="Refresh model list").click()
    expect(ui.get_by_text("Model list refreshed", exact=False)).to_be_visible()


def test_mobile_keyboard_only_settings(ui, live):
    ui.set_viewport_size({"width": 375, "height": 667})
    settings_page(ui, live)
    scan(ui, "settings mobile")
    assert ui.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    ui.get_by_label("Search by provider or model").focus()
    ui.keyboard.type("other")
    box = model_row(ui, OTHER).get_by_role("checkbox", name="Favorite", exact=False)
    box.focus()
    ui.keyboard.press("Space")
    expect(box).to_be_checked()
    ui.get_by_role("button", name="Save settings").focus()
    ui.keyboard.press("Enter")
    expect(
        ui.get_by_text("Saved. Other devices see this on their next load.")
    ).to_be_visible()


def test_ask_model_control_lists_choices_and_reports_a_rejected_model(ui, live):
    # The E2E server is not an OpenRouter backend, so a chosen model is rejected (422)
    # and the UI explains it and keeps the question.
    select = ui.get_by_label("Answer model")
    expect(select).to_have_value(DEFAULT_ANSWER_MODEL)
    expect(
        ui.get_by_role("option", name="acme/big-model", exact=False)
    ).to_be_disabled()
    scan(ui, "ask model control")
    ui.get_by_role("textbox", name="Your question").fill("Question?")
    ui.get_by_role("button", name="Ask", exact=True).click()
    expect(
        ui.get_by_text("That model cannot be used right now", exact=False)
    ).to_be_visible()
    expect(ui.get_by_role("textbox", name="Your question")).to_have_value("Question?")
    select.select_option("")
    ui.get_by_role("button", name="Ask", exact=True).click()
    expect(ui.get_by_text("A grounded answer.", exact=True)).to_be_visible()
