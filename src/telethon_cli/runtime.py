import asyncio
import contextlib
import datetime
import getpass
import inspect
import mimetypes
import os
import re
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
from telethon.tl.types import SendMessageCancelAction

from .config import (
    ENV_SESSION,
    load_client_config,
    mask_proxy,
    resolve_client_config,
    validate_proxy_spec,
)
from .errors import CLIError, UncertainOutcomeError

try:
    from telethon.tl.tlobject import TLObject, TLRequest
except ImportError:  # pragma: no cover - covered once bootstrap runs
    TLObject = TLRequest = None

try:
    from telethon.errors import (
        PasswordHashInvalidError,
        SessionPasswordNeededError,
        UnauthorizedError,
    )
except ImportError:  # pragma: no cover - covered once bootstrap runs
    PasswordHashInvalidError = SessionPasswordNeededError = UnauthorizedError = None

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
# they sign in themselves, or they answer about the connection or the session
# itself. A check that signed the session in first would answer about a state
# it had just changed (issue #32).
CONNECT_FIRST_METHODS = SIGN_IN_METHODS | frozenset({"is_connected", "is_user_authorized"})


def _bind_arguments(signature, args, kwargs, label):
    """The call bound to ``signature``: one that does not bind is a ``CLIError``
    that says why (a missing or repeated parameter, an unknown name)."""
    try:
        return signature.bind(*args, **kwargs)
    except TypeError as exc:
        raise CLIError("Invalid arguments for {}: {}".format(label, exc)) from exc


def _validate_call(target, args, kwargs, label):
    try:
        signature = inspect.signature(target)
    except (TypeError, ValueError):
        return

    _bind_arguments(signature, args, kwargs, label)


def sign_up_refused_upstream():
    """Whether the installed telethon's ``sign_up`` refuses before it touches
    the client: 1.46.0 raises for every call, since third-party applications
    cannot sign up for Telegram. A build that signs up gets as far as the
    client, and this answers ``False`` for it, so the refusal and the note
    that read it retire by themselves (issue #35).

    ``sign_up`` is a coroutine function: calling it builds the call and runs
    nothing, and it is started here on a stand-in for the client, which has
    no attribute a real sign-up could use. ponytail: a build that refuses
    with something other than ``ValueError``, or after touching the client,
    is not recognised; its refusal is telethon's own then."""
    sign_up = getattr(telethon.TelegramClient, "sign_up", None)
    if not inspect.iscoroutinefunction(sign_up):
        return False
    try:
        call = sign_up(object(), "0", "name")
    except TypeError:
        return False  # a build whose sign-up takes other arguments
    try:
        call.send(None)
    except ValueError:
        return True
    except Exception:
        pass  # as far as the client: a build that signs up
    finally:
        call.close()
    return False


def edit_folder_unpack_refused_upstream():
    """Whether the installed telethon lacks the request ``edit_folder
    --unpack`` sends."""
    return not hasattr(functions.folders, "DeleteFolderRequest")


def _refuse_upstream_gap(method, kwargs):
    """Refuses a method, or a method branch, that the installed telethon
    cannot run, before any client exists. Each check reads the installed
    build, so it retires itself with a telethon that can run it."""
    if method == "sign_up" and sign_up_refused_upstream():
        raise CLIError(
            "`auth sign-up` cannot run with the installed telethon {}: `sign_up` refuses every "
            "call, because third-party applications cannot sign up for Telegram (telethon "
            "issue #4050). Create the account in an official Telegram app, then sign in with "
            "`telethon-cli login`.".format(telethon.__version__)
        )
    if method != "edit_folder" or kwargs.get("unpack") is None:
        return
    if edit_folder_unpack_refused_upstream():
        raise CLIError(
            "`dialogs edit-folder --unpack` cannot run with the installed telethon {}: "
            "`edit_folder` sends folders.DeleteFolderRequest, which this build lacks. "
            "Unpack the folder from another Telegram client; `--entity` with "
            "`--folder` is not affected.".format(telethon.__version__)
        )


# What telethon 1.46.0 accepts in `send_message`/`send_file` but silently
# leaves out of the request it builds (telethon's client/messages.py and
# client/uploads.py). tests/test_send_guards.py and tests/test_dropped_flags_rest.py
# hold every row to the real methods on a scripted sender, so a telethon that
# starts forwarding a field turns its entry red. A flag set to a value other
# than its default that the call does not read (`_dropped_of`) is refused
# before a client exists: sending while silently dropping `--noforwards` would
# promise protection that was never requested.
#
# The sets are named by what leaves the flags out.

# `send_file` takes these and builds no field for them: its `**kwargs` swallows them.
_SWALLOWED_BY_SEND_FILE = (
    "link_preview", "update_stickersets_order", "quick_reply_shortcut",
    "noforwards", "invert_media", "allow_paid_floodskip",
    "schedule_repeat_period", "allow_paid_stars", "suggested_post",
)
# `send_message` reads these in its file branch only.
_READ_IN_THE_FILE_BRANCH = (
    "attributes", "thumb", "force_document", "supports_streaming", "nosound_video",
)
# A photo uploaded in this call goes out as the photo alone: of the options of
# an upload it takes only its size and its progress.
_OF_AN_UPLOADED_PHOTO = (
    "mime_type", "attributes", "thumb", "voice_note", "video_note",
    "supports_streaming", "nosound_video",
)
# An http URL, a Bot API file id and a media object that is already on
# Telegram go into the request as it is: nothing is uploaded, nothing is read.
_OF_A_FILE_NOT_UPLOADED = _OF_AN_UPLOADED_PHOTO + ("file_size", "progress_callback")
# The album branch of `send_file` forwards none of the single-file options.
_NOT_IN_AN_ALBUM = (
    "mime_type", "file_size", "attributes", "thumb", "allow_cache", "voice_note",
    "video_note", "buttons", "ttl", "nosound_video",
)
# `send_message` hands these to `send_file`, which drops them for an album.
_ALBUM_OF_SEND_MESSAGE = ("buttons", "attributes", "thumb", "nosound_video")
# A Message object brings its own text and entities.
_OF_A_MESSAGE_OBJECT = ("parse_mode", "formatting_entities")

_WITHOUT_A_FILE = ("invert_media", "quick_reply_shortcut") + _READ_IN_THE_FILE_BRANCH

# The rows that read no file: a text message, or a Message object as the
# message. A file or an album is read call by call (`_dropped_of`).
_DROPPED_FLAGS = {
    "send_message": {
        "text": ("without a file", _WITHOUT_A_FILE),
        # Sent through `send_file` with a subset of the flags.
        "message": (
            "with a Message that carries media",
            _SWALLOWED_BY_SEND_FILE + ("clear_draft",) + _READ_IN_THE_FILE_BRANCH
            + _OF_A_MESSAGE_OBJECT),
        "message-text": ("with a Message object as the message",
                         _WITHOUT_A_FILE + _OF_A_MESSAGE_OBJECT),
        "message-webpage": ("with a Message that carries a web page",
                            _WITHOUT_A_FILE + _OF_A_MESSAGE_OBJECT + ("link_preview",)),
    },
    "send_file": {},
}


def _send_branch(bound):
    """The branch of ``send_message``/``send_file`` the bound arguments pick:
    ``text`` (no file), ``file`` (one file), ``album`` (a list of files), or
    ``message``: a ``types.Message`` object as the message, which is sent with
    its own text and entities."""
    file = bound.arguments.get("file")
    if file is not None:
        return "album" if telethon.utils.is_list_like(file) else "file"
    return "message" if isinstance(bound.arguments.get("message"), types.Message) else "text"


def _file_kind(file, force_document=False):
    """How ``send_file`` sends ``file``, read as its ``_file_to_media`` reads
    it. Uploaded in this call it is a ``photo`` (an image, unless it is forced
    into a document), a ``video`` (by its name) or a ``document``. Otherwise it
    is an ``url`` (an http URL Telegram fetches), or ``existing``: a Bot API
    file id, or a media object that is already on Telegram, which goes into
    the request as it is. A name that is none of these is no file to telethon
    either: it refuses it itself, so it reads as a document, of which little
    is dropped."""
    if isinstance(file, Path):
        file = str(file.absolute())
    if (not isinstance(file, (str, bytes, types.InputFile, types.InputFileBig))
            and not hasattr(file, "read")):
        return "existing"
    if isinstance(file, str) and not os.path.isfile(file):
        if re.match("https?://", file):
            return "url"
        if telethon.utils.resolve_bot_file_id(file):
            return "existing"
    if not force_document and telethon.utils.is_image(file):
        return "photo"
    if not force_document and telethon.utils.is_video(file):
        return "video"
    return "document"


def _is_video_mime(file, given):
    """Whether ``send_file`` sends an uploaded document with ``nosound_video``:
    under a mime type whose type is ``video``, the one it was given (an empty
    one stays empty and is not guessed from the name again), else the one
    guessed from the file's name. Two lines of telethon's, ``get_attributes``
    and ``_file_to_media``, read as they are."""
    name = file if isinstance(file, str) else getattr(file, "name", "unnamed")
    mime = mimetypes.guess_type(name)[0] if given is None else given
    return bool(mime) and mime.split("/")[0] == "video"


def _dropped_of_files(command, bound):
    """What ``send_file`` leaves out for the file or the album the call
    ``bound`` describes: (a label for the message, the names of the flags).

    A document uploaded in this call takes every option of an upload but the
    video ones: ``video_note`` and ``supports_streaming`` only as a video that
    is not forced into a document, ``nosound_video`` only under a video mime
    type. An album forwards none of the single-file options; it takes
    ``supports_streaming`` when one of its files is such a video, the progress
    callback when one is uploaded here, and ``force_document`` when one is not
    already on Telegram."""
    file = bound.arguments["file"]
    album = telethon.utils.is_list_like(file)
    forced = bool(bound.arguments.get("force_document"))
    kinds = [_file_kind(item, forced) for item in (file if album else [file])]

    if not album:
        (kind,) = kinds
        if kind in ("photo", "video", "document"):
            unread: set = set(_OF_AN_UPLOADED_PHOTO) if kind == "photo" else set()
            if kind != "video":
                unread |= {"video_note", "supports_streaming"}
            if not _is_video_mime(file, bound.arguments.get("mime_type")):
                unread.add("nosound_video")
            if kind == "photo":
                label = "with a photo uploaded in this call"
            elif kind == "video":
                label = "with a video uploaded in this call under another mime type"
            elif telethon.utils.is_video(file):
                label = "with a video uploaded in this call as a document"
            else:
                label = "with a file uploaded in this call that is no video"
        else:
            unread: set = set(_OF_A_FILE_NOT_UPLOADED)
            if kind == "existing":
                unread.add("force_document")
                label = "with a file that is already on Telegram (a Bot API file id or a media object)"
            else:
                label = "with a file that is an http URL"
        if command.name == "send_file":
            return label, unread
        return label, set(_SWALLOWED_BY_SEND_FILE) | (unread & set(_READ_IN_THE_FILE_BRANCH))

    uploaded = any(kind in ("photo", "video", "document") for kind in kinds)
    names: set = set(_NOT_IN_AN_ALBUM if command.name == "send_file"
                     else _SWALLOWED_BY_SEND_FILE + _ALBUM_OF_SEND_MESSAGE)
    label = "with an album (a list of files)"
    if not uploaded:
        label = "with an album (a list of files) in which nothing is uploaded"
        names.add("progress_callback")
    if "video" not in kinds:
        names.add("supports_streaming")
        if uploaded:
            label = "with an album (a list of files) in which no file is a video"
    if all(kind == "existing" for kind in kinds):
        names.add("force_document")
    return label, names


def _dropped_of(command, bound):
    """What ``command`` leaves out of the request for the call ``bound``
    describes: (a label for the message, the names of the flags), or
    ``(None, ())`` where every named parameter reaches the request."""
    branch = _send_branch(bound)
    if branch in ("file", "album"):
        return _dropped_of_files(command, bound)
    if branch == "message":
        media = bound.arguments["message"].media
        if not media:
            return _DROPPED_FLAGS["send_message"]["message-text"]
        key = "message-webpage" if isinstance(media, types.MessageMediaWebPage) else "message"
        return _DROPPED_FLAGS["send_message"][key]
    return _DROPPED_FLAGS[command.name].get(branch, (None, ()))


def _refuse_dropped_flags(command, args, kwargs):
    """Before a client exists: refuses a flag the installed telethon accepts
    but silently leaves out of the request it sends (``_DROPPED_FLAGS``), and
    a ``--kwargs-json`` key the method only swallows as ``**kwargs``. The
    arguments are already bound to the signature the method is called with
    (``run_public_command``), so a positional ``file`` picks the branch like
    ``--file`` does."""
    signature = getattr(command, "signature", None)
    if signature is None:
        return
    bound = signature.bind_partial(*args, **kwargs)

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
    label, names = _dropped_of(command, bound)
    set_names = [
        parameter for parameter in signature.parameters
        if parameter in names and parameter in bound.arguments
        and bound.arguments[parameter] != signature.parameters[parameter].default
    ]
    if set_names:
        flags = ", ".join("--{}".format(name.replace("_", "-")) for name in set_names)
        raise CLIError(
            "`{} {}` {} would silently ignore the flags you set: {}. telethon {} "
            "accepts them but builds no request field for them. Drop {}, or update "
            "telethon to a build that forwards them.".format(
                command.group, command.cli_name, label, flags, telethon.__version__, flags))


# What a streamed iterator returns once its last item was handed over: the
# lines are out, and there is nothing left for `app.main` to render.
STREAMED = object()


async def _maybe_await(value, emit=None):
    if inspect.isawaitable(value):
        value = await value
    if hasattr(value, "__aiter__"):
        if emit is not None:
            # Streamed (issue #56): each item is handed over as it arrives. An
            # `emit` that fails (its reader went away) ends the read here, and
            # the caller's `finally` still closes the client.
            async for item in value:
                emit(item)
            return STREAMED
        collect = getattr(value, "collect", None)
        if callable(collect):
            # telethon's own request iterator: its TotalList keeps the total
            # the iterator reported, as `get_messages` returns it (issue #46).
            return await collect()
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


def _session_db_path(session):
    """The file telethon opens for a session given as text: ``SQLiteSession``
    appends ``.session`` unless the name already ends with it, so any other
    dot is part of the name — ``with.dot`` is ``with.dot.session``. Found, and
    removed, by no other rule (issue #51)."""
    name = str(session)
    if not name.endswith(".session"):
        name += ".session"
    return Path(name)


def _session_exists(session):
    return _session_db_path(session).exists()


def _ensure_session_directory(session):
    session_path = Path(session)
    directory = session_path.parent
    if not directory:
        return
    directory.mkdir(parents=True, exist_ok=True)


def _session_file_paths(session):
    db_path = _session_db_path(session)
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


def _second_factor_password(namespace, password, command_line):
    """The 2FA password of a login telethon stopped at
    ``SessionPasswordNeededError``: the one the command was given, the
    client's ``--2fa-password``, or a prompt where there is a terminal.
    Without one the login stops here, with the next step and exit code 2;
    the login code is never asked for again (issue #33). ``auth start`` asks
    for it through the same step."""
    if not password:
        password = load_client_config(namespace).password
    if not password:
        if not sys.stdin.isatty():
            raise CLIError(
                "Two-step verification is on for this account: {} stopped at the 2FA password, "
                "which was not given and cannot be asked for without a terminal. Finish the "
                "login with `telethon-cli auth sign-in --password <2FA password>`."
                .format(command_line)
            )
        password = _prompt("Telegram 2FA password: ", secret=True)
    if not password:
        raise CLIError("Telegram 2FA password is required")
    return password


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
        password = _second_factor_password(namespace, None, "`telethon-cli login`")
        await client.sign_in(password=password)

    if not await client.is_user_authorized():
        raise CLIError("Telegram login failed")
    return client


def _email_code(email):
    """The code Telegram sent to ``email``, read from the terminal. telethon
    asks for it once Telegram answered that it was sent (issue #33)."""
    code = _prompt("Confirmation code Telegram sent to {}: ".format(email))
    if not code:
        raise CLIError("The email confirmation code is required; nothing was confirmed")
    return code


def _reuse_note(bot_token, user=None):
    """Said on stderr when a login was asked for and the session turned out to
    be signed in already: the account was not changed (issue #34). The token
    is never repeated, only whether the account is the bot it belongs to."""
    account = "the account that is signed in already"
    if user is not None:
        name = telethon.utils.get_display_name(user)
        account = "{} (id {})".format(name, user.id) if name else "id {}".format(user.id)
    if not bot_token:
        return "The session was signed in as {} already; nothing was signed in.".format(account)
    if user is not None and str(bot_token).partition(":")[0] == str(user.id):
        return "The session was signed in as this bot (id {}) already; the token was not used.".format(
            user.id)
    return (
        "The session was signed in as {} already, so the token was not used and the account was "
        "not changed. To sign in as the bot the token belongs to, use another --session or run "
        "`telethon-cli logout` first.".format(account)
    )


def _refuse_incomplete_sign_in(command, args, kwargs):
    """Before a client exists: an ``auth sign-in`` that telethon would refuse
    on its own says here why, and what the next step is (issue #33)."""
    signature = getattr(command, "signature", None)
    if command.name != "sign_in" or signature is None:
        return
    # The signature is the method's, `self` first; the arguments are those of
    # the call, so a positional one must not land on `self`.
    parameters = list(signature.parameters.values())
    if parameters and parameters[0].name == "self":
        signature = signature.replace(parameters=parameters[1:])
    try:
        given = signature.bind_partial(*args, **kwargs).arguments
    except TypeError:
        return  # a binding error: _validate_call reports it itself

    if given.get("code") and not given.get("phone_code_hash"):
        raise CLIError(
            "`auth sign-in --code` needs `--phone-code-hash`, the `phone_code_hash` of "
            "`auth send-code-request`: every command runs in its own process, so the hash "
            "telethon keeps for the phone is gone by the next one. Nothing was sent:\n"
            "  telethon-cli auth send-code-request --phone <phone> --output json\n"
            "  telethon-cli auth sign-in --phone <phone> --code <code> "
            "--phone-code-hash <phone_code_hash> --output json"
        )
    if given.get("code") and not given.get("phone"):
        raise CLIError(
            "`auth sign-in --code` needs `--phone` too, the number the code was sent to. "
            "Nothing was sent."
        )
    if not (given.get("phone") or given.get("password") or given.get("bot_token")):
        raise CLIError(
            "`auth sign-in` signs in to an account that exists and needs one of: `--phone`, "
            "to have Telegram send the code; `--phone` with `--code` and `--phone-code-hash`, "
            "the code and the hash `auth send-code-request` answered; `--password`, the second "
            "step of an account with 2FA; or `--bot-token`. Nothing was sent."
        )


def _refuse_unanswerable_email(command, kwargs):
    """Before a client exists: ``auth edit-2fa --email`` cannot finish where
    nothing can read the code Telegram sends to the new address (issue #33)."""
    if (command.name == "edit_2fa" and kwargs.get("email")
            and not callable(kwargs.get("email_code_callback")) and not sys.stdin.isatty()):
        raise CLIError(
            "`auth edit-2fa --email` changes the recovery address, and Telegram answers with a "
            "code sent to that address, which `edit_2fa` asks a callback for "
            "(`--email-code-callback`) and a flag cannot carry. Nothing was sent. To set the "
            "password alone, leave `--email` out; to change the address too, run the command in "
            "a terminal, where the CLI asks for the code."
        )


def _command_line(command):
    """The command as it is typed, for a message: ``auth sign-in``."""
    return "`{} {}`".format(command.group, command.cli_name)


async def _call(namespace, client, command, method, args, kwargs, emit=None):
    """The command's method on ``client``, with what a one-shot CLI adds to
    the commands that sign in or change the account's security (issues #32,
    #33): the link of ``qr_login`` and the wait for its scan, the second
    factor of a login, the code Telegram emails for ``edit_2fa``, and
    telethon's argument errors as ``CLIError``. With ``emit``, an iterator
    the method answers is handed over item by item instead of collected
    (issue #56)."""
    if (command.name == "edit_2fa" and kwargs.get("email")
            and not callable(kwargs.get("email_code_callback"))):
        # `_refuse_unanswerable_email` made sure there is a terminal to read it from.
        kwargs = dict(kwargs, email_code_callback=lambda _length: _email_code(kwargs["email"]))
    if command.name == "sign_in" and kwargs.get("bot_token"):
        # telethon's sign_in answers with the account of a session that is
        # signed in already, and does not use the token (issue #34).
        signed_in_as = await client.get_me()
        if signed_in_as is not None:
            print(_reuse_note(kwargs["bot_token"], signed_in_as), file=sys.stderr)
    try:
        try:
            result = await _maybe_await(method(*args, **kwargs), emit)
            if command.name == "qr_login" and callable(getattr(result, "wait", None)):
                # `qr_login` only draws the code; the session is signed in when
                # `wait` sees it scanned, so the command waits for that.
                print(
                    "Log in by opening this link, valid until {}: {}".format(
                        result.expires, result.url),
                    file=sys.stderr,
                )
                try:
                    result = await _maybe_await(result.wait())
                except asyncio.TimeoutError as exc:
                    raise CLIError(
                        "The login link expired before it was opened; run the command again"
                    ) from exc
        except SessionPasswordNeededError:
            if command.name not in ("sign_in", "qr_login"):
                raise
            # The code was accepted, or the QR was scanned, and the account
            # has 2FA: on with the password, inside the same handling.
            result = await client.sign_in(password=_second_factor_password(
                namespace, kwargs.get("password"), _command_line(command)))
    except PasswordHashInvalidError as exc:
        raise CLIError(
            "Telegram rejected the 2FA password given to {}".format(_command_line(command))
        ) from exc
    except UnauthorizedError as exc:
        if not getattr(namespace, "no_auto_login", False):
            raise
        raise CLIError(
            "Telegram refused `{}` as it refuses a session that is not signed in ({}: {}). If "
            "the session is not signed in, the command needs it to be: drop --no-auto-login, "
            "and it signs in first."
            .format(_command_line(command), type(exc).__name__, exc)
        ) from exc
    except TypeError as exc:
        if not getattr(namespace, "no_auto_login", False):
            raise
        # e.g. `get-peer-id --peer me`: telethon asked for the account's own
        # id, was refused, and could not cast the None it was left with.
        raise CLIError(
            "`{}` could not answer on the session as it is ({}: {}). If the session is not "
            "signed in, that is why: drop --no-auto-login, and the command signs in first."
            .format(_command_line(command), type(exc).__name__, exc)
        ) from exc
    except ValueError as exc:
        if getattr(command, "group", None) != "auth":
            raise
        # telethon's own argument errors, e.g. `start` with a phone and a bot token
        raise CLIError("{}: {}".format(_command_line(command), exc)) from exc
    return result


async def _auth_start(namespace, client, command, args, kwargs):
    """``auth start``: telethon's own interactive sign-in, answering with the
    account the session is signed in as (issue #34).

    ``start`` returns the client and prints its dialogue and its "Signed in"
    line to stdout, none of which is a result the CLI can output: here the
    dialogue goes to stderr, and stdout keeps the one result. Wherever the
    phone or the code is not given, telethon reads it with ``input()``: a
    session that is not signed in is refused before any code is sent unless
    what was given answers both, or there is a terminal to answer. A session
    that is signed in already is left as it is: the result and a line on
    stderr say that nothing was signed in."""
    given = inspect.signature(client.start).bind(*args, **kwargs).arguments
    reused = await client.is_user_authorized()
    # A bot token needs neither; the phone as given is not asked for; the code
    # comes from a callback instead of telethon's own prompt.
    answered = given.get("bot_token") or (
        "phone" in given and callable(given.get("code_callback")))
    if not (reused or answered or sys.stdin.isatty()):
        asked = [word for word, has in (
            ("phone number", "phone" in given),
            ("login code", callable(given.get("code_callback"))),
        ) if not has]
        raise CLIError(
            "{} would read the {} from a terminal, and there is none: the session is not "
            "signed in. No code was sent. Without a terminal, `auth start` signs in with "
            "`--bot-token`, or with `--phone` and a `--code-callback` that reads the code "
            "without a terminal. Or run it in a terminal, or sign in step by step: "
            "`telethon-cli auth send-code-request --phone ...` and then `auth sign-in "
            "--phone ... --code ... --phone-code-hash ...` (README, \"Signing in\")."
            .format(_command_line(command), " and the ".join(asked))
        )
    if "password" not in given:
        # telethon's own 2FA prompt reads stdin even where there is none; this
        # one asks a terminal and, without one, names the next step.
        kwargs = dict(kwargs, password=load_client_config(namespace).password or (
            lambda: _second_factor_password(namespace, None, _command_line(command))))
    try:
        # telethon's dialogue and its "Signed in" line are not the result.
        with contextlib.redirect_stdout(sys.stderr):
            await client.start(*args, **kwargs)
    except ValueError as exc:
        # telethon's own argument errors, e.g. a phone and a bot token together
        raise CLIError("{}: {}".format(_command_line(command), exc)) from exc
    except EOFError:
        # A prompt, or a callback of the user's, read an answer and stdin was empty.
        raise CLIError(
            "{} read an answer and stdin ended: nothing more was sent".format(
                _command_line(command))
        ) from None
    except PasswordHashInvalidError as exc:
        raise CLIError(
            "Telegram rejected the 2FA password given to {}".format(_command_line(command))
        ) from exc

    user = await client.get_me()
    if reused:
        print(_reuse_note(given.get("bot_token"), user), file=sys.stderr)
    return {
        "authorized": True,
        "signed_in": not reused,
        "session": load_client_config(namespace).session,
        "user": user,
    }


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
    """A client from ``create_client`` that is connected and, unless the
    command was given ``--no-auto-login``, signed in. With the flag the
    session is left as it is, so a command answers for it without changing
    it (issue #32)."""
    client = await _connected_client(namespace, **(client_options or {}))
    if getattr(namespace, "no_auto_login", False) or await client.is_user_authorized():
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
        signed_in = not await client.is_user_authorized()
        if signed_in:
            await client.sign_in(bot_token=bot_token)
        if not await client.is_user_authorized():
            raise CLIError("Bot login failed")
        if not signed_in:
            # The session belongs to another account already, or to this bot:
            # it is kept, and the token is not used (issue #34).
            print(_reuse_note(bot_token), file=sys.stderr)
        return {
            "authorized": True,
            "signed_in": signed_in,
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
        # One request per run (issue #54): `TelegramClient.__call__` also
        # takes a list of requests; the CLI does not send one.
        got = ("a list of {} requests".format(len(request))
               if isinstance(request, (list, tuple))
               else "None" if request is None else type(request).__name__)
        raise CLIError(
            "`call --client-invoke` sends one TLRequest per run, not {}. Run one command "
            "per request. Nothing was sent.".format(got))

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


def _bound(command, args, kwargs):
    """The call bound to the command's signature, or ``None`` when it does not
    bind: the check that binds it for good reports that itself."""
    signature = getattr(command, "signature", None)
    if signature is None:
        return None
    try:
        return signature.bind_partial(*args, **kwargs)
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


async def _run_public_command_async(namespace, command, args, kwargs, emit=None):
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
        try:
            client = await _connected_client(namespace)
        except Exception as exc:
            if command.name != "is_connected" or isinstance(exc, CLIError):
                raise
            # README: `base is-connected` "answers for real: `false` means the
            # connection could not be made". The failed client was already
            # released by `_connected_client` (issue #28).
            print("Could not connect: {}".format(_describe(exc)), file=sys.stderr)
            return False
    else:
        client = await _authorized_client(namespace)

    try:
        method = getattr(client, command.name)
        if command.name == "disconnect" and not client.is_connected():
            # Nothing was ever connected in this process: running telethon's
            # disconnect would only record an empty update state over the
            # session's real positions (issue #27). Say so instead.
            result = {"connected": False, "disconnected": False}
        elif command.name == "start":
            result = await _auth_start(namespace, client, command, args, kwargs)
        else:
            if command.name == "edit_admin":
                await _refuse_rights_a_normal_group_cannot_hold(client, command, args, kwargs)
            result = await _call(namespace, client, command, method, args, kwargs, emit=emit)
        if proxy_url is not None:
            # The proxy now sits on a client that is about to be discarded, so
            # the command tries it: it connects through it and reports whether
            # that worked.
            try:
                await client.connect()
                # A plain method in telethon 1.46.0, not a coroutine.
                connected = await _maybe_await(client.is_connected())
            except Exception as exc:
                raise CLIError(
                    "Could not connect through {}: {}".format(mask_proxy(proxy_url), _describe(exc))
                ) from exc
            return {"proxy": mask_proxy(proxy_url), "connected": bool(connected)}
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
    an explicit ``null`` (= None: read everything) — as a flag, as the
    positional ``--args-json`` limit or as a ``--kwargs-json`` key, and
    ``iter-messages`` keeps its own semantics."""
    if command.name != "get_messages":
        return
    signature = getattr(command, "signature", None)
    if signature is None:
        return
    bound = signature.bind_partial(*args, **kwargs)
    if "limit" in bound.arguments:
        return
    ranged = "min_id" in bound.arguments and "max_id" in bound.arguments
    kwargs["limit"] = None if ranged else 1


# The parameters that are the file location of a download method: what
# telethon's own `utils._get_file_info` reads, which no text is.
FILE_LOCATION_PARAMETERS = {"download_file": "input_location", "iter_download": "file"}
# ponytail: telethon's private `utils._get_file_info`, the check its own
# methods run, so nothing of it is repeated here. A build that renames it
# loses the early check and keeps telethon's own, which runs later;
# test_coverage_contract.py pins the name, so the daily coverage job goes red.
_FILE_INFO = getattr(telethon.utils, "_get_file_info", None)

# Working forms of what the download commands take, for `--help` and for the
# refusals of `_refuse_unusable_download_arguments`. A file reference is
# bytes, which a `$call` carries through `builtins.bytes.fromhex` in
# developer mode only: without developer mode no location of a document or a
# photo of a message can be given (README, "Downloads").
_BYTES_FROM_HEX = '{"$call": {"path": "builtins.bytes.fromhex", "args": ["<hex>"]}}'
LOCATION_FORM = (
    '{"$call": {"path": "telethon.tl.types.InputDocumentFileLocation", "kwargs": {"id": <id>, '
    '"access_hash": <access_hash>, "file_reference": ' + _BYTES_FROM_HEX + ', "thumb_size": ""}}}')
MEDIA_FORM = (
    '{"$call": {"path": "telethon.tl.types.MessageMediaDocument", "kwargs": {"document": '
    '{"$call": {"path": "telethon.tl.types.Document", "kwargs": {"id": <id>, '
    '"access_hash": <access_hash>, "file_reference": ' + _BYTES_FROM_HEX + ', "date": "<date>", '
    '"mime_type": "<mime type>", "size": <size>, "dc_id": <dc id>, "attributes": []}}}}}}')


def _refuse_unusable_file_reference(command_line, flag, holder, form):
    """A file reference is bytes, and telethon sends any other kind unchecked
    (PR #61 review): the request goes out and fails on the reference, after
    ``download_file`` has opened the output file. ``holder`` is what carries
    it: the location, or the document or photo telethon builds the location
    from. A location without one, a profile photo's, is fine; empty bytes are
    too, which is what telethon builds from a Bot API file id."""
    if not hasattr(holder, "file_reference"):
        return
    reference = holder.file_reference
    if isinstance(reference, bytes):
        return
    raise CLIError(
        "{} {}: a file reference is bytes, not {!r}, and telethon does not check it: the "
        "request goes out and fails on the reference, after `download-file` has opened the "
        "output file. Build it in developer mode, where bytes come from hex:\n"
        "  {} '{}'\n"
        "Without developer mode, give a location that has no reference (a profile photo's "
        "InputPeerPhotoFileLocation), a Bot API file id to `download-media --message`, or use "
        "`download-profile-photo` (README, \"Downloads\")."
        .format(command_line, flag, reference, flag, form))


def _document_or_photo_of(media):
    """The document or photo ``download_media`` builds its file location from,
    unwrapped as the method unwraps it; whatever holds no file comes back as
    it is. The reference is read off this, not off a location made by
    ``utils._get_file_info``, which sees less than the method does (issue
    #45): not the web page inside a message, not the photo a service message
    changed a group's picture to, and no location at all for a photo with a
    video size only. Each of the three went out unchecked."""
    if isinstance(media, types.Message):
        media = media.media
    if isinstance(media, types.MessageService) and isinstance(
            media.action, types.MessageActionChatEditPhoto):
        # The method reads it through this property, which gives the photo of
        # a photo media of the service message before the one of its action.
        media = media.photo
    if isinstance(media, types.MessageMediaWebPage) and isinstance(media.webpage, types.WebPage):
        # What `download_media` downloads from a webpage: its document or
        # photo. A web document has no file location.
        media = media.webpage.document or media.webpage.photo
    if isinstance(media, types.MessageMediaPhoto):
        media = media.photo
    elif isinstance(media, types.MessageMediaDocument):
        media = media.document
    return media


def _refuse_unusable_download_arguments(command, args, kwargs):
    """Before a client exists: refuses what the download methods cannot work
    with, for the flags and for the JSON arguments alike (issue #45).

    ``download_file`` and ``iter_download`` read a file location, which no
    text is (a path is not one), and ``download_file`` opens the output file
    before it looks at the location, so a wrong one emptied the file it was
    given. The location, and the document or photo the media of
    ``download_media`` holds, carry a file reference that telethon sends
    unchecked unless it is bytes (``_refuse_unusable_file_reference``); the
    media is unwrapped as the method unwraps it (``_document_or_photo_of``).
    ``download_media`` reads text as a Bot API file id and answers ``None`` for
    what it does not know, without a
    request: ``--message 42`` was a silent ``null``. ``iter_download --limit
    0`` makes telethon 1.46.0 divide by zero before its first request.
    tests/test_downloads.py holds each to the real method, so a telethon that
    mends one turns its test red and the entry here must go.
    """
    signature = getattr(command, "signature", None)
    if signature is None:
        return
    # The command's signature is the method's, `self` first; the arguments are
    # those of the call, so a positional one must not land on `self`.
    parameters = list(signature.parameters.values())
    if parameters and parameters[0].name == "self":
        signature = signature.replace(parameters=parameters[1:])
    try:
        bound = signature.bind_partial(*args, **kwargs)
    except TypeError:
        return  # a binding error: _validate_call reports it itself

    command_line = "`{} {}`".format(command.group, command.cli_name)
    location_parameter = FILE_LOCATION_PARAMETERS.get(command.name)
    if _FILE_INFO is not None and location_parameter in bound.arguments:
        flag = "--{}".format(location_parameter.replace("_", "-"))
        try:
            location = _FILE_INFO(bound.arguments[location_parameter]).location
        except Exception as exc:
            raise CLIError(
                "{} {} is not a file location telethon can read ({}), and text never is one: "
                "a path is not a location. Give an InputFileLocation of telethon.tl.types, or "
                "the Document or Photo itself, as a $call:\n"
                "  {} '{}'\n"
                "Its values are in the output of `messages get-messages`; its file reference is "
                "bytes, which a $call carries in developer mode only (README, \"Downloads\")."
                .format(command_line, flag, exc, flag, LOCATION_FORM))
        _refuse_unusable_file_reference(command_line, flag, location, LOCATION_FORM)

    if command.name == "download_media" and "message" in bound.arguments:
        # Text is the one thing telethon reads without an object: a Bot API file id.
        message = bound.arguments["message"]
        media = telethon.utils.resolve_bot_file_id(message) if isinstance(message, str) else message
        if not isinstance(media, TLObject):
            raise CLIError(
                "{} --message {!r}: a message id is not looked up. The method takes the media "
                "itself, or a Bot API file id, which is the only text it reads and which this "
                "is not. Give the media as a $call of telethon.tl.types:\n"
                "  --message '{}'\n"
                "The Document is in the output of `messages get-messages`; its file reference is "
                "bytes, which a $call carries in developer mode only. Without developer mode, "
                "a Bot API file id is the way (README, \"Downloads\")."
                .format(command_line, message, MEDIA_FORM))
        _refuse_unusable_file_reference(
            command_line, "--message", _document_or_photo_of(media), MEDIA_FORM)

    if command.name == "iter_download" and bound.arguments.get("limit") == 0:
        raise CLIError(
            "{} --limit 0 cannot run with the installed telethon {}: `iter_download` computes "
            "`offset % limit` before its first request and divides by zero. `--limit` is how "
            "many chunks are yielded at most: leave it out, or give a number other than 0."
            .format(command_line, telethon.__version__))


def run_public_command(namespace, command, args, kwargs, emit=None):
    # Before a client exists: a call the method cannot take, a branch telethon
    # cannot run, and a flag it would silently drop must neither connect nor
    # send. The binding comes first (issue #52), so the guards below read a
    # call that is known to bind, whether it came from flags or from JSON.
    signature = getattr(command, "signature", None)
    if signature is not None:
        _bind_arguments(signature, args, kwargs, command.dotted_path)
    _refuse_in_one_run(command, args, kwargs)
    if command.name == "end_takeout":
        _refuse_without_takeout(namespace)
        _refuse_lost_takeout_result(command, args, kwargs)
    _refuse_upstream_gap(command.name, kwargs)
    _refuse_dropped_flags(command, args, kwargs)
    # A sign-in step that lacks what it needs must not connect either (issue #33).
    _refuse_incomplete_sign_in(command, args, kwargs)
    _refuse_unanswerable_email(command, kwargs)
    _default_get_messages_limit(command, args, kwargs)
    _refuse_unusable_download_arguments(command, args, kwargs)
    return _run(_run_public_command_async(namespace, command, args, kwargs, emit))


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


# --- what one run cannot do (issues #47, #48, #49) ----------------------------
#
# Each refusal below runs before a client exists: nothing connects, so nothing
# is sent. `registry.ONE_SHOT_NOTES` says of the command what it cannot do,
# `--help` and the registry show that, and the refusal repeats it.


def _cancels(action):
    """Whether ``chats action`` got the one action that is a single request
    (telethon's `ChatMethods.action`): the word `cancel`, in any case, or the
    ``SendMessageCancelAction`` object."""
    if isinstance(action, SendMessageCancelAction):
        return True
    return isinstance(action, str) and action.lower() == "cancel"


def _refuse_in_one_run(command, args, kwargs):
    """Refuses a command whose method needs a program that stays alive, where
    a run that answered "done" would have been untrue. A registry note that
    starts with "refused" is this refusal, with the same reason; `chats
    action` is refused for every action but `cancel`, whose context manager
    would never be entered: unentered, it sends nothing, and a serialized
    context is no action shown."""
    label = " ".join(
        part for part in (getattr(command, "group", ""), command.name.replace("_", "-")) if part)
    note = getattr(command, "note", "")
    if note.startswith("refused: "):
        raise CLIError(
            "`{}` cannot run in a process that runs one command and exits: {}. "
            "Nothing was sent.".format(label, note[len("refused: "):]))

    if command.name == "action":
        action = kwargs.get("action", args[1] if len(args) > 1 else None)
        if action is not None and not _cancels(action):
            raise CLIError(
                "`{}` cannot show the action {!r} in a process that runs one command and "
                "exits: any other action is a context manager that repeats "
                "messages.SetTypingRequest every `--delay` seconds while a program does its "
                "work, and cancels the action on exit. Nothing was sent. `--action cancel` "
                "is the one action that runs: it is a single request.".format(label, action))


def _refuse_without_takeout(namespace):
    """``account end-takeout`` finishes the takeout session the session file
    holds. Without one there is nothing to finish: telethon would invoke the
    client with ``None`` and fail with a TypeError. Read on a client that
    never connects."""
    if create_client(namespace).session.takeout_id is None:
        raise CLIError(
            "`account end-takeout` has no takeout session to finish: the session holds none. "
            "A takeout export runs inside a `with` block of a program that stays alive, "
            "which one command is not. Nothing was sent.")


class _ClientStandIn:
    """Takes any attribute, as a client does."""


def _takeout_result_is_kept():
    """Whether the installed telethon passes the result ``end-takeout`` is
    given on to Telegram. 1.46.0 does not: ``takeout.success = False`` lands
    on the client behind the takeout proxy, the proxy keeps no result, and the
    session is finished as a success. Read from the installed build, so the
    refusal that uses it retires with a telethon that keeps it."""
    # ponytail: reads telethon's private `_TakeoutClient`; a build that
    # renames it is not known to lose the result, and is not refused.
    proxy_class = getattr(getattr(getattr(telethon, "client", None), "account", None), "_TakeoutClient", None)
    if proxy_class is None:
        return True
    stand_in = _ClientStandIn()
    try:
        proxy = proxy_class(True, stand_in, None)
        proxy.success = False
    except (AttributeError, TypeError):
        return True
    return proxy.success is False and not hasattr(stand_in, "success")


def _refuse_lost_takeout_result(command, args, kwargs):
    """Refuses ``account end-takeout --success false`` where the installed
    telethon would send Telegram the opposite."""
    success = kwargs.get("success", args[0] if args else None)
    if success is False and not _takeout_result_is_kept():
        raise CLIError(
            "`account end-takeout --success false` cannot run with the installed telethon {}: "
            "`end_takeout(success=False)` sends Telegram success=true and finishes the takeout "
            "session as a success, the opposite of what was asked. Nothing was sent. "
            "`--success true` runs; finish an unsuccessful export from a telethon that keeps "
            "the result.".format(telethon.__version__))
