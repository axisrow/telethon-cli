"""The contract of the client settings with the user (issue #53): the help and
the README say of each setting what it is and what the CLI does not take, and
the CLI does what they say. Without network.
"""
import argparse
import asyncio
import inspect
from pathlib import Path

import pytest
from telethon import TelegramClient
from telethon.client.telegrambaseclient import TelegramBaseClient
from telethon.network.connection.tcpfull import ConnectionTcpFull
from telethon.sessions import MemorySession

from telethon_cli import app
from telethon_cli.config import CLIENT_TUNING, CONSTRUCTOR_PARAM_STATUS, TUNING_ENV_KEYS, load_client_config
from telethon_cli.errors import CLIError

README = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")
# The number settings that take `0`; `timeout` is the one that takes more than that.
NUMBERS = ("request_retries", "connection_retries", "retry_delay", "flood_sleep_threshold")
EXCLUDED = [key for key, status in CONSTRUCTOR_PARAM_STATUS.items() if status.startswith("excluded: ")]


def _namespace(**settings):
    values = {"api_id": "100", "api_hash": "hash", "session": None, "password": None, "env_file": None}
    values.update(settings)
    return argparse.Namespace(**values)


def _client_flag(flag):
    """An action of the client flags on a real command's parser."""
    parser = app.build_parser()
    (top,) = [action for action in parser._actions if isinstance(action, argparse._SubParsersAction)]
    (inner,) = [
        action for action in top.choices["users"]._actions if isinstance(action, argparse._SubParsersAction)]
    return next(action for action in inner.choices["get-me"]._actions if flag in action.option_strings)


def _settings_section():
    start = README.index("### Client settings")
    return README[start:README.index("### Floodgate", start)]


def test_timeout_is_described_as_the_connection_timeout():
    """Telethon's own documentation: `timeout` is used when connecting, and is
    **not** the timeout of an awaited request."""
    (table,) = [help for key, _kind, help in CLIENT_TUNING if key == "timeout"]
    document = " ".join(inspect.getdoc(TelegramBaseClient).split())

    assert table == (
        "Seconds to wait for the connection to be established, "
        "not for the answer to a request: more than 0")
    assert _client_flag("--timeout").help == table
    assert "timeout in seconds to be used when connecting" in document
    assert "**not** the timeout to be used when ``await``'ing for invoked requests" in document


def test_the_reason_timeout_takes_more_than_0_is_telethons_wait_for():
    """Telethon hands `timeout` to `asyncio.wait_for`, and a connection awaited
    for `0` seconds is cancelled before it starts: `0` would never connect,
    so it is not a working value the help may offer. A telethon that stops
    doing so turns this red, and the refusal can go."""
    connecting = inspect.getsource(ConnectionTcpFull._connect)

    assert "asyncio.wait_for(" in connecting and "timeout=timeout" in connecting

    async def never():
        pytest.fail("a connection awaited for 0 seconds must not start")

    with pytest.raises(asyncio.TimeoutError):
        asyncio.run(asyncio.wait_for(never(), timeout=0))


@pytest.mark.parametrize("value", ["0", "-1"])
@pytest.mark.parametrize("source", ["flag", "environment"])
def test_timeout_takes_more_than_0_and_is_refused_with_its_source(
        tmp_path, monkeypatch, value, source):
    monkeypatch.chdir(tmp_path)
    if source == "flag":
        namespace, environ = _namespace(timeout=value), {}
        named = "--timeout"
    else:
        namespace, environ = _namespace(), {TUNING_ENV_KEYS["timeout"]: value}
        named = "{} in environment".format(TUNING_ENV_KEYS["timeout"])

    with pytest.raises(CLIError) as excinfo:
        load_client_config(namespace, environ={"TG_API_ID": "100", "TG_API_HASH": "hash", **environ})

    assert str(excinfo.value) == "--timeout must be more than 0 ({}, got {!r})".format(named, value)


def test_a_fraction_of_a_second_is_a_timeout(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    config = load_client_config(_namespace(timeout="0.5"))

    assert config.tuning == {"timeout": 0.5}


@pytest.mark.parametrize("key", NUMBERS)
def test_every_number_setting_says_0_or_more(key):
    (help,) = [help for name, _kind, help in CLIENT_TUNING if name == key]

    assert "0 or more" in help
    assert _client_flag("--{}".format(key.replace("_", "-"))).help == help


@pytest.mark.parametrize("key", NUMBERS)
@pytest.mark.parametrize("source", ["flag", "environment"])
def test_a_negative_number_setting_is_refused_with_its_source(tmp_path, monkeypatch, key, source):
    monkeypatch.chdir(tmp_path)
    flag = "--{}".format(key.replace("_", "-"))
    if source == "flag":
        namespace, environ = _namespace(**{key: "-1"}), {}
        named = flag
    else:
        namespace, environ = _namespace(), {TUNING_ENV_KEYS[key]: "-1"}
        named = "{} in environment".format(TUNING_ENV_KEYS[key])

    with pytest.raises(CLIError) as excinfo:
        load_client_config(namespace, environ={"TG_API_ID": "100", "TG_API_HASH": "hash", **environ})

    assert str(excinfo.value) == "{} must be 0 or more ({}, got '-1')".format(flag, named)


def test_zero_stays_what_it_is_for_every_setting_that_takes_it(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    config = load_client_config(_namespace(request_retries="0", connection_retries="0",
                                            retry_delay="0", flood_sleep_threshold="0"))

    assert config.tuning == {
        "request_retries": 0, "connection_retries": 0, "retry_delay": 0.0, "flood_sleep_threshold": 0,
    }


def test_the_settings_reach_the_client_by_the_names_telethon_takes(tmp_path, monkeypatch):
    """Not only names in tables: what the flags say is what a real client holds."""
    monkeypatch.chdir(tmp_path)
    namespace = app.build_parser().parse_args([
        "users", "get-me", "--api-id", "100", "--api-hash", "hash",
        "--timeout", "2.5", "--request-retries", "0", "--connection-retries", "3",
        "--retry-delay", "0.5", "--flood-sleep-threshold", "30",
    ])
    config = load_client_config(namespace)
    client = TelegramClient(MemorySession(), config.api_id, config.api_hash, **config.tuning)

    # The attributes telethon's own code reads, by telethon's names.
    assert (client._timeout, client._request_retries, client._connection_retries) == (2.5, 0, 3)
    assert (client._retry_delay, client.flood_sleep_threshold) == (0.5, 30)
    assert client._sender._connect_timeout == 2.5  # where the timeout is used: the connection


@pytest.mark.parametrize("key", [key for key, _kind, _help in CLIENT_TUNING])
def test_every_setting_is_a_parameter_of_the_client_constructor(key):
    assert key in inspect.signature(TelegramBaseClient.__init__).parameters


def test_readme_calls_timeout_the_connection_timeout_and_says_what_it_takes():
    section = " ".join(_settings_section().split())  # the page as it reads, not as it is wrapped

    assert "| Connect timeout | `--timeout` | `TG_TIMEOUT` | seconds, more than 0 |" in section
    assert ("`--timeout` takes more than `0`: telethon hands it to `asyncio.wait_for`, which ends a "
            "connection awaited for `0` seconds before it starts") in section
    assert "not of a request: no setting limits how long a command waits" in section
    assert "not a reading of the properties of a client" in section


@pytest.mark.parametrize("key", EXCLUDED)
def test_readme_names_what_the_cli_leaves_out(key):
    assert "`{}`".format(key) in _settings_section(), key


def test_the_update_settings_say_why_they_are_left_out():
    """Their status matches the boundary of the `updates` commands (issue #49)."""
    for key in ("sequential_updates", "receive_updates", "catch_up"):
        assert "handler" in CONSTRUCTOR_PARAM_STATUS[key], key
    for key in ("use_ipv6", "local_addr"):
        assert "the CLI connects" in CONSTRUCTOR_PARAM_STATUS[key], key
