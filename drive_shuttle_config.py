#!/usr/bin/env python3
"""Helpers for locating Drive Shuttle auth/config files."""

from __future__ import annotations

import os
from pathlib import Path


# Single source of truth for the toolkit version. Surfaced by the CLI via
# `drive-shuttle --version` and the `version` subcommand so scripts and
# support requests can pin the exact release in use.
__version__ = "0.1.0"

CONFIG_DIR_ENV = "DRIVE_SHUTTLE_CONFIG_DIR"


def config_root() -> Path:
    """Return the config root used for auth files when configured."""
    raw = os.environ.get(CONFIG_DIR_ENV)
    if not raw:
        return Path.cwd()

    root = Path(raw).expanduser()
    root.mkdir(parents=True, exist_ok=True)
    return root


def config_path(filename: str) -> str:
    """Return the configured path for a Drive Shuttle auth file."""
    return str(config_root() / filename)


def resolve_client_file(filename: str = "client.json") -> str:
    """Prefer a local client file, otherwise fall back to the config root."""
    local_path = Path.cwd() / filename
    if local_path.exists():
        return str(local_path)
    return config_path(filename)
