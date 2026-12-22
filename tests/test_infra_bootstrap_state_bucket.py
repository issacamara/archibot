"""Static checks for the bootstrap state bucket (issue #129, ADR-012 (bootstrap)).

terraform test cannot assert lifecycle meta-arguments, so prevent_destroy and the
no-backend/no-override rules are checked on the HCL here (no Terraform binary needed).
Lifecycle rules are asserted by infra/bootstrap/tests/state-bucket.tftest.hcl.
"""

import re
from pathlib import Path

BOOTSTRAP = Path(__file__).resolve().parent.parent / "infra/bootstrap"


def state_bucket_block():
    text = (BOOTSTRAP / "main.tf").read_text()
    start = text.index('resource "google_storage_bucket" "state"')
    end = text.index("\nresource ", start + 1)
    return text[start:end]


def test_state_bucket_prevents_destroy():
    block = state_bucket_block()
    assert re.search(r"lifecycle \{\s*prevent_destroy = true\s*\}", block)


def test_lock_file_has_hashes_for_every_provider():
    lock = (BOOTSTRAP / ".terraform.lock.hcl").read_text()
    assert 'provider "registry.terraform.io/hashicorp/google"' in lock
    assert '"h1:' in lock and '"zh:' in lock


def test_no_backend_block_or_override_file():
    assert not list(BOOTSTRAP.glob("*override.tf"))
    assert not list(BOOTSTRAP.glob("*override.tf.json"))
    for tf in BOOTSTRAP.glob("*.tf"):
        assert not re.search(r'^\s*backend\s+"', tf.read_text(), re.M), tf
