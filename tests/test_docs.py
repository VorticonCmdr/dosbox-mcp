# This file is part of the dosbox-mcp Project.
# License: GPL-2.0-or-later. Contact: dosbox-mcp@trinity2k.net
#

"""The tool tables in docs/ and feelies/ against what the server
registers: names, read-only flags, features and the example arguments
are all things a reader copies, so they are checked, not trusted."""

import asyncio
import json
import re
from pathlib import Path

import jsonschema
import mcp.types as types
import pytest

from dosbox_mcp.config import Config
from dosbox_mcp.connection import Connection
from dosbox_mcp.server import build_server

ROOT = Path(__file__).resolve().parent.parent


def _server():
    config = Config(base_url="http://127.0.0.1:8386", token=None)
    return build_server(Connection(config), mode="full")


def _tools():
    handler = _server().request_handlers[types.ListToolsRequest]
    result = asyncio.run(handler(types.ListToolsRequest(method="tools/list")))
    return {tool.name: tool for tool in result.root.tools}


def _table_rows():
    """docs/tools-data.js: one JSON array per line,
    [name, readOnly, category, feature, description, example]."""
    rows = []
    for line in (ROOT / "docs" / "tools-data.js").read_text().splitlines():
        line = line.strip()
        if line.startswith('["'):
            rows.append(json.loads(line.rstrip(",")))
    return rows


def _refcard_entries():
    """feelies/REFCARD.md: "- **name** (read-only) - text `{example}`"
    entries, each running until the next entry or heading."""
    text = (ROOT / "feelies" / "REFCARD.md").read_text()
    entries = {}
    for match in re.finditer(
            r"^- \*\*(\w+)\*\*( \(read-only\))? - (.*?)(?=^- \*\*|^#|\Z)",
            text, re.M | re.S):
        entries[match.group(1)] = (bool(match.group(2)), match.group(3))
    return entries


def test_tools_data_lists_exactly_the_registered_tools():
    names = [row[0] for row in _table_rows()]
    assert len(names) == len(set(names))
    assert set(names) == set(_tools())


def test_tools_data_read_only_flags_match_the_annotations():
    tools = _tools()
    wrong = [row[0] for row in _table_rows()
             if tools[row[0]].annotations.readOnlyHint != row[1]]
    assert wrong == []


def test_tools_data_features_match_the_gates():
    features = _server().registered_tool_features()
    wrong = {row[0]: (row[3], features[row[0]]) for row in _table_rows()
             if row[3] != features[row[0]]}
    assert wrong == {}


@pytest.mark.parametrize("row", _table_rows(), ids=lambda row: row[0])
def test_tools_data_example_passes_the_tools_own_schema(row):
    jsonschema.validate(instance=json.loads(row[5]),
                        schema=_tools()[row[0]].inputSchema)


def test_refcard_lists_exactly_the_registered_tools():
    assert set(_refcard_entries()) == set(_tools())


def test_refcard_read_only_marks_match_the_annotations():
    tools = _tools()
    wrong = [name for name, (read_only, _) in _refcard_entries().items()
             if bool(tools[name].annotations.readOnlyHint) != read_only]
    assert wrong == []


def test_refcard_examples_pass_the_tools_own_schemas():
    tools = _tools()
    checked = 0
    for name, (_, body) in _refcard_entries().items():
        for example in re.findall(r"`(\{.*?\})`", body, re.S):
            try:
                instance = json.loads(example)
            except ValueError:
                # Result shapes and partial fragments are quoted in
                # backticks too; only whole JSON objects are examples.
                continue
            if not isinstance(instance, dict):
                continue
            try:
                jsonschema.validate(instance=instance,
                                    schema=tools[name].inputSchema)
            except jsonschema.ValidationError as e:
                pytest.fail(f"{name}: {example} - {e.message}")
            checked += 1
    assert checked >= len(tools) // 2


@pytest.mark.parametrize("path", ["README.md", "docs/index.html"])
def test_the_stated_tool_count_is_the_real_one(path):
    text = (ROOT / path).read_text()
    counts = re.findall(r"(\d+) tools\b", text)
    assert counts, f"{path} no longer states a tool count"
    assert {int(count) for count in counts} == {len(_tools())}


@pytest.mark.parametrize("path", [
    "README.md", "PROTOCOL.md", "docs/tools-data.js", "docs/index.html",
    "feelies/REFCARD.md", "feelies/MANUAL.md",
])
def test_no_doc_offers_the_no_key_placeholder_as_a_key(path):
    for line in (ROOT / path).read_text().splitlines():
        if "KBD_NONE" in line:
            # Mentioned only to say it is refused.
            assert re.search(r"refus|reject|400|not a key", line), line
