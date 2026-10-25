"""Temporary bridge for TL schema drift (issue #1).

``schema status`` detects drift between the installed telethon layer and a
published schema; ``schema patch`` generates deserialization-only classes for
constructors missing from the installed telethon into a local override module
(``.telethon-cli/tl_patch.py``) and applies it to the runtime. Deliberately
temporary: reduced or removed once upstream telethon ships the missing layer.
"""
import importlib.util
import os
import re
import sys
from pathlib import Path

from . import tlgen
from .config import DEFAULT_SESSION_DIR_NAME
from .errors import CLIError
from .runtime import _authorized_client, _prompt, _run
from .settings import ensure_developer_mode_enabled, find_project_root

try:
    from telethon.errors import TypeNotFoundError
except ImportError:
    TypeNotFoundError = None

OVERRIDE_FILE_NAME = "tl_patch.py"
PATCH_CONFIRMATION = "apply schema patch"
PROBE_LIMIT = 5
# ponytail: message regex is a fallback; TypeNotFoundError.invalid_constructor_id
# is the primary source. Drop the regex once no supported telethon lacks the attr.
_CTOR_ID_RE = re.compile(r"ID ([0-9a-f]{8})")


def get_override_dir(start_path=None):
    return find_project_root(start_path) / DEFAULT_SESSION_DIR_NAME


def get_override_path(start_path=None):
    return get_override_dir(start_path) / OVERRIDE_FILE_NAME


def read_installed_layer():
    try:
        from telethon.tl import alltlobjects
    except ImportError:
        return None
    return getattr(alltlobjects, "LAYER", None)


def load_schema_text(namespace, start_path=None):
    """Returns (text, source_name) from --schema-file.

    There is no auto-fetch: no public source publishes a fresh api.tl (the
    PyPI sdist stopped shipping telethon_generator data, the upstream v1
    branch and docs pages lag the releases). Obtain the schema text from the
    telethon source tree of the release to match.
    """
    schema_file = getattr(namespace, "schema_file", None)
    if not schema_file:
        raise CLIError(
            "No schema to compare against. Pass --schema-file with a .tl "
            "schema text (e.g. telethon_generator/data/api.tl from the "
            "telethon source tree of the release to match)."
        )
    source = Path(schema_file)
    if not source.is_absolute():
        source = find_project_root(start_path) / source
    try:
        return source.read_text(encoding="utf-8"), "file:{}".format(source)
    except OSError as exc:
        raise CLIError("Unable to read schema file '{}': {}".format(source, exc)) from exc


def extract_ctor_id(exc):
    invalid_id = getattr(exc, "invalid_constructor_id", None)
    if isinstance(invalid_id, int):
        return invalid_id
    match = _CTOR_ID_RE.search(str(exc))
    return int(match.group(1), 16) if match else None


async def _probe_async(namespace, entity):
    if TypeNotFoundError is None:
        raise CLIError("telethon is not installed; the probe requires it")
    client = await _authorized_client(namespace, allow_interactive_login=False)
    unknown_ids = set()
    unparsed_errors = []
    try:
        # ponytail: a single pass reports the first unknown constructor; walking
        # past a failing message would need an offset cursor — only if asked.
        async for _message in client.iter_messages(entity, limit=PROBE_LIMIT):
            pass
    except TypeNotFoundError as exc:
        ctor_id = extract_ctor_id(exc)
        if ctor_id is None:
            unparsed_errors.append(str(exc))
        else:
            unknown_ids.add(ctor_id)
    finally:
        await client.disconnect()
    return {
        "unknown_constructor_ids": ["{:08x}".format(ctor_id) for ctor_id in sorted(unknown_ids)],
        "errors": unparsed_errors,
    }


def _probe_entity(namespace, entity):
    try:
        return _run(_probe_async(namespace, entity))
    except CLIError:
        raise
    except Exception as exc:
        raise CLIError("Probe for '{}' failed: {}".format(entity, exc)) from exc


def _installed_constructor_ids():
    try:
        from telethon.tl import alltlobjects
        from telethon.tl.core import core_objects
    except ImportError:
        return None
    return set(alltlobjects.tlobjects) | set(core_objects)


def load_override(path, installed_layer):
    """Returns (status, module, detail); never raises.

    Status: missing | applied | stale | error. 'stale' means the override was
    generated for a different installed telethon layer (telethon was upgraded);
    in that case module is None.
    """
    if not path.exists():
        return "missing", None, None
    try:
        spec = importlib.util.spec_from_file_location("telethon_cli_tl_patch", str(path))
        if spec is None or spec.loader is None:
            return "error", None, "importlib produced no module spec for '{}'".format(path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    except Exception as exc:
        return "error", None, str(exc)
    module_layer = getattr(module, "PATCH_INSTALLED_LAYER", None)
    if module_layer != installed_layer:
        return "stale", None, (
            "override targets installed layer {}, current is {}".format(module_layer, installed_layer)
        )
    return "applied", module, None


def auto_apply_override(start_path=None):
    """Applies .telethon-cli/tl_patch.py before command dispatch. Never raises."""
    try:
        path = get_override_path(start_path)
        if not path.exists():
            return
        status, module, detail = load_override(path, read_installed_layer())
        if status == "applied":
            module.apply()
            return
        print(
            "Warning: ignoring TL schema override '{}' ({}). "
            "Re-run `telethon-cli schema patch` or delete the file.".format(path, detail or status),
            file=sys.stderr,
        )
    except Exception as exc:
        # ponytail: the temporary bridge must never break an unrelated command,
        # but a silently unapplied patch must still be visible — stay loud.
        print(
            "Warning: TL schema override check failed ({}). "
            "Re-run `telethon-cli schema patch` or delete the file.".format(exc),
            file=sys.stderr,
        )


def _load_published_schema(namespace, start_path=None):
    """Returns (layer, constructors, parse_skipped, source_name)."""
    text, source_name = load_schema_text(namespace, start_path)
    layer, constructors, parse_skipped = tlgen.parse_schema(text)
    if layer is None:
        raise CLIError(
            "Schema from '{}' declares no '// LAYER <n>' line".format(source_name)
        )
    return layer, constructors, parse_skipped, source_name


def _schema_status_payload(namespace, start_path=None):
    installed_layer = read_installed_layer()
    if installed_layer is None:
        raise CLIError(
            "Cannot determine the installed telethon layer (is telethon installed?)"
        )
    try:
        layer, _constructors, _parse_skipped, source = _load_published_schema(namespace, start_path)
    except CLIError as exc:
        raise CLIError(
            "{} (installed telethon layer is {})".format(exc, installed_layer)
        ) from exc
    return {
        "installed_layer": installed_layer,
        "published_layer": layer,
        "published_source": source,
        "drift": layer != installed_layer,
        "override_path": str(get_override_path(start_path)),
    }


def _confirm_patch(namespace):
    if getattr(namespace, "yes", False):
        return
    if not sys.stdin.isatty():
        raise CLIError(
            "Applying a schema patch requires explicit confirmation with --yes."
        )
    answer = _prompt("Type '{}' to continue: ".format(PATCH_CONFIRMATION))
    if answer != PATCH_CONFIRMATION:
        raise CLIError("Schema patch was not applied")


def _print_patch_plan(target_path, installed_layer, source_layer, source_name, emitted, skipped, unpatchable):
    print("schema patch plan:")
    print("  target: {}".format(target_path))
    print(
        "  installed layer {installed} vs source layer {source} ({name})".format(
            installed=installed_layer, source=source_layer, name=source_name)
    )
    print("  constructors to generate ({}):".format(len(emitted)))
    for name, ctor_id in emitted:
        print("    {}#{:08x}".format(name, ctor_id))
    for name, reason in skipped:
        print("  skipped: {} ({})".format(name, reason))
    if unpatchable:
        print("  unpatchable (live-unknown, absent from schema): {}".format(
            ", ".join(unpatchable)))


def _handle_schema_status(namespace):
    payload = _schema_status_payload(namespace)
    if getattr(namespace, "probe", None):
        probe = _probe_entity(namespace, namespace.probe)
        payload["probe"] = probe
        if probe["unknown_constructor_ids"] or probe["errors"]:
            raise CLIError(
                "Schema probe for '{entity}' hit unknown constructors: {ids} ({errors})".format(
                    entity=namespace.probe,
                    ids=", ".join(probe["unknown_constructor_ids"]) or "none",
                    errors="; ".join(probe["errors"]) or "no raw errors",
                )
            )
    return payload


def _handle_schema_patch(namespace):
    ensure_developer_mode_enabled("schema patch")
    # main() skips auto_apply_override for `schema` commands, so the lookup
    # tables here are pristine — the diff needs no patch-of-its-own-patch.
    installed_layer = read_installed_layer()
    installed_ids = _installed_constructor_ids()
    if installed_layer is None or installed_ids is None:
        raise CLIError("telethon is not installed; there is nothing to patch")

    source_layer, constructors, parse_skipped, source_name = _load_published_schema(namespace)
    missing = [ctor for ctor in constructors if ctor.constructor_id not in installed_ids]

    unpatchable = []
    if getattr(namespace, "probe", None):
        probe = _probe_entity(namespace, namespace.probe)
        schema_ids = {ctor.constructor_id for ctor in constructors}
        unpatchable = [
            ctor_id for ctor_id in probe["unknown_constructor_ids"]
            if int(ctor_id, 16) not in schema_ids
        ]

    if not missing:
        return {
            "patched": 0,
            "installed_layer": installed_layer,
            "source_layer": source_layer,
            "message": "Installed telethon covers all {} constructors of schema '{}'".format(
                len(constructors), source_name),
            "unpatchable": unpatchable,
        }

    source_code, emitted, skipped = tlgen.emit_module(
        missing, source_layer, installed_layer, source_name)
    if not emitted:
        raise CLIError(
            "None of the {} missing constructors can be generated: {}".format(
                len(missing), "; ".join("{} ({})".format(name, reason) for name, reason in skipped))
        )

    target_path = get_override_path()
    _print_patch_plan(target_path, installed_layer, source_layer, source_name,
                      emitted, skipped, unpatchable)
    for line_snippet, reason in parse_skipped:
        print("  unparsable schema line skipped: {} ({})".format(line_snippet, reason))

    if getattr(namespace, "dry_run", False):
        return {
            "dry_run": True,
            "generated": ["{}#{:08x}".format(name, ctor_id) for name, ctor_id in emitted],
            "skipped": ["{} ({})".format(name, reason) for name, reason in skipped],
            "unpatchable": unpatchable,
            "target_path": str(target_path),
        }

    _confirm_patch(namespace)

    try:
        target_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = target_path.with_name(target_path.name + ".tmp")
        tmp_path.write_text(source_code, encoding="utf-8")
        os.replace(str(tmp_path), str(target_path))
    except OSError as exc:
        raise CLIError("Unable to write override '{}': {}".format(target_path, exc)) from exc

    status, module, detail = load_override(target_path, installed_layer)
    if status != "applied":
        raise CLIError("Written override failed to load ({}): {}".format(status, detail))
    module.apply()
    return {
        "patched": len(emitted),
        "skipped": ["{} ({})".format(name, reason) for name, reason in skipped],
        "unpatchable": unpatchable,
        "installed_layer": installed_layer,
        "source_layer": source_layer,
        "override_path": str(target_path),
        "message": (
            "Patch applied now and auto-applied for every future command in this "
            "project. Delete the file to undo; re-run `schema patch` after "
            "upgrading telethon."
        ),
    }
