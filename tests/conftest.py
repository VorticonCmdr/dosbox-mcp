# This file is part of the dosbox-mcp Project.
# License: GPL-2.0-or-later. Contact: dosbox-mcp@trinity2k.net
#

import pytest


@pytest.fixture(autouse=True)
def isolate_token(monkeypatch, tmp_path):
    """Keep the token lookup off the developer's real config.

    read_token() reads DOSBOX_API_TOKEN, then falls back to a token
    file. Without isolation a token file left on the machine (or the
    env var from a shell session) leaks into tests that assert 'no
    token available', making them pass or fail by environment. House
    rule: unit tests never touch live user configuration.
    """
    monkeypatch.delenv("DOSBOX_API_TOKEN", raising=False)
    monkeypatch.setenv("DOSBOX_TOKEN_FILE", str(tmp_path / "no_such_token"))


@pytest.fixture(autouse=True)
def isolate_config(monkeypatch, tmp_path):
    """Point the toml lookup at a nonexistent file so a developer's real
    ~/.config/dosbox-mcp/config.toml never leaks into test results."""
    monkeypatch.setenv("DOSBOX_MCP_CONFIG", str(tmp_path / "no_such_config.toml"))
    monkeypatch.delenv("DOSBOX_API_URL", raising=False)


@pytest.fixture(autouse=True)
def isolate_ghidra_map(monkeypatch, tmp_path):
    """Point the persisted Ghidra address map at a disposable file. Any
    debug_map_set_base/_auto/_delete call persists, and build_server
    loads the map at startup, so without this a test that anchors a
    range (test_symbols_tools' annotator tests did) writes the real
    user config dir, and a developer's real map leaks ranges into every
    server-building test."""
    monkeypatch.setenv("DOSBOX_MCP_GHIDRA_MAP", str(tmp_path / "ghidra_map.json"))
