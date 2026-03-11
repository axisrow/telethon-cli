from dataclasses import dataclass
import os

from .errors import CLIError


ENV_API_ID = "TELETHON_API_ID"
ENV_API_HASH = "TELETHON_API_HASH"
ENV_SESSION = "TELETHON_SESSION"


@dataclass(frozen=True)
class ClientConfig:
    api_id: int
    api_hash: str
    session: str


def add_client_arguments(parser):
    parser.add_argument("--api-id", dest="api_id", type=int, help="Telegram API ID")
    parser.add_argument("--api-hash", dest="api_hash", help="Telegram API hash")
    parser.add_argument("--session", dest="session", help="Telethon session name or path")


def load_client_config(namespace, environ=None):
    environ = os.environ if environ is None else environ

    api_id = namespace.api_id if getattr(namespace, "api_id", None) is not None else environ.get(ENV_API_ID)
    api_hash = namespace.api_hash if getattr(namespace, "api_hash", None) is not None else environ.get(ENV_API_HASH)
    session = namespace.session if getattr(namespace, "session", None) is not None else environ.get(ENV_SESSION)

    missing = []
    if api_id in (None, ""):
        missing.append(ENV_API_ID)
    if not api_hash:
        missing.append(ENV_API_HASH)
    if not session:
        missing.append(ENV_SESSION)
    if missing:
        raise CLIError("Missing Telethon client config: {}".format(", ".join(missing)))

    try:
        api_id = int(api_id)
    except (TypeError, ValueError) as exc:
        raise CLIError("{} must be an integer".format(ENV_API_ID)) from exc

    return ClientConfig(api_id=api_id, api_hash=api_hash, session=session)
