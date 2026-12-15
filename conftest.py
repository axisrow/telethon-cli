"""Point test imports at the local src/ tree instead of the installed copy."""
import asyncio
import json
import sys
from pathlib import Path

import pytest
from telethon import TelegramClient
from telethon.sessions import MemorySession

sys.path.insert(0, str(Path(__file__).parent / "src"))


@pytest.fixture
def project_root(tmp_path, monkeypatch):
    """A throwaway project root (cwd + planted pyproject.toml)."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "pyproject.toml").write_text("", encoding="utf-8")
    return tmp_path


@pytest.fixture(autouse=True)
def isolated_user_config(tmp_path, monkeypatch):
    """Keeps os.environ-based flows away from the developer's real user config."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))


def _write_user_config(tmp_path, payload):
    config_dir = tmp_path / "xdg" / "telethon-cli"
    config_dir.mkdir(parents=True)
    path = config_dir / "config.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _user_config_environ(tmp_path, **extra):
    environ = {"XDG_CONFIG_HOME": str(tmp_path / "xdg")}
    environ.update(extra)
    return environ


def _returns(value):
    async def call(*args, **kwargs):
        return value

    return call


_CANCELLED = object()


class _FakeTransport:
    """Stands in for telethon's MTProtoSender: every dispatched request is
    recorded and answered from a script (a result, an exception, or a callable
    that takes the request)."""

    def __init__(self):
        self.answers = []
        self.requests = []
        self.created = []
        self.senders = []
        self.connect_error = None
        self.entity = None
        self.entity_error = None
        self.resolved = []
        self.input_peers = {}
        self.input_entities = []
        self.disconnected = False
        self.disconnect_error = None

    def send(self, request, ordered=False):
        self.requests.append(request)
        future = asyncio.get_running_loop().create_future()
        answer = self.answers.pop(0)
        if callable(answer):
            answer = answer(request)
        if answer is _CANCELLED:
            future.cancel()
        elif isinstance(answer, BaseException):
            future.set_exception(answer)
        else:
            future.set_result(answer)
        return future


@pytest.fixture
def transport(monkeypatch, tmp_path):
    """Routes the CLI onto a real TelegramClient whose sender is the fake.

    ``get_entity`` answers ``entity``. ``get_input_entity`` answers
    ``input_peers`` by the value it was asked with and keeps telethon's own
    resolution for everything else.
    """
    from telethon_cli import runtime

    monkeypatch.chdir(tmp_path)
    fake = _FakeTransport()

    async def connect():
        if fake.connect_error:
            raise fake.connect_error

    async def get_entity(entity):
        fake.resolved.append(entity)
        if fake.entity_error:
            raise fake.entity_error
        return fake.entity

    async def disconnect():
        fake.disconnected = True
        if fake.disconnect_error:
            raise fake.disconnect_error

    def make_client(session, api_id, api_hash, **options):
        # A real client keeps telethon's own request handling in the tested
        # path and yields its real sender for the connection-loss test; only
        # the session store and the sender are replaced.
        client = TelegramClient(MemorySession(), api_id, api_hash, **options)
        fake.senders.append(client._sender)
        client._sender = fake
        client.connect = connect
        client.is_user_authorized = _returns(True)
        client.get_entity = get_entity
        resolve_input_entity = client.get_input_entity

        async def get_input_entity(value):
            fake.input_entities.append(value)
            # Only a command's own flag values are scripted; a TL object has no hash.
            if isinstance(value, (int, str)) and value in fake.input_peers:
                return fake.input_peers[value]
            return await resolve_input_entity(value)

        client.get_input_entity = get_input_entity
        client.disconnect = disconnect
        fake.created.append((session, options))
        return client

    monkeypatch.setattr(runtime, "TelegramClient", make_client)
    return fake
