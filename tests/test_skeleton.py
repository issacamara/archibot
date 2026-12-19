import importlib

import pytest


@pytest.mark.parametrize(
    "name", ["api", "models", "answer", "index", "entries", "ingest"]
)
def test_module_imports(name):
    assert importlib.import_module(f"archibot.{name}")
