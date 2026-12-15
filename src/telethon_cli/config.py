from dataclasses import dataclass, field
import math
import os
from pathlib import Path
import shlex
from urllib.parse import urlsplit, urlunsplit

from .errors import CLIError
from .settings import find_project_root, load_user_config, user_config_path


ENV_API_ID = "TG_API_ID"
ENV_API_HASH = "TG_API_HASH"
ENV_SESSION = "TG_SESSION"
ENV_PASSWORD = "TG_PASSWORD"
ENV_PROXY = "TG_PROXY"
LEGACY_ENV_API_ID = "TELETHON_API_ID"
LEGACY_ENV_API_HASH = "TELETHON_API_HASH"
LEGACY_ENV_SESSION = "TELETHON_SESSION"
LEGACY_ENV_PASSWORD = "TELETHON_PASSWORD"
LEGACY_ENV_PROXY = "TELETHON_PROXY"
# Settings of the client itself, beyond the credentials. Each is a flag
# (`--device-model`), a `TG_*` variable (`TG_DEVICE_MODEL`) and a key of the
# user config (`device_model`); `kind` reads the text every source gives.
CLIENT_TUNING = (
    ("device_model", str, "Device model Telegram sees"),
    ("system_version", str, "Operating system version Telegram sees"),
    ("app_version", str, "Application version Telegram sees"),
    ("lang_code", str, "Language code of the client, e.g. en"),
    ("system_lang_code", str, "Language code of the operating system, e.g. en"),
    ("timeout", float, "Seconds to wait for the connection to be established, not for the answer to a request: more than 0"),
    ("request_retries", int, "Retries of a request Telegram answered with an error: 0 or more (write commands ignore it)"),
    ("connection_retries", int, "Connection attempts before giving up: 0 or more"),
    ("retry_delay", float, "Seconds between two connection attempts: 0 or more"),
    ("auto_reconnect", bool, "Reconnect by itself when the connection drops: true or false (write commands ignore it)"),
    ("flood_sleep_threshold", int, "Whole seconds of FLOOD_WAIT telethon sleeps through by itself, 0 or more (write commands ignore it)"),
)
TUNING_ENV_KEYS = {key: "TG_{}".format(key.upper()) for key, _kind, _help in CLIENT_TUNING}
ENV_KEY_ALIASES = {
    ENV_API_ID: (ENV_API_ID, LEGACY_ENV_API_ID),
    ENV_API_HASH: (ENV_API_HASH, LEGACY_ENV_API_HASH),
    ENV_SESSION: (ENV_SESSION, LEGACY_ENV_SESSION),
    ENV_PASSWORD: (ENV_PASSWORD, LEGACY_ENV_PASSWORD),
    ENV_PROXY: (ENV_PROXY, LEGACY_ENV_PROXY),
    **{env: (env,) for env in TUNING_ENV_KEYS.values()},
}
SUPPORTED_ENV_KEYS = tuple(
    key
    for aliases in ENV_KEY_ALIASES.values()
    for key in aliases
)
DEFAULT_ENV_FILE_NAME = ".env"
DEFAULT_SESSION_DIR_NAME = ".telethon-cli"
DEFAULT_SESSION_FILE_NAME = "session"
PROXY_SCHEMES = ("socks5", "socks4", "http")
USER_CONFIG_ENV_KEYS = {
    "api_id": ENV_API_ID,
    "api_hash": ENV_API_HASH,
    "session": ENV_SESSION,
    "password": ENV_PASSWORD,
    "proxy": ENV_PROXY,
    **TUNING_ENV_KEYS,
}
# Values masked as "***" by `config show`
SECRET_USER_CONFIG_KEYS = frozenset({"api_hash", "password"})


@dataclass(frozen=True)
class ClientConfig:
    api_id: int
    api_hash: str
    session: str
    password: str = None
    proxy: str = None
    # The settings of CLIENT_TUNING that were given anywhere, read as their kind.
    tuning: dict = field(default_factory=dict)


def validate_proxy_spec(raw_value, source=ENV_PROXY):
    """Validates a TG_PROXY URL and returns it unchanged."""
    split = urlsplit(raw_value)
    if split.scheme not in PROXY_SCHEMES:
        raise CLIError(
            "{} must use one of the schemes {} (got {!r})".format(
                source, ", ".join(PROXY_SCHEMES), raw_value)
        )
    if not split.hostname:
        raise CLIError("{} must include a proxy host: {}".format(source, raw_value))
    try:
        port = split.port
    except ValueError as exc:
        raise CLIError(
            "{} must include a valid port in 1..65535: {}".format(source, raw_value)
        ) from exc
    if port is None or not 1 <= port <= 65535:
        raise CLIError("{} must include a port in 1..65535: {}".format(source, raw_value))
    return raw_value


_TUNING_WORDS = {str: "text", int: "an integer", float: "a number", bool: "true or false"}


def _read_tuning_value(key, kind, value, source):
    """Reads the text of a CLIENT_TUNING setting as its ``kind``. The error
    names the flag and where the value came from, like the proxy errors do."""
    problem = "--{} must be {} ({}, got {!r})".format(
        key.replace("_", "-"), _TUNING_WORDS[kind], source, value)
    if kind is bool:
        lowered = value.lower()
        if lowered in ("true", "1"):
            return True
        if lowered in ("false", "0"):
            return False
        raise CLIError(problem)
    try:
        read = kind(value)
    except ValueError:
        raise CLIError(problem) from None
    if kind is float and not math.isfinite(read):
        raise CLIError(problem)
    if kind is not str:
        # A number setting of the client is a count or a duration. Telethon
        # reads a negative count of retries as endless retries, which a
        # command that has to end does not offer; and it hands `timeout` to
        # `asyncio.wait_for`, which ends a connection awaited for 0 seconds
        # before it starts, so 0 would never connect (issue #53).
        if read < 0 or (key == "timeout" and read == 0):
            raise CLIError("--{} must be {} ({}, got {!r})".format(
                key.replace("_", "-"), "more than 0" if key == "timeout" else "0 or more",
                source, value))
    return read


_CLIENT_ARGUMENTS = (
    ("--api-id", {"dest": "api_id", "type": int, "help": "Telegram API ID"}),
    ("--api-hash", {"dest": "api_hash", "help": "Telegram API hash"}),
    ("--session", {"dest": "session", "help": "Telethon session name or path"}),
    ("--2fa-password", {"dest": "password", "help": "Telegram 2FA password"}),
    ("--proxy", {"dest": "proxy", "help": "Proxy URL, e.g. socks5://user:pass@host:1080 (socks5/socks4/http)"}),
    ("--env-file", {"dest": "env_file", "help": "Path to a dotenv file with Telethon credentials"}),
) + tuple(
    ("--{}".format(key.replace("_", "-")), {"dest": key, "help": help})
    for key, _kind, help in CLIENT_TUNING
)
_CLIENT_FLAG_SOURCES = tuple(
    (options["dest"], flag)
    for flag, options in _CLIENT_ARGUMENTS
    if flag != "--env-file"
)
# Every parameter of the client's constructor: how the CLI sets it, or why it
# does not. tests/test_coverage_contract.py holds the table to the signature.
CONSTRUCTOR_PARAM_STATUS = {
    "session": "flag --session / TG_SESSION",
    "api_id": "flag --api-id / TG_API_ID",
    "api_hash": "flag --api-hash / TG_API_HASH",
    "proxy": "flag --proxy / TG_PROXY",
    **{
        key: "flag --{} / {}".format(key.replace("_", "-"), env)
        for key, env in TUNING_ENV_KEYS.items()
    },
    "connection": "excluded: the transport is the CLI's own, not a user setting",
    "use_ipv6": "excluded: the CLI connects over IPv4; add a TG_USE_IPV6 key when a network needs the other",
    "local_addr": "excluded: the CLI connects from any local address; add a TG_LOCAL_ADDR key when a network requires a specific one",
    "sequential_updates": "excluded: no command registers event handlers, so there is no order of updates to keep",
    "receive_updates": "excluded: updates are switched for one client only, and no command registers a handler for them",
    "catch_up": "excluded: catching up is for the handlers of a program that stays alive",
    "raise_last_call_error": "excluded: changes which error telethon raises after its own retries; the command fails either way",
    "entity_cache_limit": "excluded: the cache of a process that runs one command",
    "loop": "excluded: process-level, the CLI owns the event loop",
    "base_logger": "excluded: process-level logging, the CLI owns the output",
}


def add_client_arguments(parser, skip_flags=()):
    """Adds client connection arguments; flags in `skip_flags` are left to the
    command's own method parameters (e.g. set_proxy's `proxy`)."""
    for flag, options in _CLIENT_ARGUMENTS:
        if flag in skip_flags:
            continue
        parser.add_argument(flag, **options)


def _strip_inline_comment(raw_value):
    in_single = False
    in_double = False
    escaped = False

    for index, char in enumerate(raw_value):
        if escaped:
            escaped = False
            continue
        if char == "\\":
            escaped = True
            continue
        if char == "'" and not in_double:
            in_single = not in_single
            continue
        if char == '"' and not in_single:
            in_double = not in_double
            continue
        if char == "#" and not in_single and not in_double:
            if index == 0 or raw_value[index - 1].isspace():
                return raw_value[:index].rstrip()
    return raw_value.strip()


def _parse_dotenv_value(raw_value, path, line_number):
    value = _strip_inline_comment(raw_value).strip()
    if not value:
        return ""

    if value[0] in ("'", '"'):
        try:
            parsed = shlex.split(value, posix=True)
        except ValueError as exc:
            raise CLIError(
                "Invalid dotenv value for line {} in '{}': {}".format(line_number, path, exc)
            ) from exc
        if len(parsed) != 1:
            raise CLIError(
                "Invalid dotenv value for line {} in '{}': {}".format(
                    line_number,
                    path,
                    raw_value.strip(),
                )
            )
        return parsed[0]

    return value


def _load_dotenv_file(path):
    values = {}
    try:
        content = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise CLIError("Unable to read env file '{}': {}".format(path, exc)) from exc

    for line_number, raw_line in enumerate(content.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in raw_line:
            raise CLIError("Invalid dotenv line {} in '{}': {}".format(line_number, path, raw_line))

        key, raw_value = raw_line.split("=", 1)
        key = key.strip()
        if key.startswith("export "):
            key = key[len("export "):].strip()
        if not key:
            raise CLIError("Invalid dotenv line {} in '{}': {}".format(line_number, path, raw_line))
        if key not in SUPPORTED_ENV_KEYS:
            continue
        values[key] = _parse_dotenv_value(raw_value, path, line_number)

    return values


def _canonicalize_environment(values, scope):
    canonical = {}
    conflicts = []

    for canonical_key, aliases in ENV_KEY_ALIASES.items():
        present = [(key, values[key]) for key in aliases if key in values]
        if not present:
            continue

        selected_key, selected_value = present[0]
        for key, value in present[1:]:
            if value != selected_value:
                conflicts.append(
                    "{} ({} in {} vs {} in {})".format(
                        canonical_key, selected_key, scope, key, scope
                    )
                )
                break
        else:
            canonical[canonical_key] = (selected_value, "{} in {}".format(selected_key, scope))

    if conflicts:
        raise CLIError(
            "Conflicting Telethon client config values: {}".format(", ".join(conflicts))
        )

    return canonical


def mask_proxy(value):
    """The proxy URL with its password replaced by ``***``, for output."""
    if not value:
        return value
    split = urlsplit(value)
    if not split.password:
        return value
    host_port = split.netloc.rsplit("@", 1)[1]
    masked_netloc = "{}:***@{}".format(split.username, host_port)
    return urlunsplit((split.scheme, masked_netloc, split.path, split.query, split.fragment))


def resolve_env_file(namespace):
    explicit_path = getattr(namespace, "env_file", None)
    if explicit_path:
        path = Path(explicit_path).expanduser()
        if not path.is_absolute():
            path = Path.cwd() / path
        path = path.resolve()
        if not path.exists():
            raise CLIError("Env file '{}' does not exist".format(path))
        if path.is_dir():
            raise CLIError("Env file '{}' must be a file".format(path))
        return path

    candidates = []
    cwd_path = (Path.cwd() / DEFAULT_ENV_FILE_NAME).resolve()
    candidates.append(cwd_path)

    project_root_path = (find_project_root() / DEFAULT_ENV_FILE_NAME).resolve()
    if project_root_path not in candidates:
        candidates.append(project_root_path)

    for candidate in candidates:
        if candidate.exists() and candidate.is_file():
            return candidate
    return None


def _merge_sources(primary, secondary):
    """Merges {key: (value, source)} layers; equal values keep the primary
    source, mismatches raise with both sources named."""
    merged = dict(primary)
    conflicts = []

    for key, (value, source) in secondary.items():
        if key not in merged:
            merged[key] = (value, source)
            continue
        if merged[key][0] != value:
            conflicts.append("{} ({} vs {})".format(key, merged[key][1], source))

    if conflicts:
        raise CLIError(
            "Conflicting Telethon client config values: {}".format(", ".join(conflicts))
        )

    return merged


def _load_user_config_sources(environ):
    path = user_config_path(environ)
    return {
        USER_CONFIG_ENV_KEYS[key]: (value, "{} in {}".format(key, path))
        for key, value in load_user_config(environ).items()
    }


def _default_session_path(start_path=None):
    project_root = find_project_root(start_path)
    return project_root / DEFAULT_SESSION_DIR_NAME / DEFAULT_SESSION_FILE_NAME


_UNSET = object()


def resolve_client_config(namespace, environ=None, env_file=_UNSET):
    """Resolves every client config key to (value, source): env > .env >
    user config, flags silently override, session default and proxy
    validation included; api_id/api_hash presence is not checked. Callers
    that already resolved the dotenv path may pass it as `env_file`."""
    environ = os.environ if environ is None else environ
    resolved = _canonicalize_environment(environ, "environment")

    dotenv_path = resolve_env_file(namespace) if env_file is _UNSET else env_file
    if dotenv_path is not None:
        dotenv_values = _canonicalize_environment(_load_dotenv_file(dotenv_path), str(dotenv_path))
        resolved = _merge_sources(resolved, dotenv_values)

    resolved = _merge_sources(resolved, _load_user_config_sources(environ))

    for attr, flag in _CLIENT_FLAG_SOURCES:
        value = getattr(namespace, attr, None)
        if value is not None:
            resolved["TG_{}".format(attr.upper())] = (value, flag)

    session = resolved.get(ENV_SESSION)
    if session is None or not session[0]:
        resolved[ENV_SESSION] = (str(_default_session_path()), "default")

    proxy = resolved.get(ENV_PROXY)
    if proxy is not None and proxy[0]:
        resolved[ENV_PROXY] = (validate_proxy_spec(proxy[0], source=proxy[1]), proxy[1])

    return resolved


def load_client_config(namespace, environ=None):
    resolved = resolve_client_config(namespace, environ)

    def entry_value(key):
        entry = resolved.get(key)
        return entry[0] if entry is not None else None

    api_id = entry_value(ENV_API_ID)
    api_hash = entry_value(ENV_API_HASH)

    missing = []
    if api_id in (None, ""):
        missing.append(ENV_API_ID)
    if not api_hash:
        missing.append(ENV_API_HASH)
    if missing:
        raise CLIError("Missing Telethon client config: {}".format(", ".join(missing)))

    try:
        api_id = int(api_id)
    except (TypeError, ValueError) as exc:
        raise CLIError("{} must be an integer".format(ENV_API_ID)) from exc

    # A setting that was not given anywhere is left out: telethon's own default applies.
    tuning = {}
    for key, kind, _help in CLIENT_TUNING:
        entry = resolved.get(TUNING_ENV_KEYS[key])
        if entry is None or entry[0] in (None, ""):
            continue
        value, source = entry
        tuning[key] = _read_tuning_value(key, kind, value, source)

    return ClientConfig(
        api_id=api_id,
        api_hash=api_hash,
        session=entry_value(ENV_SESSION),
        password=entry_value(ENV_PASSWORD),
        proxy=entry_value(ENV_PROXY),
        tuning=tuning,
    )
