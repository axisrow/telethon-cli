"""A method branch the installed telethon cannot run (issue #11).

telethon 1.46.0's ``edit_folder`` sends ``folders.DeleteFolderRequest``, which
that build lacks. The tests run telethon's real method on a fake authorized
client, without network.
"""
import argparse

import pytest
from telethon.client.dialogs import DialogMethods
from telethon.tl import types

from telethon_cli import runtime
from telethon_cli.errors import CLIError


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
