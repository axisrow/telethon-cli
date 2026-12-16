"""The session file is named the way telethon names it, everywhere (issue #51).

No network: the client is a fake whose session store is telethon's own
``SQLiteSession``, so the file it opens is the file a real client opens.
"""
import json
import os
from pathlib import Path

import pytest
from telethon.crypto import AuthKey
from telethon.sessions import SQLiteSession

from telethon_cli import app, runtime

# A name without an extension, with a dot, with the full suffix, and inside a
# directory with a dot: the cases of the issue.
NAMES = (
    "acct",
    "with.dot",
    "with.dot.session",
    "acct.session",
    "dir.with.dot/acct",
    "dir.with.dot/with.dot",
)
SIDEKICKS = ("-journal", "-shm", "-wal")


class _Client:
    """Telethon's session store and a fake network: what it opens is what a
    real client opens."""

    def __init__(self, session, api_id, api_hash, **_options):
        self.session = SQLiteSession(str(session))
        self.log_out_calls = 0

    async def connect(self):
        pass

    async def is_user_authorized(self):
        return bool(self.session.auth_key)

    async def log_out(self):
        """What telethon's ``log_out`` leaves behind: no session file."""
        self.log_out_calls += 1
        await self.disconnect()
        self.session.delete()  # a plain method, like the rest of the session store
        self.session = None
        return True

    async def disconnect(self):
        if self.session is not None:  # telethon: already logged out
            self.session.close()


@pytest.fixture(autouse=True)
def _no_gate(monkeypatch, tmp_path):
    """The fake has no sender for the Floodgate to wrap."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(runtime, "attach_rpc_gate", lambda *args, **kwargs: None)


@pytest.fixture
def directory(tmp_path):
    """Where the sessions live, one of them inside a directory with a dot."""
    directory = tmp_path / "sessions"
    (directory / "dir.with.dot").mkdir(parents=True)
    return directory


@pytest.fixture
def clients(monkeypatch):
    """The clients the CLI creates."""
    created = []

    def make_client(session, api_id, api_hash, **options):
        client = _Client(session, api_id, api_hash, **options)
        created.append(client)
        return client

    monkeypatch.setattr(runtime, "TelegramClient", make_client)
    return created


def _plant(directory, name, *, signed_in=True):
    """Opens the session the way telethon does and leaves the file behind,
    with an auth key when it is signed in. Returns the file telethon named."""
    session = SQLiteSession(str(directory / name))
    if signed_in:
        session.auth_key = AuthKey(data=os.urandom(256))
    session.save()
    session.close()
    return Path(session.filename)


def _files(directory):
    return sorted(
        str(path.relative_to(directory)) for path in directory.rglob("*") if path.is_file())


def _logout(capsys, session):
    code = app.main([
        "logout", "--session", str(session), "--api-id", "100", "--api-hash", "hash",
        "--output", "json",
    ])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


@pytest.mark.parametrize("signed_in", [True, False], ids=["signed-in", "empty"])
@pytest.mark.parametrize("name", NAMES)
def test_logout_finds_and_removes_the_file_telethon_opens(clients, capsys, directory, name, signed_in):
    """``with.dot`` is ``with.dot.session`` for telethon: logout used to
    answer ``logged_out: false`` for it and leave a signed-in session be."""
    session_file = _plant(directory, name, signed_in=signed_in)
    for sidekick in SIDEKICKS:
        Path(str(session_file) + sidekick).write_bytes(b"")

    code, out, err = _logout(capsys, directory / name)

    assert (code, err) == (0, "")
    assert json.loads(out) == {
        "authorized": False,
        "logged_out": True,
        "session": str(directory / name),
    }
    # Telegram is asked only for a session that is signed in; the files are gone.
    (client,) = clients
    assert client.log_out_calls == (1 if signed_in else 0)
    assert _files(directory) == []


def test_logout_is_idempotent_for_a_dotted_name(clients, capsys, directory):
    _plant(directory, "with.dot")
    _logout(capsys, directory / "with.dot")

    code, out, err = _logout(capsys, directory / "with.dot")

    assert (code, err) == (0, "")
    assert json.loads(out)["logged_out"] is False
    assert len(clients) == 1  # the second run created none
    assert _files(directory) == []


@pytest.mark.parametrize("name", NAMES)
def test_logout_without_a_session_creates_nothing(clients, capsys, directory, name):
    code, out, err = _logout(capsys, directory / name)

    assert (code, err) == (0, "")
    assert json.loads(out) == {
        "authorized": False,
        "logged_out": False,
        "session": str(directory / name),
    }
    assert clients == []
    assert _files(directory) == []


def test_logout_leaves_the_neighbours_of_a_dotted_name_alone(clients, capsys, directory):
    """A file called ``with.dot`` is not the session ``with.dot.session``, and
    neither are its own sidekicks: logout used to remove all four and leave
    the real session in place."""
    neighbours = ["with.dot", "with.dot-journal", "with.dot-shm", "with.dot-wal"]
    for neighbour in neighbours:
        (directory / neighbour).write_text("not a session", encoding="utf-8")
    _plant(directory, "with.dot")

    code, out, err = _logout(capsys, directory / "with.dot")

    assert (code, err) == (0, "")
    assert json.loads(out)["logged_out"] is True
    assert _files(directory) == sorted(neighbours)
    assert all(
        (directory / neighbour).read_text(encoding="utf-8") == "not a session"
        for neighbour in neighbours)


def test_a_file_of_the_sessions_name_is_no_session(clients, capsys, directory):
    """Without ``acct.session`` a file called ``acct`` is not a session
    either: no client is created for it, so nothing connects and nothing is
    removed."""
    for name in ("acct", "acct-journal"):
        (directory / name).write_text("not a session", encoding="utf-8")

    code, out, err = _logout(capsys, directory / "acct")

    assert (code, err) == (0, "")
    assert json.loads(out)["logged_out"] is False
    assert clients == []
    assert _files(directory) == ["acct", "acct-journal"]
