import json
import os
from dataclasses import dataclass
from pathlib import Path

from .errors import CLIError


SETTINGS_FILE_NAME = ".telethon-cli.json"
DEVELOPER_MODE_CONFIRMATION = "enable developer mode"
DEVELOPER_MODE_WARNING = (
    "Developer mode enables dangerous features, including internal callable "
    "dispatch and JSON materialization helpers. Enable it only if you "
    "understand and accept the risk."
)


@dataclass(frozen=True)
class ProjectSettings:
    developer_mode: bool = False


def find_project_root(start_path=None):
    current = Path.cwd() if start_path is None else Path(start_path)
    current = current.resolve()
    if current.is_file():
        current = current.parent

    for candidate in (current,) + tuple(current.parents):
        if (candidate / ".git").exists() or (candidate / "pyproject.toml").exists():
            return candidate
    return current


def get_settings_path(start_path=None):
    return find_project_root(start_path) / SETTINGS_FILE_NAME


def load_project_settings(start_path=None):
    path = get_settings_path(start_path)
    if not path.exists():
        return ProjectSettings()

    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise CLIError("Unable to read settings file '{}': {}".format(path, exc)) from exc
    except json.JSONDecodeError as exc:
        raise CLIError("Invalid settings file '{}': {}".format(path, exc)) from exc

    if not isinstance(payload, dict):
        raise CLIError("Settings file '{}' must contain a JSON object".format(path))

    developer_mode = payload.get("developer_mode", False)
    if not isinstance(developer_mode, bool):
        raise CLIError("Setting 'developer_mode' in '{}' must be a boolean".format(path))

    return ProjectSettings(developer_mode=developer_mode)


def save_project_settings(settings, start_path=None):
    path = get_settings_path(start_path)
    payload = {
        "developer_mode": settings.developer_mode,
    }
    try:
        path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    except OSError as exc:
        raise CLIError("Unable to write settings file '{}': {}".format(path, exc)) from exc
    return path


def ensure_developer_mode_enabled(feature_name, start_path=None):
    settings = load_project_settings(start_path)
    if settings.developer_mode:
        return

    raise CLIError(
        "{} is disabled until developer mode is enabled in project settings. "
        "Run `telethon-cli settings developer-mode --enable "
        "--accept-dangerous-features` after reviewing the warning.".format(feature_name)
    )


USER_CONFIG_DIRECTORY = "telethon-cli"
USER_CONFIG_FILE_NAME = "config.json"
USER_CONFIG_KEYS = (
    "api_id", "api_hash", "session", "password", "proxy",
    # The client settings of config.CLIENT_TUNING, spelled here as well:
    # config imports this module, and a test holds the two lists equal.
    "device_model", "system_version", "app_version", "lang_code", "system_lang_code",
    "timeout", "request_retries", "connection_retries", "retry_delay",
    "auto_reconnect", "flood_sleep_threshold",
)


def user_config_path(environ=None):
    """User-level config file path; XDG_CONFIG_HOME and HOME come from the
    passed environ (os.environ by default) so callers can isolate it."""
    environ = os.environ if environ is None else environ
    base = environ.get("XDG_CONFIG_HOME")
    if base:
        return Path(base) / USER_CONFIG_DIRECTORY / USER_CONFIG_FILE_NAME
    home = environ.get("HOME") or Path.home()
    return Path(home) / ".config" / USER_CONFIG_DIRECTORY / USER_CONFIG_FILE_NAME


def load_user_config(environ=None):
    """Loads the optional user config file; a missing file is not an error."""
    path = user_config_path(environ)
    if not path.exists():
        return {}

    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise CLIError("Unable to read user config '{}': {}".format(path, exc)) from exc
    except json.JSONDecodeError as exc:
        raise CLIError("Invalid user config '{}': {}".format(path, exc)) from exc

    if not isinstance(payload, dict):
        raise CLIError("User config '{}' must contain a JSON object".format(path))

    values = {}
    for key, value in payload.items():
        if key not in USER_CONFIG_KEYS:
            raise CLIError(
                "Unknown key '{}' in user config '{}'; expected one of: {}".format(
                    key, path, ", ".join(USER_CONFIG_KEYS)
                )
            )
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            raise CLIError(
                "Key '{}' in user config '{}' must be a string or an integer".format(key, path)
            )
        values[key] = value
    return values
