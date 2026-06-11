#!/usr/bin/env python3
"""Interactive terminal UI for Drive Shuttle.

A lightweight, menu-driven front end that ties the upload/backup CLIs, the web
dashboards and the setup doctor together in one place. It renders with `rich`
when available and degrades gracefully to a plain-text menu otherwise, so the
mode stays usable even on a bare Python install.

Launch it with::

    drive-shuttle tui

or directly::

    python drive_shuttle_tui.py
"""

from __future__ import annotations

import importlib
import os
import shlex
from pathlib import Path

from drive_shuttle_config import config_root

try:  # rich is listed in requirements.txt but optional at runtime.
    from rich.console import Console
    from rich.panel import Panel
    from rich.prompt import Prompt
    from rich.table import Table
    from rich.text import Text

    _RICH = True
except Exception:  # pragma: no cover - exercised only without rich installed
    _RICH = False


BANNER = "Drive Shuttle"
SUBTITLE = "Resumable Google Drive upload & backup toolkit"


def _console():
    return Console() if _RICH else None


def _doctor_checks() -> list[tuple[str, bool, str]]:
    # Imported lazily so the CLI module (which imports nothing heavy) stays the
    # single source of truth for what a healthy setup looks like.
    from drive_shuttle_cli import doctor_checks

    return doctor_checks()


# --- menu definition ---------------------------------------------------------

MENU = [
    ("1", "Doctor", "Check Python, config dir and OAuth/token files"),
    ("2", "Upload dashboard", "Start the browser upload dashboard (upload-web)"),
    ("3", "Backup dashboard", "Start the browser backup dashboard (backup-web)"),
    ("4", "Upload (CLI)", "Run the upload CLI with custom arguments"),
    ("5", "Backup (CLI)", "Run the backup/download CLI with custom arguments"),
    ("6", "Config paths", "Show where auth/config files are resolved from"),
    ("q", "Quit", "Leave the interactive interface"),
]


# --- rendering helpers -------------------------------------------------------


def _render_header(console) -> None:
    if _RICH:
        title = Text(BANNER, style="bold cyan")
        title.append("  ")
        title.append(SUBTITLE, style="dim")
        console.print(Panel(title, border_style="cyan", padding=(0, 2)))
    else:
        print("=" * 60)
        print(f" {BANNER} - {SUBTITLE}")
        print("=" * 60)


def _render_menu(console) -> None:
    if _RICH:
        table = Table(show_header=True, header_style="bold", box=None, pad_edge=False)
        table.add_column("Key", style="bold yellow", width=4)
        table.add_column("Action", style="bold")
        table.add_column("Description", style="dim")
        for key, action, desc in MENU:
            table.add_row(key, action, desc)
        console.print(table)
    else:
        for key, action, desc in MENU:
            print(f"  [{key}] {action:20} {desc}")


def _render_doctor(console) -> None:
    checks = _doctor_checks()
    if _RICH:
        table = Table(title="Setup doctor", title_style="bold cyan", box=None)
        table.add_column("Check", style="bold")
        table.add_column("Status")
        table.add_column("Detail", style="dim", overflow="fold")
        for label, ok, detail in checks:
            status = Text("OK", style="bold green") if ok else Text("MISSING", style="bold red")
            table.add_row(label, status, detail)
        console.print(table)
    else:
        print("\nSetup doctor")
        print("-" * 40)
        for label, ok, detail in checks:
            mark = "OK" if ok else "MISSING"
            print(f"{label:18} {mark:8} {detail}")
    _pause(console)


def _render_config(console) -> None:
    root = config_root().resolve()
    lines = [
        ("Config root", str(root)),
        ("OAuth client", str(root / "client.json")),
        ("Upload token", str(root / "token.pickle")),
        ("Download token", str(root / "token_download.pickle")),
    ]
    if _RICH:
        table = Table(title="Config paths", title_style="bold cyan", box=None)
        table.add_column("Name", style="bold")
        table.add_column("Path", style="dim", overflow="fold")
        for name, value in lines:
            table.add_row(name, value)
        console.print(table)
        console.print(
            "[dim]Override the root with the DRIVE_SHUTTLE_CONFIG_DIR environment variable.[/dim]"
        )
    else:
        print("\nConfig paths")
        print("-" * 40)
        for name, value in lines:
            print(f"{name:16} {value}")
        print("Override the root with DRIVE_SHUTTLE_CONFIG_DIR.")
    _pause(console)


def _pause(console) -> None:
    if _RICH:
        Prompt.ask("[dim]Press Enter to return to the menu[/dim]", default="", show_default=False)
    else:
        input("Press Enter to return to the menu... ")


def _prompt(console, message: str, default: str = "") -> str:
    if _RICH:
        return Prompt.ask(message, default=default)
    raw = input(f"{message} [{default}] " if default else f"{message} ").strip()
    return raw or default


def _notify(console, message: str, style: str = "cyan") -> None:
    if _RICH:
        console.print(f"[{style}]{message}[/{style}]")
    else:
        print(message)


# --- actions -----------------------------------------------------------------


def _launch_web(console, module_name: str, label: str) -> None:
    _notify(console, f"Starting the {label} dashboard - press Ctrl+C to stop and return.")
    try:
        module = importlib.import_module(module_name)
        module.main()
    except KeyboardInterrupt:
        _notify(console, f"\n{label} dashboard stopped.", style="yellow")
    except Exception as exc:  # pragma: no cover - depends on runtime environment
        _notify(console, f"{label} dashboard exited: {exc}", style="red")
    _pause(console)


def _run_cli(console, module_name: str, label: str) -> None:
    raw = _prompt(console, f"Arguments for the {label} CLI (blank for --help)", default="--help")
    try:
        argv = shlex.split(raw)
    except ValueError as exc:
        _notify(console, f"Could not parse arguments: {exc}", style="red")
        _pause(console)
        return
    try:
        module = importlib.import_module(module_name)
        module.main(argv)
    except SystemExit:
        # argparse in the underlying CLIs may raise SystemExit on --help/errors.
        pass
    except KeyboardInterrupt:
        _notify(console, f"\n{label} interrupted.", style="yellow")
    except Exception as exc:  # pragma: no cover - depends on runtime environment
        _notify(console, f"{label} failed: {exc}", style="red")
    _pause(console)


def _dispatch(console, choice: str) -> bool:
    """Handle a menu choice. Returns False when the user wants to quit."""
    if choice in ("q", "quit", "exit"):
        return False
    if choice == "1":
        _render_doctor(console)
    elif choice == "2":
        _launch_web(console, "upload_web", "upload")
    elif choice == "3":
        _launch_web(console, "download_web", "backup")
    elif choice == "4":
        _run_cli(console, "upload_to_drive", "upload")
    elif choice == "5":
        _run_cli(console, "download_from_drive", "backup")
    elif choice == "6":
        _render_config(console)
    else:
        _notify(console, f"Unknown option: {choice!r}", style="red")
    return True


# --- entrypoint --------------------------------------------------------------


def run() -> int:
    """Run the interactive loop until the user quits."""
    console = _console()
    valid = {key for key, _, _ in MENU}
    try:
        while True:
            if _RICH:
                console.clear()
            else:
                # Best-effort clear without depending on a specific terminal.
                os.system("cls" if os.name == "nt" else "clear")
            _render_header(console)
            _render_menu(console)
            choice = _prompt(console, "Select an option", default="1").strip().lower()
            if choice not in valid:
                _notify(console, f"Please pick one of: {', '.join(sorted(valid))}", style="red")
                _pause(console)
                continue
            if not _dispatch(console, choice):
                break
    except (KeyboardInterrupt, EOFError):
        pass
    _notify(console, "Goodbye.", style="dim")
    return 0


def main(argv: list[str] | None = None) -> int:
    return run()


if __name__ == "__main__":
    raise SystemExit(main())
