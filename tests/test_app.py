import argparse

import pytest
from telethon.tl import types

from conftest import _write_user_config
from telethon_cli import app, runtime
from telethon_cli.registry import CallableRecord


def _config_show_namespace(**overrides):
    values = {
        "api_id": None,
        "api_hash": None,
        "session": None,
        "password": None,
        "proxy": None,
        "env_file": None,
    }
    values.update(overrides)
    return argparse.Namespace(**values)


def test_call_parser_accepts_kebab_case_init_json(monkeypatch):
    monkeypatch.setattr(app, "discover_public_commands", lambda: ())

    parser = app.build_parser()
    namespace = parser.parse_args([
        "call",
        "telethon.sessions.memory.MemorySession",
        "--init-args-json",
        "[1]",
    ])

    assert namespace.init_args_json == "[1]"


def test_registry_project_output_includes_method_field(monkeypatch):
    monkeypatch.setattr(app, "ensure_developer_mode_enabled", lambda _feature_name: None)
    monkeypatch.setattr(
        app,
        "discover_project_callables",
        lambda: (
            CallableRecord(dotted_path="telethon.sample.Widget", kind="method", method_name="run"),
            CallableRecord(dotted_path="telethon.sample.Widget", kind="class"),
        ),
    )

    output = app._handle_registry_project(argparse.Namespace(prefix=None))

    assert output == [
        {"path": "telethon.sample.Widget", "kind": "method", "method": "run"},
        {"path": "telethon.sample.Widget", "kind": "class"},
    ]


def test_set_proxy_command_owns_proxy_flag():
    # set_proxy's method parameter predates the client-level --proxy flag and
    # keeps owning it; the connection proxy is then configured via TG_PROXY.
    parser = app.build_parser()
    namespace = parser.parse_args([
        "base",
        "set-proxy",
        "--proxy",
        "socks5://localhost:1080",
    ])

    assert namespace.param_proxy == "socks5://localhost:1080"
    assert not hasattr(namespace, "proxy")


# --- config show ------------------------------------------------------------


def test_config_show_parser_accepts_client_flags(monkeypatch):
    monkeypatch.setattr(app, "discover_public_commands", lambda: ())

    parser = app.build_parser()
    namespace = parser.parse_args(["config", "show", "--session", "s", "--output", "json"])

    assert namespace.handler is app._handle_config_show
    assert namespace.session == "s"


def test_config_show_masks_secrets_and_reports_sources(monkeypatch, project_root):
    config_path = _write_user_config(
        project_root, {"api_hash": "user-hash", "session": "user-session"})
    monkeypatch.setenv("XDG_CONFIG_HOME", str(project_root / "xdg"))
    monkeypatch.setenv("TG_API_ID", "100")
    monkeypatch.setenv("TG_PROXY", "socks5://user:secret@host:1080")

    payload = app._handle_config_show(_config_show_namespace())

    assert payload["api_id"] == {"value": "100", "source": "TG_API_ID in environment"}
    assert payload["api_hash"]["value"] == "***"
    assert "config.json" in payload["api_hash"]["source"]
    assert payload["password"] == {"value": None, "source": None}
    assert payload["proxy"] == {
        "value": "socks5://user:***@host:1080",
        "source": "TG_PROXY in environment",
    }
    assert payload["session"] == {
        "value": "user-session",
        "source": "session in {}".format(config_path),
    }
    assert payload["user_config_path"] == str(config_path)
    assert payload["env_file"] is None


def test_config_show_works_without_any_configuration(monkeypatch, project_root):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(project_root / "xdg"))

    payload = app._handle_config_show(_config_show_namespace())

    assert payload["api_id"] == {"value": None, "source": None}
    assert payload["api_hash"] == {"value": None, "source": None}
    assert payload["session"] == {
        "value": str(project_root / ".telethon-cli" / "session"),
        "source": "default",
    }


def test_config_show_reports_flag_and_env_file_sources(monkeypatch, project_root):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(project_root / "xdg"))
    env_file = project_root / "custom.env"
    env_file.write_text("TG_API_ID=100\nTG_API_HASH=hash\n", encoding="utf-8")

    payload = app._handle_config_show(
        _config_show_namespace(session="flag-session", env_file=str(env_file))
    )

    assert payload["session"] == {"value": "flag-session", "source": "--session"}
    assert payload["api_id"] == {"value": "100", "source": "TG_API_ID in {}".format(env_file)}


# --- flag values follow the parameter's annotation (issue #18) ---------------


class _RecordingClient:
    """A connected, authorized client that records the method it is asked for."""

    calls = []

    def __init__(self, session, api_id, api_hash, **kwargs):
        pass

    async def connect(self):
        pass

    async def disconnect(self):
        pass

    async def is_user_authorized(self):
        return True

    def __getattr__(self, name):
        async def _method(*args, **kwargs):
            _RecordingClient.calls.append((name, args, kwargs))
            return {"method": name}

        return _method


def _run_command(monkeypatch, capsys, *arguments):
    """Runs one CLI command on the recording client: (exit code, last call, stderr)."""
    monkeypatch.setattr(runtime, "TelegramClient", _RecordingClient)
    monkeypatch.setattr(runtime, "attach_rpc_gate", lambda *args, **kwargs: None)
    _RecordingClient.calls = []
    code = app.main([*arguments, "--api-id", "100", "--api-hash", "hash", "--output", "json"])
    captured = capsys.readouterr()
    return code, (_RecordingClient.calls[-1] if _RecordingClient.calls else None), captured.err


def test_a_text_parameter_keeps_its_text(monkeypatch, capsys, project_root):
    code, call, _stderr = _run_command(
        monkeypatch, capsys, "messages", "send-message", "--entity", "me", "--message", "12345")

    assert code == 0
    assert call[2]["message"] == "12345" and type(call[2]["message"]) is str

    _code, call, _stderr = _run_command(
        monkeypatch, capsys, "messages", "send-message", "--entity", "me", "--message", "null")

    assert call[2]["message"] == "null"


def test_numbers_and_booleans_are_read_as_such(monkeypatch, capsys, project_root):
    code, call, stderr = _run_command(
        monkeypatch, capsys, "messages", "iter-messages", "--entity", "me", "--limit", "10")

    assert (code, stderr) == (0, "")
    assert call[2]["limit"] == 10 and type(call[2]["limit"]) is int

    _code, call, _stderr = _run_command(
        monkeypatch, capsys,
        "messages", "send-message", "--entity", "me", "--message", "x", "--link-preview", "false")

    assert call[2]["link_preview"] is False


def test_a_value_the_annotation_does_not_allow_exits_2_before_any_client(monkeypatch, capsys, project_root):
    code, call, stderr = _run_command(
        monkeypatch, capsys, "messages", "iter-messages", "--entity", "me", "--limit", "abc")

    assert code == 2
    assert call is None
    assert "--limit must be a number, not 'abc'" in stderr


def test_a_ref_in_a_flag_without_developer_mode_exits_2(monkeypatch, capsys, project_root):
    code, _call, stderr = _run_command(
        monkeypatch, capsys, "users", "get-entity", "--entity", '{"$ref": "telethon.TelegramClient"}')

    assert code == 2
    assert "developer mode" in stderr


# --- objects in flags, without developer mode (issue #17) -------------------


def test_objects_are_built_for_telethon_without_developer_mode(monkeypatch, capsys, project_root):
    code, call, _stderr = _run_command(
        monkeypatch, capsys,
        "messages", "send-message", "--entity", "me", "--message", "x", "--buttons", '[["OK"]]')
    assert (code, type(call[2]["buttons"][0][0]).__name__) == (0, "Button")

    code, call, _stderr = _run_command(
        monkeypatch, capsys, "chats", "iter-participants", "--entity", "me",
        "--filter", "ChannelParticipantsAdmins")
    assert (code, call[2]["filter"]) == (0, types.ChannelParticipantsAdmins)

    code, call, _stderr = _run_command(
        monkeypatch, capsys, "uploads", "upload-file", "--file", "/tmp/x", "--key", "00ff")
    assert (code, call[2]["key"]) == (0, b"\x00\xff")


def test_an_object_flag_that_does_not_fit_exits_2(monkeypatch, capsys, project_root):
    code, call, stderr = _run_command(
        monkeypatch, capsys, "chats", "iter-participants", "--entity", "me", "--filter", "Nope")

    assert (code, call) == (2, None)
    assert "--filter must be a filter class" in stderr

    code, _call, stderr = _run_command(
        monkeypatch, capsys, "updates", "add-event-handler", "--callback", "handle")

    assert (code, "which a flag cannot carry" in stderr) == (2, True)


def test_help_says_what_each_flag_carries(capsys):
    with pytest.raises(SystemExit):
        app.build_parser().parse_args(["messages", "send-message", "--help"])
    help_text = capsys.readouterr().out

    assert "--link-preview LINK_PREVIEW" in help_text and "true or false" in help_text
    assert "--message MESSAGE" in help_text and "text" in help_text
    assert "--buttons BUTTONS" in help_text and "JSON rows of buttons" in help_text
