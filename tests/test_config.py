import argparse
import inspect

import pytest

from conftest import _user_config_environ, _write_user_config
from telethon_cli import app
from telethon_cli.config import (
    ClientConfig,
    ENV_API_HASH,
    ENV_API_ID,
    ENV_PASSWORD,
    ENV_PROXY,
    ENV_SESSION,
    LEGACY_ENV_API_HASH,
    LEGACY_ENV_API_ID,
    LEGACY_ENV_PASSWORD,
    LEGACY_ENV_PROXY,
    LEGACY_ENV_SESSION,
    load_client_config,
)
from telethon_cli.errors import CLIError
from telethon_cli.registry import PublicCommand


def _namespace(**overrides):
    values = {
        "api_id": None,
        "api_hash": None,
        "session": None,
        "password": None,
        "env_file": None,
    }
    values.update(overrides)
    return argparse.Namespace(**values)


def _write_dotenv(path, lines):
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_load_client_config_reads_canonical_values_from_environment(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)

    config = load_client_config(
        _namespace(),
        environ={
            ENV_API_ID: "100",
            ENV_API_HASH: "hash",
        },
    )

    assert config == ClientConfig(
        api_id=100,
        api_hash="hash",
        session=str(tmp_path / ".telethon-cli" / "session"),
        password=None,
    )


def test_load_client_config_reads_legacy_values_from_environment(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)

    config = load_client_config(
        _namespace(),
        environ={
            LEGACY_ENV_API_ID: "100",
            LEGACY_ENV_API_HASH: "hash",
        },
    )

    assert config == ClientConfig(
        api_id=100,
        api_hash="hash",
        session=str(tmp_path / ".telethon-cli" / "session"),
        password=None,
    )


def test_load_client_config_reads_values_from_explicit_env_file(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    env_file = tmp_path / "custom.env"
    _write_dotenv(
        env_file,
        [
            f"{ENV_API_ID}=100",
            f"{ENV_API_HASH}='hash value'",
        ],
    )

    config = load_client_config(_namespace(env_file=str(env_file)), environ={})

    assert config == ClientConfig(
        api_id=100,
        api_hash="hash value",
        session=str(tmp_path / ".telethon-cli" / "session"),
        password=None,
    )


def test_cli_flags_override_environment_and_dotenv(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    env_file = tmp_path / ".env"
    _write_dotenv(
        env_file,
        [
            f"{ENV_API_ID}=100",
            f"{ENV_API_HASH}=dotenv-hash",
            f"{ENV_SESSION}=dotenv-session",
            f"{ENV_PASSWORD}=dotenv-password",
        ],
    )

    config = load_client_config(
        _namespace(api_id=200, api_hash="flag-hash", session="flag-session", password="flag-password"),
        environ={},
    )

    assert config == ClientConfig(
        api_id=200,
        api_hash="flag-hash",
        session="flag-session",
        password="flag-password",
    )


def test_matching_environment_and_dotenv_do_not_raise(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    _write_dotenv(
        tmp_path / ".env",
        [
            f"{ENV_API_ID}=100",
            f"{ENV_API_HASH}=hash",
        ],
    )

    config = load_client_config(
        _namespace(),
        environ={
            LEGACY_ENV_API_ID: "100",
            LEGACY_ENV_API_HASH: "hash",
        },
    )

    assert config == ClientConfig(
        api_id=100,
        api_hash="hash",
        session=str(tmp_path / ".telethon-cli" / "session"),
        password=None,
    )


def test_conflicting_environment_and_dotenv_raise(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    _write_dotenv(
        tmp_path / ".env",
        [
            f"{LEGACY_ENV_API_ID}=100",
            f"{LEGACY_ENV_API_HASH}=dotenv-hash",
            f"{LEGACY_ENV_SESSION}=dotenv-session",
        ],
    )

    with pytest.raises(CLIError, match=ENV_API_HASH) as excinfo:
        load_client_config(
            _namespace(),
            environ={
                ENV_API_ID: "100",
                ENV_API_HASH: "env-hash",
                ENV_SESSION: "dotenv-session",
            },
        )

    assert str((tmp_path / ".env").resolve()) in str(excinfo.value)


def test_matching_canonical_and_legacy_values_in_environment_do_not_raise(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)

    config = load_client_config(
        _namespace(),
        environ={
            ENV_API_ID: "100",
            LEGACY_ENV_API_ID: "100",
            ENV_API_HASH: "hash",
            LEGACY_ENV_API_HASH: "hash",
            ENV_SESSION: "session-path",
            LEGACY_ENV_SESSION: "session-path",
            ENV_PASSWORD: "secret",
            LEGACY_ENV_PASSWORD: "secret",
        },
    )

    assert config == ClientConfig(
        api_id=100,
        api_hash="hash",
        session="session-path",
        password="secret",
    )


def test_conflicting_canonical_and_legacy_values_in_environment_raise(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)

    with pytest.raises(CLIError, match=ENV_API_HASH) as excinfo:
        load_client_config(
            _namespace(),
            environ={
                ENV_API_ID: "100",
                LEGACY_ENV_API_ID: "100",
                ENV_API_HASH: "canonical-hash",
                LEGACY_ENV_API_HASH: "legacy-hash",
            },
        )

    assert LEGACY_ENV_API_HASH in str(excinfo.value)


def test_autoloads_dotenv_from_current_working_directory(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    _write_dotenv(
        tmp_path / ".env",
        [
            f"{ENV_API_ID}=100",
            f"{ENV_API_HASH}=hash",
        ],
    )

    config = load_client_config(_namespace(), environ={})

    assert config == ClientConfig(
        api_id=100,
        api_hash="hash",
        session=str(tmp_path / ".telethon-cli" / "session"),
        password=None,
    )


def test_autoloads_dotenv_from_project_root_when_cwd_has_none(monkeypatch, tmp_path):
    project_root = tmp_path / "project"
    project_root.mkdir()
    (project_root / "pyproject.toml").write_text("[project]\nname='demo'\n", encoding="utf-8")
    _write_dotenv(
        project_root / ".env",
        [
            f"{ENV_API_ID}=100",
            f"{ENV_API_HASH}=hash",
        ],
    )
    nested = project_root / "nested"
    nested.mkdir()
    monkeypatch.chdir(nested)

    config = load_client_config(_namespace(), environ={})

    assert config == ClientConfig(
        api_id=100,
        api_hash="hash",
        session=str(project_root / ".telethon-cli" / "session"),
        password=None,
    )


def test_invalid_api_id_from_dotenv_raises(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    _write_dotenv(
        tmp_path / ".env",
        [
            f"{ENV_API_ID}=abc",
            f"{ENV_API_HASH}=hash",
        ],
    )

    with pytest.raises(CLIError, match="{} must be an integer".format(ENV_API_ID)):
        load_client_config(_namespace(), environ={})


def test_explicit_session_overrides_default(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)

    config = load_client_config(
        _namespace(session="custom-session"),
        environ={
            ENV_API_ID: "100",
            ENV_API_HASH: "hash",
        },
    )

    assert config.session == "custom-session"


def test_env_session_overrides_default(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)

    config = load_client_config(
        _namespace(),
        environ={
            ENV_API_ID: "100",
            ENV_API_HASH: "hash",
            ENV_SESSION: "env-session",
        },
    )

    assert config.session == "env-session"


def test_legacy_session_and_password_aliases_still_work(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)

    config = load_client_config(
        _namespace(),
        environ={
            ENV_API_ID: "100",
            ENV_API_HASH: "hash",
            LEGACY_ENV_SESSION: "legacy-session",
            LEGACY_ENV_PASSWORD: "secret",
        },
    )

    assert config.session == "legacy-session"
    assert config.password == "secret"


def test_password_can_come_from_environment(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)

    config = load_client_config(
        _namespace(),
        environ={
            ENV_API_ID: "100",
            ENV_API_HASH: "hash",
            ENV_PASSWORD: "secret",
        },
    )

    assert config.password == "secret"


def test_public_command_parser_accepts_env_file_flag(monkeypatch):
    def sample_method(self, entity):
        return entity

    monkeypatch.setattr(
        app,
        "discover_public_commands",
        lambda: (
            PublicCommand(
                group="users",
                name="sample_method",
                cli_name="sample-method",
                dotted_path="telethon.client.users.UserMethods.sample_method",
                signature=inspect.signature(sample_method),
                summary="Sample",
            ),
        ),
    )

    parser = app.build_parser()
    namespace = parser.parse_args(
        [
            "users",
            "sample-method",
            "--env-file",
            "/tmp/telethon.env",
            "--entity",
            "me",
        ]
    )

    assert namespace.env_file == "/tmp/telethon.env"


def test_auth_login_parser_accepts_password_flag(monkeypatch):
    monkeypatch.setattr(app, "discover_public_commands", lambda: ())

    parser = app.build_parser()
    namespace = parser.parse_args(
        [
            "login",
            "--2fa-password",
            "secret",
        ]
    )

    assert namespace.password == "secret"


def test_logout_parser_accepts_session_flag(monkeypatch):
    monkeypatch.setattr(app, "discover_public_commands", lambda: ())

    parser = app.build_parser()
    namespace = parser.parse_args(
        [
            "logout",
            "--session",
            "/tmp/telethon-session",
        ]
    )

    assert namespace.session == "/tmp/telethon-session"


# --- proxy -----------------------------------------------------------------


def test_load_client_config_parses_proxy_from_environment(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)

    config = load_client_config(
        _namespace(),
        environ={
            ENV_API_ID: "100",
            ENV_API_HASH: "hash",
            ENV_PROXY: "socks5://user:secret@localhost:1080",
        },
    )

    assert config.proxy == "socks5://user:secret@localhost:1080"


def test_load_client_config_parses_proxy_from_legacy_environment(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)

    config = load_client_config(
        _namespace(),
        environ={
            ENV_API_ID: "100",
            ENV_API_HASH: "hash",
            LEGACY_ENV_PROXY: "http://proxy.local:8080",
        },
    )

    assert config.proxy == "http://proxy.local:8080"


def test_proxy_flag_overrides_environment(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)

    config = load_client_config(
        _namespace(proxy="socks4://flag-host:1080"),
        environ={
            ENV_API_ID: "100",
            ENV_API_HASH: "hash",
            ENV_PROXY: "socks5://env-host:1080",
        },
    )

    assert config.proxy == "socks4://flag-host:1080"


def test_proxy_without_scheme_raises(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)

    with pytest.raises(CLIError, match="must use one of the schemes"):
        load_client_config(
            _namespace(),
            environ={
                ENV_API_ID: "100",
                ENV_API_HASH: "hash",
                ENV_PROXY: "localhost:1080",
            },
        )


def test_proxy_without_port_raises(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)

    with pytest.raises(CLIError, match="port"):
        load_client_config(
            _namespace(),
            environ={
                ENV_API_ID: "100",
                ENV_API_HASH: "hash",
                ENV_PROXY: "socks5://localhost",
            },
        )


def test_proxy_with_non_numeric_port_raises_instead_of_crashing(monkeypatch, tmp_path):
    # urlsplit().port raises ValueError itself; it must surface as CLIError
    monkeypatch.chdir(tmp_path)

    with pytest.raises(CLIError, match="port"):
        load_client_config(
            _namespace(),
            environ={
                ENV_API_ID: "100",
                ENV_API_HASH: "hash",
                ENV_PROXY: "socks5://localhost:abc",
            },
        )


def test_proxy_error_names_the_flag_when_it_came_from_the_flag(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)

    with pytest.raises(CLIError, match="--proxy"):
        load_client_config(
            _namespace(proxy="socks4a://localhost:1080"),
            environ={
                ENV_API_ID: "100",
                ENV_API_HASH: "hash",
            },
        )


def test_proxy_without_host_raises(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)

    with pytest.raises(CLIError, match="host"):
        load_client_config(
            _namespace(),
            environ={
                ENV_API_ID: "100",
                ENV_API_HASH: "hash",
                ENV_PROXY: "socks5://:1080",
            },
        )


def test_proxy_parser_accepts_proxy_flag(monkeypatch):
    monkeypatch.setattr(app, "discover_public_commands", lambda: ())

    parser = app.build_parser()
    namespace = parser.parse_args(
        [
            "login",
            "--proxy",
            "socks5://localhost:1080",
        ]
    )

    assert namespace.proxy == "socks5://localhost:1080"


# --- user config ------------------------------------------------------------


def test_load_client_config_reads_values_from_user_config(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    _write_user_config(tmp_path, {"api_id": 100, "api_hash": "hash"})

    config = load_client_config(_namespace(), environ=_user_config_environ(tmp_path))

    assert config == ClientConfig(
        api_id=100,
        api_hash="hash",
        session=str(tmp_path / ".telethon-cli" / "session"),
        password=None,
    )


def test_matching_environment_and_user_config_do_not_raise(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    _write_user_config(tmp_path, {"api_id": "100", "api_hash": "hash"})

    config = load_client_config(
        _namespace(),
        environ=_user_config_environ(tmp_path, **{ENV_API_ID: "100", ENV_API_HASH: "hash"}),
    )

    assert config == ClientConfig(
        api_id=100,
        api_hash="hash",
        session=str(tmp_path / ".telethon-cli" / "session"),
        password=None,
    )


def test_conflicting_environment_and_user_config_raise(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    config_path = _write_user_config(tmp_path, {"api_id": 100, "api_hash": "user-hash"})

    with pytest.raises(CLIError, match=ENV_API_HASH) as excinfo:
        load_client_config(
            _namespace(),
            environ=_user_config_environ(tmp_path, **{ENV_API_ID: "100", ENV_API_HASH: "env-hash"}),
        )

    assert "TG_API_HASH in environment" in str(excinfo.value)
    assert "api_hash in {}".format(config_path) in str(excinfo.value)


def test_conflicting_dotenv_and_user_config_raise(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    _write_dotenv(
        tmp_path / ".env",
        [
            f"{ENV_API_ID}=100",
            f"{ENV_API_HASH}=dotenv-hash",
        ],
    )
    config_path = _write_user_config(tmp_path, {"api_id": 100, "api_hash": "user-hash"})

    with pytest.raises(CLIError, match=ENV_API_HASH) as excinfo:
        load_client_config(_namespace(), environ=_user_config_environ(tmp_path))

    assert "TG_API_HASH in" in str(excinfo.value)
    assert str(config_path) in str(excinfo.value)


def test_client_flags_override_user_config_without_conflict(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    _write_user_config(tmp_path, {"api_id": 100, "api_hash": "hash", "session": "user-session"})

    config = load_client_config(
        _namespace(session="flag-session"),
        environ=_user_config_environ(tmp_path),
    )

    assert config.session == "flag-session"


def test_invalid_proxy_from_user_config_raises(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    config_path = _write_user_config(
        tmp_path,
        {"api_id": 100, "api_hash": "hash", "proxy": "localhost:1080"},
    )

    with pytest.raises(CLIError, match="must use one of the schemes") as excinfo:
        load_client_config(_namespace(), environ=_user_config_environ(tmp_path))

    assert str(config_path) in str(excinfo.value)


# --- client tuning -----------------------------------------------------------


TUNING_TEXT = {
    "device_model": "PC 64bit",
    "system_version": "macOS 15.2",
    "app_version": "telethon-cli 0.1.2",
    "lang_code": "ru",
    "system_lang_code": "en",
    "timeout": "2.5",
    "request_retries": "2",
    "connection_retries": "3",
    "retry_delay": "0.5",
    "auto_reconnect": "false",
    "flood_sleep_threshold": "30",
}
TUNING_VALUES = {
    "device_model": "PC 64bit",
    "system_version": "macOS 15.2",
    "app_version": "telethon-cli 0.1.2",
    "lang_code": "ru",
    "system_lang_code": "en",
    "timeout": 2.5,
    "request_retries": 2,
    "connection_retries": 3,
    "retry_delay": 0.5,
    "auto_reconnect": False,
    "flood_sleep_threshold": 30,
}


def _tuning_environ(key, text):
    return {ENV_API_ID: "100", ENV_API_HASH: "hash", "TG_{}".format(key.upper()): text}


def test_client_tuning_is_empty_when_nothing_is_given(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)

    config = load_client_config(_namespace(), environ={ENV_API_ID: "100", ENV_API_HASH: "hash"})

    assert config.tuning == {}


@pytest.mark.parametrize("key", list(TUNING_TEXT))
def test_load_client_config_reads_client_tuning_from_environment(monkeypatch, tmp_path, key):
    monkeypatch.chdir(tmp_path)

    config = load_client_config(_namespace(), environ=_tuning_environ(key, TUNING_TEXT[key]))

    assert config.tuning == {key: TUNING_VALUES[key]}


def test_client_tuning_flag_overrides_environment(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)

    config = load_client_config(
        _namespace(timeout="7"), environ=_tuning_environ("timeout", "2.5"))

    assert config.tuning == {"timeout": 7.0}


def test_client_tuning_reads_dotenv_and_user_config(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    _write_dotenv(tmp_path / ".env", ["TG_TIMEOUT=3"])
    _write_user_config(tmp_path, {"api_id": 100, "api_hash": "hash", "app_version": "1.0"})

    config = load_client_config(_namespace(), environ=_user_config_environ(tmp_path))

    assert config.tuning == {"timeout": 3.0, "app_version": "1.0"}


def test_conflicting_environment_and_user_config_raise_for_client_tuning(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    config_path = _write_user_config(tmp_path, {"api_id": 100, "api_hash": "hash", "timeout": "3"})

    with pytest.raises(CLIError, match="TG_TIMEOUT") as excinfo:
        load_client_config(
            _namespace(), environ=_user_config_environ(tmp_path, TG_TIMEOUT="2"))

    assert str(config_path) in str(excinfo.value)


@pytest.mark.parametrize(
    "key, text, expected",
    [
        ("timeout", "abc", "--timeout must be a number"),
        ("timeout", "inf", "--timeout must be a number"),
        ("retry_delay", "abc", "--retry-delay must be a number"),
        ("request_retries", "1.5", "--request-retries must be an integer"),
        ("connection_retries", "many", "--connection-retries must be an integer"),
        ("flood_sleep_threshold", "30s", "--flood-sleep-threshold must be an integer"),
        ("auto_reconnect", "maybe", "--auto-reconnect must be true or false"),
    ],
)
def test_invalid_client_tuning_raises(monkeypatch, tmp_path, key, text, expected):
    monkeypatch.chdir(tmp_path)

    with pytest.raises(CLIError, match=expected):
        load_client_config(_namespace(), environ=_tuning_environ(key, text))


def test_invalid_client_tuning_names_the_flag_and_its_source(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)

    with pytest.raises(CLIError, match=r"--timeout must be a number \(--timeout, got 'abc'\)"):
        load_client_config(
            _namespace(timeout="abc"), environ={ENV_API_ID: "100", ENV_API_HASH: "hash"})

    with pytest.raises(CLIError, match=r"--timeout must be a number \(TG_TIMEOUT in environment, got 'abc'\)"):
        load_client_config(_namespace(), environ=_tuning_environ("timeout", "abc"))


def test_client_tuning_flag_is_accepted_by_every_client_parser(monkeypatch):
    monkeypatch.setattr(app, "discover_public_commands", lambda: ())

    namespace = app.build_parser().parse_args(
        ["login", "--timeout", "5", "--auto-reconnect", "false", "--app-version", "1.0"])

    assert (namespace.timeout, namespace.auto_reconnect, namespace.app_version) == ("5", "false", "1.0")
