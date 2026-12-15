import json

import pytest

from telethon_cli import app, registry
from telethon_cli.registry import CallableRecord


def test_public_commands_include_the_curated_chat_writes():
    offered = {
        command.name: command
        for command in registry.discover_public_commands()
        if command.group == "chats"
    }

    assert [name for name in offered["add_member"].signature.parameters] == ["entity", "user"]
    assert [name for name in offered["export_invite"].signature.parameters] == [
        "entity", "title", "expire_date", "usage_limit"
    ]
    assert (offered["add_member"].cli_name, offered["add_member"].dotted_path) == (
        "add-member", "telethon_cli.chats.add_member"
    )
    assert offered["add_member"].write is True
    assert offered["export_invite"].write is True
    # A reflected command is a method of the client, not a curated write.
    assert offered["edit_admin"].write is False


def test_registry_public_lists_the_curated_chat_writes(capsys):
    assert app.main(["registry", "public", "--output", "json"]) == 0

    listed = {(item["group"], item["command"]): item for item in json.loads(capsys.readouterr().out)}
    assert listed["chats", "add-member"] == {
        "group": "chats",
        "command": "add-member",
        "method": "add_member",
        "path": "telethon_cli.chats.add_member",
    }
    assert listed["chats", "export-invite"]["path"] == "telethon_cli.chats.export_invite"


def test_discover_project_callables_skips_missing_optional_packages_and_keeps_method_targets_usable(
    monkeypatch,
    tmp_path,
):
    package_dir = tmp_path / "telethon"
    package_dir.mkdir()
    (package_dir / "__init__.py").write_text("", encoding="utf-8")
    (package_dir / "sample.py").write_text(
        "def helper():\n"
        "    return 1\n\n"
        "class Widget:\n"
        "    def run(self):\n"
        "        return 2\n",
        encoding="utf-8",
    )

    package_requests = []

    def fake_find_spec(name):
        return object() if name == "telethon" else None

    def fake_package_dir(name):
        package_requests.append(name)
        return package_dir

    monkeypatch.setattr(registry.importlib.util, "find_spec", fake_find_spec)
    monkeypatch.setattr(registry, "_package_dir", fake_package_dir)

    registry.discover_project_callables.cache_clear()
    try:
        records = registry.discover_project_callables()
    finally:
        registry.discover_project_callables.cache_clear()

    assert package_requests == ["telethon"]
    assert CallableRecord(dotted_path="telethon.sample.helper", kind="function") in records
    assert CallableRecord(dotted_path="telethon.sample.Widget", kind="class") in records
    assert CallableRecord(
        dotted_path="telethon.sample.Widget",
        kind="method",
        method_name="run",
    ) in records


def test_one_shot_notes_belong_to_real_commands():
    commands = {command.name: command for command in registry.discover_public_commands()}

    assert set(registry.ONE_SHOT_NOTES) <= set(commands)
    assert commands["disconnect"].note == registry.ONE_SHOT_NOTES["disconnect"]
    assert commands["get_me"].note == ""


def test_registry_public_shows_a_note_only_where_there_is_one(capsys):
    assert app.main(["registry", "public", "--output", "json"]) == 0

    listed = {(item["group"], item["command"]): item for item in json.loads(capsys.readouterr().out)}
    assert listed["base", "disconnect"]["note"] == registry.ONE_SHOT_NOTES["disconnect"]
    assert "note" not in listed["base", "connect"]


def test_help_marks_a_command_that_has_no_effect_in_a_single_run(capsys):
    with pytest.raises(SystemExit):
        app.build_parser().parse_args(["base", "disconnect", "--help"])

    # A fragment: argparse wraps the note across lines of the help page.
    assert "nothing to disconnect" in capsys.readouterr().out
