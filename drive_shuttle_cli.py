#!/usr/bin/env python3
"""Unified CLI for Drive Shuttle."""

from __future__ import annotations

import argparse
import importlib
import json
import os
import platform
import sys
from pathlib import Path
from drive_shuttle_config import __version__, config_path, config_root, resolve_client_file


def _strip_remainder(args: list[str]) -> list[str]:
    if args and args[0] == "--":
        return args[1:]
    return args


def _collect_doctor_checks() -> list[dict]:
    """Gather the doctor diagnostics as structured records.

    Each record carries a stable ``key`` (for machine consumers), a human
    ``label``, an ``ok`` flag, whether the check is ``required`` for the auth
    flows to work, and a free-form ``detail`` string. Keeping this separate
    from rendering lets the same data drive both the text and JSON views.
    """
    client_json = Path(resolve_client_file("client.json"))
    upload_token = Path(config_path("token.pickle"))
    download_token = Path(config_path("token_download.pickle"))

    return [
        {"key": "python", "label": "Python", "ok": True, "required": False,
         "detail": sys.version.split()[0]},
        {"key": "platform", "label": "Platform", "ok": True, "required": False,
         "detail": platform.platform()},
        {"key": "config_dir", "label": "Config dir", "ok": True, "required": False,
         "detail": str(config_root().resolve())},
        {"key": "oauth_client", "label": "OAuth client file", "ok": client_json.exists(),
         "required": True, "detail": str(client_json.resolve())},
        {"key": "upload_token", "label": "Upload token", "ok": upload_token.exists(),
         "required": False, "detail": str(upload_token.resolve())},
        {"key": "download_token", "label": "Download token", "ok": download_token.exists(),
         "required": False, "detail": str(download_token.resolve())},
    ]


def doctor_checks() -> list[tuple[str, bool, str]]:
    """Return the doctor diagnostics as ``(label, ok, detail)`` tuples.

    A thin compatibility view over :func:`_collect_doctor_checks` so the
    interactive TUI and other simple consumers can render an identical
    snapshot of the local setup without depending on the richer dict schema.
    """
    return [
        (check["label"], check["ok"], check["detail"])
        for check in _collect_doctor_checks()
    ]


def _doctor_next_steps(checks: list[dict]) -> list[str]:
    """Derive actionable hints from the collected checks."""
    by_key = {check["key"]: check for check in checks}
    steps: list[str] = []
    if not by_key["oauth_client"]["ok"]:
        steps.append(
            f"Put your Google OAuth desktop credentials in {by_key['oauth_client']['detail']}"
        )
    if not by_key["upload_token"]["ok"]:
        steps.append("Run `drive-shuttle upload ...` once to complete upload OAuth")
    if not by_key["download_token"]["ok"]:
        steps.append("Run `drive-shuttle backup ...` once to complete backup OAuth")
    if not steps:
        steps.append("Your local auth files are in place")
        steps.append("Start with `drive-shuttle upload-web` or `drive-shuttle backup-web`")
    return steps


def _print_doctor(as_json: bool = False, strict: bool = False) -> int:
    """Report local setup and auth status.

    With ``as_json`` the diagnostics are emitted as a single JSON object so
    monitoring scripts can parse them. With ``strict`` the command exits
    non-zero when any *required* check is missing, which makes it usable as a
    readiness gate in shell pipelines and CI.
    """
    checks = _collect_doctor_checks()
    steps = _doctor_next_steps(checks)
    healthy = all(check["ok"] for check in checks if check["required"])

    if as_json:
        payload = {
            "version": __version__,
            "healthy": healthy,
            "checks": checks,
            "next_steps": steps,
        }
        print(json.dumps(payload, indent=2))
    else:
        print("Drive Shuttle doctor")
        print("=" * 40)
        for check in checks:
            mark = "OK" if check["ok"] else "MISSING"
            print(f"{check['label']:18} {mark:8} {check['detail']}")

        print("\nSuggested next steps:")
        for step in steps:
            print(f"- {step}")

    if strict and not healthy:
        return 1
    return 0


def _run_upload(args: argparse.Namespace) -> int:
    module = importlib.import_module("upload_to_drive")
    module.main(_strip_remainder(args.remainder))
    return 0


def _run_backup(args: argparse.Namespace) -> int:
    module = importlib.import_module("download_from_drive")
    module.main(_strip_remainder(args.remainder))
    return 0


def _run_upload_web(args: argparse.Namespace) -> int:
    if args.port is not None:
        os.environ["UPLOAD_WEB_PORT"] = str(args.port)
    if args.source_path:
        os.environ["UPLOAD_SOURCE_PATH"] = args.source_path
    if args.recovery_folder_name:
        os.environ["UPLOAD_RECOVERY_FOLDER_NAME"] = args.recovery_folder_name
    if args.root_folder_name is not None:
        os.environ["UPLOAD_ROOT_FOLDER_NAME"] = args.root_folder_name

    module = importlib.import_module("upload_web")
    module.main()
    return 0


def _run_tui(args: argparse.Namespace) -> int:
    module = importlib.import_module("drive_shuttle_tui")
    return int(module.main() or 0)


def _run_backup_web(args: argparse.Namespace) -> int:
    if args.port is not None:
        os.environ["DOWNLOAD_WEB_PORT"] = str(args.port)
    if args.destination:
        os.environ["DOWNLOAD_DEFAULT_DESTINATION"] = args.destination

    module = importlib.import_module("download_web")
    module.main()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="drive-shuttle",
        description="Resumable Google Drive upload and backup toolkit.",
    )
    # Top-level --version so `drive-shuttle --version` works without a
    # subcommand, mirroring the standalone `version` subcommand below.
    parser.add_argument(
        "--version",
        action="version",
        version=f"drive-shuttle {__version__}",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    upload = subparsers.add_parser("upload", help="Run the upload CLI")
    upload.add_argument("remainder", nargs=argparse.REMAINDER, help="Arguments passed to upload_to_drive.py")
    upload.set_defaults(func=_run_upload)

    backup = subparsers.add_parser("backup", aliases=["download"], help="Run the backup/download CLI")
    backup.add_argument("remainder", nargs=argparse.REMAINDER, help="Arguments passed to download_from_drive.py")
    backup.set_defaults(func=_run_backup)

    upload_web = subparsers.add_parser("upload-web", help="Start the upload web dashboard")
    upload_web.add_argument("--port", type=int, help="Port for the upload dashboard")
    upload_web.add_argument("--source-path", help="Default source path shown in the upload dashboard")
    upload_web.add_argument("--root-folder-name", help="Managed root folder name for uploads")
    upload_web.add_argument("--recovery-folder-name", help="Default recovery folder name for reruns")
    upload_web.set_defaults(func=_run_upload_web)

    backup_web = subparsers.add_parser("backup-web", aliases=["download-web"], help="Start the backup web dashboard")
    backup_web.add_argument("--port", type=int, help="Port for the backup dashboard")
    backup_web.add_argument("--destination", help="Default backup destination shown in the dashboard")
    backup_web.set_defaults(func=_run_backup_web)

    tui = subparsers.add_parser("tui", help="Launch the interactive terminal interface")
    tui.set_defaults(func=_run_tui)

    doctor = subparsers.add_parser("doctor", help="Check local setup and auth files")
    doctor.add_argument("--json", action="store_true", help="Emit diagnostics as JSON")
    doctor.add_argument(
        "--strict",
        action="store_true",
        help="Exit non-zero when a required check (OAuth client file) is missing",
    )
    doctor.set_defaults(func=lambda args: _print_doctor(as_json=args.json, strict=args.strict))

    version = subparsers.add_parser("version", help="Print the drive-shuttle version")
    version.set_defaults(func=lambda args: (print(f"drive-shuttle {__version__}") or 0))

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
