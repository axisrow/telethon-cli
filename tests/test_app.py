import argparse

from telethon_cli import app
from telethon_cli.registry import CallableRecord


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
