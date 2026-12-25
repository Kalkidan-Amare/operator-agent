"""The documents say what the registry says, and every evidence file they name exists."""
import importlib.util
import re
from pathlib import Path

import pytest

from opagent.registry import Registry

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("make_docs", ROOT / "scripts" / "make_docs.py")
make_docs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(make_docs)


@pytest.mark.parametrize("name", ["OFFER.md", "RULES.md", "CONTEXT.md"])
def test_the_document_matches_the_registry(name):
    assert (ROOT / name).read_text() == make_docs.files(Registry(ROOT / "registry"))[name]


@pytest.mark.parametrize("name", ["OFFER.md", "CONTEXT.md", "ARCHITECTURE.md"])
def test_every_linked_file_exists(name):
    links = re.findall(r"\]\((?!https?:)([^)#]+)", (ROOT / name).read_text())
    assert links
    assert [x for x in links if not (ROOT / x).exists()] == []
