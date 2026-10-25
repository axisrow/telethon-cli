"""Gated live verification for `schema status` / `schema patch` (issue #1).

Manual, network- and session-dependent — never run by pytest. Requires a
logged-in session (`telethon-cli login`) and a real channel known to trip the
schema drift (see issue #1).

Usage:
    python scripts/smoke/schema_drift_live.py --entity @somechannel
    python scripts/smoke/schema_drift_live.py --entity @somechannel --schema-file path/to/api.tl
"""
import argparse
import json
from pathlib import Path
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "src"))

from telethon_cli.live_smoke import _cli_env  # noqa: E402
from telethon_cli.schema import get_override_path  # noqa: E402
from telethon_cli.settings import load_project_settings, save_project_settings  # noqa: E402


def run_cli(args, failures, expect_rc=None):
    process = subprocess.run(
        [sys.executable, "-m", "telethon_cli", *args],
        cwd=REPO_ROOT,
        env=_cli_env(REPO_ROOT),
        text=True,
        capture_output=True,
    )
    print("[rc={}] {}".format(process.returncode, " ".join(args)))
    if process.stdout.strip():
        print(process.stdout.strip()[:2000])
    if process.stderr.strip():
        print("stderr: " + process.stderr.strip()[:500])
    if expect_rc is not None and process.returncode != expect_rc:
        failures.append("{}: rc {} (expected {})".format(
            " ".join(args), process.returncode, expect_rc))
    return process


def main(argv=None):
    parser = argparse.ArgumentParser(prog="schema-drift-live")
    parser.add_argument("--entity", required=True, help="Channel known to trip the schema drift")
    parser.add_argument(
        "--schema-file",
        dest="schema_file",
        required=True,
        help=".tl schema text (e.g. api.tl from the telethon source tree to match)",
    )
    args = parser.parse_args(argv)

    schema_args = ["--schema-file", args.schema_file]
    override_path = get_override_path(REPO_ROOT)
    failures = []
    saved_settings = load_project_settings(REPO_ROOT)
    try:
        # 1. pre-patch verdict (rc 0 = no drift hits, rc 2 = unknown ids listed)
        process = run_cli(["schema", "status", "--probe", args.entity, *schema_args], failures)
        pre_patch_snapshot = (process.stdout + "\n" + process.stderr).strip()
        if process.returncode not in (0, 2):
            failures.append("step 1: status --probe exited {}".format(process.returncode))

        # 2. developer mode on (restored in `finally` below)
        run_cli(
            ["settings", "developer-mode", "--enable", "--accept-dangerous-features"],
            failures, expect_rc=0,
        )

        # 3. patch without --yes must refuse to write
        run_cli(["schema", "patch", *schema_args, "--probe", args.entity], failures, expect_rc=2)
        if override_path.exists():
            failures.append("step 3: override written without --yes")

        # 4. patch with --yes; artifact lands
        run_cli(["schema", "patch", *schema_args, "--probe", args.entity, "--yes"],
                failures, expect_rc=0)
        if not override_path.exists():
            failures.append("step 4: override file missing after patch --yes")

        # 5. AC2: iterating the affected channel no longer raises TypeNotFoundError
        process = run_cli(
            ["messages", "iter-messages", "--entity", args.entity, "--limit", "5", "--output", "json"],
            failures, expect_rc=0,
        )
        if "TypeNotFoundError" in process.stderr:
            failures.append("step 5: TypeNotFoundError in stderr after patch")

        # 6. fresh subprocess: disk auto-apply + serialize_result on patched classes
        process = run_cli(
            ["messages", "get-messages", "--entity", args.entity, "--limit", "1", "--output", "json"],
            failures, expect_rc=0,
        )
        try:
            json.loads(process.stdout)
        except json.JSONDecodeError:
            failures.append("step 6: get-messages did not return valid JSON")

        # 7. deletability: remove the override, behavior reverts
        override_path.unlink()
        process = run_cli(
            ["messages", "iter-messages", "--entity", args.entity, "--limit", "5", "--output", "json"],
            failures,
        )
        print("step 7: without override rc={} (expected to revert to pre-patch behavior)".format(
            process.returncode))
    finally:
        save_project_settings(saved_settings, REPO_ROOT)

    if failures:
        print("\nFAILURES:")
        for failure in failures:
            print("  " + failure)
        return 1
    print("\nAll steps behaved as expected. Pre-patch snapshot:")
    print(pre_patch_snapshot or "(empty)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
