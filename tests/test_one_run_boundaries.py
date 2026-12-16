"""Commands whose method needs a program that stays alive (issues #47, #48,
#49), and the one request ``call --client-invoke`` sends (issue #54).

Without network: telethon's real methods run on the scripted sender of the
``transport`` fixture, or on a fake client that carries them. What each
command still does is checked by what reached the sender and what was printed.
"""
import argparse
import asyncio
import datetime
import inspect
import json
import time
from pathlib import Path

import pytest
from telethon import errors, events
from telethon.client.updates import UpdateMethods
from telethon.client.users import UserMethods
from telethon.tl import functions, types

from telethon_cli import app, registry, runtime, serialization
from telethon_cli.errors import CLIError

DATE = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)
CLIENT_FLAGS = ("--api-id", "12345", "--api-hash", "0123456789abcdef0123456789abcdef")
DROP_AFTER = 0.05  # seconds the stand-in connection survives the wait
_NAMESPACE = argparse.Namespace(api_id=100, api_hash="hash", session=None, password=None, env_file=None)
README = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")

def _handler(_event):
    """What a program that stays alive would register."""


# The commands refused before a client exists, with what a complete call of
# each is given (a call binds first, issue #52) and the reason it gets.
REFUSED = (
    ("dialogs", "conversation", {"entity": "me"},
     "a Conversation waits for the replies of a program that stays alive"),
    ("account", "takeout", {"contacts": True, "max_file_size": 1048576},
     "a takeout export runs inside a `with` block of a program that stays alive"),
    ("updates", "on", {"event": events.NewMessage()},
     "returns a decorator that would register a handler in this process, which ends with the command"),
    ("updates", "add-event-handler", {"callback": _handler},
     "would register a handler in this process, which ends with the command"),
    ("updates", "remove-event-handler", {"callback": _handler},
     "this process has no handler to remove"),
    ("updates", "set-receive-updates", {"receive_updates": False},
     "would switch updates for the client of this run only, which ends with the command"),
    ("updates", "catch-up", {},
     "fetches the missed updates for the handlers of this process, which has none"),
)
# The same through the CLI, for the commands whose call flags can carry: an
# event builder and a callback come only from `$ref` in developer mode.
REFUSED_BY_FLAGS = (
    ("dialogs", "conversation", ("--entity", "me")),
    ("account", "takeout", ("--contacts", "true", "--max-file-size", "1048576")),
    ("updates", "set-receive-updates", ("--receive-updates", "false")),
    ("updates", "catch-up", ()),
)


def _command(name):
    """A command as the dispatcher's own tests hand it over: no note, no group."""
    return type("Command", (), {"name": name, "dotted_path": "telethon.client.{}".format(name)})


def _registry_command(name):
    return next(command for command in registry.discover_public_commands() if command.name == name)


def _refused(transport, capsys, *arguments):
    code = app.main([*arguments, *CLIENT_FLAGS, "--output", "json"])
    captured = capsys.readouterr()

    assert code == 2, captured.err
    assert captured.out == ""
    assert "Nothing was sent." in captured.err
    # Refused before a client exists: nothing connected, nothing was asked.
    assert transport.created == []
    assert transport.requests == []
    return captured.err


def _listed(capsys):
    assert app.main(["registry", "public", "--output", "json"]) == 0
    return {(item["group"], item["command"]): item for item in json.loads(capsys.readouterr().out)}


def _command_parser(group, command):
    parser = app.build_parser()
    (top,) = [action for action in parser._actions if isinstance(action, argparse._SubParsersAction)]
    (inner,) = [
        action for action in top.choices[group]._actions if isinstance(action, argparse._SubParsersAction)]
    return inner.choices[command]


def _use_clients(monkeypatch, tmp_path, client_class):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(runtime, "attach_rpc_gate", lambda *args, **kwargs: None)
    made = []

    def make_client(session, api_id, api_hash):
        client = client_class(session, api_id, api_hash)
        made.append(client)
        return client

    monkeypatch.setattr(runtime, "TelegramClient", make_client)
    return made


# --- refused before a client exists (issues #47, #48, #49) -------------------


@pytest.mark.parametrize(
    "group, command, given, reason", REFUSED, ids=[command for _g, command, _a, _r in REFUSED])
def test_a_command_that_needs_a_living_program_is_refused_before_a_client(
        transport, group, command, given, reason):
    """A complete call of it, on the registry's own command."""
    with pytest.raises(CLIError) as refused:
        runtime.run_public_command(
            _NAMESPACE, _registry_command(command.replace("-", "_")), [], given)

    assert str(refused.value) == (
        "`{} {}` cannot run in a process that runs one command and exits: {}. "
        "Nothing was sent.".format(group, command, reason))
    # Refused before a client exists: nothing connected, nothing was asked.
    assert transport.created == []
    assert transport.requests == []


@pytest.mark.parametrize("group, command, flags", REFUSED_BY_FLAGS, ids=[
    command for _g, command, _f in REFUSED_BY_FLAGS])
def test_the_same_refusal_through_the_cli(transport, capsys, group, command, flags):
    err = _refused(transport, capsys, group, command, *flags)

    assert "`{} {}` cannot run in a process that runs one command and exits: {}".format(
        group, command, dict(
            (name, reason) for _g, name, _a, reason in REFUSED)[command]) in err


def test_a_refused_command_without_its_parameters_is_refused_for_that_first(transport, capsys):
    """A call binds before anything else, as for every command (issue #52):
    `updates on` with no event is a call that does not bind, and that is the
    answer, before the command's own refusal. Nothing connects either way."""
    code = app.main(["updates", "on", *CLIENT_FLAGS, "--output", "json"])
    captured = capsys.readouterr()

    assert (code, captured.out) == (2, "")
    assert captured.err == (
        "Invalid arguments for telethon.client.updates.UpdateMethods.on: "
        "missing a required argument: 'event'\n")
    assert (transport.created, transport.requests) == ([], [])


def test_the_notes_that_say_refused_are_exactly_the_refusals_above():
    """One source: a registry note that starts with "refused" is a refusal,
    and each of them is checked here by name."""
    said = {name for name, note in registry.ONE_SHOT_NOTES.items() if note.startswith("refused: ")}

    assert said == {command.replace("-", "_") for _g, command, _f, _r in REFUSED}


def test_takeout_max_file_size_is_read_as_the_bytes_the_documentation_names():
    # telethon's signature says `bool`; the size goes into the request as an integer.
    assert serialization.parse_typed_value("1048576", bool, "--max-file-size") == 1048576
    assert serialization.flag_hint("max_file_size", bool) == "an integer"
    with pytest.raises(CLIError, match="--max-file-size must be an integer"):
        serialization.parse_typed_value("true", bool, "--max-file-size")


def test_end_takeout_without_a_takeout_session_is_refused_and_sends_nothing(transport, capsys):
    code = app.main(["account", "end-takeout", "--success", "true", *CLIENT_FLAGS, "--output", "json"])
    captured = capsys.readouterr()

    assert code == 2
    assert "`account end-takeout` has no takeout session to finish: the session holds none" in captured.err
    assert "Nothing was sent." in captured.err
    assert captured.out == ""
    # telethon would have invoked the client with None (a TypeError); nothing is.
    assert transport.requests == []
    # One client: the one the session was read from. It never connected.
    (created,) = transport.created
    assert transport.disconnected is False


def _sessions_holding_takeout(monkeypatch, transport, takeout_id):
    """The fixture's clients, each on a session that holds a takeout session."""
    inner = runtime.TelegramClient
    sessions = []

    def make_client(session, api_id, api_hash, **options):
        client = inner(session, api_id, api_hash, **options)
        client.session.takeout_id = takeout_id
        sessions.append(client.session)
        return client

    monkeypatch.setattr(runtime, "TelegramClient", make_client)
    return sessions


def test_end_takeout_finishes_the_takeout_session_the_session_holds(
        transport, capsys, monkeypatch):
    sessions = _sessions_holding_takeout(monkeypatch, transport, 55)
    transport.answers = [True]

    code = app.main(["account", "end-takeout", "--success", "true", *CLIENT_FLAGS, "--output", "json"])
    captured = capsys.readouterr()

    assert (code, captured.err) == (0, "")
    (request,) = transport.requests
    assert isinstance(request, functions.InvokeWithTakeoutRequest)
    assert (request.takeout_id, type(request.query).__name__) == (55, "FinishTakeoutSessionRequest")
    assert request.query.success is True
    assert json.loads(captured.out) is True
    # Finished: the session no longer holds the takeout session.
    assert sessions[-1].takeout_id is None
    assert transport.disconnected is True


def test_the_installed_telethon_drops_a_takeout_result_of_false():
    """The fact behind the next refusal, read from the installed build. A
    telethon that keeps the result turns this red, and the refusal goes."""
    assert runtime._takeout_result_is_kept() is False


def test_end_takeout_success_false_is_refused_instead_of_sent_as_a_success(
        transport, capsys, monkeypatch):
    _sessions_holding_takeout(monkeypatch, transport, 55)

    code = app.main(["account", "end-takeout", "--success", "false", *CLIENT_FLAGS, "--output", "json"])
    captured = capsys.readouterr()

    assert code == 2
    assert "`account end-takeout --success false` cannot run with the installed telethon" in captured.err
    assert "sends Telegram success=true" in captured.err
    assert "Nothing was sent." in captured.err
    assert captured.out == ""
    assert transport.requests == []


def test_end_takeout_runs_with_success_false_once_telethon_keeps_the_result(
        transport, capsys, monkeypatch):
    """The refusal is the installed build's to answer for, not this CLI's rule."""
    _sessions_holding_takeout(monkeypatch, transport, 55)
    monkeypatch.setattr(runtime, "_takeout_result_is_kept", lambda: True)
    transport.answers = [True]

    code = app.main(["account", "end-takeout", "--success", "false", *CLIENT_FLAGS, "--output", "json"])

    assert code == 0
    assert len(transport.requests) == 1


@pytest.mark.parametrize(
    "answer",
    [
        False,  # telethon's own `False`: Telegram did not finish the session
        lambda request: errors.RpcCallFailError(request),  # Telegram rejected it
    ],
    ids=["not-finished", "rejected"],
)
def test_end_takeout_answers_false_when_the_session_was_not_finished(
        transport, capsys, monkeypatch, answer):
    """telethon answers `False` for both, and so does the command: nothing
    claims a success, and the session still holds what was not finished."""
    sessions = _sessions_holding_takeout(monkeypatch, transport, 55)
    # No retry of telethon's own: the refusal of Telegram is the one request.
    monkeypatch.setenv("TG_REQUEST_RETRIES", "0")
    transport.answers = [answer]

    code = app.main(["account", "end-takeout", "--success", "true", *CLIENT_FLAGS, "--output", "json"])
    captured = capsys.readouterr()

    assert (code, captured.err) == (0, "")
    assert json.loads(captured.out) is False
    assert sessions[-1].takeout_id == 55
    assert len(transport.requests) == 1


# --- `chats action`: the cancel runs, nothing else does (issue #47) ----------


@pytest.mark.parametrize("action", [
    "cancel", "CANCEL", '{"$call": {"path": "telethon.tl.types.SendMessageCancelAction"}}',
], ids=["word", "any-case", "object"])
def test_action_cancel_is_the_one_action_that_runs_and_sends_the_cancel_request(
        transport, capsys, action):
    transport.input_peers = {"peer": types.InputPeerSelf()}
    transport.answers = [True]

    code = app.main([
        "chats", "action", "--entity", "peer", "--action", action, *CLIENT_FLAGS, "--output", "json"])
    captured = capsys.readouterr()

    assert (code, captured.err) == (0, "")
    (request,) = transport.requests
    assert isinstance(request, functions.messages.SetTypingRequest)
    assert isinstance(request.action, types.SendMessageCancelAction)
    assert json.loads(captured.out) is True
    assert transport.disconnected is True


@pytest.mark.parametrize("flags", [
    ("--entity", "peer", "--action", "typing"),
    ("--entity", "peer", "--action", "record-voice"),
    ("--entity", "peer", "--action", '{"$call": {"path": "telethon.tl.types.SendMessageTypingAction"}}'),
    # Positionally the entity comes in the same JSON: flags and JSON are one call (issue #52).
    ("--args-json", '["peer", "typing"]'),
], ids=["word", "alias", "object", "positional"])
def test_any_other_action_is_refused_with_nothing_sent(transport, capsys, flags):
    err = _refused(transport, capsys, "chats", "action", *flags)

    assert "`chats action` cannot show the action" in err
    assert "`--action cancel` is the one action that runs" in err


def test_an_action_telethon_does_not_know_is_refused_the_same_way(transport, capsys):
    # telethon would raise ValueError('No such action "dance"') after connecting.
    err = _refused(transport, capsys, "chats", "action", "--entity", "peer", "--action", "dance")

    assert "cannot show the action 'dance'" in err


# --- updates: what a single run can and cannot do (issue #49) ---------------


def test_list_event_handlers_is_empty_in_every_run(transport, capsys):
    code = app.main(["updates", "list-event-handlers", *CLIENT_FLAGS, "--output", "json"])
    captured = capsys.readouterr()

    assert (code, captured.err) == (0, "")
    assert json.loads(captured.out) == []
    assert transport.requests == []  # the fresh client has nothing to list
    assert transport.disconnected is True

    # In `jsonl` an empty list is no line at all: nothing is printed.
    assert app.main(["updates", "list-event-handlers", *CLIENT_FLAGS, "--output", "jsonl"]) == 0
    assert capsys.readouterr().out == ""


class _HandlersClient:
    """An authorized client that carries telethon's real list_event_handlers."""

    list_event_handlers = UpdateMethods.list_event_handlers

    def __init__(self, session, api_id, api_hash):
        self._event_builders = []

    async def connect(self):
        pass

    async def disconnect(self):
        pass

    async def is_user_authorized(self):
        return True


def test_a_handler_of_one_run_is_not_in_the_next(monkeypatch, tmp_path):
    """Two runs, two clients: what a living program registers in one process
    is gone with it, and the next command starts with none."""
    made = _use_clients(monkeypatch, tmp_path, _HandlersClient)

    first = runtime.run_public_command(_NAMESPACE, _command("list_event_handlers"), [], {})
    # What `updates on` does in a program that stays alive.
    made[0]._event_builders.append((events.Raw(), lambda event: None))
    second = runtime.run_public_command(_NAMESPACE, _command("list_event_handlers"), [], {})

    assert (first, second) == ([], [])
    assert made[0] is not made[1]


class _WaitingClient:
    """An authorized client that carries telethon's real run_until_disconnected,
    on a connection that drops DROP_AFTER seconds into the wait."""

    run_until_disconnected = UpdateMethods.run_until_disconnected
    _run_until_disconnected = UpdateMethods._run_until_disconnected

    def __init__(self, session, api_id, api_hash):
        self.events = []
        self._updates_error = None
        self.loop = None

    async def connect(self):
        self.events.append("connect")
        self.loop = asyncio.get_running_loop()

    async def disconnect(self):
        self.events.append("disconnect")

    async def is_user_authorized(self):
        return True

    async def __call__(self, request):
        self.events.append(type(request).__name__)
        return True

    @property
    def disconnected(self):
        self.events.append("waiting")
        dropped = self.loop.create_future()
        self.loop.call_later(DROP_AFTER, dropped.set_result, None)
        return dropped


def test_run_until_disconnected_waits_until_the_connection_drops(monkeypatch, tmp_path):
    made = _use_clients(monkeypatch, tmp_path, _WaitingClient)
    started = time.monotonic()

    result = runtime.run_public_command(_NAMESPACE, _command("run_until_disconnected"), [], {})

    assert time.monotonic() - started >= DROP_AFTER
    assert result is None
    # Asked Telegram for updates, then waited; the drop ended the wait; the client is closed.
    assert made[0].events == ["connect", "GetStateRequest", "waiting", "disconnect", "disconnect"]


def test_the_notes_say_what_each_command_cannot_do_in_help_and_the_registry(capsys):
    listed = _listed(capsys)
    for name, note in registry.ONE_SHOT_NOTES.items():
        command = _registry_command(name)
        parser = _command_parser(command.group, command.cli_name)

        # The description of the command's own page, whole.
        assert parser.description == "{} ({})".format(command.summary, note), name
        # The registry carries the same note.
        assert listed[command.group, command.cli_name]["note"] == note, name


def test_the_rendered_help_page_shows_the_start_of_each_note(capsys):
    """The page as a reader sees it. argparse wraps it where it wants, so the
    words are compared without the line breaks."""
    for name, note in registry.ONE_SHOT_NOTES.items():
        command = _registry_command(name)
        with pytest.raises(SystemExit):
            app.build_parser().parse_args([command.group, command.cli_name, "--help"])

        page = " ".join(capsys.readouterr().out.split())
        assert " ".join(note.split()[:4]) in page, name


def test_every_one_shot_note_belongs_to_a_command_that_has_it():
    """Nothing is marked in the registry that the dispatcher does not know to
    answer for: the seven `updates` methods, the two contexts, the cancel."""
    assert set(registry.ONE_SHOT_NOTES) == {
        "disconnect", "conversation", "takeout", "action", "end_takeout",
        "on", "add_event_handler", "remove_event_handler", "list_event_handlers",
        "set_receive_updates", "catch_up", "run_until_disconnected",
    }
    assert {_registry_command(name).group for name in registry.ONE_SHOT_NOTES} == {
        "base", "dialogs", "account", "chats", "updates"}


# --- one request per `call --client-invoke` (issue #54) ----------------------


@pytest.fixture
def developer_mode(monkeypatch):
    monkeypatch.setattr(app, "ensure_developer_mode_enabled", lambda _feature_name: None)


def test_client_invoke_sends_the_one_request_and_prints_its_answer(
        transport, capsys, developer_mode):
    transport.answers = [types.updates.State(130, 4, DATE, 20, 0)]

    code = app.main([
        "call", "telethon.tl.functions.updates.GetStateRequest", "--client-invoke",
        *CLIENT_FLAGS, "--output", "json"])
    captured = capsys.readouterr()

    assert (code, captured.err) == (0, "")
    (request,) = transport.requests
    assert isinstance(request, functions.updates.GetStateRequest)
    assert json.loads(captured.out) == {
        "_": "State", "pts": 130, "qts": 4, "date": "2026-01-01 00:00:00+00:00",
        "seq": 20, "unread_count": 0,
    }
    assert transport.disconnected is True  # the client lives around the one request


def test_client_invoke_refuses_a_list_of_requests_before_a_client(transport, capsys):
    request = functions.updates.GetStateRequest()

    with pytest.raises(CLIError) as excinfo:
        runtime.run_project_call(_NAMESPACE, lambda: [request, request], client_invoke=True)

    assert str(excinfo.value) == (
        "`call --client-invoke` sends one TLRequest per run, not a list of 2 requests. "
        "Run one command per request. Nothing was sent.")
    assert transport.created == []


@pytest.mark.parametrize(
    "target, flags, got",
    [
        ("telethon.tl.types.PeerUser", ("--init-args-json", "[5]"), "PeerUser"),
        ("telethon.utils.get_peer_id", ("--args-json", "[7]"), "int"),
    ],
    ids=["tl-type", "plain-value"],
)
def test_client_invoke_refuses_what_is_no_request_and_says_what_it_got(
        transport, capsys, developer_mode, target, flags, got):
    err = _refused(transport, capsys, "call", target, "--client-invoke", *flags)

    assert "`call --client-invoke` sends one TLRequest per run, not {}. Run one command per request.".format(
        got) in err


def test_client_invoke_help_states_the_boundary():
    parser = app.build_parser()
    (top,) = [action for action in parser._actions if isinstance(action, argparse._SubParsersAction)]
    (action,) = [
        action for action in top.choices["call"]._actions if "--client-invoke" in action.option_strings]

    assert "sends this one request" in action.help
    assert "a list of requests is refused" in action.help and "`ordered` is not offered" in action.help


def test_the_boundary_is_telethon_s_own_call():
    """The README names what `__call__` takes beyond one request; a telethon
    that changes it changes the boundary, and this goes red."""
    assert list(inspect.signature(UserMethods.__call__).parameters) == [
        "self", "request", "ordered", "flood_sleep_threshold"]


# --- the README tells the same boundaries ------------------------------------


def _section(title):
    start = README.index(title)
    end = README.find("\n## ", start + len(title))
    return README[start:end if end != -1 else len(README)]


def test_readme_tells_the_boundary_each_command_enforces():
    one_run = " ".join(_section("## Commands that cannot outlive one run").split())  # as it reads

    # Each refused command, with why.
    for _group, command, _flags, _reason in REFUSED:
        assert "`{} {}`".format(_group, command) in one_run, command
    for name in ("A `Conversation` waits", "inside a `with` block", "decorator",
                 "this process has no handler", "client of this run only", "which has none"):
        assert name in one_run, name
    # The ones that still run, and what they answer.
    for name in ("`--action cancel`", "`updates list-event-handlers`", "`updates run-until-disconnected`",
                 "`account end-takeout`", "has no takeout session to finish"):
        assert name in one_run, name
    assert "exit code `2`" in one_run
    # The call check of every command comes first (issue #52).
    assert "a call that lacks a required parameter is refused for that first" in one_run


def test_readme_promises_no_single_dispatch_for_a_reflected_command():
    """`end-takeout` and `action cancel` go through telethon's own retries, as
    every reflected command does; only the write commands send exactly once."""
    one_run = " ".join(_section("## Commands that cannot outlive one run").split())

    assert "finishTakeoutSession` once" not in one_run
    assert ("Its retries are telethon's own, as for every reflected command and for `call "
            "--client-invoke`") in one_run
    assert "with the cancel action, with telethon's own retries" in one_run


def test_readme_tells_the_boundary_of_client_invoke():
    one_request = _section("## Sending one request with `call --client-invoke`")

    for name in ("one `TLRequest`", "No list", "`ordered`", "`flood_sleep_threshold`", "exit code `2`",
                 "`--request-retries`", "disconnects"):
        assert name in one_request, name
