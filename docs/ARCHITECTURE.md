# Architecture Notes

This document is a compact map of how Drive Shuttle works.

## Main Components

- `upload_to_drive.py`: resumable parallel uploader
- `upload_web.py`: upload dashboard and control API
- `download_from_drive.py`: manifest-first backup/downloader with verification
- `download_web.py`: download dashboard and control API

## Upload Flow

1. Authenticate with Google Drive using `drive.file`.
2. Build a file list from the local source path.
3. Reuse checkpoint state to skip files that already finished.
4. Upload files in parallel with resumable Drive uploads.
5. Persist progress after each completed file.

### Upload Safety Model

- The source path is checked during chunk uploads.
- If the source disappears, the uploader pauses instead of pretending the transfer is still healthy.
- Checkpoint state stores uploaded files and created folder IDs so reruns can continue.

## Download Flow

1. Authenticate with Google Drive using `drive.readonly`.
2. Build a manifest of files and folders before download starts.
3. Record file metadata, local relative paths, and checksums when Drive exposes them.
4. Download binary files to `.part` files.
5. Verify checksum.
6. Atomically rename the verified file into place.
7. Export native Google files separately.
8. Write a final report, including any Drive changes that happened after the manifest snapshot.

### Download Safety Model

- manifest snapshot comes first
- partial files are resumed instead of discarded
- accepted binary files must pass checksum verification
- missing destination mounts trigger pause behavior instead of silent redirection
- source drift is reported rather than ignored

## Checkpoints And Runtime Files

Upload runtime files:

- `.upload_checkpoint.pkl`
- `token.pickle`

Download runtime files:

- `.download_checkpoint.pkl`
- `download_manifest.json`
- `download_report.json`
- `token_download.pickle`

These files are local operational state and should not be committed.

## Web UI Model

The Flask dashboards do not own transfer logic. They wrap the CLI engines and expose:

- start
- pause
- resume
- stats polling
- lightweight runtime state summaries

The download dashboard additionally tracks drive-availability state so the UI can explain why a job paused.

## Design Tradeoffs

- The downloader is snapshot-oriented, not a full sync engine.
- Binary files get stronger integrity guarantees than exported Google Docs/Sheets/Slides.
- The uploader favors resumability and predictable progress over maximum raw throughput.
