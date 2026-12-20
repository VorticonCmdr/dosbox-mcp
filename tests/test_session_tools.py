# This file is part of the dosbox-mcp Project.
# License: GPL-2.0-or-later. Contact: dosbox-mcp@trinity2k.net
#

import json
import shlex

from dosbox_mcp.config import Config
from dosbox_mcp.tools.session import _session_info, _shutdown, _status

_STATUS_RESPONSE = {
    "running": True,
    "shutdown_requested": False,
    "is_booted": True,
    "program": "GAME",
    "canonical_name": "C:\\GAMES\\GAME.EXE",
    "is_shell": False,
    "last_tick_ms_ago": 4,
    "frame": 12345,
    "emulation": "running",
}

_DRIVE_RESPONSE = {
    "drives": [
        {"letter": "A", "mounted": False},
        {"letter": "C", "mounted": True, "type": "fat", "info": "/games",
         "read_only": False, "removable": False},
        {"letter": "D", "mounted": True, "type": "iso", "info": "/iso/game.iso",
         "read_only": True, "removable": True},
    ] + [{"letter": chr(ord("E") + i), "mounted": False} for i in range(22)],
}

_INFO_RESPONSE = {
    "version": "dosbox-automation 0.84-da3",
    "features": {"memory": True, "debugger": True},
    "capabilities": {"memory": {"state": "on", "reason": "always available",
                                "limits": {"max_transfer_bytes": 65536}}},
    "limits": {"max_request_body_bytes": 1048576},
}


class _FakeClient:
    def __init__(self, responses):
        self._responses = responses
        self.paths = []

    def get(self, path, **kwargs):
        self.paths.append(path)
        return self._responses[path]


def _client():
    return _FakeClient({
        "/api/v1/status": _STATUS_RESPONSE,
        "/api/v1/drive": _DRIVE_RESPONSE,
        "/api/v1/dosbox/info": _INFO_RESPONSE,
    })


def test_status_never_hits_the_redundant_program_state_route():
    client = _client()
    _status(client, {})
    assert "/api/v1/program/state" not in client.paths


def test_status_summary_has_the_program_and_version_fields():
    client = _client()
    result = _status(client, {})
    body = json.loads(result[0].text)

    assert body["running"] is True
    assert body["emulation"] == "running"
    assert body["program"] == "GAME"
    assert body["canonical_name"] == "C:\\GAMES\\GAME.EXE"
    assert body["is_shell"] is False
    assert body["is_booted"] is True
    assert body["frame"] == 12345
    assert body["version"] == "dosbox-automation 0.84-da3"


def test_status_summary_lists_only_mounted_drives():
    client = _client()
    result = _status(client, {})
    body = json.loads(result[0].text)

    assert set(body["mounted_drives"]) == {"C", "D"}
    assert body["mounted_drives"]["D"] == {
        "type": "iso", "info": "/iso/game.iso",
        "read_only": True, "removable": True,
    }


def test_status_summary_omits_raw_payloads_by_default():
    client = _client()
    result = _status(client, {})
    body = json.loads(result[0].text)

    assert "status" not in body
    assert "drives" not in body
    assert "info" not in body


def test_status_detail_true_includes_the_full_raw_payloads():
    client = _client()
    result = _status(client, {"detail": True})
    body = json.loads(result[0].text)

    assert body["status"] == _STATUS_RESPONSE
    assert body["drives"] == _DRIVE_RESPONSE["drives"]
    assert len(body["drives"]) == 25
    assert body["info"] == _INFO_RESPONSE


# ---------------------------------------------------------------------------
# dosbox_shutdown
# ---------------------------------------------------------------------------


class _FakeShutdownClient:
    def __init__(self, response):
        self._response = response
        self.last_method = None
        self.last_path = None

    def post(self, path, **kwargs):
        self.last_method = "post"
        self.last_path = path
        return self._response


def test_shutdown_posts_the_shutdown_route():
    client = _FakeShutdownClient({"status": "shutting_down"})

    result = _shutdown(client)

    assert client.last_method == "post"
    assert client.last_path == "/api/v1/dosbox/shutdown"
    assert json.loads(result[0].text) == {"status": "shutting_down"}


# ---------------------------------------------------------------------------
# session_info
# ---------------------------------------------------------------------------


class _FakeInfoClient:
    """Stands in for the Connection: session_info reads base_url and the
    connection's config (token in use, token_file, require_auth)."""

    def __init__(self, base_url="http://127.0.0.1:8386", token=None,
                 token_file=None, webserver_require_auth=True):
        self.base_url = base_url
        self.config = Config(base_url=base_url, token=token,
                             token_file=token_file,
                             webserver_require_auth=webserver_require_auth)


def test_session_info_reports_absent_token_with_no_curl_example():
    # conftest.py's isolate_token fixture points DOSBOX_TOKEN_FILE at a
    # nonexistent path and clears DOSBOX_API_TOKEN, so no token is
    # available here by default.
    result = _session_info(_FakeInfoClient())
    body = json.loads(result[0].text)

    assert body["token"] == "absent"
    assert "example" not in body
    assert "note" in body


def test_session_info_reports_the_token_file_read_token_actually_used(
        monkeypatch, tmp_path):
    # Regression: this used to call default_token_path(), which ignores
    # DOSBOX_TOKEN_FILE - so a token read via the env override still got
    # reported (and curl-exampled) against the wrong file.
    token_file = tmp_path / "custom_token"
    token_file.write_text("s3cr3t", encoding="utf-8")
    monkeypatch.setenv("DOSBOX_TOKEN_FILE", str(token_file))

    result = _session_info(_FakeInfoClient())
    body = json.loads(result[0].text)

    assert body["token"] == "present"
    assert body["token_file"] == str(token_file)
    assert str(token_file) in body["example"]
    # The token value itself must never appear - only its file path.
    assert "s3cr3t" not in json.dumps(body)


SECRET = "s3cr3t-" + "x" * 40


def _info(client):
    result = _session_info(client)
    text = result[0].text
    # Hard rule, every case: the token value never reaches the output.
    assert SECRET not in text
    return json.loads(text)


def test_session_info_uses_the_configured_token_file(tmp_path):
    # Regression: token_file from the bridge config used to be ignored
    # (read_token()/resolved_token_path() were called without it), so a
    # token found only there was reported "absent".
    token_file = tmp_path / "configured_token"
    token_file.write_text(SECRET + "\n", encoding="utf-8")

    body = _info(_FakeInfoClient(token=SECRET, token_file=token_file))

    assert body["token"] == "present"
    assert body["token_source"] == "token_file"
    assert body["token_file"] == str(token_file)
    assert f"$(cat {shlex.quote(str(token_file))})" in body["example"]


def test_session_info_shell_quotes_the_token_file_path(tmp_path):
    token_file = tmp_path / "dir with space" / "it's a token"
    token_file.parent.mkdir()
    token_file.write_text(SECRET, encoding="utf-8")

    body = _info(_FakeInfoClient(token_file=token_file))

    quoted = shlex.quote(str(token_file))
    assert quoted != str(token_file)
    # Inside "$(...)" a shell parses the substitution afresh, so the
    # single-quoted path works there even within the double-quoted
    # header (checked by hand in bash and zsh; shlex.split cannot model
    # command substitution, so it is not used to check it here).
    assert f'"Authorization: Bearer $(cat {quoted})"' in body["example"]


def test_session_info_reports_the_env_var(monkeypatch, tmp_path):
    monkeypatch.setenv("DOSBOX_API_TOKEN", SECRET)

    body = _info(_FakeInfoClient(token=SECRET))

    assert body["token"] == "present"
    assert body["token_source"] == "DOSBOX_API_TOKEN"
    assert "$DOSBOX_API_TOKEN" in body["example"]
    assert "cat" not in body["example"]
    assert "token_file" not in body


def test_session_info_env_var_without_remembered_token(monkeypatch):
    monkeypatch.setenv("DOSBOX_API_TOKEN", SECRET)
    body = _info(_FakeInfoClient())
    assert body["token_source"] == "DOSBOX_API_TOKEN"


def test_session_info_spawn_token_held_in_memory_only(monkeypatch, tmp_path):
    # Regression: bridge_start hands its child the token through the
    # child's environment only and keeps it in conn.config.token. The
    # old code said "absent" here - or, with some other instance's
    # token file around, pointed the curl example at that file.
    other = tmp_path / "other_instance_token"
    other.write_text("token-of-another-instance", encoding="utf-8")
    monkeypatch.setenv("DOSBOX_TOKEN_FILE", str(other))

    body = _info(_FakeInfoClient(token=SECRET))

    assert body["token"] == "present"
    assert body["token_source"] == "bridge_memory"
    assert "not possible" in body["note"]
    assert "example" not in body
    assert "token_file" not in body
    assert str(other) not in json.dumps(body)


def test_session_info_spawn_token_with_auth_disabled(tmp_path):
    body = _info(_FakeInfoClient(token=SECRET, webserver_require_auth=False))

    assert body["token_source"] == "bridge_memory"
    assert "Authorization" not in body["example"]
    assert body["example"].startswith("curl ")


def test_session_info_no_token_and_auth_disabled():
    body = _info(_FakeInfoClient(webserver_require_auth=False))

    assert body["token"] == "absent"
    assert "no Authorization header is needed" in body["note"]
    assert body["example"] == "curl http://127.0.0.1:8386/api/v1/status"
