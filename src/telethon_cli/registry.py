import ast
import importlib
import importlib.util
import inspect
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from telethon import TelegramClient

from .chats import add_member, export_invite
from .runtime import edit_folder_unpack_refused_upstream, sign_up_refused_upstream


# A group is named after the telethon.client module of its mixin, except where
# that name would not say what the group is.
GROUP_RENAMES = {"telegrambaseclient": "base"}


@dataclass(frozen=True)
class PublicCommand:
    group: str
    name: str
    cli_name: str
    dotted_path: str
    # The signature the command is called with: the method's, without `self`.
    signature: inspect.Signature
    summary: str
    # A hand-written write (``CURATED_WRITES``): ``app`` runs it through
    # ``runtime.run_write`` instead of calling a method of the client.
    write: bool = False
    # What keeps the command from doing its method's job in a process that
    # runs one command and exits (``ONE_SHOT_NOTES``); ``--help`` and
    # ``registry public`` show it next to the command.
    note: str = ""


# Hand-written writes that are public commands of their group, listed by
# ``registry public`` like a reflected one: the flags come from the signature
# and the help from the docstring.
CURATED_WRITES = (
    ("chats", add_member),
    ("chats", export_invite),
)

# Every public property of the client: how the CLI exposes it, or why it does
# not. tests/test_coverage_contract.py holds the table to the classes.
PROPERTY_STATUS = {
    "flood_sleep_threshold": "flag --flood-sleep-threshold / TG_FLOOD_SLEEP_THRESHOLD",
    "parse_mode": "excluded: the send commands take --parse-mode per call; no other command formats text",
    "loop": "excluded: process-level, the CLI owns the event loop",
    "disconnected": "excluded: resolves when the connection drops; nothing outlives a command",
}


@dataclass(frozen=True)
class CallableRecord:
    dotted_path: str
    kind: str
    method_name: str = None


def _summary(obj):
    doc = inspect.getdoc(obj) or ""
    return doc.splitlines()[0] if doc else ""


def client_mixins(client_cls=None):
    """The mixins of ``client_cls``: every class of its MRO that telethon
    defines under ``telethon.client``, most derived first like the MRO."""
    client_cls = TelegramClient if client_cls is None else client_cls
    return [cls for cls in inspect.getmro(client_cls) if cls.__module__.startswith("telethon.client.")]


def _group(cls):
    module_name = cls.__module__.rsplit(".", 1)[-1]
    return GROUP_RENAMES.get(module_name, module_name)


def _called_signature(member):
    """``member``'s signature as the command calls it. A method of the client
    is bound when it runs, so ``self`` is not one of its arguments: bound to
    the unbound signature, every positional JSON argument lands one parameter
    early (issue #52). A static method has no ``self`` and a class method has
    lost its ``cls`` on the class already."""
    signature = inspect.signature(member)
    parameters = list(signature.parameters.values())
    if parameters and parameters[0].name in ("self", "cls"):
        signature = signature.replace(parameters=parameters[1:])
    return signature


def _command(group, name, dotted_path, member, write=False):
    return PublicCommand(
        group=group,
        name=name,
        cli_name=name.replace("_", "-"),
        dotted_path=dotted_path,
        signature=_called_signature(member),
        summary=_summary(member),
        write=write,
        note=ONE_SHOT_NOTES.get(name, "") or _upstream_note(name),
    )


def _upstream_note(name):
    """What keeps the command from doing its method's job in the installed
    telethon (issue #35). Read from the build itself, like the refusals of
    ``runtime``, so a telethon that mends the command drops the note with
    the refusal."""
    if name == "sign_up" and sign_up_refused_upstream():
        return (
            "cannot run: the installed telethon refuses every sign-up, since third-party "
            "applications cannot register accounts; exits 2 before a client exists"
        )
    if name == "edit_folder" and edit_folder_unpack_refused_upstream():
        return (
            "`--unpack` cannot run: the installed telethon lacks the request it sends, and "
            "the command exits 2 before a client exists; `--entity` with `--folder` is not affected"
        )
    return ""


@lru_cache(maxsize=1)
def discover_public_commands():
    """One command per public method of the client, found by reflection, and
    the curated writes.

    The mixins come from the MRO of ``TelegramClient``, not from a list, so a
    method or mixin that a telethon upgrade adds becomes a command without a
    change here; ``tests/test_coverage_contract.py`` holds the CLI to that.
    A name is judged by the attribute the client itself exposes, not by the
    descriptor in the mixin's ``__dict__``: a raw ``staticmethod`` is not
    callable on Python before 3.10 and would lose the command there (issue
    #57). Where several classes define the same name, the one first in the
    MRO owns it: that is the one ``getattr(client, name)`` reaches.
    """
    client_cls = TelegramClient
    owners = {}
    for cls in client_mixins(client_cls):
        for name, member in cls.__dict__.items():
            if name.startswith("_") or isinstance(member, property):
                continue
            owners.setdefault(name, (cls, member))

    commands = []
    for name, (cls, _descriptor) in owners.items():
        member = getattr(client_cls, name)
        if not callable(member):
            continue
        commands.append(
            _command(_group(cls), name, "{}.{}.{}".format(cls.__module__, cls.__name__, name), member)
        )
    commands.extend(
        _command(group, member.__name__, "{}.{}".format(member.__module__, member.__name__), member, write=True)
        for group, member in CURATED_WRITES
    )
    # Groups alphabetically; inside a group, definition order, then the curated writes.
    commands.sort(key=lambda command: command.group)
    return tuple(commands)


def _package_dir(package_name):
    module = importlib.import_module(package_name)
    return Path(module.__file__).resolve().parent


def _module_name(package_name, package_dir, file_path):
    relative = file_path.relative_to(package_dir).with_suffix("")
    if relative.name == "__init__":
        parts = relative.parts[:-1]
    else:
        parts = relative.parts
    if not parts:
        return package_name
    return ".".join((package_name,) + parts)


@lru_cache(maxsize=1)
def discover_project_callables():
    records = []
    for package_name in ("telethon", "telethon_generator"):
        if importlib.util.find_spec(package_name) is None:
            continue
        package_dir = _package_dir(package_name)
        for file_path in sorted(package_dir.rglob("*.py")):
            tree = ast.parse(file_path.read_text(encoding="utf-8"))
            module_name = _module_name(package_name, package_dir, file_path)
            for node in tree.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    records.append(CallableRecord(
                        dotted_path="{}.{}".format(module_name, node.name),
                        kind="function",
                    ))
                elif isinstance(node, ast.ClassDef):
                    records.append(CallableRecord(
                        dotted_path="{}.{}".format(module_name, node.name),
                        kind="class",
                    ))
                    for child in node.body:
                        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                            records.append(CallableRecord(
                                dotted_path="{}.{}".format(module_name, node.name),
                                kind="method",
                                method_name=child.name,
                            ))
    return tuple(records)


# Commands whose method only makes sense in a program that stays alive. Each
# stays a command, for the 1:1 coverage, and says here what it cannot do:
# `--help` and `registry public` show it next to the command. A note that
# starts with "refused" is refused before a client exists (issues #47, #48,
# #49), because a run that answered "done" would have been untrue;
# `runtime._refuse_in_one_run` says the same.
ONE_SHOT_NOTES = {
    "disconnect": "nothing to disconnect in a fresh process: the session stays untouched",
    "conversation": "refused: a Conversation waits for the replies of a program that stays alive",
    "takeout": "refused: a takeout export runs inside a `with` block of a program that stays alive",
    "action": "only `--action cancel` runs; every other action is refused: it repeats its request while a program that stays alive works",
    "on": "refused: returns a decorator that would register a handler in this process, which ends with the command",
    "add_event_handler": "refused: would register a handler in this process, which ends with the command",
    "remove_event_handler": "refused: this process has no handler to remove",
    "list_event_handlers": "always empty: a handler lives only in the process that registered it",
    "set_receive_updates": "refused: would switch updates for the client of this run only, which ends with the command",
    "catch_up": "refused: fetches the missed updates for the handlers of this process, which has none",
    "run_until_disconnected": "waits until the connection drops or you interrupt it; no handler of any run receives the updates",
    "end_takeout": "finishes only a takeout session the session file holds; without one it is refused, nothing is sent",
}
