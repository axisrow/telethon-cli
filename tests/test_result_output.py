"""What a result tells: a page with its total, attached fields, items as they
arrive (issues #46 and #56).

Without network: telethon's real methods run on the scripted sender of the
``transport`` fixture and return telethon's real result types. Every check
reads the final JSON the command printed.
"""
import argparse
import asyncio
import datetime
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
from telethon import TelegramClient, errors
from telethon.requestiter import RequestIter
from telethon.sessions import MemorySession
from telethon.tl import custom, types

from telethon_cli import app, runtime, serialization

DATE = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)
CLIENT_FLAGS = ("--api-id", "12345", "--api-hash", "0123456789abcdef0123456789abcdef")
CHANNEL_ID = 1234
CHANNEL = -(10**12 + CHANNEL_ID)
CHANNEL_PEER = types.InputPeerChannel(CHANNEL_ID, 777)
MEMBER_ID = 9000000001
MEMBER_PEER = types.InputPeerUser(MEMBER_ID, 555)
_NAMESPACE = argparse.Namespace(api_id=100, api_hash="hash", session=None, password=None, env_file=None)
_ITER_MESSAGES = type(
    "Command", (), {"name": "iter_messages", "dotted_path": "telethon.client.messages.MessageMethods.iter_messages"})


def _run(capsys, *arguments):
    code = app.main([*arguments, *CLIENT_FLAGS])
    captured = capsys.readouterr()
    assert (code, captured.err) == (0, "")
    return json.loads(captured.out)


def _message(message_id):
    return types.Message(id=message_id, peer_id=types.PeerUser(1), date=DATE, message="m{}".format(message_id))


def _slice(count, *messages):
    return types.messages.MessagesSlice(
        count=count, messages=list(messages), chats=[], users=[], topics=[])


# --- a page carries its total (issue #46) ------------------------------------


@pytest.mark.parametrize("output, expected", [
    ("json", []),
    ("text", []),
    ("full", {"items": [], "total": 42}),
])
def test_an_empty_page_with_limit_0_keeps_the_total_in_full_only(transport, capsys, output, expected):
    transport.input_peers = {"me": types.InputPeerSelf()}
    transport.answers = [_slice(42)]

    printed = _run(capsys, "messages", "get-messages", "--entity", "me", "--limit", "0", "--output", output)

    assert printed == expected
    # One probe for the total, whatever the format.
    assert len(transport.requests) == 1


def _channel_full(participants_count):
    return types.messages.ChatFull(
        full_chat=types.ChannelFull(
            id=CHANNEL_ID, about="", read_inbox_max_id=0, read_outbox_max_id=0, unread_count=0,
            chat_photo=types.ChatPhotoEmpty(), notify_settings=types.PeerNotifySettings(),
            bot_info=[], pts=0, participants_count=participants_count),
        chats=[], users=[])


# The four pages of issue #46 that `--limit 0` answered with a bare `[]`:
# what each asks for is what Telegram answers the count with. A numeric
# `--entity` reaches the client as a number, so the session answers to both.
LIMIT_ZERO = [
    ("messages", "get-messages", "me", ["me"], types.InputPeerSelf(), _slice(42), 42),
    ("dialogs", "get-dialogs", None, [], None,
     types.messages.DialogsSlice(count=39, dialogs=[], messages=[], chats=[], users=[]), 39),
    ("chats", "get-participants", str(CHANNEL), [CHANNEL, str(CHANNEL)], CHANNEL_PEER,
     _channel_full(42), 42),
    ("chats", "get-profile-photos", str(MEMBER_ID), [MEMBER_ID, str(MEMBER_ID)], MEMBER_PEER,
     types.photos.PhotosSlice(count=42, photos=[], users=[]), 42),
]


@pytest.mark.parametrize(
    "group, command, entity, keys, peer, answer, total", LIMIT_ZERO,
    ids=[command for _g, command, *_ in LIMIT_ZERO])
def test_the_four_pages_limit_0_reads_the_count_of(
        transport, capsys, group, command, entity, keys, peer, answer, total):
    transport.input_peers = {key: peer for key in keys}
    transport.answers = [answer] * 2
    arguments = (group, command) + (("--entity", entity) if entity else ()) + ("--limit", "0")

    bare = _run(capsys, *arguments, "--output", "json")
    full = _run(capsys, *arguments, "--output", "full")

    assert bare == []
    assert full == {"items": [], "total": total}


def _old_page():
    """Two messages whose ids are not above the limit asked for: telethon then
    knows, from the answer alone, that the history is at its end."""
    return _slice(42, _message(3), _message(2))


def test_a_page_keeps_the_total_telegram_reported_next_to_its_items(transport, capsys):
    transport.input_peers = {"me": types.InputPeerSelf()}
    transport.answers = [_old_page()] * 2
    arguments = ("messages", "get-messages", "--entity", "me", "--limit", "3")

    page = _run(capsys, *arguments, "--output", "full")
    # The default is what it was: the bare array.
    bare = _run(capsys, *arguments, "--output", "json")

    assert [item["id"] for item in page["items"]] == [3, 2]
    assert page["total"] == 42  # not 2, the length of the list
    assert [item["id"] for item in bare] == [3, 2]
    assert page["items"] == bare


def test_an_iterator_reports_its_total_like_a_page_does(transport, capsys):
    """`iter-*` used to be drained into a bare list before the serializer saw
    it; telethon's own `collect()` keeps the total the iterator learned."""
    transport.input_peers = {"me": types.InputPeerSelf()}
    transport.answers = [_old_page()] * 2
    arguments = ("messages", "iter-messages", "--entity", "me", "--limit", "2")

    page = _run(capsys, *arguments, "--output", "full")
    bare = _run(capsys, *arguments, "--output", "json")

    assert [item["id"] for item in page["items"]] == [3, 2]
    assert page["total"] == 42
    assert [item["id"] for item in bare] == [3, 2]


def test_a_single_answer_by_id_is_an_object_in_every_format(transport, capsys):
    transport.input_peers = {"me": types.InputPeerSelf()}
    # The message by its id, then the answer to telethon's own check that the
    # message belongs to `me`.
    transport.answers = [
        types.messages.Messages(messages=[_message(5)], chats=[], users=[], topics=[]),
        [types.User(id=1, access_hash=1)],
    ] * 2
    arguments = ("messages", "get-messages", "--entity", "me", "--ids", "5")

    full = _run(capsys, *arguments, "--output", "full")
    bare = _run(capsys, *arguments, "--output", "json")

    assert full == bare
    assert full["id"] == 5
    assert "items" not in full and "total" not in full


def test_a_plain_list_stays_an_array():
    messages = [_message(9), _message(8)]

    assert serialization.serialize_result(messages, full=True) == [
        serialization.serialize_result(message) for message in messages]
    assert serialization.serialize_result((1, 2), full=True) == [1, 2]
    assert serialization.serialize_result([1, {"total": 3}], full=True) == [1, {"total": 3}]


class _NeverATotal(RequestIter):
    """A request iterator that learns no total, as telethon's iterators do not
    before their first answer."""

    async def _init(self, numbers):
        self.buffer.extend(numbers)
        return True

    async def _load_next_chunk(self):
        return True


def test_an_iterator_without_a_total_says_null_and_never_the_length():
    collected = asyncio.run(runtime._maybe_await(_NeverATotal(None, 3, numbers=[1, 2, 3])))

    assert list(collected) == [1, 2, 3]
    assert serialization.serialize_result(collected, full=True) == {"items": [1, 2, 3], "total": None}


# --- what telethon attaches to the items (issue #46) ------------------------


def _dialog_answer():
    user = types.User(id=5, access_hash=555, first_name="Ann")
    dialog = types.Dialog(
        peer=types.PeerUser(5), top_message=9, read_inbox_max_id=0, read_outbox_max_id=0,
        unread_count=3, unread_mentions_count=1, unread_reactions_count=0, unread_poll_votes_count=0,
        notify_settings=types.PeerNotifySettings(), pinned=True, folder_id=1)
    return types.messages.Dialogs(dialogs=[dialog], messages=[_message(9)], chats=[], users=[user])


def test_a_dialog_tells_its_id_folder_and_unread_counts_in_full(transport, capsys):
    transport.answers = [_dialog_answer()] * 2
    arguments = ("dialogs", "get-dialogs", "--limit", "1")

    (dialog,) = _run(capsys, *arguments, "--output", "full")["items"]
    (bare,) = _run(capsys, *arguments, "--output", "json")

    assert (dialog["_"], dialog["id"], dialog["name"]) == ("Dialog", 5, "Ann")
    assert (dialog["pinned"], dialog["folder_id"], dialog["archived"]) == (True, 1, True)
    assert (dialog["unread_count"], dialog["unread_mentions_count"]) == (3, 1)
    assert (dialog["is_user"], dialog["is_group"], dialog["is_channel"]) == (True, False, False)
    # The default is what it was.
    assert sorted(bare) == ["_", "date", "draft", "entity", "message", "name"]


def _participants(count, *participants):
    return types.channels.ChannelParticipants(
        participants=list(participants),
        chats=[],
        users=[types.User(id=5, access_hash=555, first_name="Ann")],
        count=count,
    )


def test_a_participant_carries_its_role_in_the_chat_in_full(transport, capsys):
    transport.input_peers = {CHANNEL: CHANNEL_PEER}
    role = types.ChannelParticipant(user_id=5, date=DATE, rank="vip")
    transport.answers = [_participants(42, role), _participants(42)] * 2
    arguments = ("chats", "get-participants", "--entity", str(CHANNEL), "--limit", "2")

    (user,) = _run(capsys, *arguments, "--output", "full")["items"]
    (bare,) = _run(capsys, *arguments, "--output", "json")

    assert user["participant"] == {
        "_": "ChannelParticipant", "user_id": 5, "date": "2026-01-01 00:00:00+00:00",
        "rank": "vip", "subscription_until_date": None,
    }
    # The default is what it was: the user alone, without the role.
    assert "participant" not in bare
    assert bare["id"] == 5


def test_an_empty_participant_page_keeps_the_count_in_full(transport, capsys):
    transport.input_peers = {CHANNEL: CHANNEL_PEER}
    transport.answers = [_participants(42)]

    page = _run(capsys, "chats", "get-participants", "--entity", str(CHANNEL), "--limit", "2", "--output", "full")

    assert page == {"items": [], "total": 42}


def _bot_results(*results, next_offset=None):
    return types.messages.BotResults(
        query_id=7, results=list(results), cache_time=300, users=[], next_offset=next_offset)


def test_inline_results_tell_the_next_offset_and_the_rest_of_the_answer_in_full(transport, capsys):
    transport.input_peers = {"qa_bot": MEMBER_PEER}
    result = types.BotInlineResult(
        id="1", type="article", send_message=types.BotInlineMessageText(message="hi"), title="T")
    transport.answers = [_bot_results(result, next_offset="20")] * 2
    arguments = ("bots", "inline-query", "--bot", "qa_bot", "--query", "hi")

    full = _run(capsys, *arguments, "--output", "full")
    bare = _run(capsys, *arguments, "--output", "json")

    assert [item["attributes"]["title"] for item in full["items"]] == ["T"]
    assert (full["query_id"], full["cache_time"], full["next_offset"]) == (7, 300, "20")
    assert full["result"]["next_offset"] == "20"  # the original answer, as Telegram sent it
    assert len(bare) == 1 and isinstance(bare, list)


def test_an_empty_inline_page_is_an_empty_array_or_an_empty_object_with_the_cursor(
        transport, capsys):
    transport.input_peers = {"qa_bot": MEMBER_PEER}
    transport.answers = [_bot_results()] * 2
    arguments = ("bots", "inline-query", "--bot", "qa_bot", "--query", "hi")

    full = _run(capsys, *arguments, "--output", "full")
    bare = _run(capsys, *arguments, "--output", "json")

    assert bare == []
    assert full["items"] == []
    assert (full["query_id"], full["next_offset"]) == (7, None)


def _permissions(participant):
    return custom.ParticipantPermissions(participant, chat=False)


# Every trait telethon's ParticipantPermissions computes.
_TRAITS = [
    "add_admins", "anonymous", "ban_users", "change_info", "delete_messages", "edit_messages",
    "has_default_permissions", "has_left", "invite_users", "is_admin", "is_banned", "is_creator",
    "manage_call", "pin_messages", "post_messages",
]


def test_permissions_are_told_by_what_they_mean_in_full():
    """`get-permissions` returns Telethon's own object: its computed traits are properties, not fields."""
    admin = types.ChannelParticipantAdmin(
        user_id=5, promoted_by=1, date=DATE, admin_rights=types.ChatAdminRights(pin_messages=True))
    plain = types.ChannelParticipant(user_id=6, date=DATE)

    def rendered(participant):
        return json.loads(serialization.render_output(_permissions(participant), "full"))["attributes"]

    assert (rendered(admin)["is_admin"], rendered(admin)["is_creator"]) == (True, False)
    # A right the administrator was not given is what Telethon keeps for it: unset.
    assert (rendered(admin)["pin_messages"], rendered(admin)["ban_users"]) == (True, None)
    assert (rendered(plain)["is_admin"], rendered(plain)["has_default_permissions"]) == (False, True)
    assert sorted(rendered(admin)) == sorted(_TRAITS + ["is_chat", "participant"])
    # The default is what it was: the raw participant.
    bare = json.loads(serialization.render_output(_permissions(admin), "json"))["attributes"]
    assert sorted(bare) == ["is_chat", "participant"]


def test_get_permissions_through_the_cli(transport, capsys):
    transport.entity = types.Channel(
        id=CHANNEL_ID, access_hash=777, title="c", photo=types.ChatPhotoEmpty(), date=DATE)
    transport.input_peers = {MEMBER_ID: MEMBER_PEER}
    transport.answers = [types.channels.ChannelParticipant(
        participant=types.ChannelParticipantAdmin(
            user_id=MEMBER_ID, promoted_by=1, date=DATE, admin_rights=types.ChatAdminRights()),
        chats=[transport.entity], users=[])] * 2
    arguments = ("chats", "get-permissions", "--entity", str(CHANNEL), "--user", str(MEMBER_ID))

    full = _run(capsys, *arguments, "--output", "full")
    bare = _run(capsys, *arguments, "--output", "json")

    assert (full["attributes"]["is_admin"], full["attributes"]["is_creator"]) == (True, False)
    assert "is_admin" not in bare["attributes"]


def test_a_client_is_never_opened_up():
    client = TelegramClient(MemorySession(), 100, "SECRET-HASH")
    item = custom.InlineResult(client, types.BotInlineResult(
        id="1", type="article", send_message=types.BotInlineMessageText(message="hi")))

    for output_format in ("json", "full"):
        printed = json.loads(serialization.render_output(item, output_format))["attributes"]

        assert printed["_client"] == {"__callable__": "telethon.client.telegramclient.TelegramClient"}
        assert "api_hash" not in json.dumps(printed)
        assert "SECRET-HASH" not in json.dumps(printed)


# --- an iterator's items as they arrive (issue #56) --------------------------


class _StreamingClient:
    """An authorized client whose iterator tells whenever it is pulled."""

    def __init__(self, session, api_id, api_hash, log, fail_after=None):
        self.log = log
        self.fail_after = fail_after
        self.connected = False
        self.disconnected = False

    async def connect(self):
        self.connected = True

    async def disconnect(self):
        self.disconnected = True

    async def is_user_authorized(self):
        return True

    def iter_messages(self, *args, **kwargs):
        async def items():
            for index in (1, 2, 3):
                self.log.append("pulled {}".format(index))
                if self.fail_after == index:
                    raise errors.RpcCallFailError(request=None)
                yield {"index": index}

        return items()


@pytest.fixture
def clients(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(runtime, "attach_rpc_gate", lambda *args, **kwargs: None)
    made = []

    def use(log, fail_after=None):
        def make_client(session, api_id, api_hash):
            client = _StreamingClient(session, api_id, api_hash, log, fail_after)
            made.append(client)
            return client

        monkeypatch.setattr(runtime, "TelegramClient", make_client)

    return made, use


def test_streamed_items_are_handed_over_as_each_arrives(clients):
    made, use = clients
    log = []
    use(log)
    lines = []

    result = runtime.run_public_command(
        _NAMESPACE, _ITER_MESSAGES, [], {"entity": "me"},
        emit=lambda item: (log.append("emitted"), lines.append(item)))

    assert log == [
        "pulled 1", "emitted", "pulled 2", "emitted", "pulled 3", "emitted"]
    assert lines == [{"index": 1}, {"index": 2}, {"index": 3}]
    # Nothing is left for `main` to render: the items are out.
    assert result is runtime.STREAMED
    assert made[0].disconnected is True


def test_without_a_reader_of_lines_the_iterator_is_still_read_to_its_end(clients):
    made, use = clients
    log = []
    use(log)

    result = runtime.run_public_command(_NAMESPACE, _ITER_MESSAGES, [], {"entity": "me"})

    assert log == ["pulled 1", "pulled 2", "pulled 3"]
    assert list(result) == [{"index": 1}, {"index": 2}, {"index": 3}]
    assert made[0].disconnected is True


def test_a_reader_that_goes_away_ends_the_read_and_closes_the_client(clients):
    made, use = clients
    log = []
    use(log)

    def gone(_item):
        raise BrokenPipeError

    with pytest.raises(BrokenPipeError):
        runtime.run_public_command(_NAMESPACE, _ITER_MESSAGES, [], {"entity": "me"}, emit=gone)

    # Pulled once, for the item whose line could not be delivered; never again.
    assert log == ["pulled 1"]
    assert made[0].disconnected is True


def test_an_iterator_that_fails_after_some_items_is_no_success(clients):
    made, use = clients
    log = []
    use(log, fail_after=2)
    lines = []

    with pytest.raises(errors.RpcCallFailError):
        runtime.run_public_command(
            _NAMESPACE, _ITER_MESSAGES, [], {"entity": "me"}, emit=lines.append)

    assert lines == [{"index": 1}]
    assert made[0].disconnected is True


def test_jsonl_prints_one_document_per_line_on_the_real_path(transport, capsys):
    transport.input_peers = {"me": types.InputPeerSelf()}
    transport.answers = [_slice(42, _message(9), _message(8))]

    code = app.main([
        "messages", "iter-messages", "--entity", "me", "--limit", "2", *CLIENT_FLAGS, "--output", "jsonl"])
    captured = capsys.readouterr()

    assert (code, captured.err) == (0, "")
    lines = captured.out.splitlines()
    assert [json.loads(line)["id"] for line in lines] == [9, 8]
    assert all(line.startswith("{") and "\n" not in line for line in lines)
    assert transport.disconnected is True


def test_jsonl_of_a_result_that_is_no_iterator_is_one_document_on_one_line(transport, capsys):
    transport.entity = types.User(id=5, first_name="Ann")

    code = app.main(["users", "get-entity", "--entity", "me", *CLIENT_FLAGS, "--output", "jsonl"])
    captured = capsys.readouterr()

    assert (code, captured.err) == (0, "")
    assert captured.out.count("\n") == 1
    printed = json.loads(captured.out)
    assert (printed["_"], printed["id"], printed["first_name"]) == ("User", 5, "Ann")


def test_jsonl_prints_each_item_of_a_list_on_its_own_line():
    lines = serialization.render_output([{"a": 1}, {"b": "x\ny"}], "jsonl").split("\n")

    assert [json.loads(line) for line in lines] == [{"a": 1}, {"b": "x\ny"}]
    assert serialization.render_output({"one": 1}, "jsonl") == '{"one": 1}'
    assert serialization.render_output(None, "jsonl") == "null"
    # A list that is no iterator gets a line per item too; an empty one none.
    assert serialization.render_output([], "jsonl") == ""
    assert serialization.render_output((1, 2), "jsonl") == "1\n2"


def test_jsonl_of_a_page_prints_each_item_on_its_own_line(transport, capsys):
    """`get-messages` answers a list, no iterator: a line per message, all of
    them printed once the page is read and the client closed."""
    transport.input_peers = {"me": types.InputPeerSelf()}
    transport.answers = [_old_page()]

    code = app.main([
        "messages", "get-messages", "--entity", "me", "--limit", "3", *CLIENT_FLAGS, "--output", "jsonl"])
    captured = capsys.readouterr()

    assert (code, captured.err) == (0, "")
    assert captured.out.count("\n") == 2  # two lines; `total` is not one of them
    assert [json.loads(line)["id"] for line in captured.out.splitlines()] == [3, 2]


def _output_action(group, command):
    parser = app.build_parser()
    (top,) = [action for action in parser._actions if isinstance(action, argparse._SubParsersAction)]
    (inner,) = [action for action in top.choices[group]._actions if isinstance(action, argparse._SubParsersAction)]
    return next(action for action in inner.choices[command]._actions if "--output" in action.option_strings)


def test_help_names_the_output_formats_and_what_each_prints():
    output = _output_action("messages", "get-messages")

    assert output.choices == ("text", "json", "full", "jsonl")
    assert "a page of results as a JSON array" in output.help
    assert "a page" in output.help and "total" in output.help and "next offset" in output.help
    assert "one JSON document per line" in output.help
    # Every command that has `--output` offers the same formats.
    assert _output_action("users", "get-me").choices == output.choices


# --- a reader that goes away: end to end in a fresh process ------------------


# What the two ways into `--output jsonl` print, on a fake client: an iterator
# handed over as it goes, and a page far larger than a pipe's buffer, printed
# by one `print` after the handler returned.
WAYS_INTO_JSONL = [
    (
        "iter-messages",
        "    def iter_messages(self, entity, **kwargs):\n"
        "        async def items():\n"
        "            for index in range(1, 1000001):\n"
        "                yield {'index': index}\n"
        "        return items()\n",
    ),
    (
        "get-messages",
        "    async def get_messages(self, entity, **kwargs):\n"
        "        return [{'index': index, 'text': 'x' * 100} for index in range(1, 3001)]\n",
    ),
]


@pytest.mark.parametrize("command, method", WAYS_INTO_JSONL, ids=["iterator", "page"])
def test_a_reader_that_goes_away_gets_a_closed_client_and_141(tmp_path, command, method):
    """`telethon-cli messages <command> --output jsonl | head -n 1`, in a fresh
    process. The first line is out while the result is still being produced;
    when the reader is gone, the read stops at once for an iterator and the
    printing stops for a page larger than the pipe. Either way the client is
    closed, nothing is reported as an error, and the status says the output
    was cut short."""
    marker = tmp_path / "client-closed"
    source_root = Path(runtime.__file__).resolve().parents[1]
    script = tmp_path / "run.py"
    script.write_text(
        "import sys\n"
        "sys.path.insert(0, {!r})\n"
        "from telethon_cli import app, runtime\n"
        "MARKER = sys.argv[1]\n"
        "class Client:\n"
        "    def __init__(self, session, api_id, api_hash):\n"
        "        pass\n"
        "    async def connect(self):\n"
        "        pass\n"
        "    async def is_user_authorized(self):\n"
        "        return True\n"
        "    async def disconnect(self):\n"
        "        with open(MARKER, 'w') as handle:\n"
        "            handle.write('disconnected')\n"
        "{method}"
        "runtime.TelegramClient = Client\n"
        "runtime.attach_rpc_gate = lambda *args, **kwargs: None\n"
        "sys.exit(app.main(['messages', {command!r}, '--entity', 'me',\n"
        "                   '--api-id', '100', '--api-hash', 'hash', '--output', 'jsonl']))\n"
        .format(str(source_root), method=method, command=command),
        encoding="utf-8",
    )

    process = subprocess.Popen(
        [sys.executable, str(script), str(marker)],
        cwd=tmp_path,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        # The first line, read while the process is still producing.
        first = process.stdout.readline()
        process.stdout.close()  # the reader is gone
        _, stderr = process.communicate(timeout=60)
    finally:
        if process.poll() is None:  # pragma: no cover - only if the output did not stop
            process.kill()

    assert json.loads(first)["index"] == 1
    assert (process.returncode, stderr) == (app.BROKEN_PIPE, "")
    assert marker.read_text(encoding="utf-8") == "disconnected"


def test_a_reader_that_goes_away_at_the_print_of_a_page_is_no_traceback(monkeypatch):
    """`registry public --output jsonl | head -n 1`: the lines are printed by
    one `print` after the handler returned, outside its `try`. The reader gone
    there is answered like one gone during a stream."""
    monkeypatch.setattr(app, "_reader_gone", lambda: app.BROKEN_PIPE)

    def gone(*_args, **_options):
        raise BrokenPipeError

    monkeypatch.setattr(app, "print", gone, raising=False)

    assert app.main(["registry", "public", "--output", "jsonl"]) == app.BROKEN_PIPE


def test_the_broken_pipe_is_not_reported_again_at_exit(monkeypatch, capfd):
    """Without the /dev/null the interpreter's last flush would fail on the
    dead pipe a second time and print an `Exception ignored` line."""
    read_end, write_end = os.pipe()
    monkeypatch.setattr(sys, "stdout", os.fdopen(write_end, "w"))
    os.close(read_end)
    with pytest.raises(BrokenPipeError):
        print("a line", flush=True)

    assert app._reader_gone() == app.BROKEN_PIPE

    print("another line", flush=True)  # the pipe is gone; this goes to /dev/null
    assert capfd.readouterr().err == ""


def _readme_section(title):
    text = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")
    start = text.index(title)
    end = text.find("\n## ", start + len(title))
    return " ".join(text[start:end if end != -1 else len(text)].split())  # as it reads


def test_readme_says_what_jsonl_prints_and_when():
    section = _readme_section("### `--output jsonl`")

    # An iterator: a line per item, as each arrives.
    assert "An iterator** (the `iter-*` commands): each item, as soon as it has arrived" in section
    # A list that is no iterator: a line per item too, all of it once the result is complete.
    assert ("A list that is no iterator** (the pages of the `get-*` commands, `registry public`): "
            "each item too, but all of it at once") in section
    assert "An empty list prints nothing" in section
    # Only what is no list is one document on one line.
    assert "Anything else**: one document, on one line" in section
    # A reader gone is answered the same way for a result printed at once.
    assert "same way in every format" in section and "the printing stops" in section
