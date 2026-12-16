"""A method the installed telethon cannot run (issues #11 and #35).

telethon 1.46.0's ``edit_folder`` sends ``folders.DeleteFolderRequest``, which
that build lacks, and its ``sign_up`` raises for every call. The tests run
telethon's real methods on a fake authorized client, without network.
"""
import argparse
import asyncio
import inspect
import json
import re

import pytest
import telethon
from telethon import TelegramClient
from telethon.client.auth import AuthMethods
from telethon.client.dialogs import DialogMethods
from telethon.tl import types

from telethon_cli import app, registry, runtime
from telethon_cli.errors import CLIError
from telethon_cli.serialization import NO_EFFECT_FLAGS, flag_hint


class _EditFolderClient:
    """An authorized client that carries telethon's real edit_folder."""

    edit_folder = DialogMethods.edit_folder

    def __init__(self, session, api_id, api_hash):
        self.created.append(self)

    created = []

    async def connect(self):
        pass

    async def disconnect(self):
        self.disconnected = True

    async def is_user_authorized(self):
        return True

    async def get_input_entity(self, entity):
        return types.InputPeerSelf()

    async def __call__(self, request):
        return request


@pytest.fixture(autouse=True)
def _fake_client(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    _EditFolderClient.created = []
    monkeypatch.setattr(runtime, "TelegramClient", _EditFolderClient)
    monkeypatch.setattr(runtime, "attach_rpc_gate", lambda *args, **kwargs: None)


def _edit_folder(**kwargs):
    return runtime.run_public_command(
        argparse.Namespace(api_id=100, api_hash="hash", session=None, password=None, env_file=None),
        argparse.Namespace(
            name="edit_folder",
            dotted_path="telethon.client.dialogs.DialogMethods.edit_folder",
        ),
        [],
        kwargs,
    )


def test_edit_folder_unpack_is_refused_before_a_client_exists():
    # The method would raise AttributeError after connecting.
    with pytest.raises(CLIError, match="--unpack"):
        _edit_folder(unpack=1)

    assert _EditFolderClient.created == []


def test_edit_folder_entity_and_folder_still_run():
    result = _edit_folder(entity="me", folder=1)

    # telethon's real edit_folder built its request and sent it through the fake.
    assert type(result).__name__ == "EditPeerFoldersRequest"
    assert _EditFolderClient.created[0].disconnected is True


def test_edit_folder_unpack_runs_once_telethon_has_the_request(monkeypatch):
    class _DeleteFolderRequest:
        def __init__(self, folder_id):
            self.folder_id = folder_id

    # Stands for a telethon build that ships the request.
    monkeypatch.setattr(
        runtime.functions.folders, "DeleteFolderRequest", _DeleteFolderRequest, raising=False)

    assert isinstance(_edit_folder(unpack=1), _DeleteFolderRequest)


# --- said before the call: the registration, and the flags without an effect (issue #35) ---


def _namespace():
    return argparse.Namespace(api_id=100, api_hash="hash", session=None, password=None, env_file=None)


def _signs_up(self, code, first_name, last_name="", *, phone=None, phone_code_hash=None):
    """Stands for a telethon build that signs up: it gets as far as the client."""
    return types.User(id=7, first_name=first_name)


def test_sign_up_is_refused_before_a_client_exists(capsys):
    code = app.main([
        "auth", "sign-up", "--code", "12345", "--first-name", "New",
        "--api-id", "100", "--api-hash", "hash", "--output", "json"])
    captured = capsys.readouterr()

    # Not a traceback after a connection: the reason, and the way in.
    assert (code, captured.out) == (2, "")
    assert "cannot sign up for Telegram" in captured.err and "telethon-cli login" in captured.err
    assert _EditFolderClient.created == []


def test_the_installed_telethon_refuses_every_sign_up():
    """What the refusal reads: `sign_up` raises before it asks the client for anything."""
    assert runtime.sign_up_refused_upstream()
    with pytest.raises(ValueError, match="cannot sign up"):
        asyncio.run(AuthMethods.sign_up(object(), "12345", "New"))


def test_sign_up_runs_once_telethon_signs_up(monkeypatch):
    """The refusal is not unconditional: it goes by itself with a build that signs up."""
    class _SigningUpClient(_EditFolderClient):
        sign_up = _signs_up

    monkeypatch.setattr(telethon.TelegramClient, "sign_up", _signs_up)
    monkeypatch.setattr(runtime, "TelegramClient", _SigningUpClient)

    assert not runtime.sign_up_refused_upstream()
    result = runtime.run_public_command(
        _namespace(),
        argparse.Namespace(name="sign_up", dotted_path="telethon.client.auth.AuthMethods.sign_up"),
        [], {"code": "12345", "first_name": "New"})

    assert result.id == 7 and len(_EditFolderClient.created) == 1


def test_the_notes_say_what_the_installed_telethon_cannot_do(capsys):
    assert app.main(["registry", "public", "--output", "json"]) == 0
    listed = {(item["group"], item["command"]): item for item in json.loads(capsys.readouterr().out)}

    assert "refuses every sign-up" in listed["auth", "sign-up"]["note"]
    assert "`--unpack` cannot run" in listed["dialogs", "edit-folder"]["note"]
    assert "note" not in listed["auth", "sign-in"]

    for command_line in (["auth", "sign-up"], ["dialogs", "edit-folder"]):
        with pytest.raises(SystemExit):
            app.build_parser().parse_args([*command_line, "--help"])
        # One line of it however argparse wraps the page.
        assert "exits 2 before a client exists" in " ".join(capsys.readouterr().out.split())


def test_the_notes_go_with_the_refusals_once_telethon_can_run_it(monkeypatch):
    monkeypatch.setattr(telethon.TelegramClient, "sign_up", _signs_up)
    monkeypatch.setattr(
        runtime.functions.folders, "DeleteFolderRequest", type("DeleteFolderRequest", (), {}),
        raising=False)
    registry.discover_public_commands.cache_clear()
    try:
        notes = {command.name: command.note for command in registry.discover_public_commands()}
    finally:
        registry.discover_public_commands.cache_clear()

    assert (notes["sign_up"], notes["edit_folder"]) == ("", "")


@pytest.mark.parametrize("command_line, flag, said", [
    (["auth", "send-code-request"], "--force-sms", "deprecated"),
    (["auth", "start"], "--force-sms", "deprecated"),
    (["auth", "start"], "--first-name", "for the sign-up, which telethon 1.46.0 refuses"),
    (["auth", "start"], "--last-name", "for the sign-up, which telethon 1.46.0 refuses"),
    (["chats", "iter-participants"], "--aggressive", "does nothing"),
    (["chats", "get-participants"], "--aggressive", "does nothing"),
    (["messages", "forward-messages"], "--as-album", "does nothing"),
    (["uploads", "send-file"], "--allow-cache", "does nothing"),
    (["uploads", "upload-file"], "--use-cache", "does nothing"),
    (["auth", "send-code-request"], "---retry-count", "not a retry setting"),
])
def test_help_says_it_next_to_a_flag_telethon_keeps_without_using(command_line, flag, said, capsys):
    with pytest.raises(SystemExit):
        app.build_parser().parse_args([*command_line, "--help"])
    page = capsys.readouterr().out

    # The flag is still there, for the coverage, and its line says what it is.
    assert flag in page
    line = page[page.rindex(flag):]
    assert said in line[:300]
    assert "developer mode" not in line[:300]


def test_every_flag_said_to_have_no_effect_is_a_parameter_of_a_command():
    """The table cannot rot on a rename: each of its names is a flag today."""
    parameters = {
        name
        for command in registry.discover_public_commands()
        for name in command.signature.parameters
    }

    assert set(NO_EFFECT_FLAGS) <= parameters


def _telethon_says_it_has_no_effect(parameter):
    """Whether telethon's own documentation of the installed build still marks
    the parameter as one it does not use."""
    for _name, member in inspect.getmembers(TelegramClient, inspect.isfunction):
        if parameter not in inspect.signature(member).parameters:
            continue
        lines = (inspect.getdoc(member) or "").splitlines()
        for index, line in enumerate(lines):
            if re.match(r"\s*{}\s*\(".format(re.escape(parameter)), line):
                # Its paragraph: up to the next parameter or blank line.
                paragraph = [line]
                for follow in lines[index + 1:]:
                    if not follow.strip() or re.match(r"\s{0,12}\w+ \(", follow):
                        break
                    paragraph.append(follow)
                if re.search(r"does nothing|no longer has any effect|has been deprecated",
                             " ".join(paragraph), re.IGNORECASE):
                    return True
    return False


@pytest.mark.parametrize("parameter", ["aggressive", "force_sms", "as_album", "allow_cache", "use_cache"])
def test_telethon_itself_still_says_the_parameter_has_no_effect(parameter):
    # A build that gives the parameter its effect back turns this red: the
    # entry must go (README, "What Telethon 1.46.0 cannot do").
    assert _telethon_says_it_has_no_effect(parameter)


def test_use_cache_is_not_advertised_as_something_to_bring_in_developer_mode():
    """It does nothing, so how a class could be brought is no advice."""
    assert flag_hint("use_cache", type) == "telethon 1.46.0 does nothing with it, whatever is given"
    assert flag_hint("force_sms", bool) == "true or false; deprecated by telethon 1.46.0: the code is not sent as an SMS"
