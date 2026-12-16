import argparse
import inspect

import pytest
from telethon.sessions import MemorySession
from telethon.tl import types

from telethon_cli import runtime
from telethon_cli.command_matrix import (
    LIVE_MODES,
    NON_LIVE_MODES,
    PUBLIC_COMMAND_MATRIX,
)
from telethon_cli.errors import CLIError
from telethon_cli.live_smoke import LIVE_HANDLER_KEYS, STATIC_LIVE_ARGS
from telethon_cli.registry import discover_public_commands


def _namespace(**overrides):
    values = {
        "api_id": None,
        "api_hash": None,
        "session": None,
        "password": None,
        "env_file": None,
    }
    values.update(overrides)
    return argparse.Namespace(**values)


def _command(spec):
    return type(
        "Command",
        (),
        {
            "name": spec.method_name,
            "dotted_path": "telethon.client.{}.{}".format(spec.group, spec.method_name),
        },
    )


@pytest.fixture(autouse=True)
def _clients_without_a_sender(monkeypatch):
    """This fake answers every attribute lookup, the Floodgate's own markers
    included; the gate is exercised where the sender is faked on a real
    client (test_floodgate.py)."""
    monkeypatch.setattr(runtime, "attach_rpc_gate", lambda *args, **kwargs: None)


class _MatrixClient:
    def __init__(self, session, api_id, api_hash):
        # A session object, as a real client has one: `account end-takeout`
        # reads whether it holds a takeout session before anything connects.
        self.session = MemorySession()
        self.api_id = api_id
        self.api_hash = api_hash
        self.connected = False
        self.disconnected = False
        self.calls = []

    async def connect(self):
        self.connected = True

    async def disconnect(self):
        self.disconnected = True

    async def is_user_authorized(self):
        return True

    async def get_me(self, input_peer=False):
        # What `auth start` answers with: the account, a real one (issue #34).
        return types.User(id=7, first_name="Matrix")

    def __getattr__(self, name):
        if name in runtime.NO_AUTO_CONNECT_METHODS:
            def _sync(*args, **kwargs):
                self.calls.append((name, args, kwargs))
                return {"name": name, "args": list(args), "kwargs": kwargs}

            return _sync

        async def _async(*args, **kwargs):
            self.calls.append((name, args, kwargs))
            return {"name": name, "args": list(args), "kwargs": kwargs}

        return _async


def test_public_command_matrix_covers_every_public_command_exactly_once():
    registry_keys = {(command.group, command.cli_name) for command in discover_public_commands()}
    matrix_keys = [spec.key for spec in PUBLIC_COMMAND_MATRIX]

    assert len(matrix_keys) == len(set(matrix_keys))
    assert set(matrix_keys) == registry_keys


def test_non_live_specs_have_reasons_and_live_specs_have_runner_coverage():
    live_keys = {spec.key for spec in PUBLIC_COMMAND_MATRIX if spec.mode in LIVE_MODES}
    handled_live_keys = set(STATIC_LIVE_ARGS) | set(LIVE_HANDLER_KEYS)

    for spec in PUBLIC_COMMAND_MATRIX:
        if spec.mode in NON_LIVE_MODES:
            assert spec.reason

    assert live_keys == handled_live_keys


@pytest.mark.parametrize(
    "spec",
    [spec for spec in PUBLIC_COMMAND_MATRIX if spec.mode in NON_LIVE_MODES],
    ids=lambda spec: "{}-{}".format(spec.group, spec.cli_name),
)
def test_non_live_commands_have_mocked_runtime_coverage(monkeypatch, tmp_path, spec):
    monkeypatch.chdir(tmp_path)
    created_clients = []

    def make_client(session, api_id, api_hash):
        client = _MatrixClient(session, api_id, api_hash)
        created_clients.append(client)
        return client

    monkeypatch.setattr(runtime, "TelegramClient", make_client)
    (command,) = [
        command for command in discover_public_commands()
        if (command.group, command.cli_name) == spec.key
    ]
    if command.note.startswith("refused") or command.name == "end_takeout":
        # Refused in a single run (issues #47, #48, #49), said by its note in
        # the registry: nothing connects, so nothing is sent. The call binds
        # first (issue #52), so every required parameter gets a stand-in.
        with pytest.raises(CLIError, match="Nothing was sent"):
            runtime.run_public_command(
                _namespace(api_id=100, api_hash="hash"), command, [],
                {parameter.name: "x" for parameter in command.signature.parameters.values()
                 if parameter.default is inspect.Parameter.empty})
        assert not any(client.connected for client in created_clients)
        return

    if spec.method_name == "sign_up":
        # Refused before a client exists while telethon refuses every sign-up
        # (issue #35): exit code 2 is what the command does.
        with pytest.raises(CLIError, match="cannot sign up"):
            runtime.run_public_command(
                _namespace(api_id=100, api_hash="hash"), _command(spec), [], {})
        assert created_clients == []
        return

    if spec.method_name == "build_reply_markup":
        # A static method needs no client (issue #36): the real one answers.
        assert runtime.run_public_command(
            _namespace(), _command(spec), [], {"buttons": None}) is None
        assert created_clients == []
        return

    result = runtime.run_public_command(
        _namespace(api_id=100, api_hash="hash"),
        _command(spec),
        [],
        {},
    )

    if spec.method_name == "start":
        # `auth start` answers with the account the session is signed in as,
        # not with the client telethon's method returns (issue #34).
        assert (result["authorized"], result["signed_in"], result["user"].id) == (True, False, 7)
    else:
        assert result["name"] == spec.method_name
    assert len(created_clients) == 1
    assert created_clients[0].disconnected is True
