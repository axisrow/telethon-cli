import argparse
import inspect
import os
import sys

from .config import (
    SECRET_USER_CONFIG_KEYS,
    USER_CONFIG_ENV_KEYS,
    add_client_arguments,
    mask_proxy,
    resolve_client_config,
    resolve_env_file,
)
from .errors import CLIError, UncertainOutcomeError
from .forums import create_forum, create_topic
from .registry import discover_project_callables, discover_public_commands
from .resolver import import_dotted_path
from .runtime import (
    STREAMED,
    _validate_call,
    login,
    logout,
    run_project_call,
    run_public_command,
    run_write,
)
from .schema import _handle_schema_patch, _handle_schema_status, auto_apply_override
from .serialization import (
    flag_hint,
    json_line,
    parse_cli_value,
    parse_json_input,
    parse_typed_value,
    render_output,
)
from .settings import (
    DEVELOPER_MODE_CONFIRMATION,
    DEVELOPER_MODE_WARNING,
    ProjectSettings,
    ensure_developer_mode_enabled,
    find_project_root,
    get_settings_path,
    load_project_settings,
    save_project_settings,
    user_config_path,
)


MISSING = object()

# What the reader of an output that went away with: the shell's status of a
# process that wrote into a closed pipe.
BROKEN_PIPE = 128 + 13


def _reader_gone():
    """The reader of the output went away and the pipe on stdout is closed.
    Point it at /dev/null, so that the interpreter's last flush at exit does
    not fail on it a second time, and answer with the status of an output
    that was cut short."""
    try:
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
    except (OSError, ValueError):
        pass
    return BROKEN_PIPE


def _add_output_argument(parser):
    parser.add_argument(
        "--output",
        choices=("text", "json", "full", "jsonl"),
        default="text",
        help=(
            "Output format. text and json print the result as one JSON document, a page of "
            "results as a JSON array; full is json with what Telethon carries outside the list "
            "or its dictionary (a page's total, the next offset, a dialog's and a participant's "
            "fields); jsonl prints one JSON document per line: each item of a list or of an "
            "iterator, the iterator's as they arrive"
        ),
    )


def _add_schema_source_arguments(parser, probe_help):
    parser.add_argument(
        "--schema-file",
        dest="schema_file",
        help="Path to a .tl schema text defining the published layer",
    )
    parser.add_argument("--probe", metavar="ENTITY", help=probe_help)


def _add_json_arguments(parser, flag_prefix="", dest_prefix=None):
    dest_prefix = flag_prefix if dest_prefix is None else dest_prefix
    parser.add_argument(
        "--{}args-json".format(flag_prefix),
        dest="{}args_json".format(dest_prefix),
    )
    parser.add_argument(
        "--{}args-file".format(flag_prefix),
        dest="{}args_file".format(dest_prefix),
    )
    parser.add_argument(
        "--{}kwargs-json".format(flag_prefix),
        dest="{}kwargs_json".format(dest_prefix),
    )
    parser.add_argument(
        "--{}kwargs-file".format(flag_prefix),
        dest="{}kwargs_file".format(dest_prefix),
    )


def _load_call_arguments(namespace, prefix=""):
    args = parse_json_input(
        getattr(namespace, "{}args_json".format(prefix)),
        getattr(namespace, "{}args_file".format(prefix)),
        default=[],
    )
    kwargs = parse_json_input(
        getattr(namespace, "{}kwargs_json".format(prefix)),
        getattr(namespace, "{}kwargs_file".format(prefix)),
        default={},
    )

    if not isinstance(args, list):
        raise CLIError("{}args payload must decode to a list".format(prefix))
    if not isinstance(kwargs, dict):
        raise CLIError("{}kwargs payload must decode to an object".format(prefix))
    return args, kwargs


def _iter_signature_parameters(signature):
    for param in signature.parameters.values():
        if param.name in ("self", "cls"):
            continue
        if param.kind not in (
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.KEYWORD_ONLY,
        ):
            continue
        yield param


def _merge_flag_arguments(namespace, kwargs, command):
    """Reads each flag of a public command as its parameter's annotation says."""
    for param in _iter_signature_parameters(command.signature):
        raw = getattr(namespace, "param_{}".format(param.name))
        if raw is MISSING:
            continue
        # A curated write takes a str parameter as raw text (`forums create
        # --title` does the same): a link named "null" or "2026" is a name,
        # not JSON.
        takes_text = command.write and (
            param.annotation is str or str in getattr(param.annotation, "__args__", ())
        )
        if takes_text:
            kwargs[param.name] = raw
            continue
        kwargs[param.name] = parse_typed_value(
            raw, param.annotation, "--{}".format(param.name.replace("_", "-")),
            default=param.default)


def _handle_public_command(namespace):
    args, kwargs = _load_call_arguments(namespace)
    command = namespace.public_command
    _merge_flag_arguments(namespace, kwargs, command)
    if command.write:
        # A curated write: its flags build the operation, and `run_write`
        # dispatches it once on an explicitly selected account.
        target = import_dotted_path(command.dotted_path)
        _validate_call(target, args, kwargs, command.dotted_path)
        operation = target(*args, **kwargs)
        return run_write(namespace, "{} {}".format(command.group, command.cli_name), operation)
    if getattr(namespace, "output", "text") == "jsonl":
        # An iterator is not read to its end first: each item is printed as it
        # arrives, while the client is still connected (issue #56).
        return run_public_command(
            namespace, command, args, kwargs,
            emit=lambda item: print(json_line(item), flush=True))
    return run_public_command(namespace, command, args, kwargs)


def _handle_call(namespace):
    ensure_developer_mode_enabled("call")
    target = import_dotted_path(namespace.target, project_only=True)
    args, kwargs = _load_call_arguments(namespace)
    init_args, init_kwargs = _load_call_arguments(namespace, prefix="init_")
    return run_project_call(
        namespace,
        target,
        method_name=namespace.method,
        init_args=init_args,
        init_kwargs=init_kwargs,
        args=args,
        kwargs=kwargs,
        client_invoke=namespace.client_invoke,
    )


def _handle_registry_public(_namespace):
    listed = []
    for command in discover_public_commands():
        item = {
            "group": command.group,
            "command": command.cli_name,
            "method": command.name,
            "path": command.dotted_path,
        }
        if command.note:
            item["note"] = command.note
        listed.append(item)
    return listed


def _handle_auth_login(namespace):
    return login(namespace)


def _handle_auth_logout(namespace):
    return logout(namespace)


def _project_settings_payload(settings):
    return {
        "project_root": str(find_project_root()),
        "settings_path": str(get_settings_path()),
        "developer_mode": settings.developer_mode,
    }


def _confirm_developer_mode_enable(namespace):
    if namespace.accept_dangerous_features:
        return

    if not sys.stdin.isatty():
        raise CLIError(
            "Enabling developer mode requires explicit confirmation with "
            "--accept-dangerous-features. {}".format(DEVELOPER_MODE_WARNING)
        )

    print(DEVELOPER_MODE_WARNING, file=sys.stderr)
    print(
        "Type '{}' to continue: ".format(DEVELOPER_MODE_CONFIRMATION),
        file=sys.stderr,
        end="",
    )
    response = sys.stdin.readline().strip()
    if response != DEVELOPER_MODE_CONFIRMATION:
        raise CLIError("Developer mode was not enabled")


def _handle_settings_show(_namespace):
    return _project_settings_payload(load_project_settings())


def _handle_settings_developer_mode(namespace):
    current = load_project_settings()
    if namespace.enable and current.developer_mode:
        return _project_settings_payload(current)

    if namespace.enable:
        _confirm_developer_mode_enable(namespace)
        settings = ProjectSettings(developer_mode=True)
    else:
        settings = ProjectSettings(developer_mode=False)

    save_project_settings(settings)
    return _project_settings_payload(settings)


def _handle_config_show(namespace):
    env_file_path = resolve_env_file(namespace)
    resolved = resolve_client_config(namespace, env_file=env_file_path)
    payload = {}
    for key, env_key in USER_CONFIG_ENV_KEYS.items():
        entry = resolved.get(env_key)
        value, source = entry if entry is not None else (None, None)
        if key in SECRET_USER_CONFIG_KEYS:
            value = None if value is None else "***"
        elif key == "proxy":
            value = mask_proxy(value)
        payload[key] = {"value": value, "source": source}

    payload["env_file"] = str(env_file_path) if env_file_path else None
    payload["user_config_path"] = str(user_config_path())
    return payload


def _handle_registry_project(namespace):
    ensure_developer_mode_enabled("registry project")
    records = discover_project_callables()
    if namespace.prefix:
        records = [record for record in records if record.dotted_path.startswith(namespace.prefix)]
    output = []
    for record in records:
        item = {
            "path": record.dotted_path,
            "kind": record.kind,
        }
        if record.method_name:
            item["method"] = record.method_name
        output.append(item)
    return output


def build_parser():
    parser = argparse.ArgumentParser(prog="telethon-cli")
    subparsers = parser.add_subparsers(dest="command")

    public_commands = discover_public_commands()
    grouped = {}
    for command in public_commands:
        grouped.setdefault(command.group, []).append(command)

    for group, commands in grouped.items():
        group_parser = subparsers.add_parser(group, help="{} commands".format(group))
        group_subparsers = group_parser.add_subparsers(dest="{}_command".format(group))
        for command in commands:
            summary = command.summary or command.name
            if command.note:
                summary = "{} ({})".format(summary, command.note)
            command_parser = group_subparsers.add_parser(
                command.cli_name,
                help=summary,
                description=summary or command.dotted_path,
            )
            # A method parameter that would collide with a client flag (e.g.
            # set_proxy's `proxy`) owns the flag, as before the client flags
            # existed; the connection itself is then configured via TG_PROXY.
            parameter_flags = {
                "--{}".format(param.name.replace("_", "-"))
                for param in _iter_signature_parameters(command.signature)
            }
            add_client_arguments(command_parser, skip_flags=parameter_flags)
            _add_output_argument(command_parser)
            _add_json_arguments(command_parser)
            # A check must not change what it checks (issue #32): the session
            # as it is, signed in or not, and no login started.
            command_parser.add_argument(
                "--no-auto-login",
                action="store_true",
                help=(
                    "Connect without signing in and never start a login: the command answers "
                    "for the session as it is (users get-me and is-bot answer null until it "
                    "is signed in; get-peer-id of an id and get-input-entity of me need no "
                    "network)"
                ),
            )

            # A flag keeps its text: it is read as the parameter's annotation
            # says when the command runs (`_merge_flag_arguments`), where a
            # refusal is a CLIError and not a traceback out of argparse.
            for param in _iter_signature_parameters(command.signature):
                command_parser.add_argument(
                    "--{}".format(param.name.replace("_", "-")),
                    dest="param_{}".format(param.name),
                    default=MISSING,
                    metavar=param.name.upper(),
                    help=flag_hint(param.name, param.annotation, command.name),
                )

            command_parser.set_defaults(
                handler=_handle_public_command,
                public_command=command,
            )

    call_parser = subparsers.add_parser("call", help="Invoke any telethon/telethon_generator callable")
    call_parser.add_argument("target", help="Dotted path under telethon or telethon_generator")
    call_parser.add_argument("--method", help="Method name when the target is a class")
    call_parser.add_argument(
        "--client-invoke",
        action="store_true",
        help=(
            "Send the built TLRequest through a client that connects, signs in, sends this one "
            "request and disconnects; a list of requests is refused, and `ordered` is not offered"
        ),
    )
    add_client_arguments(call_parser)
    _add_output_argument(call_parser)
    _add_json_arguments(call_parser)
    _add_json_arguments(call_parser, flag_prefix="init-", dest_prefix="init_")
    call_parser.set_defaults(handler=_handle_call)

    registry_parser = subparsers.add_parser("registry", help="Inspect discovered CLI coverage")
    _add_output_argument(registry_parser)
    registry_subparsers = registry_parser.add_subparsers(dest="registry_command")

    public_parser = registry_subparsers.add_parser("public", help="List public TelegramClient commands")
    _add_output_argument(public_parser)
    public_parser.set_defaults(handler=_handle_registry_public)

    project_parser = registry_subparsers.add_parser("project", help="List discovered project callables")
    _add_output_argument(project_parser)
    project_parser.add_argument("--prefix", help="Filter dotted paths by prefix")
    project_parser.set_defaults(handler=_handle_registry_project)

    login_parser = subparsers.add_parser("login", help="Create or refresh a Telegram session")
    login_parser.add_argument(
        "--bot-token",
        help="Sign in as a bot with its token, instead of a phone number and a code",
    )
    add_client_arguments(login_parser)
    _add_output_argument(login_parser)
    login_parser.set_defaults(handler=_handle_auth_login)

    logout_parser = subparsers.add_parser("logout", help="Log out and remove the saved Telegram session")
    add_client_arguments(logout_parser)
    _add_output_argument(logout_parser)
    logout_parser.set_defaults(handler=_handle_auth_logout)

    settings_parser = subparsers.add_parser("settings", help="Manage project settings")
    settings_subparsers = settings_parser.add_subparsers(dest="settings_command")

    settings_show_parser = settings_subparsers.add_parser("show", help="Show project settings")
    _add_output_argument(settings_show_parser)
    settings_show_parser.set_defaults(handler=_handle_settings_show)

    developer_mode_parser = settings_subparsers.add_parser(
        "developer-mode",
        help="Enable or disable project-wide developer mode",
    )
    _add_output_argument(developer_mode_parser)
    action_group = developer_mode_parser.add_mutually_exclusive_group(required=True)
    action_group.add_argument("--enable", action="store_true", help="Enable developer mode")
    action_group.add_argument("--disable", action="store_true", help="Disable developer mode")
    developer_mode_parser.add_argument(
        "--accept-dangerous-features",
        action="store_true",
        help="Confirm that you understand developer mode enables dangerous features",
    )
    developer_mode_parser.set_defaults(handler=_handle_settings_developer_mode)

    schema_parser = subparsers.add_parser(
        "schema",
        help="Inspect and patch TL schema drift (temporary bridge)",
    )
    schema_subparsers = schema_parser.add_subparsers(dest="schema_command")

    status_parser = schema_subparsers.add_parser(
        "status",
        help="Compare the installed telethon layer against a published schema",
    )
    _add_schema_source_arguments(
        status_parser, "Read-only live check that ENTITY's recent messages parse")
    add_client_arguments(status_parser)
    _add_output_argument(status_parser)
    status_parser.set_defaults(handler=_handle_schema_status)

    patch_parser = schema_subparsers.add_parser(
        "patch",
        help="Generate constructors missing from the installed telethon",
    )
    _add_schema_source_arguments(
        patch_parser, "Also live-probe ENTITY and report ids the schema cannot fix")
    patch_parser.add_argument(
        "--yes",
        action="store_true",
        help="Apply without interactive confirmation",
    )
    patch_parser.add_argument(
        "--dry-run",
        dest="dry_run",
        action="store_true",
        help="Print the plan without writing anything",
    )
    add_client_arguments(patch_parser)
    _add_output_argument(patch_parser)
    patch_parser.set_defaults(handler=_handle_schema_patch)

    forums_parser = subparsers.add_parser(
        "forums",
        help="Create a private forum supergroup and topics in an existing forum",
    )
    forums_subparsers = forums_parser.add_subparsers(dest="forums_command")

    forum_create_parser = forums_subparsers.add_parser(
        "create",
        help="Create a private supergroup with forum topics enabled",
    )
    forum_create_parser.add_argument("--title", required=True, help="Forum title")
    add_client_arguments(forum_create_parser)
    _add_output_argument(forum_create_parser)
    forum_create_parser.set_defaults(handler=create_forum)

    topic_create_parser = forums_subparsers.add_parser(
        "create-topic",
        help="Create a topic in an existing forum",
    )
    topic_create_parser.add_argument(
        "--forum",
        required=True,
        type=parse_cli_value,
        help="Forum to add the topic to, as the chat_id returned by `forums create`",
    )
    topic_create_parser.add_argument("--title", required=True, help="Topic title")
    add_client_arguments(topic_create_parser)
    _add_output_argument(topic_create_parser)
    topic_create_parser.set_defaults(handler=create_topic)

    config_parser = subparsers.add_parser("config", help="Inspect effective client configuration")
    config_subparsers = config_parser.add_subparsers(dest="config_command")

    config_show_parser = config_subparsers.add_parser(
        "show", help="Show effective client config with the source of every value"
    )
    add_client_arguments(config_show_parser)
    _add_output_argument(config_show_parser)
    config_show_parser.set_defaults(handler=_handle_config_show)

    return parser


# The shared Floodgate needs Python 3.11+ and no request is sent without it,
# so older interpreters are refused up front (issue #55) instead of failing
# with a floodgate-install error they cannot act on.
MIN_PYTHON = (3, 11)


def main(argv=None):
    if sys.version_info < MIN_PYTHON:
        print(
            "telethon-cli requires Python {}.{} or newer (the mandatory Floodgate needs it); "
            "this interpreter is Python {}.".format(MIN_PYTHON[0], MIN_PYTHON[1], sys.version.split()[0]),
            file=sys.stderr,
        )
        return 2
    parser = build_parser()
    try:
        namespace = parser.parse_args(argv)
    except CLIError as exc:
        # A flag value can be refused while it is parsed: a $ref/$call payload
        # needs developer mode, and $call never creates a client.
        print(str(exc), file=sys.stderr)
        return 2
    if not hasattr(namespace, "handler"):
        parser.print_help(sys.stderr)
        return 1

    # `schema` handlers need the pristine lookup tables for the diff, so the
    # override is auto-applied for every command EXCEPT schema (a fresh
    # process after this one applies it normally).
    if namespace.command != "schema":
        auto_apply_override()

    try:
        result = namespace.handler(namespace)
    except BrokenPipeError:
        # The reader of a streamed output went away: the read stopped at once
        # and the client is closed; the output is cut short, which is no success.
        return _reader_gone()
    except UncertainOutcomeError as exc:
        print(str(exc), file=sys.stderr)
        return 3
    except CLIError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("Interrupted", file=sys.stderr)
        return 130

    if result is STREAMED:
        return 0  # an iterator printed its items as they arrived
    output = render_output(result, getattr(namespace, "output", "text"))
    try:
        if output:
            print(output)
    except BrokenPipeError:
        # The same reader, gone while a result printed at once was still
        # going: a page of lines larger than the pipe.
        return _reader_gone()
    return 0
