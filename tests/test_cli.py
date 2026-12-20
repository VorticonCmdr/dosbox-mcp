# This file is part of the dosbox-mcp Project.
# License: GPL-2.0-or-later. Contact: dosbox-mcp@trinity2k.net
#

import httpx
import pytest

from dosbox_mcp import cli
from dosbox_mcp.config import Config
from dosbox_mcp.connection import Connection


@pytest.fixture
def config_path(tmp_path, monkeypatch):
    path = tmp_path / "config.toml"
    monkeypatch.setenv("DOSBOX_MCP_CONFIG", str(path))
    return path


class TestSetup:
    def test_init_writes_template(self, config_path, capsys):
        assert cli.main(["setup", "--init"]) == 0
        assert config_path.is_file()
        assert "binary" in config_path.read_text(encoding="utf-8")
        assert str(config_path) in capsys.readouterr().out

    def test_init_refuses_overwrite(self, config_path, capsys):
        config_path.write_text("port = 9000\n", encoding="utf-8")
        assert cli.main(["setup", "--init"]) != 0
        assert "exists" in capsys.readouterr().err

    def test_flags_write_config(self, config_path, capsys):
        code = cli.main(["setup", "--binary", "/opt/dosbox/dosbox",
                         "--port", "9000", "--mode", "observe"])
        assert code == 0
        text = config_path.read_text(encoding="utf-8")
        assert "/opt/dosbox/dosbox" in text
        assert "port = 9000" in text
        assert "observe" in text

    def test_no_args_prints_current_config(self, config_path, capsys):
        assert cli.main(["setup"]) == 0
        out = capsys.readouterr().out
        assert "port" in out
        assert "8386" in out

    def test_no_args_prints_mount_policy(self, config_path, capsys, tmp_path):
        games = tmp_path / "games"
        games.mkdir()
        config_path.write_text(f'mount_allowed_bases = ["{games}"]\n',
                               encoding="utf-8")
        assert cli.main(["setup"]) == 0
        out = capsys.readouterr().out
        assert str(games) in out
        assert "mount_allowed_image_roots" in out

    def test_bad_value_fails_loudly(self, config_path, capsys):
        assert cli.main(["setup", "--port", "99999"]) == 2
        assert "range" in capsys.readouterr().err


class TestProbe:
    def test_reports_config_error(self, config_path, capsys):
        config_path.write_text("port = = 1\n", encoding="utf-8")
        assert cli.main(["probe"]) == 2
        assert "malformed" in capsys.readouterr().err

    def test_no_binary_and_nothing_listening(self, config_path, capsys,
                                             monkeypatch):
        def refused(request):
            raise httpx.ConnectError("connection refused")

        def factory(config):
            return Connection(config, transport=httpx.MockTransport(refused))

        monkeypatch.setattr(cli, "_connection_factory", factory)
        monkeypatch.delenv("DOSBOX_TOKEN_FILE", raising=False)
        assert cli.main(["probe"]) == 1
        out = capsys.readouterr().out
        assert "no binary configured" in out
        assert "not connected" in out

    def test_attaches_to_running_instance(self, config_path, capsys,
                                          monkeypatch, tmp_path):
        token_file = tmp_path / "tok"
        token_file.write_text("0" * 64, encoding="utf-8")
        monkeypatch.setenv("DOSBOX_TOKEN_FILE", str(token_file))

        def routes(request):
            if request.url.path == "/api/v1/dosbox/info":
                return httpx.Response(200, json={
                    "version": "0.84-da3", "features": {"memory": True},
                    "mcp_protocol": "1.0",
                })
            return httpx.Response(404)

        def factory(config):
            return Connection(config, transport=httpx.MockTransport(routes))

        monkeypatch.setattr(cli, "_connection_factory", factory)
        assert cli.main(["probe"]) == 0
        out = capsys.readouterr().out
        assert "0.84-da3" in out
        assert "1.0" in out


def test_default_command_serves(monkeypatch):
    called = []
    monkeypatch.setattr(cli, "_serve", lambda: called.append(True) or 0)
    assert cli.main([]) == 0
    assert called == [True]


class TestConfigErrors:
    """A malformed config file is reported as its one-line message with
    exit status 2 - by every command, not only probe."""

    def test_setup_print_reports_malformed(self, config_path, capsys):
        config_path.write_text("port = = 1\n", encoding="utf-8")
        assert cli.main(["setup"]) == 2
        err = capsys.readouterr().err
        assert "malformed config" in err and "Traceback" not in err

    def test_setup_write_reports_malformed(self, config_path, capsys):
        config_path.write_text("port = = 1\n", encoding="utf-8")
        assert cli.main(["setup", "--port", "9000"]) == 2
        err = capsys.readouterr().err
        assert "malformed config" in err and str(config_path) in err
        assert config_path.read_text(encoding="utf-8") == "port = = 1\n"

    def test_setup_rejects_unspeakable_protocol_pin(self, config_path, capsys):
        assert cli.main(["setup", "--protocol", "1.99"]) == 2
        assert "1.99" in capsys.readouterr().err
        assert not config_path.exists()

    def test_server_startup_reports_invalid_config(self, config_path, capsys,
                                                   monkeypatch):
        from dosbox_mcp import server

        config_path.write_text('mode = "god"\n', encoding="utf-8")
        ran = []
        monkeypatch.setattr(server.asyncio, "run", lambda coro: ran.append(coro))
        with pytest.raises(SystemExit) as excinfo:
            server.main()
        assert excinfo.value.code == 2
        assert ran == []
        err = capsys.readouterr().err
        assert "mode must be one of" in err and str(config_path) in err


def test_probe_binary_closes_each_client(monkeypatch):
    closed, made = [], []

    class FakeClient:
        def __init__(self, base_url, token):
            made.append(self)

        def get(self, path):
            if len(made) < 3:
                raise httpx.ConnectError("not yet")
            return {"version": "x"}

        def close(self):
            closed.append(self)

    class FakeManager:
        def __init__(self, config, attach):
            self._attach = attach

        def start(self):
            for _ in range(3):
                try:
                    return self._attach("http://127.0.0.1:8386", "t")
                except httpx.ConnectError:
                    continue

        def stop(self):
            pass

    monkeypatch.setattr(cli, "DosboxClient", FakeClient)
    monkeypatch.setattr(cli, "InstanceManager", FakeManager)
    config = Config(base_url="http://127.0.0.1:8386", binary="/x/dosbox")
    assert cli._probe_binary(config) == 0
    assert len(made) == 3 and closed == made
