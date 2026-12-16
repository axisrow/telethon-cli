"""Typed flags: containers, lists, counts and the boolean telethon does not
annotate (issues #38 and #40).

Through the real CLI, on real telethon over the scripted sender. What is
asserted is the exit code, the stderr, and that no client was made for a
refusal — or the TLRequest that left the client, serialized as the wire would.
"""
import datetime
import inspect
import struct
import typing

import pytest
from telethon.tl import types
from telethon.tl.functions.channels import GetAdminLogRequest, GetParticipantsRequest
from telethon.tl.functions.messages import GetDialogsRequest, GetHistoryRequest

from telethon_cli import app, registry, runtime
from telethon_cli.errors import CLIError
from telethon_cli.serialization import (
    NOT_FROM_A_FLAG,
    NO_EFFECT_FLAGS,
    OBJECT_BUILDERS,
    _declared,
    _item_types,
    flag_hint,
    parse_typed_value,
    scalar_types,
)

DATE = datetime.datetime(2026, 1, 1)
CLIENT_FLAGS = ("--session", "qa", "--api-id", "100", "--api-hash", "hash")
COMMANDS = registry.discover_public_commands()


def _parameters():
    """Every flag the CLI has, with its Telethon parameter."""
    for command in COMMANDS:
        for param in command.signature.parameters.values():
            if param.name not in ("self", "cls"):
                yield command, param


def _flag(param):
    return "--{}".format(param.name.replace("_", "-"))


def _sorted(parameters):
    return sorted(parameters, key=lambda item: (item[0].cli_name, item[1].name))


PLAIN = _sorted(
    (command, param) for command, param in _parameters() if param.annotation in (int, float, bool))
UNCARRIABLE = _sorted(
    (command, param) for command, param in _parameters() if param.name in NOT_FROM_A_FLAG)


def _serialized(transport):
    """What left the client can go on the wire."""
    return [bytes(request) for request in transport.requests]


def _run(monkeypatch, capsys, *arguments):
    monkeypatch.setattr(runtime, "attach_rpc_gate", lambda *args, **kwargs: None)
    code = app.main([*arguments, *CLIENT_FLAGS, "--output", "json"])
    return code, capsys.readouterr()


@pytest.fixture
def one_parser(monkeypatch):
    """`app.main` builds the whole command tree for each call; a sweep over
    every flag is fine with one."""
    parser = app.build_parser()
    monkeypatch.setattr(app, "build_parser", lambda: parser)


# --- a container where a number or a boolean belongs (issue #38) --------------


@pytest.mark.parametrize("container", ("{}", "[]"))
def test_every_number_and_boolean_flag_refuses_a_json_container(
        monkeypatch, transport, capsys, one_parser, container):
    refused = 0
    for command, param in PLAIN:
        flag = _flag(param)

        code, captured = _run(monkeypatch, capsys, command.group, command.cli_name, flag, container)

        assert (code, transport.created, transport.requests) == (2, [], []), (command.cli_name, flag)
        assert "{} must be".format(flag) in captured.err
        refused += 1

    assert refused >= 175


def _refused_before_the_client(captured, *named):
    """The refusal names the flag — or, once a call is bound before it is
    checked, the parameter whose absence keeps it from binding; or the command
    is one a single run refuses as such (issue #47), whatever its arguments."""
    return (any(name in captured.err for name in named)
            or "missing a required argument" in captured.err
            or "cannot run in a process that runs one command" in captured.err)


@pytest.mark.parametrize("container", ("{}", "[]"))
def test_the_same_container_in_the_json_arguments_is_refused_before_the_client(
        monkeypatch, transport, capsys, one_parser, container):
    for command, param in PLAIN:
        if param.name in NO_EFFECT_FLAGS:
            continue  # telethon does nothing with it, whatever is given (issue #35)
        if command.name == "end_takeout":
            continue  # refused as such through a client that reads the session and never connects (issue #49)
        flag = _flag(param)
        payload = '{{"{}": {}}}'.format(param.name, container)

        code, captured = _run(
            monkeypatch, capsys, command.group, command.cli_name, "--kwargs-json", payload)

        assert (code, transport.created) == (2, []), (command.cli_name, payload)
        # A flag the send guards refuse for their own reason is named there too.
        assert _refused_before_the_client(captured, flag), (command.cli_name, payload)


def test_a_flag_telethon_does_nothing_with_is_not_checked_from_json_either(monkeypatch, transport, capsys):
    """`--help` says it does nothing; a value for it is not refused from JSON
    (issue #35): telethon ignores it, and the request goes as without it."""
    transport.answers = [types.auth.SentCode(
        type=types.auth.SentCodeTypeApp(length=5), phone_code_hash="hash")]

    code, captured = _run(
        monkeypatch, capsys, "auth", "send-code-request", "--phone", "+100",
        "--kwargs-json", '{"force_sms": []}')

    assert (code, captured.err) == (0, "")
    assert [type(request).__name__ for request in transport.requests] == ["SendCodeRequest"]


def test_a_json_number_is_still_a_number_and_a_boolean_a_boolean(monkeypatch, transport, capsys):
    transport.input_peers = {"me": types.InputPeerSelf()}
    transport.answers = [types.Updates(updates=[], users=[], chats=[], date=DATE, seq=0)]

    code, captured = _run(
        monkeypatch, capsys, "messages", "send-message", "--entity", "me", "--message", "x",
        "--kwargs-json", '{"link_preview": true}')

    assert (code, captured.err) == (0, "")
    (request,) = transport.requests
    assert request.no_webpage is False
    _serialized(transport)


# --- what a flag cannot carry is refused as an object too (issue #38) ----------


@pytest.mark.parametrize("container", ("{}", "[]", "5"))
def test_what_a_flag_cannot_carry_is_refused_from_the_json_arguments_too(
        monkeypatch, transport, capsys, one_parser, container):
    for command, param in UNCARRIABLE:
        payload = '{{"{}": {}}}'.format(param.name, container)

        code, captured = _run(
            monkeypatch, capsys, command.group, command.cli_name, "--kwargs-json", payload)

        assert (code, transport.created) == (2, []), (command.cli_name, payload)
        assert _refused_before_the_client(captured, "{} must be {}".format(
            _flag(param), NOT_FROM_A_FLAG[param.name])), (command.cli_name, payload)
        assert _refused_before_the_client(captured, "$ref or $call")


def test_a_callback_object_no_longer_reaches_telethon(monkeypatch, transport, capsys):
    """`auth start --code-callback '{}'` used to be a traceback out of
    telethon, after the client was made."""
    code, captured = _run(
        monkeypatch, capsys, "auth", "start", "--phone", "+100", "--code-callback", "{}")

    assert (code, transport.created, transport.requests) == (2, [], [])
    assert "--code-callback must be a callable" in captured.err


# --- a list is a list (issue #38) ---------------------------------------------


@pytest.mark.parametrize("text", ("7", '"7"', "{}", '["x"]', "abc"))
def test_ignored_ids_takes_a_list_of_integers_and_nothing_else(
        monkeypatch, transport, capsys, text):
    code, captured = _run(monkeypatch, capsys, "auth", "qr-login", "--ignored-ids", text)

    assert (code, transport.created) == (2, [])
    assert "--ignored-ids must be a list of integers" in captured.err


def test_a_list_of_ids_is_what_the_request_takes(monkeypatch, transport, capsys):
    transport.answers = [types.auth.LoginToken(
        expires=DATE.replace(tzinfo=datetime.timezone.utc), token=b"token")]

    code, captured = _run(monkeypatch, capsys, "auth", "qr-login", "--ignored-ids", "[7]")

    # The scripted link is long expired, so the command ends there; what
    # matters is the request, which `--ignored-ids 7` failed to serialize.
    assert code == 2 and "login link expired" in captured.err
    (request,) = transport.requests
    assert request.except_ids == [7]
    _serialized(transport)


def test_help_says_the_flag_takes_a_list():
    assert flag_hint("ignored_ids", typing.List[int]) == "a list of integers"


# --- the boolean telethon does not annotate (issue #38) -----------------------


def _read_flag(*arguments):
    """What the parser and the flag reading make of one command line, up to
    where the dispatcher takes over."""
    namespace = app.build_parser().parse_args([*arguments, *CLIENT_FLAGS])
    kwargs = {}
    app._merge_flag_arguments(namespace, kwargs, namespace.public_command)
    return kwargs


@pytest.mark.parametrize("text, on", [("False", False), ("false", False), ("0", False),
                                      ("True", True), ("true", True), ("1", True)])
def test_set_receive_updates_reads_a_boolean_however_it_is_spelled(text, on):
    # "False" used to be a non-empty text, which turned them on like "True".
    assert _read_flag("updates", "set-receive-updates", "--receive-updates", text)["receive_updates"] is on


def test_set_receive_updates_is_refused_before_a_client_once_it_is_read(monkeypatch, transport, capsys):
    """The method changes the client of a running program, so one run refuses
    it (issue #47) before any client is made; the reading comes first."""
    code, captured = _run(
        monkeypatch, capsys, "updates", "set-receive-updates", "--receive-updates", "False")

    assert (code, transport.created, transport.requests) == (2, [], [])
    assert "cannot run in a process" in captured.err
    assert "must be true or false" not in captured.err


def test_set_receive_updates_refuses_what_is_no_boolean(monkeypatch, transport, capsys):
    code, captured = _run(
        monkeypatch, capsys, "updates", "set-receive-updates", "--receive-updates", "maybe")

    assert (code, transport.created) == (2, [])
    assert "--receive-updates must be true or false, not 'maybe'" in captured.err


def test_the_row_is_read_only_while_telethon_leaves_the_parameter_unannotated():
    """Annotated one day, the row retires: the annotation itself is read then."""
    (command,) = [command for command in COMMANDS if command.name == "set_receive_updates"]
    (param,) = [param for param in command.signature.parameters.values() if param.name == "receive_updates"]

    assert param.annotation is inspect.Parameter.empty
    assert _declared(param.name, param.annotation) is bool
    assert flag_hint(param.name, _declared(param.name, param.annotation)) == "true or false"


# --- a count is whole (issue #40) ---------------------------------------------


COUNTS = (
    ("messages", "get-messages", ("--entity", "me")),
    ("messages", "iter-messages", ("--entity", "me")),
    ("dialogs", "get-dialogs", ()),
    ("dialogs", "iter-dialogs", ()),
    ("chats", "get-participants", ("--entity", "me")),
    ("chats", "iter-participants", ("--entity", "me")),
    ("chats", "get-admin-log", ("--entity", "me")),
    ("chats", "iter-admin-log", ("--entity", "me")),
)


@pytest.mark.parametrize("group, name, extra", COUNTS, ids=[count[1] for count in COUNTS])
@pytest.mark.parametrize("text", ("1.5", "NaN", "Infinity", "true"))
def test_a_fraction_of_a_count_is_refused_before_the_client(
        monkeypatch, transport, capsys, group, name, extra, text):
    code, captured = _run(monkeypatch, capsys, group, name, *extra, "--limit", text)

    assert (code, transport.created, transport.requests) == (2, [], [])
    assert "--limit must be an integer, not '{}'".format(text) in captured.err

@pytest.mark.parametrize("group, name, extra", COUNTS, ids=[count[1] for count in COUNTS])
def test_a_fraction_of_a_count_in_the_json_arguments_too(
        monkeypatch, transport, capsys, group, name, extra):
    code, captured = _run(monkeypatch, capsys, group, name, *extra, "--kwargs-json", '{"limit": 1.5}')

    assert (code, transport.created, transport.requests) == (2, [], [])
    assert "--limit must be an integer, not 1.5" in captured.err


def test_a_fraction_of_a_count_given_positionally(monkeypatch, transport, capsys):
    """`--args-json` gives the limit as the second positional argument. The
    call is read as the method is called, `self` left out: with `self` in the
    signature it landed on `entity`, which is loose, and went on to telethon."""
    code, captured = _run(monkeypatch, capsys, "messages", "iter-messages", "--args-json", '["me", 1.5]')

    assert (code, transport.created, transport.requests) == (2, [], [])
    assert "--limit must be an integer, not 1.5" in captured.err


def test_whole_counts_and_no_count_reach_the_wire(monkeypatch, transport, capsys):
    transport.input_peers = {"me": types.InputPeerSelf()}
    for limit in ("0", "1", "null"):
        transport.requests = []
        transport.answers = [types.messages.Messages(messages=[], topics=[], chats=[], users=[])]

        code, captured = _run(
            monkeypatch, capsys, "messages", "get-messages", "--entity", "me", "--limit", limit)

        assert (code, captured.err) == (0, ""), limit
        (request,) = transport.requests
        assert isinstance(request, GetHistoryRequest)
        _serialized(transport)


def test_a_duration_keeps_its_fraction(monkeypatch, transport, capsys):
    """`--wait-time 0.5` is a real number of seconds, not a count."""
    transport.input_peers = {"me": types.InputPeerSelf()}
    transport.answers = [types.messages.Messages(messages=[], topics=[], chats=[], users=[])]

    code, captured = _run(
        monkeypatch, capsys, "messages", "iter-messages", "--entity", "me",
        "--limit", "1", "--wait-time", "0.5")

    assert (code, captured.err) == (0, "")
    assert len(_serialized(transport)) == 1


@pytest.mark.parametrize(
    "build",
    [
        lambda: GetHistoryRequest(
            peer=types.InputPeerSelf(), offset_id=0, offset_date=None, add_offset=0,
            limit=1.5, max_id=0, min_id=0, hash=0),
        lambda: GetDialogsRequest(
            offset_date=None, offset_id=0, offset_peer=types.InputPeerEmpty(), limit=1.5, hash=0),
        lambda: GetParticipantsRequest(
            channel=types.InputChannel(4, 5), filter=types.ChannelParticipantsRecent(),
            offset=0, limit=1.5, hash=0),
        lambda: GetAdminLogRequest(
            channel=types.InputChannel(4, 5), q="", events_filter=None, admins=[],
            max_id=0, min_id=0, limit=1.5),
    ],
    ids=["messages", "dialogs", "participants", "admin log"],
)
def test_the_tl_requests_cannot_carry_a_fraction_of_a_count(build):
    """Why the count is kept whole: the request fails to serialize, and only
    once the client has connected."""
    with pytest.raises(struct.error):
        bytes(build())


def test_every_count_telethon_annotates_as_a_number_is_one_of_the_eight():
    counted = sorted(
        "{}.{}".format(command.group, command.cli_name)
        for command, param in _parameters() if param.name == "limit" and param.annotation is float)
    assert counted == sorted("{}.{}".format(group, name) for group, name, _extra in COUNTS)


# --- null: omitted, `null` and a text have one contract (issue #38) -----------


def test_null_has_one_contract_for_every_flag():
    """The contract of README "Flag values", for each flag of the CLI. A flag
    that takes text keeps the word `null` — a file named null is a file —
    unless its type is optional (`--parse-mode null`). A flag that takes no
    text reads `null` as "not set" where Telethon's default is None, or its
    type allows None (`--limit null`, `--code-callback null`). Anything else
    refuses it with exit code 2; a flag whose type does not settle the reading
    keeps the JSON `null`."""
    outcome = {"none": 0, "text": 0, "refused": 0}
    total = 0
    for _command, param in _parameters():
        annotation = _declared(param.name, param.annotation)
        allowed = scalar_types(annotation)
        builder = param.name in OBJECT_BUILDERS
        if builder:
            expected = None if param.default is None or "Optional" in repr(annotation) else "refused"
        elif allowed is None and param.name in NOT_FROM_A_FLAG:
            expected = None if param.default is None else "refused"
        elif allowed is None:
            # A list is all it takes, or a JSON value: not set only where the default is None.
            expected = None if _item_types(annotation) is None or param.default is None else "refused"
        elif type(None) in allowed or (param.default is None and str not in allowed):
            expected = None
        elif str in allowed:
            expected = "null"
        else:
            expected = "refused"

        try:
            value = parse_typed_value("null", annotation, _flag(param), default=param.default)
        except CLIError:
            value = "refused"
        assert value == expected, _flag(param)
        outcome["text" if value == "null" else "refused" if value == "refused" else "none"] += 1
        total += 1

    assert total > 340 and min(outcome.values()) > 0, outcome
