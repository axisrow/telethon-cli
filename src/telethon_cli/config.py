from dataclasses import dataclass
import os
from pathlib import Path
import shlex
from urllib.parse import urlsplit

from .errors import CLIError
from .settings import find_project_root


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
ENV_KEY_ALIASES = {
    ENV_API_ID: (ENV_API_ID, LEGACY_ENV_API_ID),
    ENV_API_HASH: (ENV_API_HASH, LEGACY_ENV_API_HASH),
    ENV_SESSION: (ENV_SESSION, LEGACY_ENV_SESSION),
    ENV_PASSWORD: (ENV_PASSWORD, LEGACY_ENV_PASSWORD),
    ENV_PROXY: (ENV_PROXY, LEGACY_ENV_PROXY),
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


@dataclass(frozen=True)
class ClientConfig:
    api_id: int
    api_hash: str
    session: str
    password: str = None
    proxy: str = None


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


_CLIENT_ARGUMENTS = (
    ("--api-id", {"dest": "api_id", "type": int, "help": "Telegram API ID"}),
    ("--api-hash", {"dest": "api_hash", "help": "Telegram API hash"}),
    ("--session", {"dest": "session", "help": "Telethon session name or path"}),
    ("--2fa-password", {"dest": "password", "help": "Telegram 2FA password"}),
    ("--proxy", {"dest": "proxy", "help": "Proxy URL, e.g. socks5://user:pass@host:1080 (socks5/socks4/http)"}),
    ("--env-file", {"dest": "env_file", "help": "Path to a dotenv file with Telethon credentials"}),
)
CLIENT_ARGUMENT_FLAGS = tuple(flag for flag, _options in _CLIENT_ARGUMENTS)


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


def _canonicalize_environment(values, source_name):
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
                    "{} ({}: {} vs {})".format(canonical_key, source_name, selected_key, key)
                )
                break
        else:
            canonical[canonical_key] = selected_value

    if conflicts:
        raise CLIError(
            "Conflicting Telethon client config values: {}".format(", ".join(conflicts))
        )

    return canonical


def _resolve_env_file(namespace):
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


def _merge_environment(environ, dotenv_values, dotenv_path):
    merged = dict(environ)
    conflicts = []

    for key, dotenv_value in dotenv_values.items():
        env_value = environ.get(key)
        if env_value is None:
            merged[key] = dotenv_value
            continue
        if env_value != dotenv_value:
            conflicts.append("{} (environment vs {})".format(key, dotenv_path))

    if conflicts:
        raise CLIError(
            "Conflicting Telethon client config values: {}".format(", ".join(conflicts))
        )

    return merged


def _default_session_path(start_path=None):
    project_root = find_project_root(start_path)
    return project_root / DEFAULT_SESSION_DIR_NAME / DEFAULT_SESSION_FILE_NAME


def load_client_config(namespace, environ=None):
    environ = os.environ if environ is None else environ
    environ = _canonicalize_environment(environ, "environment")
    dotenv_path = _resolve_env_file(namespace)
    if dotenv_path is not None:
        dotenv_values = _canonicalize_environment(_load_dotenv_file(dotenv_path), dotenv_path)
        environ = _merge_environment(environ, dotenv_values, dotenv_path)

    api_id = namespace.api_id if getattr(namespace, "api_id", None) is not None else environ.get(ENV_API_ID)
    api_hash = namespace.api_hash if getattr(namespace, "api_hash", None) is not None else environ.get(ENV_API_HASH)
    session = namespace.session if getattr(namespace, "session", None) is not None else environ.get(ENV_SESSION)
    password = namespace.password if getattr(namespace, "password", None) is not None else environ.get(ENV_PASSWORD)
    proxy = namespace.proxy if getattr(namespace, "proxy", None) is not None else environ.get(ENV_PROXY)
    if proxy:
        proxy_source = "--proxy" if getattr(namespace, "proxy", None) is not None else ENV_PROXY
        proxy = validate_proxy_spec(proxy, source=proxy_source)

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

    if not session:
        session = str(_default_session_path())

    return ClientConfig(api_id=api_id, api_hash=api_hash, session=session, password=password, proxy=proxy)
