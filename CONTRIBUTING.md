# Contributing

Thanks for taking the time to improve Drive Shuttle.

This project is aimed at one thing above all else: making long Google Drive transfers safer and more predictable. If you are changing behavior around checkpoints, manifests, pausing, retries, or verification, please optimize for reliability before convenience.

## Local Setup

1. Create a virtual environment if you want one.
2. Install dependencies:

```bash
pip install -r requirements.txt
```

3. Add your own `client.json` OAuth desktop credentials file.

## Development Priorities

Changes are most valuable when they improve one of these:

- resumability after interruption
- verification and corruption detection
- clear operator feedback in the CLI or web UI
- safer handling of mount loss, network drops, and source drift
- clearer documentation for people running multi-day transfers

## Before Opening A PR

Run the local checks:

```bash
python -m py_compile upload_to_drive.py download_from_drive.py upload_web.py download_web.py
python -m unittest discover -s tests
```

If you changed docs or UI copy, check that the README and screenshots still match the product.

## Style Notes

- Prefer small, reviewable commits.
- Preserve checkpoint compatibility unless there is a strong reason to break it.
- Avoid destructive behavior when the source path or destination mount disappears.
- Keep defaults safe and explicit.

## Reporting Bugs

Good bug reports usually include:

- whether the issue was upload or download
- CLI or web UI
- source path / destination type
- whether a checkpoint already existed
- whether the machine slept, the network dropped, or a drive was unplugged
- the error text or report output
