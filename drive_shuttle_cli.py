#!/usr/bin/env python3
"""Unified CLI for Drive Shuttle."""

from __future__ import annotations

import argparse
import importlib
import os
import platform
import sys
from pathlib import Path
from drive_shuttle_config import config_path, config_root, resolve_client_file


def _strip_remainder(args: list[str]) -> list[str]:
    if args and args[0] == "--":
        return args[1:]
    return args


def doctor_checks() -> list[tuple[str, bool, str]]:
    """Collect environment/auth checks as (label, ok, detail) tuples.

    Shared by the ``doctor`` command and the interactive TUI so both surface
    an identical view of the local setup.
    """
    checks: list[tuple[str, bool, str]] = []
    checks.append(("Python", True, sys.version.split()[0]))
    checks.append(("Platform", True, platform.platform()))
    checks.append(("Config dir", True, str(config_root().resolve())))

    client_json = Path(resolve_client_file("client.json"))
    checks.append(("OAuth client file", client_json.exists(), str(client_json.resolve())))

    upload_token = Path(config_path("token.pickle"))
    checks.append(("Upload token", upload_token.exists(), str(upload_token.resolve())))

    download_token = Path(config_path("token_download.pickle"))
    checks.append(("Download token", download_token.exists(), str(download_token.resolve())))

    return checks


def _print_doctor() -> int:
    checks = doctor_checks()

    print("Drive Shuttle doctor")
    print("=" * 40)
    for label, ok, detail in checks:
        mark = "OK" if ok else "MISSING"
        print(f"{label:18} {mark:8} {detail}")

    status = {label: ok for label, ok, _ in checks}
    detail = {label: value for label, _, value in checks}

    print("\nSuggested next steps:")
    if not status.get("OAuth client file"):
        print(f"- Put your Google OAuth desktop credentials in {detail.get('OAuth client file')}")
    if not status.get("Upload token"):
        print("- Run `drive-shuttle upload ...` once to complete upload OAuth")
    if not status.get("Download token"):
        print("- Run `drive-shuttle backup ...` once to complete backup OAuth")
    if status.get("OAuth client file") and status.get("Upload token") and status.get("Download token"):
        print("- Your local auth files are in place")
        print("- Start with `drive-shuttle upload-web` or `drive-shuttle backup-web`")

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
    doctor.set_defaults(func=lambda args: _print_doctor())

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
