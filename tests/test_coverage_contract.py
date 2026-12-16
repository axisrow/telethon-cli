"""The coverage contract with telethon (issue #10).

Every public method of ``TelegramClient`` is exactly one CLI command and every
one of its parameters is exactly one flag. The surface is computed here by its
own reflection rather than through the registry, so a gap cannot hide behind a
helper the two would share.
"""
import argparse
import importlib
import inspect

import telethon
from telethon import TelegramClient
from telethon.client.telegrambaseclient import TelegramBaseClient
from telethon.sessions import MemorySession, SQLiteSession

from telethon_cli import registry
from telethon_cli.app import build_parser
from telethon_cli.config import (
    CONSTRUCTOR_PARAM_STATUS,
    ENV_KEY_ALIASES,
    USER_CONFIG_ENV_KEYS,
    _CLIENT_ARGUMENTS,
)
from telethon_cli.settings import USER_CONFIG_KEYS

# The only commands that are not a method of the client: hand-written writes,
# each with the reason it exists.
CURATED_COMMANDS = {
    "add_member": "telethon_cli.chats.add_member",  # a basic-group write telethon has no method for
    "export_invite": "telethon_cli.chats.export_invite",  # same for the invite link
}
# Parameters without a flag of their own, each with the reason.
FLAG_EXCEPTIONS = {
    ("send_file", "kwargs"): "forwarded through --kwargs-json",
}
# Method parameters that own a client flag, each with the reason. For that
# command the connection reads the value from the environment instead.
KNOWN_FLAG_COLLISIONS = {
    ("set_proxy", "--proxy"): "predates the client flag; the connection reads TG_PROXY",
    ("conversation", "--timeout"): "the method's own per-reply timeout; the connection timeout comes from TG_TIMEOUT",
}
# Flags every command parser adds for itself: a parameter of the same name
# would keep argparse from building the parser at all.
RESERVED_FLAGS = (
    "--output", "--args-json", "--args-file", "--kwargs-json", "--kwargs-file",
    "--no-auto-login",  # the mode flag of every public command (issue #32)
)
PARAM_PREFIX = "param_"


def telethon_surface(client_cls=TelegramClient):
    """name -> (defining class, signature) of every public method of ``client_cls``.

    Walks the MRO most derived first, so the class recorded for a name is the
    one ``getattr`` reaches. The member is read off ``client_cls`` itself, not
    out of the class ``__dict__``: a raw ``staticmethod`` descriptor is not
    callable on Python before 3.10 (issue #57).
    """
    owners = {}
    for cls in inspect.getmro(client_cls):
        for name, member in cls.__dict__.items():
            if name.startswith("_") or isinstance(member, property):
                continue
            owners.setdefault(name, cls)

    surface = {}
    for name, cls in owners.items():
        member = getattr(client_cls, name)
        if callable(member):
            surface[name] = (cls, inspect.signature(member))
    return surface


def declared_signatures():
    """name -> signature of every command, read from telethon or, for a curated
    command, from the function it names; never from the registry."""
    signatures = {name: signature for name, (_cls, signature) in telethon_surface().items()}
    for name, dotted_path in CURATED_COMMANDS.items():
        module_name, _, attr = dotted_path.rpartition(".")
        signatures[name] = inspect.signature(getattr(importlib.import_module(module_name), attr))
    return signatures


def mapped_parameters(signature):
    """Parameter names a signature maps to flags: positional and keyword-only, without ``self``."""
    return {
        name
        for name, parameter in signature.parameters.items()
        if name not in ("self", "cls")
        and parameter.kind in (parameter.POSITIONAL_OR_KEYWORD, parameter.KEYWORD_ONLY)
    }


def coverage_gaps(surface, commands):
    """What is missing on each side, by method name. ``CURATED_COMMANDS`` are
    the only commands allowed without a method of the client."""
    names = [command.name for command in commands]
    return {
        "missing": sorted(set(surface) - set(names)),
        "extra": sorted(set(names) - set(surface) - set(CURATED_COMMANDS)),
        "missing curated": sorted(set(CURATED_COMMANDS) - set(names)),
        "duplicated": sorted({name for name in names if names.count(name) > 1}),
    }


def contract_report(surface, commands):
    gaps = coverage_gaps(surface, commands)
    return "telethon {}: {!r}".format(telethon.__version__, gaps)


def command_parsers():
    """(group, cli name) -> parser of every public command, from the real parser."""
    parsers = {}
    for top_action in build_parser()._actions:
        if not isinstance(top_action, argparse._SubParsersAction):
            continue
        for group, group_parser in top_action.choices.items():
            for group_action in group_parser._actions:
                if isinstance(group_action, argparse._SubParsersAction):
                    for cli_name, command_parser in group_action.choices.items():
                        parsers[(group, cli_name)] = command_parser
    return parsers


def test_every_public_method_is_exactly_one_command():
    surface = telethon_surface()
    commands = registry.discover_public_commands()

    assert not any(coverage_gaps(surface, commands).values()), contract_report(surface, commands)


def test_command_points_at_the_effective_definition():
    surface = telethon_surface()
    for command in registry.discover_public_commands():
        if command.name in CURATED_COMMANDS:
            assert (command.dotted_path, command.write) == (CURATED_COMMANDS[command.name], True), command.name
            continue

        owner = surface[command.name][0]
        assert command.dotted_path == "{}.{}.{}".format(owner.__module__, owner.__name__, command.name), command.name
        assert command.write is False, command.name


def test_every_parameter_is_exactly_one_flag():
    parsers = command_parsers()
    signatures = declared_signatures()
    for command in registry.discover_public_commands():
        actions = [action for action in parsers[(command.group, command.cli_name)]._actions
                   if action.dest.startswith(PARAM_PREFIX)]
        # One action per parameter, named after it.
        assert len({action.dest for action in actions}) == len(actions), command.cli_name
        for action in actions:
            assert action.option_strings == ["--" + action.dest[len(PARAM_PREFIX):].replace("_", "-")], (
                command.cli_name, action.dest)

        expected = mapped_parameters(signatures[command.name])
        expected -= {parameter for method, parameter in FLAG_EXCEPTIONS if method == command.name}
        assert {action.dest[len(PARAM_PREFIX):] for action in actions} == expected, command.cli_name


def test_flag_collisions_are_the_declared_ones():
    client_flags = {flag for flag, _options in _CLIENT_ARGUMENTS}
    parsers = command_parsers()
    signatures = declared_signatures()
    for command in registry.discover_public_commands():
        flags = {"--" + name.replace("_", "-") for name in mapped_parameters(signatures[command.name])}

        assert not flags & set(RESERVED_FLAGS), "the parser would not build: " + command.cli_name
        assert flags & client_flags == {
            flag for method, flag in KNOWN_FLAG_COLLISIONS if method == command.name
        }, command.cli_name

    # For the command whose parameter owns --proxy, that flag is the parameter's
    # and the client flag is not there.
    set_proxy = parsers[("base", "set-proxy")]
    assert [action.dest for action in set_proxy._actions if "--proxy" in action.option_strings] == ["param_proxy"]


class _StoryMixin:
    """Stands for a mixin a telethon upgrade adds."""

    __module__ = "telethon.client.stories"

    async def send_story(self, entity, media):
        """Posts a story."""


class _SyntheticClient(_StoryMixin, TelegramClient):
    pass


def test_new_mixin_becomes_a_command_and_a_gap_is_reported(monkeypatch):
    monkeypatch.setattr(registry, "TelegramClient", _SyntheticClient)
    registry.discover_public_commands.cache_clear()
    try:
        commands = registry.discover_public_commands()
    finally:
        registry.discover_public_commands.cache_clear()

    story = [command for command in commands if command.name == "send_story"]
    assert [(command.group, command.cli_name) for command in story] == [("stories", "send-story")]

    surface = telethon_surface(_SyntheticClient)
    assert not any(coverage_gaps(surface, commands).values()), contract_report(surface, commands)

    # Without the command, as while a new method is not exposed yet, the gap is named.
    gaps = coverage_gaps(surface, [command for command in commands if command.name != "send_story"])
    assert gaps["missing"] == ["send_story"]


class _MarkupMixin:
    """Stands for a static or class method a telethon upgrade adds (issue #57)."""

    __module__ = "telethon.client.markup"

    @staticmethod
    def build_markup(buttons):
        """Builds a reply markup."""

    @classmethod
    def default_markup(cls, rows):
        """The default reply markup."""


class _MarkupClient(_MarkupMixin, TelegramClient):
    pass


def test_static_and_class_methods_are_commands_without_a_self_flag(monkeypatch):
    monkeypatch.setattr(registry, "TelegramClient", _MarkupClient)
    registry.discover_public_commands.cache_clear()
    try:
        commands = registry.discover_public_commands()
    finally:
        registry.discover_public_commands.cache_clear()

    special = {
        command.name: command
        for command in commands
        if command.name in ("build_markup", "default_markup")
    }
    # The explicit presence is the regression: on Python < 3.10 the raw
    # staticmethod descriptor is not callable, the command vanished, and the
    # surface check repeated the same mistake and stayed green (issue #57).
    assert sorted(special) == ["build_markup", "default_markup"]
    assert {command.group for command in special.values()} == {"markup"}
    # The signature comes from the attribute the client exposes: no self/cls flag.
    assert list(special["build_markup"].signature.parameters) == ["buttons"]
    assert list(special["default_markup"].signature.parameters) == ["rows"]

    surface = telethon_surface(_MarkupClient)
    assert not any(coverage_gaps(surface, commands).values()), contract_report(surface, commands)


# --- what is not a method: the constructor and the properties (issue #13) ----
#
# A new parameter or property upstream is red until it has a status here:
# "flag --x / TG_X" for one the CLI exposes, "excluded: <reason>" for one it
# deliberately leaves alone.


def public_properties(client_cls=TelegramClient):
    """Names of the public properties of ``client_cls``, by its own reflection."""
    return {
        name
        for cls in inspect.getmro(client_cls)
        for name, member in cls.__dict__.items()
        if not name.startswith("_") and isinstance(member, property)
    }


def test_every_constructor_parameter_has_a_status():
    parameters = set(inspect.signature(TelegramBaseClient.__init__).parameters) - {"self"}

    assert set(CONSTRUCTOR_PARAM_STATUS) == parameters


def test_every_public_property_has_a_status():
    assert set(registry.PROPERTY_STATUS) == public_properties()


def test_exposed_status_names_a_real_flag_and_variable():
    client_flags = {flag: options["dest"] for flag, options in _CLIENT_ARGUMENTS}
    for status in list(CONSTRUCTOR_PARAM_STATUS.values()) + list(registry.PROPERTY_STATUS.values()):
        if not status.startswith("flag "):
            assert status.startswith("excluded: ") and len(status) > len("excluded: "), status
            continue

        flag, _separator, variable = status[len("flag "):].partition(" / ")
        assert client_flags.get(flag, "").replace("_", "-") == flag[len("--"):], status
        assert variable in ENV_KEY_ALIASES, status
        assert variable in USER_CONFIG_ENV_KEYS.values(), status


def test_user_config_accepts_exactly_the_client_settings():
    assert set(USER_CONFIG_KEYS) == set(USER_CONFIG_ENV_KEYS)


# --- the private names the issue 27 shutdown guard reads ---------------------
#
# `runtime._disconnect` skips telethon's state save for a client whose
# message box is empty (issue #27), through two private names. A build that
# renames them would fall back to telethon's own save — the wipe — silently;
# this pin is what turns that red in the daily coverage job.


def test_the_update_state_guard_names_exist_in_telethon():
    client = TelegramClient(MemorySession(), 1, "hash")

    assert callable(client._message_box.is_empty)
    assert callable(client._save_states_and_entities)


# --- the private name the issue 45 download guard reads -----------------------
#
# `runtime._refuse_unusable_download_arguments` reads a file location with
# telethon's own check, before a client exists and before `download_file`
# opens its output file. A build that renames it would silently lose that
# early check and leave telethon's, which runs after the file was emptied.


def test_the_download_guard_name_exists_in_telethon():
    assert callable(telethon.utils._get_file_info)


# --- the name of a session's file ----------------------------------------------
#
# `runtime` finds and removes a session's file by telethon's own rule for a
# session given as text (issue #51): `SQLiteSession` appends `.session` unless
# the name already ends with it. A build that names the file differently would
# leave the real file behind, or remove a neighbour: this pin is what turns
# that red in the daily coverage job.


def test_the_session_file_is_the_one_sqlitesession_opens(tmp_path):
    from telethon_cli import runtime

    (tmp_path / "dir.with.dot").mkdir()
    for name in ("session", "with.dot", "with.dot.session", ".session", "dir.with.dot/with.dot"):
        session = SQLiteSession(str(tmp_path / name))
        session.close()

        assert session.filename == str(runtime._session_db_path(tmp_path / name))
