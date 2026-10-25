import argparse

import pytest
from telethon.tl import alltlobjects

from telethon_cli import schema
from telethon_cli.errors import CLIError
from telethon_cli.settings import ProjectSettings, save_project_settings

from test_tlgen import SCHEMA

SCHEMA_FILE = SCHEMA.lstrip("\n")


def _namespace(**kwargs):
    defaults = {
        "schema_file": None,
        "probe": None,
        "yes": False,
        "dry_run": False,
        "output": "text",
    }
    defaults.update(kwargs)
    return argparse.Namespace(**defaults)


@pytest.fixture
def schema_file(project_root):
    path = project_root / "published.tl"
    path.write_text(SCHEMA_FILE, encoding="utf-8")
    return path


def _enable_developer_mode():
    save_project_settings(ProjectSettings(developer_mode=True))


def _use_installed_layer(monkeypatch, layer=227):
    monkeypatch.setattr(schema, "read_installed_layer", lambda: layer)


def _use_installed_ids(monkeypatch, ids=frozenset()):
    monkeypatch.setattr(schema, "_installed_constructor_ids", lambda: set(ids))


# --- status ----------------------------------------------------------------


def test_status_reports_drift_from_fixture_file(schema_file, monkeypatch):
    _use_installed_layer(monkeypatch, 227)
    payload = schema._handle_schema_status(_namespace(schema_file=str(schema_file)))
    assert payload["installed_layer"] == 227
    assert payload["published_layer"] == 229
    assert payload["drift"] is True
    assert payload["published_source"].startswith("file:")


def test_status_no_drift_when_layers_match(schema_file, monkeypatch):
    _use_installed_layer(monkeypatch, 229)
    payload = schema._handle_schema_status(_namespace(schema_file=str(schema_file)))
    assert payload["drift"] is False


def test_status_raises_when_published_undeterminable(project_root, monkeypatch):
    _use_installed_layer(monkeypatch, 227)
    with pytest.raises(CLIError, match="227"):
        schema._handle_schema_status(_namespace())


def test_status_raises_when_installed_undeterminable(schema_file, monkeypatch):
    _use_installed_layer(monkeypatch, None)
    with pytest.raises(CLIError, match="installed"):
        schema._handle_schema_status(_namespace(schema_file=str(schema_file)))


# --- patch -----------------------------------------------------------------


def test_patch_requires_developer_mode(schema_file, monkeypatch):
    _use_installed_layer(monkeypatch)
    _use_installed_ids(monkeypatch)
    with pytest.raises(CLIError, match="schema patch is disabled"):
        schema._handle_schema_patch(_namespace(schema_file=str(schema_file), yes=True))


def test_patch_noop_when_telethon_covers_schema(schema_file, monkeypatch):
    _enable_developer_mode()
    _use_installed_layer(monkeypatch)
    _use_installed_ids(monkeypatch, {0x1234ABC1, 0x05E2C3D9})
    payload = schema._handle_schema_patch(_namespace(schema_file=str(schema_file), yes=True))
    assert payload["patched"] == 0
    assert not schema.get_override_path().exists()


def test_patch_dry_run_prints_and_writes_nothing(schema_file, monkeypatch, capsys):
    _enable_developer_mode()
    _use_installed_layer(monkeypatch)
    _use_installed_ids(monkeypatch)
    payload = schema._handle_schema_patch(
        _namespace(schema_file=str(schema_file), dry_run=True, yes=True))
    captured = capsys.readouterr()
    assert "polyfill.rich#05e2c3d9" in captured.out
    assert "target:" in captured.out
    assert payload["dry_run"] is True
    assert len(payload["generated"]) == 2
    assert not schema.get_override_path().exists()


def test_patch_requires_explicit_confirmation_in_non_tty(schema_file, monkeypatch):
    _enable_developer_mode()
    _use_installed_layer(monkeypatch)
    _use_installed_ids(monkeypatch)
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    with pytest.raises(CLIError, match="--yes"):
        schema._handle_schema_patch(_namespace(schema_file=str(schema_file)))


def test_patch_writes_override_and_loads_it(schema_file, monkeypatch):
    _enable_developer_mode()
    _use_installed_layer(monkeypatch)
    _use_installed_ids(monkeypatch)
    # isolate the real lookup table; apply() must mutate the copy in place
    monkeypatch.setattr(alltlobjects, "tlobjects", dict(alltlobjects.tlobjects))
    payload = schema._handle_schema_patch(_namespace(schema_file=str(schema_file), yes=True))
    assert payload["patched"] == 2

    override_path = schema.get_override_path()
    assert override_path.exists()
    status, module, detail = schema.load_override(override_path, 227)
    assert status == "applied"
    assert detail is None

    original = alltlobjects.tlobjects
    module.apply()
    assert alltlobjects.tlobjects is original
    assert 0x1234ABC1 in alltlobjects.tlobjects


def test_patch_diff_sees_through_previously_applied_patch(schema_file, monkeypatch):
    # regression for the pristine-table diff: after apply() mutates the
    # installed table in-process, a second patch must still be a no-op
    # against the same schema (its constructors are now "installed").
    _enable_developer_mode()
    _use_installed_layer(monkeypatch)
    monkeypatch.setattr(alltlobjects, "tlobjects", dict(alltlobjects.tlobjects))
    schema._handle_schema_patch(_namespace(schema_file=str(schema_file), yes=True))
    monkeypatch.setattr(schema, "_installed_constructor_ids", lambda: set(alltlobjects.tlobjects))
    payload = schema._handle_schema_patch(_namespace(schema_file=str(schema_file), yes=True))
    assert payload["patched"] == 0


# --- load_override / auto_apply --------------------------------------------


def test_load_override_missing_and_stale(project_root):
    assert schema.load_override(schema.get_override_path(), 227)[0] == "missing"

    stale = schema.get_override_path()
    stale.parent.mkdir(parents=True, exist_ok=True)
    stale.write_text("PATCH_INSTALLED_LAYER = 999\n", encoding="utf-8")
    status, module, detail = schema.load_override(stale, 227)
    assert status == "stale"
    assert module is None
    assert "999" in detail


def test_auto_apply_silent_without_file(project_root, capsys):
    schema.auto_apply_override()
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""


def test_auto_apply_warns_on_corrupt_file(project_root, capsys):
    override = schema.get_override_path()
    override.parent.mkdir(parents=True, exist_ok=True)
    override.write_text("this is not python (", encoding="utf-8")
    schema.auto_apply_override()
    captured = capsys.readouterr()
    assert "schema patch" in captured.err
    assert captured.out == ""


def test_auto_apply_warns_on_stale_file(project_root, capsys):
    override = schema.get_override_path()
    override.parent.mkdir(parents=True, exist_ok=True)
    override.write_text("PATCH_INSTALLED_LAYER = 999\n", encoding="utf-8")
    schema.auto_apply_override()
    captured = capsys.readouterr()
    assert "schema patch" in captured.err


# --- probe -----------------------------------------------------------------


def test_probe_offline_degrades_with_login_hint(project_root, monkeypatch):
    def _raise(namespace, *, allow_interactive_login=True):
        raise CLIError("No saved Telegram session. Run `telethon-cli login` first.")

    monkeypatch.setattr(schema, "_authorized_client", _raise)
    with pytest.raises(CLIError, match="login"):
        schema._probe_entity(_namespace(), "@somechannel")


def test_extract_ctor_id_prefers_attribute_and_falls_back_to_regex():
    try:
        from telethon.errors import TypeNotFoundError
    except ImportError:
        pytest.skip("telethon is not installed")
    exc = TypeNotFoundError(0xDEADBEEF, b"rest")
    assert schema.extract_ctor_id(exc) == 0xDEADBEEF
    assert schema.extract_ctor_id(ValueError("ID 1234abcd stuff")) == 0x1234ABCD
    assert schema.extract_ctor_id(ValueError("no id here")) is None
