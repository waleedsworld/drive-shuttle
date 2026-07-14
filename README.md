<div align="center">

# Drive Shuttle

### Move gigabytes between your machine and Google Drive without playing roulette with long-running transfers.

[![CI](https://github.com/waleedsworld/drive-shuttle/actions/workflows/ci.yml/badge.svg)](https://github.com/waleedsworld/drive-shuttle/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-3776ab.svg?logo=python&logoColor=white)](https://www.python.org/)
[![Platform: macOS | Linux](https://img.shields.io/badge/platform-macOS%20%7C%20Linux-lightgrey.svg)](#the-easiest-way-to-use-it)
[![Web UI: Flask](https://img.shields.io/badge/web%20UI-Flask-000000.svg?logo=flask&logoColor=white)](#web-ui)

![Download dashboard demo](docs/assets/download-ui-demo.gif)

</div>

---

Drive Shuttle exists for a very specific kind of problem: you have a lot of data, the connection is slow or unreliable, the laptop sleeps, the external drive might get unplugged mid-transfer — and *"just start the transfer again"* is not an acceptable answer.

The goal is not flashy cloud sync. The goal is **boring, dependable progress** that survives restarts, dropped mounts, and drift on the Drive side.

```bash
curl -fsSL https://raw.githubusercontent.com/waleedsworld/drive-shuttle/main/scripts/install.sh | bash
drive-shuttle doctor
drive-shuttle backup-web
```

## Table of Contents

- [Why Drive Shuttle](#why-drive-shuttle)
- [Features](#features)
- [The Easiest Way To Use It](#the-easiest-way-to-use-it)
- [A Quick Look](#a-quick-look)
- [Command Reference](#command-reference)
- [Usage](#usage)
- [Web UI](#web-ui)
- [Architecture](#architecture)
- [Safety Model](#safety-model)
- [Runtime Files](#runtime-files)
- [Testing](#testing)
- [Troubleshooting](#troubleshooting)
- [License](#license)

## Why Drive Shuttle

Google Drive works well for everyday files. It gets much less comfortable when you are trying to move tens or hundreds of gigabytes over a connection that drops, a laptop that sleeps, or an external drive that may vanish mid-transfer.

This project is built around those failure cases rather than the happy path:

- **Resumable both ways** — checkpoints let uploads and downloads pick up exactly where they stopped.
- **Verified, not just copied** — binary downloads are checksum-checked against Drive before being accepted.
- **Manifest-first backups** — the downloader plans the whole job before touching the disk, so progress is predictable.
- **Pause, don't corrupt** — if the destination drive disappears, the job pauses instead of blindly writing somewhere wrong.
- **Drift-aware** — the final report tells you if Drive changed underneath you during the run.
- **One launcher** — a single `drive-shuttle` command instead of four separate entrypoints to remember.

## Features

### Upload — local disk → Google Drive

- Upload a whole folder tree, preserving hierarchy
- Resume after interruption using checkpoint files
- Chunked, resumable uploads for reliability on flaky links
- Target a specific Drive folder ID, or keep uploads grouped under a managed top-level folder
- Optional recovery-folder runs that re-send only the remaining files
- Monitor progress from the terminal or the web dashboard

### Download / Backup — Google Drive → local storage

- Back up all of My Drive or a specific Drive folder
- Manifest-first workflow for predictable, plannable backups
- MD5 / SHA1 / SHA256 verification when Drive exposes checksums
- Atomic rename after verification (`.part` → final)
- Export Google Docs / Sheets / Slides to local files
- Preserve empty folders and full folder structure
- Detect source drift — files added, changed, moved, or deleted during a run
- Pause cleanly when the destination mount disappears, then resume from partial files

## The Easiest Way To Use It

Most people never need to think about the individual Python files.

**1. Install it**

```bash
curl -fsSL https://raw.githubusercontent.com/waleedsworld/drive-shuttle/main/scripts/install.sh | bash
```

**2. Drop in your Google OAuth desktop credentials**

```text
~/.local/share/drive-shuttle/state/client.json
```

**3. Confirm the local setup looks right**

```bash
drive-shuttle doctor
```

**4. Start the UI**

```bash
drive-shuttle backup-web
```

The installer sets up everything under a stable home:

| Path | What it is |
| --- | --- |
| `~/.local/share/drive-shuttle` | Local clone of the tool |
| `~/.local/share/drive-shuttle/venv` | Isolated virtual environment |
| `~/.local/share/drive-shuttle/state` | Stable auth/config folder |
| `~/.local/bin/drive-shuttle` | The unified launcher |

On **macOS** the installer uses Homebrew to fill in a missing `git` or `python3`. On **Linux** it handles the common `apt`, `dnf`, and `pacman` paths first.

## A Quick Look

The unified CLI in action — `drive-shuttle --help` followed by `drive-shuttle doctor`, which sanity-checks your Python, platform, and local auth files before any transfer:

![Drive Shuttle CLI session](assets/cli-demo.gif)

The same session as a still, if the animation is not playing:

![Drive Shuttle CLI help and doctor output](assets/cli-demo.png)

Download dashboard during a normal run:

![Download dashboard running](docs/assets/download-ui-running.png)

Download dashboard when the destination drive disappears — the job pauses instead of writing to the wrong disk:

![Download dashboard paused](docs/assets/download-ui-paused.png)

Upload dashboard:

![Upload dashboard](docs/assets/upload-ui-idle.png)

### The landing page (light and dark)

The project site ships with a proper light/dark toggle that remembers your choice, so it looks at home whichever way your OS leans — and stays responsive down to phone widths.

| Light | Dark |
| --- | --- |
| ![Drive Shuttle landing page, light theme](docs/media/site-light-desktop.png) | ![Drive Shuttle landing page, dark theme](docs/media/site-dark-desktop.png) |

> **Live demo:** deploying soon. In the meantime the landing page lives in [`site/`](site) and runs locally with one `npm run dev`.

## Command Reference

Everything routes through the unified `drive-shuttle` launcher:

| Command | What it does |
| --- | --- |
| `drive-shuttle doctor` | Check Python, platform, config dir, and auth files (`--json`, `--strict`) |
| `drive-shuttle tui` | Launch the interactive terminal menu |
| `drive-shuttle upload -- <args>` | Run the CLI uploader |
| `drive-shuttle backup -- <args>` | Run the CLI backup/downloader |
| `drive-shuttle upload-web` | Start the upload dashboard (default port `5001`) |
| `drive-shuttle backup-web` | Start the backup dashboard (default port `5002`) |
| `drive-shuttle version` / `--version` | Print the installed version |

Anything after `--` is forwarded verbatim to the underlying CLI:

```bash
drive-shuttle upload -- /path/to/local/folder --root-folder-name "Drive Shuttle Uploads"
drive-shuttle backup -- --destination /Volumes/stuff/bk_stuff
```

### Interactive terminal UI

Prefer one menu over remembering subcommands? Launch the interactive terminal interface:

```bash
drive-shuttle tui
```

It opens a keyboard-driven menu that runs the setup doctor, starts the upload or backup dashboards, forwards arbitrary arguments to the raw CLIs, and shows where your auth/config files are resolved from. It renders with [`rich`](https://github.com/Textualize/rich) when available and falls back to a plain-text menu otherwise, so it works even on a bare install.

### Version and diagnostics

Check the installed version at any time:

```bash
drive-shuttle --version
drive-shuttle version
```

The `doctor` command can also emit machine-readable output and act as a readiness gate in scripts and CI:

```bash
# JSON diagnostics for monitoring or dashboards
drive-shuttle doctor --json

# Exit non-zero when required auth files are missing
drive-shuttle doctor --strict
```

## Usage

### Setup from a checkout

Prefer the installer above for day-to-day use. To run from a local clone instead:

```bash
pip install -r requirements.txt
```

Create a **Desktop OAuth client** in the Google Cloud Console and save the downloaded file as `client.json` (or place it at `~/.local/share/drive-shuttle/state/client.json`). The two flows use different scopes:

- uploader → `drive.file`
- downloader → `drive.readonly`

The first time you run each flow, a browser window opens for OAuth approval. This repo ships **no secrets or tokens** — local token files are created on your machine and are ignored by git.

### Upload a local folder to Google Drive

```bash
# Straight to My Drive
python upload_to_drive.py /path/to/local/folder

# Into a specific Drive folder
python upload_to_drive.py /path/to/local/folder --destination-id DRIVE_FOLDER_ID

# Into a managed top-level folder name
python upload_to_drive.py /path/to/local/folder --root-folder-name "Drive Shuttle Uploads"

# Directly to Drive root
python upload_to_drive.py /path/to/local/folder --root-folder-name ""
```

### Back up Google Drive to local storage

```bash
# All of My Drive (defaults to ./drive-shuttle-backup if no destination given)
python download_from_drive.py --destination /Volumes/stuff/bk_stuff

# A specific Drive folder
python download_from_drive.py \
  --source-id DRIVE_FOLDER_ID \
  --destination /Volumes/stuff/bk_stuff

# Verify an existing backup without re-downloading
python download_from_drive.py \
  --source-id DRIVE_FOLDER_ID \
  --destination /Volumes/stuff/bk_stuff \
  --verify-only

# Rebuild the manifest from scratch
python download_from_drive.py \
  --source-id DRIVE_FOLDER_ID \
  --destination /Volumes/stuff/bk_stuff \
  --rebuild-manifest
```

## Web UI

### Upload dashboard

```bash
drive-shuttle upload-web      # then open http://localhost:5001
```

Set the source path, an optional destination folder ID, an optional managed root folder name, and an optional recovery folder for retry-only runs.

### Download dashboard

```bash
drive-shuttle backup-web              # then open http://localhost:5002
drive-shuttle backup-web --port 5003  # pick another port
```

Raw Python entrypoints still work if you prefer them:

```bash
python upload_web.py
python download_web.py
```

## Architecture

Two symmetric pipelines share a common config layer and a unified CLI front door.

```mermaid
flowchart LR
    CLI["drive-shuttle CLI<br/>(argparse)"] --> UP["upload_to_drive.py"]
    CLI --> DL["download_from_drive.py"]
    CLI --> UW["upload_web.py<br/>(Flask :5001)"]
    CLI --> DW["download_web.py<br/>(Flask :5002)"]

    UP -->|drive.file| GD[(Google Drive)]
    DL -->|drive.readonly| GD

    UP -.checkpoint.-> ST["~/.local/share/drive-shuttle/state"]
    DL -.manifest + checkpoint.-> ST
    UW --> UP
    DW --> DL
```

**Upload flow** — authenticate (`drive.file`), build the local file list, reuse checkpoint state to skip finished files, upload in parallel with resumable Drive uploads, and persist progress after every completed file.

**Download flow** — authenticate (`drive.readonly`), build a full manifest before writing anything, download binaries to `.part` files, verify checksums, atomically rename into place, and record any source drift in the final report.

| File | Role |
| --- | --- |
| `drive_shuttle_cli.py` | Unified `drive-shuttle` launcher |
| `drive_shuttle_config.py` | Config/state path resolution |
| `upload_to_drive.py` | Resumable parallel uploader (CLI) |
| `download_from_drive.py` | Manifest-first backup/downloader (CLI) |
| `upload_web.py` / `download_web.py` | Flask dashboards + control APIs |
| `templates/*.html` | Dashboard UIs |
| `site/` | Vite + React 18 landing page |

For a deeper map see [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Safety Model

This is the part that matters.

### Downloads

A binary file is only accepted as complete after:

1. it is fully downloaded to `filename.part`,
2. the local checksum matches the checksum reported by Google Drive, and
3. the `.part` file is atomically renamed into place.

If the process dies halfway through you keep the partial file and the checkpoint, and the next run resumes from that partial state instead of starting from zero. If the destination drive disappears, the UI marks the job paused, the downloader waits for the mount to return, and it does **not** intentionally continue writing somewhere else. If Drive changed during the run, the final report records that drift.

### Uploads

Uploads track checkpoint state and preserve folder-creation state, so interrupted runs continue without recreating everything from scratch.

## Runtime Files

Auth files created by the installer:

- `~/.local/share/drive-shuttle/state/client.json`
- `~/.local/share/drive-shuttle/state/token.pickle`
- `~/.local/share/drive-shuttle/state/token_download.pickle`

Per-job runtime files (created where you launch the transfer, ignored by git):

- `.upload_checkpoint.pkl`
- `.download_checkpoint.pkl`
- `download_manifest.json`
- `download_report.json`

## Testing

```bash
# Compile-check the Python entrypoints
python -m py_compile upload_to_drive.py download_from_drive.py upload_web.py download_web.py drive_shuttle_cli.py

# Run the test suite
python -m unittest discover -s tests
```

Landing page:

```bash
cd site
npm install
npm run dev
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for contribution guidelines.

## Notes And Limits

- Google-native files (Docs, Sheets, Slides) are exported to local files during backup. Those exports do not carry the same checksum guarantees as normal binaries, because Google does not expose equivalent source checksums for exported content.
- The downloader is a **snapshot backup tool**, not a bidirectional sync engine.
- The upload web flow includes an optional recovery-folder action for rerunning only the remaining files into a separate subfolder.

## Troubleshooting

**The backup drive disappears mid-run** — expected. Reconnect the drive at the same mount path and resume the job.

**OAuth opens but access is denied** — make sure the Google Cloud OAuth app lists your account as a test user, or publish the app if you use it outside a private test setup.

**I want a clean restart** — use the CLI `--reset` flow where supported, or remove the local checkpoint and manifest files before restarting.

## License

Released under the [MIT License](LICENSE).
