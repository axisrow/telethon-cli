import asyncio
import datetime
import getpass
import inspect
from pathlib import Path
import sys
import typing
from urllib.parse import unquote, urlsplit

import telethon
import telethon.hints
from telethon import TelegramClient
from telethon.errors import RPCError
from telethon.tl import functions, types
from telethon.tl.functions.messages import AddChatUserRequest, ExportChatInviteRequest

from .config import (
    ENV_SESSION,
    load_client_config,
    mask_proxy,
    resolve_client_config,
    validate_proxy_spec,
)
from .errors import CLIError, UncertainOutcomeError

try:
    from telethon.tl.tlobject import TLRequest
except ImportError:  # pragma: no cover - covered once bootstrap runs
    TLRequest = None

try:
    from telethon.errors import SessionPasswordNeededError
except ImportError:  # pragma: no cover - covered once bootstrap runs
    SessionPasswordNeededError = None

try:
    import python_socks  # noqa: F401 - availability flag for the proxy feature
except ImportError:  # pragma: no cover - covered once bootstrap runs
    python_socks = None

# The shared Floodgate. Without it no request is sent, so nothing can be
# refused by it either.
try:
    from telethon_floodgate import (
        DEFAULT_RPC_OPERATIONS,
        TRANSIENT_FLOOD_WAIT_MAX_SEC,
        RpcDispatchPolicy,
        TelegramRateLimitGate,
        TelegramRateLimitedError,
        attach_rpc_gate,
    )

    _GATE_ERRORS = (TelegramRateLimitedError,)
except ImportError:  # pragma: no cover - covered once bootstrap runs
    TelegramRateLimitGate = attach_rpc_gate = TRANSIENT_FLOOD_WAIT_MAX_SEC = None
    DEFAULT_RPC_OPERATIONS = RpcDispatchPolicy = None
    _GATE_ERRORS = ()


# The shared Floodgate prices `InviteToChannelRequest`, the same write on a
# supergroup or a channel, as an admin action, but does not know these two
# requests of `chats add-member` and `chats export-invite`: unregistered, they
# would fall into its permissive `default` bucket with a warn-once line. Drop
# a row once a Floodgate release registers it.
CHAT_WRITE_OPERATIONS = {
    AddChatUserRequest: "rpc_admin_action",
    ExportChatInviteRequest: "rpc_admin_action",
}


NO_AUTO_CONNECT_METHODS = frozenset({
    "connect",
    "disconnect",
    "set_proxy",
})

# Commands that sign in. The dispatcher connects the client for them but does
# not authorize it: signing in is what the command itself does, so it has to
# reach a client that is not logged in yet.
SIGN_IN_METHODS = frozenset({
    "start",
    "sign_in",
    "sign_up",
    "send_code_request",
    "qr_login",
})

# Commands that get a client the dispatcher connects but does not sign in:
# they sign in themselves, or they answer about the connection itself.
CONNECT_FIRST_METHODS = SIGN_IN_METHODS | frozenset({"is_connected"})


def _validate_call(target, args, kwargs, label):
    try:
        signature = inspect.signature(target)
    except (TypeError, ValueError):
        return

    try:
        signature.bind(*args, **kwargs)
    except TypeError as exc:
        raise CLIError("Invalid arguments for {}: {}".format(label, exc)) from exc


def _refuse_upstream_gap(method, kwargs):
    """Refuses a method branch that needs a request the installed telethon
    lacks, before any client exists. The check reads the installed build, so
    it retires itself with a telethon that ships the request."""
    if method != "edit_folder" or kwargs.get("unpack") is None:
        return
    if not hasattr(functions.folders, "DeleteFolderRequest"):
        raise CLIError(
            "`dialogs edit-folder --unpack` cannot run with the installed telethon {}: "
            "`edit_folder` sends folders.DeleteFolderRequest, which this build lacks. "
            "Unpack the folder from another Telegram client; `--entity` with "
            "`--folder` is not affected.".format(telethon.__version__)
        )


# What telethon 1.46.0 accepts in `send_message`/`send_file` but silently
# leaves out of the request it builds: `send_message`'s file branch forwards a
# subset to `send_file`, `send_file` puts no `**kwargs` key into the request
# and its album branch drops the single-file options (telethon's
# client/messages.py and client/uploads.py). tests/test_send_guards.py holds
# every row to the real methods on a scripted sender, so a telethon that
# starts forwarding a field turns its entry red. A flag set to a value other
# than its default, whose parameter is listed for the branch, is refused
# before a client exists: sending while silently dropping `--noforwards`
# would promise protection that was never requested.
_DROPPED_FLAGS = {
    "send_message": {
        "text": ("without a file", (
            "invert_media", "quick_reply_shortcut",
            # Only the file branch reads these; the text request ignores them.
            "attributes", "thumb", "force_document", "supports_streaming",
            "nosound_video",
        )),
        "file": ("with a file", (
            "link_preview", "update_stickersets_order", "quick_reply_shortcut",
            "noforwards", "invert_media", "allow_paid_floodskip",
            "schedule_repeat_period", "allow_paid_stars", "suggested_post",
        )),
        "album": ("with an album (a list of files)", (
            "link_preview", "update_stickersets_order", "quick_reply_shortcut",
            "noforwards", "invert_media", "allow_paid_floodskip",
            "schedule_repeat_period", "allow_paid_stars", "suggested_post",
            "buttons", "attributes", "thumb", "nosound_video",
        )),
    },
    "send_file": {
        # A single file: every named parameter reaches SendMediaRequest. The
        # `**kwargs` keys below are handled for every command.
        "album": ("with an album (a list of files)", (
            "mime_type", "file_size", "attributes", "thumb", "allow_cache",
            "voice_note", "video_note", "buttons", "ttl", "nosound_video",
        )),
    },
}


def _send_branch(bound):
    """The branch of ``send_message``/``send_file`` the bound ``file`` picks:
    ``text`` (no file), ``file`` (one file), ``album`` (a list of files)."""
    file = bound.arguments.get("file")
    if file is None:
        return "text"
    return "album" if telethon.utils.is_list_like(file) else "file"


def _refuse_dropped_flags(command, args, kwargs):
    """Before a client exists: refuses a flag the installed telethon accepts
    but silently leaves out of the request it sends (``_DROPPED_FLAGS``), and
    a ``--kwargs-json`` key the method only swallows as ``**kwargs``."""
    signature = getattr(command, "signature", None)
    if signature is None:
        return
    try:
        bound = signature.bind_partial(*args, **kwargs)
    except TypeError:
        return  # a binding error: _validate_call reports it itself

    # telethon methods that take ``**kwargs`` (send_file) change nothing for a
    # key the signature does not name.
    unknown = sorted(key for key in kwargs if key not in signature.parameters)
    if unknown:
        raise CLIError(
            "`{} {}` ignores keys its method does not name (telethon's **kwargs): "
            "{}. Pass only parameters the method names.".format(
                command.group, command.cli_name, ", ".join(unknown)))

    branches = _DROPPED_FLAGS.get(command.name)
    if branches is None:
        return
    branch = _send_branch(bound)
    if branch not in branches:
        return  # a branch where every named parameter reaches the request
    label, names = branches[branch]
    set_names = [
        name for name in names
        if name in bound.arguments and bound.arguments[name] != signature.parameters[name].default
    ]
    if set_names:
        flags = ", ".join("--{}".format(name.replace("_", "-")) for name in set_names)
        raise CLIError(
            "`{} {}` {} would silently ignore the flags you set: {}. telethon {} "
            "accepts them but builds no request field for them. Drop {}, or update "
            "telethon to a build that forwards them.".format(
                command.group, command.cli_name, label, flags, telethon.__version__, flags))


async def _maybe_await(value):
    if inspect.isawaitable(value):
        value = await value
    if hasattr(value, "__aiter__"):
        return [item async for item in value]
    return value


def _run(value):
    if inspect.isawaitable(value):
        try:
            return asyncio.run(value)
        except _GATE_ERRORS as exc:
            # Refused here, before anything was sent.
            raise CLIError("Floodgate: {}".format(exc)) from exc
    return value


def _session_exists(session):
    session_path = Path(session)
    if session_path.exists():
        return True
    if session_path.suffix:
        return False
    return session_path.with_suffix(".session").exists()


def _ensure_session_directory(session):
    session_path = Path(session)
    directory = session_path.parent
    if not directory:
        return
    directory.mkdir(parents=True, exist_ok=True)


def _session_file_paths(session):
    session_path = Path(session)
    db_path = session_path if session_path.suffix else session_path.with_suffix(".session")
    return (
        db_path,
        Path(str(db_path) + "-journal"),
        Path(str(db_path) + "-shm"),
        Path(str(db_path) + "-wal"),
    )


def _remove_session_files(session):
    removed = []
    for path in _session_file_paths(session):
        if not path.exists():
            continue
        path.unlink()
        removed.append(str(path))
    return removed


def _prompt(label, *, secret=False):
    if not sys.stdin.isatty():
        raise CLIError("Interactive authentication requires a TTY")
    if secret:
        return getpass.getpass(label)
    print(label, file=sys.stderr, end="", flush=True)
    return sys.stdin.readline().strip()


async def _authorize_client(client, namespace):
    if await client.is_user_authorized():
        return client

    if not sys.stdin.isatty():
        raise CLIError(
            "No saved Telegram session was found and interactive login requires a TTY. "
            "Run `telethon-cli login` in an interactive terminal first."
        )

    phone = _prompt("Telegram phone number: ")
    if not phone:
        raise CLIError("Telegram phone number is required")

    sent = await client.send_code_request(phone)
    code = _prompt("Telegram login code: ")
    if not code:
        raise CLIError("Telegram login code is required")

    try:
        await client.sign_in(phone=phone, code=code, phone_code_hash=sent.phone_code_hash)
    except Exception as exc:
        if SessionPasswordNeededError is None or not isinstance(exc, SessionPasswordNeededError):
            raise
        password = load_client_config(namespace).password
        if not password:
            password = _prompt("Telegram 2FA password: ", secret=True)
        if not password:
            raise CLIError("Telegram 2FA password is required")
        await client.sign_in(password=password)

    if not await client.is_user_authorized():
        raise CLIError("Telegram login failed")
    return client


def _proxy_arg(proxy_spec):
    """Telethon proxy tuple ("socks5"/"socks4"/"http", host, port, rdns, user, pass)."""
    if python_socks is None:
        raise CLIError(
            "A proxy is configured but python-socks is not installed, and telethon "
            "would silently ignore it. Install it with: pip install 'telethon-cli[proxy]'"
        )
    split = urlsplit(proxy_spec)
    # urlsplit keeps percent-encoding in .username/.password; the proxy expects
    # the decoded credentials ("p%40ss" must arrive as "p@ss").
    username = unquote(split.username) if split.username else None
    password = unquote(split.password) if split.password else None
    return (split.scheme, split.hostname, split.port, True, username, password)


async def _gate_sleep(seconds):
    print("Floodgate: waiting {:.0f}s before the next Telegram request".format(seconds), file=sys.stderr)
    await asyncio.sleep(seconds)


def _attach_floodgate(client, account):
    """Puts the shared Floodgate in front of every request ``client`` sends.

    Runs before the client connects, so its first request is gated like every
    other one. The gate lives in memory: each CLI process starts with empty
    windows. A wait it asks for is slept through while the shared policy calls
    it transient and refused otherwise (see ``_run``) instead of being sent.
    The account's buckets are keyed by its session.
    """
    if TelegramRateLimitGate is None:
        raise CLIError(
            "telethon-floodgate is not installed, and no request is sent without Floodgate "
            "protection. Install it with: pip install 'telethon-cli[floodgate]'"
        )
    try:
        attach_rpc_gate(client, TelegramRateLimitGate(), account,
                        policy=RpcDispatchPolicy(
                            operations={**DEFAULT_RPC_OPERATIONS, **CHAT_WRITE_OPERATIONS}),
                        gate_wait_max_sec=TRANSIENT_FLOOD_WAIT_MAX_SEC, sleep=_gate_sleep)
    except Exception as exc:
        raise CLIError(
            "Floodgate protection could not be initialized ({}: {}), and no request is "
            "sent without it.".format(type(exc).__name__, exc)
        ) from exc


def create_client(namespace, **client_options):
    config = load_client_config(namespace)
    _ensure_session_directory(config.session)
    # The client settings that were given; `client_options` (the write
    # commands) still win over them.
    options = dict(config.tuning)
    if config.proxy:
        options["proxy"] = _proxy_arg(config.proxy)
    options.update(client_options)
    client = TelegramClient(config.session, config.api_id, config.api_hash, **options)
    _attach_floodgate(client, config.session)
    return client


async def _connected_client(namespace, **client_options):
    """A client from ``create_client`` that is connected, and nothing more."""
    client = create_client(namespace, **client_options)
    try:
        await client.connect()
    except BaseException:
        await _disconnect(client)
        raise
    return client


async def _authorized_client(namespace, *, allow_interactive_login=True, client_options=None):
    client = await _connected_client(namespace, **(client_options or {}))
    if await client.is_user_authorized():
        return client

    if not allow_interactive_login:
        await _disconnect(client)
        raise CLIError(
            "No saved Telegram session was found for '{}'. Run `telethon-cli login` first."
            .format(load_client_config(namespace).session)
        )

    try:
        return await _authorize_client(client, namespace)
    except Exception:
        await _disconnect(client)
        raise


def login(namespace):
    return _run(_login_async(namespace))


async def _login_async(namespace):
    bot_token = getattr(namespace, "bot_token", None)
    if bot_token:
        return await _bot_login(namespace, bot_token)

    client = await _authorized_client(namespace, allow_interactive_login=True)
    session = load_client_config(namespace).session
    try:
        return {
            "authorized": True,
            "session": session,
        }
    finally:
        await _disconnect(client)


async def _bot_login(namespace, bot_token):
    """Signs in as a bot: its token is all Telegram asks for, no phone or code."""
    client = await _connected_client(namespace)
    try:
        if not await client.is_user_authorized():
            await client.sign_in(bot_token=bot_token)
        if not await client.is_user_authorized():
            raise CLIError("Bot login failed")
        return {
            "authorized": True,
            "session": load_client_config(namespace).session,
        }
    finally:
        await _disconnect(client)


def logout(namespace):
    return _run(_logout_async(namespace))


async def _logout_async(namespace):
    session = load_client_config(namespace).session
    if not _session_exists(session):
        return {
            "authorized": False,
            "logged_out": False,
            "session": session,
        }

    client = create_client(namespace)
    logged_out = False
    try:
        await client.connect()
        if await client.is_user_authorized():
            logged_out = await client.log_out()
    finally:
        await _disconnect(client)

    removed_files = _remove_session_files(session)
    return {
        "authorized": False,
        "logged_out": bool(logged_out or removed_files),
        "session": session,
    }


async def _invoke_request_with_client(namespace, request):
    if TLRequest is not None and not isinstance(request, TLRequest):
        raise CLIError("Client invocation expects a TLRequest instance")

    client = await _authorized_client(namespace)
    try:
        return await client(request)
    finally:
        await _disconnect(client)


def refuse_client(value, feature):
    """Refuses a TelegramClient: the class, a subclass, or an instance. Clients
    exist only through ``create_client``; one made anywhere else has no
    Floodgate, so a method that connects by itself would send ungated.

    The check reads telethon's own class, not the (test-rebindable) global
    ``create_client`` uses: the refusal must hold however ``TelegramClient``
    is patched."""
    classes = {telethon.TelegramClient}
    if inspect.isclass(TelegramClient):
        classes.add(TelegramClient)
    is_client = any(
        (inspect.isclass(value) and issubclass(value, cls)) or isinstance(value, cls)
        for cls in classes)
    if is_client:
        raise CLIError(
            "{} cannot create a TelegramClient: clients exist only through `create_client`, "
            "which attaches the Floodgate. Use the CLI command for the method, or send a "
            "request with `call <TLRequest> --client-invoke`.".format(feature)
        )


# Telethon on its own re-sends a request: `request_retries` times after a 5xx
# answer, once more after sleeping through a short flood wait, and again when
# it reconnects after a dropped connection (`auto_reconnect`). A write is
# instead dispatched exactly once and its outcome reported, so all three are
# switched off for write commands.
WRITE_CLIENT_OPTIONS = {
    "request_retries": 0,
    "flood_sleep_threshold": 0,
    "auto_reconnect": False,
}


def _require_explicit_session(namespace, command):
    """Write commands never fall back to the project's default session."""
    _, source = resolve_client_config(namespace)[ENV_SESSION]
    if source == "default":
        raise CLIError(
            "`{}` changes Telegram and needs an explicitly selected account: pass "
            "--session (or set TG_SESSION). The default project session is not used."
            .format(command)
        )


def _describe(exc):
    if isinstance(exc, asyncio.CancelledError):
        # What telethon does to a pending request when the connection is lost.
        return "the connection was lost before an answer arrived"
    return "{}: {}".format(type(exc).__name__, exc)


def run_write(namespace, command, operation):
    """Runs ``await operation(client, send)`` and reports what the write did.

    ``send`` dispatches exactly one request. Whatever fails before that is an
    ordinary ``CLIError``. Once the request is on the wire, only an explicit
    Telegram error proves that nothing was written; any other failure, or an
    answer without the id of what was created, raises ``UncertainOutcomeError``.
    Nothing is ever retried.
    """
    _require_explicit_session(namespace, command)
    state = {"sent": False}

    async def send(client, request):
        state["sent"] = True
        try:
            return await client(request)
        except _GATE_ERRORS:
            state["sent"] = False  # the Floodgate refused it: nothing left the client
            raise

    def uncertain(cause):
        return UncertainOutcomeError(
            "Uncertain outcome of `{}`: {}. The write may or may not have been "
            "applied; check what exists before running the command again. "
            "Nothing was retried.".format(command, cause)
        )

    try:
        result = _run(_write_async(namespace, operation, send))
    except KeyboardInterrupt:
        if state["sent"]:
            raise uncertain("interrupted after the request was sent") from None
        raise
    except (Exception, asyncio.CancelledError) as exc:
        if state["sent"] and not isinstance(exc, RPCError):
            raise uncertain("Telegram did not confirm it ({})".format(_describe(exc))) from exc
        if isinstance(exc, CLIError):
            raise
        if state["sent"]:
            raise CLIError("Telegram rejected `{}`: {}".format(command, _describe(exc))) from exc
        raise CLIError(
            "`{}` failed before the request was sent: {}".format(command, _describe(exc))
        ) from exc

    if result is None:
        raise uncertain("Telegram accepted the request, but its answer carries no id")
    return result


async def _disconnect(client):
    """Closing the client must not decide what the write did: Telegram has
    already answered, so a failure here is only reported.

    A client that holds no update state — it never connected, or its connect
    failed before Telegram answered — has nothing real to save, and
    telethon's disconnect would still write that empty state over the
    session's saved positions (issue #27). For such a client the state save
    is skipped and the disconnect runs as usual."""
    # ponytail: reads telethon's private `_message_box` and
    # `_save_states_and_entities`; a build that renames them falls back to
    # telethon's own save, and test_coverage_contract.py pins both names so
    # the daily coverage job goes red instead.
    is_empty = getattr(getattr(client, "_message_box", None), "is_empty", None)
    if is_empty is not None and is_empty():
        async def _save_nothing():
            pass  # telethon's `_save_states_and_entities`, minus the wipe

        client._save_states_and_entities = _save_nothing
    try:
        await client.disconnect()
    except Exception as exc:
        print("Warning: could not disconnect cleanly: {}".format(_describe(exc)), file=sys.stderr)


async def _write_async(namespace, operation, send):
    client = await _authorized_client(namespace, client_options=WRITE_CLIENT_OPTIONS)
    try:
        result = await operation(client, send)
    except BaseException:
        await _disconnect(client)
        raise
    await _disconnect(client)
    return result


def _as_called(signature):
    """``signature`` as the method is called, ``self`` left out. The registry
    still keeps the unbound signature on this head (PR #63 takes ``self`` off
    there): bound with it, a positional argument lands one parameter early,
    and a positional album read as no file (issue #39). A no-op once the
    signature has no ``self``."""
    parameters = list(signature.parameters.values())
    if parameters and parameters[0].name in ("self", "cls"):
        return signature.replace(parameters=parameters[1:])
    return signature


def _bound(command, args, kwargs):
    """The call bound to the command's signature, or ``None`` when it does not
    bind: the check that binds it for good reports that itself."""
    signature = getattr(command, "signature", None)
    if signature is None:
        return None
    try:
        return _as_called(signature).bind_partial(*args, **kwargs)
    except TypeError:
        return None


def _are_messages(value):
    """Message objects, one or many: telethon reads the id off each of them."""
    items = value if isinstance(value, list) else [value]
    return bool(items) and all(isinstance(item, _MESSAGE_OBJECTS) for item in items)


_MESSAGE_OBJECTS = tuple(kind for kind in typing.get_args(telethon.hints.MessageIDLike) if kind is not int)


def _read_acknowledge_max_id(command, bound, kwargs):
    """``send_read_acknowledge`` reads the id off ``message.id``, so the integer
    ids its own annotation and docstring admit failed on ``'int' object has no
    attribute 'id'``, and an empty list asked for the whole chat to be read
    (issue #42). Ids now name what to read up to: the highest of them, which is
    what the method makes of them. An explicit ``--max-id`` keeps its priority
    over ``--message``; ``--max-id null`` is none, so there the ids are read.
    Message objects are telethon's own to read."""
    if command.name != "send_read_acknowledge" or kwargs.get("max_id") is not None:
        return
    message = bound.arguments.get("message")
    if message is None or _are_messages(message):
        return
    ids = [message] if type(message) is int else message if isinstance(message, list) else None
    if ids is None or not ids or not all(type(item) is int for item in ids):
        raise CLIError(
            "--message takes integer message ids or Message objects, one kind per list and "
            "at least one (an empty list would mark the whole chat as read). To read up to "
            "a message, name its id with --max-id")
    kwargs["max_id"] = max(ids)


def _dialogs_offset_date(command, bound, kwargs):
    """``get_dialogs`` and ``iter_dialogs`` call ``.timestamp()`` on the offset
    date they are given, which a number does not have (issue #41): the number
    is handed over as the date it names, Unix seconds in UTC. One outside the
    range of a TL ``date`` is refused before any client exists."""
    from .serialization import UNIX_TIME_PARAMETERS

    if (command.name, "offset_date") not in UNIX_TIME_PARAMETERS:
        return
    value = bound.arguments.get("offset_date")
    if value is None or isinstance(value, datetime.datetime):
        return
    try:
        if type(value) not in (int, float) or not -(2 ** 31) <= value < 2 ** 31:
            raise OverflowError
        kwargs["offset_date"] = datetime.datetime.fromtimestamp(value, datetime.timezone.utc)
    except (OverflowError, OSError, ValueError):
        raise CLIError(
            "--offset-date must be Unix time in seconds (UTC) from {} to {}, not {!r}".format(
                datetime.datetime.fromtimestamp(-(2 ** 31), datetime.timezone.utc).date(),
                datetime.datetime.fromtimestamp(2 ** 31 - 1, datetime.timezone.utc).date(),
                value)) from None


def _adapt_arguments(command, args, kwargs):
    """Before a client exists: what telethon 1.46.0 cannot take the way the
    flag reads it is given as what it takes, or refused if it names no date
    and no message. ``kwargs`` is changed in place."""
    bound = _bound(command, args, kwargs)
    if bound is not None:
        _read_acknowledge_max_id(command, bound, kwargs)
        _dialogs_offset_date(command, bound, kwargs)


def _refuse_mistyped_arguments(command, args, kwargs):
    """Before a client exists: a value its parameter's type does not take, from
    flags and from ``--args-json``/``--kwargs-json`` alike (issues #38 #39
    #40), by ``serialization.check_arguments``, and one list of entities per
    file where the call has a single file (issue #39)."""
    from .serialization import check_arguments

    signature = getattr(command, "signature", None)
    if signature is not None:
        signature = _as_called(signature)
        check_arguments(signature, args, kwargs, command.name)
        _refuse_entities_of_an_album_for_one_file(command, signature, args, kwargs)


def _refuse_entities_of_an_album_for_one_file(command, signature, args, kwargs):
    """``--formatting-entities`` of the send commands comes as a flat list for
    one file, or as one list per file of an album, which ``send_message`` hands
    on to ``send_file``. For a single file a nested list used to pass and to
    fail at the wire (``TypeError``), after the client had connected: it is
    refused here, before any client exists. The branch is the one the send
    guards read (``_send_branch``), of the call bound as the method is
    called, so a positional album is an album too."""
    from .serialization import one_list_per_file

    if command.name not in ("send_message", "send_file"):
        return
    try:
        bound = signature.bind_partial(*args, **kwargs)
    except TypeError:
        return  # a call the method cannot take is reported where it binds for good
    if one_list_per_file(bound.arguments.get("formatting_entities")) and _send_branch(bound) != "album":
        raise CLIError(
            "`{} {}` takes one flat list of entities in --formatting-entities, not a list of "
            "lists: one list per file is for an album, `--file` with several files. Nothing "
            "was sent.".format(command.group, command.cli_name))


def _read_set_proxy(command, args, kwargs):
    """``base set-proxy`` owns ``--proxy``: read it like the client flag of
    every other command, as a URL, and hand telethon what ``set_proxy`` takes.

    Returns the URL, or ``None`` when none was given, and the arguments to call
    the method with.
    """
    if command.name != "set_proxy" or not (args or "proxy" in kwargs):
        return None, args, kwargs

    url = args[0] if args else kwargs["proxy"]
    if not isinstance(url, str):
        raise CLIError("--proxy must be a proxy URL, not {!r}".format(url))
    proxy = _proxy_arg(validate_proxy_spec(url, source="--proxy"))
    if args:
        return url, [proxy] + list(args[1:]), kwargs
    return url, args, dict(kwargs, proxy=proxy)


async def _run_public_command_async(namespace, command, args, kwargs):
    # First thing in the coroutine, before anything is made: what telethon
    # cannot take the way the flag reads it is given as what it takes.
    _adapt_arguments(command, args, kwargs)
    # Before anything is made: a value of a type the method does not take is
    # refused, for flags and for `--args-json`/`--kwargs-json` alike.
    _refuse_mistyped_arguments(command, args, kwargs)
    static = inspect.getattr_static(telethon.TelegramClient, command.name, None)
    if isinstance(static, staticmethod):
        # A static method needs no client (issue #36): `buttons
        # build-reply-markup` runs without credentials, a session or a
        # connection.
        _validate_call(static.__func__, args, kwargs, command.dotted_path)
        return static.__func__(*args, **kwargs)
    proxy_url, args, kwargs = _read_set_proxy(command, args, kwargs)
    if command.name in NO_AUTO_CONNECT_METHODS:
        client = create_client(namespace)
    elif command.name in CONNECT_FIRST_METHODS:
        client = await _connected_client(namespace)
    else:
        client = await _authorized_client(namespace)

    try:
        method = getattr(client, command.name)
        _validate_call(method, args, kwargs, command.dotted_path)
        if command.name == "disconnect" and not client.is_connected():
            # Nothing was ever connected in this process: running telethon's
            # disconnect would only record an empty update state over the
            # session's real positions (issue #27). Say so instead.
            result = {"connected": False, "disconnected": False}
        else:
            if command.name == "edit_admin":
                await _refuse_rights_a_normal_group_cannot_hold(client, command, args, kwargs)
            result = await _maybe_await(method(*args, **kwargs))
        if proxy_url is not None:
            # The proxy now sits on a client that is about to be discarded, so
            # the command tries it: it connects through it and reports whether
            # that worked.
            try:
                await client.connect()
                connected = await client.is_connected()
            except Exception as exc:
                raise CLIError(
                    "Could not connect through {}: {}".format(mask_proxy(proxy_url), _describe(exc))
                ) from exc
            return {"proxy": mask_proxy(proxy_url), "connected": bool(connected)}
        if command.name == "qr_login" and callable(getattr(result, "wait", None)):
            # `qr_login` only draws the code; the session is signed in when
            # `wait` sees it scanned, so the command waits for that.
            print(
                "Log in by opening this link, valid until {}: {}".format(result.expires, result.url),
                file=sys.stderr,
            )
            try:
                result = await _maybe_await(result.wait())
            except asyncio.TimeoutError as exc:
                raise CLIError(
                    "The login link expired before it was opened; run the command again"
                ) from exc
        return result
    finally:
        await _disconnect(client)


async def _refuse_rights_a_normal_group_cannot_hold(client, command, args, kwargs):
    """``chats edit-admin`` in a normal group: the group has only the overall
    admin status, and telethon 1.46.0 sends that status alone there, leaving
    every right flag out of the request. Without ``--is-admin`` it derives the
    status from the rights and crashes on the way (``KeyError: 'change_info'``);
    with one, it would send the opposite of what was asked (``--is-admin false
    --pin-messages true`` removes the admin status). So the request that changes
    the status is not made without an explicit ``--is-admin``, nor with a right
    flag next to one: the peer has to be resolved to tell a group from a
    supergroup, which may itself ask Telegram (a username, an id the session
    does not know yet), so the refusal comes after the client and before that
    request (issue #43). A supergroup keeps its rights per permission."""
    is_admin = kwargs.get("is_admin")
    rights = _right_flags(command, kwargs)
    if is_admin is not None and not rights:
        return
    entity = args[0] if args else kwargs.get("entity")
    if entity is None:
        return
    if not isinstance(await client.get_input_entity(entity), types.InputPeerChat):
        return
    if is_admin is None:
        raise CLIError(
            "`chats edit-admin` in a normal group has only the overall admin status, no right "
            "per permission: a permission flag would either fail or make the user a full "
            "admin. Say which it is: --is-admin true (admin with every right) or --is-admin "
            "false. Nothing was changed.")
    raise CLIError(
        "`chats edit-admin` in a normal group has only the overall admin status: telethon would "
        "leave {} out of the request and send --is-admin {} alone, which {}. Drop the right "
        "flags, or grant them in a supergroup. Nothing was changed.".format(
            ", ".join(rights), "true" if is_admin else "false",
            "makes the user an admin with every right" if is_admin else "removes the admin status"))


def _right_flags(command, kwargs):
    """The flags ``edit_admin`` was given besides ``entity``, ``user`` and
    ``--is-admin``, by the method's own signature, set to something. They are
    all keyword-only, so they are in ``kwargs`` however they were given."""
    signature = getattr(command, "signature", None)
    if signature is None:
        return []
    return ["--{}".format(name.replace("_", "-"))
            for name, value in kwargs.items()
            if name in signature.parameters and name not in ("entity", "user", "is_admin")
            and value is not None]


def _default_get_messages_limit(command, args, kwargs):
    """``get_messages`` is ``iter_messages`` with one positional argument's
    defaults: telethon substitutes ``limit=1``, or ``None`` for a
    ``min_id``+``max_id`` range, but only when it receives exactly one
    positional argument (client/messages.py). The dispatcher passes every
    argument by name, so the substitution never fired and ``--entity`` without
    ``--limit`` paged through the whole chat. The same safe default applies to
    flags and JSON; ``--limit`` wins whenever it was given — 0, a number, or
    an explicit ``null`` (= None: read everything) — and ``iter-messages``
    keeps its own semantics."""
    if command.name != "get_messages":
        return
    signature = getattr(command, "signature", None)
    if signature is None:
        return
    try:
        bound = signature.bind_partial(*args, **kwargs)
    except TypeError:
        return  # a binding error: _validate_call reports it itself
    if "limit" in bound.arguments:
        return
    ranged = "min_id" in bound.arguments and "max_id" in bound.arguments
    kwargs["limit"] = None if ranged else 1


def run_public_command(namespace, command, args, kwargs):
    # Before a client exists: a branch telethon cannot run must not connect,
    # and a flag it would silently drop must not send.
    _refuse_upstream_gap(command.name, kwargs)
    _refuse_dropped_flags(command, args, kwargs)
    _default_get_messages_limit(command, args, kwargs)
    return _run(_run_public_command_async(namespace, command, args, kwargs))


def run_project_call(namespace, target, *, method_name=None, init_args=None,
                     init_kwargs=None, args=None, kwargs=None, client_invoke=False):
    init_args = [] if init_args is None else init_args
    init_kwargs = {} if init_kwargs is None else init_kwargs
    args = [] if args is None else args
    kwargs = {} if kwargs is None else kwargs

    if inspect.isclass(target):
        refuse_client(target, "`call --method`")
        _validate_call(target, init_args, init_kwargs, "{}.__init__".format(target.__qualname__))
        instance = target(*init_args, **init_kwargs)

        if method_name:
            method = getattr(instance, method_name, None)
            if method is None:
                raise CLIError("Class '{}' has no method '{}'".format(target.__qualname__, method_name))
            if not callable(method):
                raise CLIError("'{}' on '{}' is not callable".format(method_name, target.__qualname__))
            _validate_call(method, args, kwargs, "{}.{}".format(target.__qualname__, method_name))
            return _run(method(*args, **kwargs))

        if client_invoke:
            return _run(_invoke_request_with_client(namespace, instance))

        return instance

    if client_invoke:
        if callable(target):
            _validate_call(target, args, kwargs, getattr(target, "__qualname__", repr(target)))
            request = _run(target(*args, **kwargs))
        else:
            request = target
        return _run(_invoke_request_with_client(namespace, request))

    if callable(target):
        _validate_call(target, args, kwargs, getattr(target, "__qualname__", repr(target)))
        return _run(target(*args, **kwargs))

    if args or kwargs or init_args or init_kwargs or method_name:
        raise CLIError("Target '{}' is not callable".format(target))
    return target
