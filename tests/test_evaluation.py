import json
from collections import Counter
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from archivist.api import Settings, create_app
from archivist.evaluation import load_bank, parse_bank
from tests.fakes import FakeEntryStore

OWNER = "owner@example.com"
DEPLOYER = "deployer@proj.iam.gserviceaccount.com"
URL = "/api/evaluation/questions"


def test_owner_reads_only_reviewed_fields():
    app = create_app(
        Settings(frozenset({OWNER, DEPLOYER})), entry_store=FakeEntryStore()
    )
    client = TestClient(app)
    assert client.get(URL).status_code == 403
    header = "X-Goog-Authenticated-User-Email"
    for account in [DEPLOYER, "other@example.com"]:
        assert (
            client.get(
                URL, headers={header: f"accounts.google.com:{account}"}
            ).status_code
            == 403
        )
    response = client.get(URL, headers={header: f"accounts.google.com:{OWNER}"})
    assert response.status_code == 200
    bank = response.json()
    assert bank["bank_version"] == load_bank().bank_version
    source = Path("docs/architecture/evaluation/questions-v2.json")
    reviewed = json.loads(source.read_text())
    for item in reviewed:
        item.pop("original_question", None)
        item.pop("original_rubric", None)
        item.setdefault(
            "mode", "scenario" if item["category"] == "scenarios" else "study"
        )
    assert bank["items"] == reviewed
    assert [q["id"] for q in reviewed] == [f"Q{i:02d}" for i in range(1, 71)]
    assert sorted(Counter(q["category"] for q in reviewed).values()) == [10] * 7


def test_selection():
    bank = load_bank()
    assert bank.select(["Q70", "Q01"]) == (bank.items[-1], bank.items[0])
    assert bank.select(["Q51"]) == (bank.items[50],)
    assert bank.select([item.id for item in bank.items]) == bank.items
    for ids in [[], ["Q02", "Q02"], ["Q00"], ["Q01", "Q71"]]:
        with pytest.raises(ValueError):
            bank.select(ids)


@pytest.mark.parametrize(
    "patch",
    [
        {"id": "Q02"},
        {"category": "comparisons"},
        {"mode": "unknown"},
        {"printed_pages": [0]},
        {"printed_pages": [625]},
        {"printed_pages": []},
        {"printed_pages": [True]},
        {"original_question": "draft"},
        {"rubric": " "},
    ],
)
def test_invalid_data_rejected(patch):
    items = load_bank().model_dump(mode="json", exclude_none=True)["items"]
    items[0].update(patch)
    with pytest.raises(ValueError):
        parse_bank(json.dumps(items).encode())


def test_version_tracks_content():
    bank = load_bank()
    items = bank.model_dump(mode="json", exclude_none=True)["items"]
    assert parse_bank(json.dumps(items, indent=4).encode()) == bank
    items[-1]["rubric"] += " Updated."
    assert parse_bank(json.dumps(items).encode()).bank_version != bank.bank_version
