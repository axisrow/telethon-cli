import argparse

from conftest import _write_user_config
from telethon_cli import app, serialization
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


# --- a flag value refused while it is parsed ---------------------------------


def test_dollar_ref_without_developer_mode_exits_2_without_a_traceback(project_root, capsys):
    code = app.main([
        "users", "get-entity",
        "--entity", '{"$ref": "telethon.TelegramClient"}',
        "--api-id", "1", "--api-hash", "x",
    ])

    assert code == 2
    assert "developer mode" in capsys.readouterr().err


def test_dollar_call_of_the_client_class_in_a_flag_exits_2_without_a_traceback(
        project_root, capsys, monkeypatch):
    monkeypatch.setattr(serialization, "ensure_developer_mode_enabled", lambda _feature_name: None)

    code = app.main([
        "users", "get-entity",
        "--entity", '{"$call": {"path": "telethon.TelegramClient", "args": ["s", 1, "h"]}}',
        "--api-id", "1", "--api-hash", "x",
    ])

    assert code == 2
    assert "create_client" in capsys.readouterr().err
