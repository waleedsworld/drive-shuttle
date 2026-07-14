# Drive Shuttle

[![CI](https://github.com/waleedsworld/drive-shuttle/actions/workflows/ci.yml/badge.svg)](https://github.com/waleedsworld/drive-shuttle/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

Move large folders between your computer and Google Drive without playing roulette with long-running transfers.

This project exists for a very specific kind of problem: you have a lot of data, the connection is slow or unreliable, and "just start the transfer again" is not an acceptable answer. The goal here is not flashy cloud sync. The goal is boring, dependable progress.

Drive Shuttle gives you:

- one install script and one `drive-shuttle` launcher instead of four separate entrypoints to remember
- resumable uploads from local disk to Google Drive
- resumable downloads from Google Drive to a local backup folder
- checksum verification for binary downloads
- manifest + checkpoint files so long transfers can survive restarts
- web dashboards for watching, pausing, and resuming jobs
- folder structure preservation in both directions

![Download dashboard demo](docs/assets/download-ui-demo.gif)

**Live demo:** deploying soon. In the meantime, the landing page lives in [`site/`](site) and runs locally with one `npm run dev`.

### The landing page (light and dark)

The project site ships with a proper light/dark toggle that remembers your choice, so it looks at home whichever way your OS leans.

| Light | Dark |
| --- | --- |
| ![Drive Shuttle landing page, light theme](docs/media/site-light-desktop.png) | ![Drive Shuttle landing page, dark theme](docs/media/site-dark-desktop.png) |

It is fully responsive down to phone widths, too:

![Drive Shuttle landing page on mobile](docs/media/site-mobile.png)

## The Easiest Way To Use It

Most people do not need to think about the individual Python files.

1. Install it:

```bash
curl -fsSL https://raw.githubusercontent.com/waleedsworld/drive-shuttle/main/scripts/install.sh | bash
```

2. Put your Google OAuth desktop credentials here:

```text
~/.local/share/drive-shuttle/state/client.json
```

3. Check that the local setup looks right:

```bash
drive-shuttle doctor
```

4. Start the UI:

```bash
drive-shuttle backup-web
```

The installer creates:

- a local clone in `~/.local/share/drive-shuttle`
- a virtual environment in `~/.local/share/drive-shuttle/venv`
- a stable auth/config folder in `~/.local/share/drive-shuttle/state`
- a `drive-shuttle` launcher in `~/.local/bin`

On macOS, the installer uses Homebrew to fill in missing `git` or `python3`. On Linux, it handles the common `apt`, `dnf`, and `pacman` path first.

## A Quick Look

Download dashboard during a normal run:

![Download dashboard running](docs/assets/download-ui-running.png)

Download dashboard when the destination drive disappears:

![Download dashboard paused](docs/assets/download-ui-paused.png)

Upload dashboard:

![Upload dashboard](docs/assets/upload-ui-idle.png)

## What Problem This Solves

Google Drive works well for everyday files. It gets much less comfortable when you are trying to move tens or hundreds of gigabytes over a connection that drops, a laptop that sleeps, or an external drive that may get unplugged mid-transfer.

This repo is built around those failure cases.

The download side is especially careful:

- it builds a manifest first
- downloads binary files to `.part` files
- verifies checksums before accepting them
- uses atomic rename after verification
- pauses cleanly if the destination drive disappears
- resumes from partial files when the drive comes back
- reports when Google Drive changed during the backup window

## Features

### Upload

- Upload a whole folder tree to Google Drive
- Resume after interruption with checkpoint files
- Preserve folder hierarchy
- Optionally upload into a specific Drive folder ID
- Optionally keep uploads grouped under a managed top-level folder
- Chunk large uploads for reliability
- Monitor progress from the terminal or web UI

### Download / Backup

- Download My Drive or a specific Drive folder to local storage
- Manifest-first workflow for predictable backups
- MD5 / SHA1 / SHA256 verification when Drive exposes checksums
- Export Google Docs / Sheets / Slides into local files
- Preserve empty folders
- Detect source drift if files are added, changed, moved, or deleted during a run
- Pause instead of blindly writing to the wrong disk when the destination mount disappears

## Project Layout

- `upload_to_drive.py`: CLI uploader
- `upload_web.py`: Flask upload dashboard
- `download_from_drive.py`: CLI downloader / backup tool
- `download_web.py`: Flask download dashboard
- `templates/upload_ui.html`: upload UI
- `templates/download_ui.html`: download UI
- `requirements.txt`: Python dependencies

## Setup

If you prefer the simple path, use the installer above and the unified `drive-shuttle` command.

If you want to run from a local checkout instead, use the manual steps below.

### 1. Install dependencies

```bash
pip install -r requirements.txt
```

### 2. Create Google OAuth credentials

Create a Desktop OAuth client in Google Cloud Console and save the downloaded file as:

```text
client.json
```

If you installed via the bootstrap script, the easiest place is:

```text
~/.local/share/drive-shuttle/state/client.json
```

This repo does **not** include secrets or tokens. After the first successful login, local token files will be created on your machine and are intentionally ignored by git.

### 3. First authentication

The uploader and downloader use different scopes:

- uploader: `drive.file`
- downloader: `drive.readonly`

The first time you run each flow, a browser window will open for OAuth approval.

## Quick Start

### Unified CLI

These are the commands most people should start with:

```bash
drive-shuttle doctor
drive-shuttle upload-web
drive-shuttle backup-web
```

### Interactive terminal UI

Prefer to drive everything from one menu instead of remembering subcommands? Launch the
interactive terminal interface:

```bash
drive-shuttle tui
```

It opens a keyboard-driven menu that runs the setup doctor, starts the upload or backup
dashboards, forwards arbitrary arguments to the raw CLIs, and shows where your auth/config
files are resolved from. It renders with [`rich`](https://github.com/Textualize/rich) when
available and falls back to a plain-text menu otherwise, so it works even on a bare install.

You can also forward arguments directly to the CLIs:

```bash
drive-shuttle upload -- /path/to/local/folder --root-folder-name "Drive Shuttle Uploads"
drive-shuttle backup -- --destination /Volumes/stuff/bk_stuff
```

Check the installed version at any time:

```bash
drive-shuttle --version
drive-shuttle version
```

The `doctor` command can also emit machine-readable output and act as a
readiness gate in scripts and CI:

```bash
# JSON diagnostics for monitoring or dashboards
drive-shuttle doctor --json

# Exit non-zero when required auth files are missing
drive-shuttle doctor --strict
```

### Raw Python entrypoints

If you are running from a checkout and want the original scripts directly, those are still available.

### Upload a local folder to Google Drive

```bash
python upload_to_drive.py /path/to/local/folder
```

Upload into a specific Drive folder:

```bash
python upload_to_drive.py /path/to/local/folder --destination-id DRIVE_FOLDER_ID
```

Upload into a managed top-level folder name:

```bash
python upload_to_drive.py /path/to/local/folder --root-folder-name "Drive Shuttle Uploads"
```

Upload directly to Drive root:

```bash
python upload_to_drive.py /path/to/local/folder --root-folder-name ""
```

### Back up Google Drive to local storage

Back up all of My Drive:

```bash
python download_from_drive.py --destination /Volumes/stuff/bk_stuff
```

If you do not pass a destination, the downloader defaults to:

```text
./drive-shuttle-backup
```

Back up a specific Drive folder:

```bash
python download_from_drive.py \
  --source-id DRIVE_FOLDER_ID \
  --destination /Volumes/stuff/bk_stuff
```

Verify an existing backup without downloading again:

```bash
python download_from_drive.py \
  --source-id DRIVE_FOLDER_ID \
  --destination /Volumes/stuff/bk_stuff \
  --verify-only
```

Rebuild the manifest from scratch:

```bash
python download_from_drive.py \
  --source-id DRIVE_FOLDER_ID \
  --destination /Volumes/stuff/bk_stuff \
  --rebuild-manifest
```

## Web UI

### Upload dashboard

```bash
drive-shuttle upload-web
```

Then open:

```text
http://localhost:5001
```

The upload dashboard lets you set:

- source path
- optional destination folder ID
- optional managed root folder name
- optional recovery folder name for retry-only runs

### Download dashboard

```bash
drive-shuttle backup-web
```

Then open:

```text
http://localhost:5002
```

You can change the download UI port with:

```bash
drive-shuttle backup-web --port 5003
```

If you still prefer the raw Python entrypoints:

```bash
python upload_web.py
python download_web.py
```

## Safety Model

This is the part that matters.

### Downloads

For binary files, the downloader only accepts a file as complete after:

1. the file is fully downloaded to `filename.part`
2. the local checksum matches the checksum from Google Drive
3. the `.part` file is atomically renamed into place

If the process dies halfway through, you keep the partial file and the checkpoint. On the next run, the downloader resumes from that partial state instead of starting from zero.

If the destination drive disappears:

- the web UI marks the job as paused
- the downloader waits for the mount to return
- it does not intentionally continue writing somewhere else

If Google Drive changes during the run, the final report records that drift so you know whether you need another pass.

### Uploads

Uploads track checkpoint state and preserve folder creation state so interrupted runs can continue without recreating everything from scratch.

## Runtime Files

Auth files created by the installer live in:

- `~/.local/share/drive-shuttle/state/client.json`
- `~/.local/share/drive-shuttle/state/token.pickle`
- `~/.local/share/drive-shuttle/state/token_download.pickle`

Job runtime files are created in the directory where you launch the transfer and are intentionally ignored by git:

- `.upload_checkpoint.pkl`
- `.download_checkpoint.pkl`
- `download_manifest.json`
- `download_report.json`

## Testing

Basic local validation:

```bash
python -m py_compile upload_to_drive.py download_from_drive.py upload_web.py download_web.py drive_shuttle_cli.py
python -m unittest discover -s tests
```

The landing page lives in `site/`:

```bash
cd site
npm install
npm run dev
```

For a higher-level map of the moving parts, see [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). For contribution guidelines, see [CONTRIBUTING.md](CONTRIBUTING.md).

## Notes And Limits

- Google-native files like Docs, Sheets, and Slides are exported to local files during backup. Those exports do not have the same checksum guarantees as normal binary files because Google does not expose equivalent source checksums for exported content.
- The downloader is designed as a snapshot backup tool, not a full bidirectional sync engine.
- The upload web flow includes an optional recovery-folder action for rerunning only the remaining files into a separate subfolder.

## Troubleshooting

### The backup drive disappears mid-run

That is an expected case. Reconnect the drive at the same mount path and resume the job.

### OAuth opens but access is denied

Make sure the Google Cloud OAuth app allows your account as a test user, or publish the app if you are using it outside a private test setup.

### I want a clean restart

Use the CLI `--reset` flow where supported, or remove the local checkpoint and manifest files before restarting.

## License

MIT
