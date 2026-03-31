#!/usr/bin/env python3
"""
Google Drive Bulk Downloader — safe, verifiable, resumable.

Mirrors My Drive to a local directory with MD5 verification, atomic writes,
byte-range resume, and a state-machine checkpoint so interruptions are safe.
"""

import hashlib
import io
import json
import os
import pickle
import random
import shutil
import signal
import socket
import ssl
import sys
import threading
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from drive_shuttle_config import config_path, resolve_client_file

try:
    import requests
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from google.auth.transport.requests import Request
    from googleapiclient.discovery import build
    from googleapiclient.errors import HttpError
    from googleapiclient.http import MediaIoBaseDownload
except ImportError:
    print("ERROR: Required packages not installed. Run: pip install -r requirements.txt")
    sys.exit(1)


SCOPES = ['https://www.googleapis.com/auth/drive.readonly']

TOKEN_FILE = config_path('token_download.pickle')
CLIENT_FILE = resolve_client_file('client.json')
MANIFEST_FILE = 'download_manifest.json'
CHECKPOINT_FILE = '.download_checkpoint.pkl'
REPORT_FILE = 'download_report.json'
DEFAULT_DOWNLOAD_DESTINATION = os.environ.get('DOWNLOAD_DEFAULT_DESTINATION', './drive-shuttle-backup')

CHUNK_SIZE = 10 * 1024 * 1024
FREE_SPACE_BUFFER = 1 * 1024 * 1024 * 1024
TEST_CHUNK_DELAY_SECONDS = float(os.environ.get('DOWNLOAD_TEST_CHUNK_DELAY_SECONDS', '0'))

GOOGLE_EXPORT_MAP = {
    'application/vnd.google-apps.document':
        ('application/vnd.openxmlformats-officedocument.wordprocessingml.document', '.docx'),
    'application/vnd.google-apps.spreadsheet':
        ('application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', '.xlsx'),
    'application/vnd.google-apps.presentation':
        ('application/vnd.openxmlformats-officedocument.presentationml.presentation', '.pptx'),
    'application/vnd.google-apps.drawing':
        ('image/png', '.png'),
    'application/vnd.google-apps.script':
        ('application/vnd.google-apps.script+json', '.json'),
}

STATE_PENDING = 'pending'
STATE_DOWNLOADING = 'downloading'
STATE_VERIFYING = 'verifying'
STATE_VERIFIED = 'verified'
STATE_EXPORTED = 'exported'
STATE_CORRUPT = 'corrupt'
STATE_FAILED = 'failed'
STATE_SKIPPED = 'skipped'


def format_size(size_bytes: float) -> str:
    for unit in ['B', 'KB', 'MB', 'GB', 'TB']:
        if size_bytes < 1024.0:
            return f"{size_bytes:.2f} {unit}"
        size_bytes /= 1024.0
    return f"{size_bytes:.2f} PB"


def format_time(seconds: float) -> str:
    if seconds < 60:
        return f"{int(seconds)}s"
    if seconds < 3600:
        return f"{int(seconds // 60)}m {int(seconds % 60)}s"
    hours = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    secs = int(seconds % 60)
    return f"{hours}h {minutes}m {secs}s"


def _hash_of_file(path: Path, algorithm: str, chunk: int = 4 * 1024 * 1024) -> str:
    h = hashlib.new(algorithm)
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(chunk), b''):
            h.update(block)
    return h.hexdigest()


class DownloadCheckpoint:
    """Per-file state machine persisted to disk. Survives crashes / Ctrl+C."""

    def __init__(self, checkpoint_file: str = CHECKPOINT_FILE):
        self.checkpoint_file = checkpoint_file
        self.lock = threading.Lock()
        self.state = self._default_state()
        self.load()

    def _default_state(self):
        return {
            'files': {},
            'total_files': 0,
            'total_size': 0,
            'verified_count': 0,
            'verified_size': 0,
            'exported_count': 0,
            'corrupt_count': 0,
            'failed_count': 0,
            'skipped_count': 0,
            'start_time': None,
            'requested_source_id': None,
            'destination_path': None,
        }

    def load(self):
        if os.path.exists(self.checkpoint_file):
            try:
                with open(self.checkpoint_file, 'rb') as f:
                    self.state = pickle.load(f)
                for key in self._default_state():
                    if key not in self.state:
                        self.state[key] = self._default_state()[key]
                print(f"✓ Loaded download checkpoint: "
                      f"{self.state['verified_count']} verified, "
                      f"{self.state['corrupt_count']} corrupt, "
                      f"{self.state['failed_count']} failed")
            except Exception as e:
                print(f"⚠ Warning: could not load checkpoint: {e}")
                self.state = self._default_state()

    def save(self):
        try:
            tmp = self.checkpoint_file + '.tmp'
            with open(tmp, 'wb') as f:
                pickle.dump(self.state, f)
            os.replace(tmp, self.checkpoint_file)
        except Exception as e:
            print(f"⚠ Warning: could not save checkpoint: {e}")

    def get_state(self, file_id: str) -> str:
        with self.lock:
            entry = self.state['files'].get(file_id)
            return entry.get('state', STATE_PENDING) if entry else STATE_PENDING

    def is_done(self, file_id: str) -> bool:
        st = self.get_state(file_id)
        return st in (STATE_VERIFIED, STATE_EXPORTED, STATE_SKIPPED)

    def set_state(self, file_id: str, new_state: str, **extra):
        with self.lock:
            entry = self.state['files'].setdefault(file_id, {})
            old_state = entry.get('state')
            entry['state'] = new_state
            entry['updated_at'] = time.time()
            entry.update(extra)

            def _bump(key):
                self.state[key] = max(0, self.state.get(key, 0) + 1)

            def _unbump(key):
                self.state[key] = max(0, self.state.get(key, 0) - 1)

            counter_map = {
                STATE_VERIFIED: 'verified_count',
                STATE_EXPORTED: 'exported_count',
                STATE_CORRUPT: 'corrupt_count',
                STATE_FAILED: 'failed_count',
                STATE_SKIPPED: 'skipped_count',
            }
            if old_state in counter_map:
                _unbump(counter_map[old_state])
            if new_state in counter_map:
                _bump(counter_map[new_state])

            if old_state == STATE_VERIFIED and new_state != STATE_VERIFIED:
                self.state['verified_size'] = max(
                    0, self.state['verified_size'] - entry.get('size', 0)
                )
            if new_state == STATE_VERIFIED and old_state != STATE_VERIFIED:
                self.state['verified_size'] += entry.get('size', 0)

            self.save()

    def reset_in_progress(self):
        """On startup, move any 'downloading'/'verifying' back to 'pending'."""
        with self.lock:
            for fid, entry in self.state['files'].items():
                if entry.get('state') in (STATE_DOWNLOADING, STATE_VERIFYING):
                    entry['state'] = STATE_PENDING
            self.save()

    def reset(self):
        if os.path.exists(self.checkpoint_file):
            os.remove(self.checkpoint_file)
        self.state = self._default_state()

    def bind_scope(self, requested_source_id: str, destination_path: Path):
        """Prevent cross-run reuse of checkpoint state for a different source/destination."""
        normalized_destination = str(Path(destination_path).resolve())
        with self.lock:
            stored_source = self.state.get('requested_source_id')
            stored_destination = self.state.get('destination_path')
            has_progress = bool(self.state.get('files'))

            if has_progress and (stored_source is None or stored_destination is None):
                print("⚠ Existing checkpoint has no scope metadata. Resetting it to avoid mixing runs.")
                self.state = self._default_state()
                stored_source = None
                stored_destination = None
                has_progress = False

            if has_progress and (
                stored_source != requested_source_id or stored_destination != normalized_destination
            ):
                print(
                    "⚠ Existing checkpoint belongs to a different backup target. "
                    "Resetting it to avoid skipping the wrong files."
                )
                print(f"   stored source:      {stored_source}")
                print(f"   stored destination: {stored_destination}")
                print(f"   requested source:   {requested_source_id}")
                print(f"   requested destination: {normalized_destination}")
                self.state = self._default_state()

            changed = (
                self.state.get('requested_source_id') != requested_source_id
                or self.state.get('destination_path') != normalized_destination
            )
            self.state['requested_source_id'] = requested_source_id
            self.state['destination_path'] = normalized_destination
            if changed:
                self.save()


class DownloadTimeEstimator:
    def __init__(self, window_size: int = 20):
        self.window_size = window_size
        self.speed_history = deque(maxlen=window_size)
        self.last_update_time = None
        self.last_downloaded_size = 0
        self.start_time = None
        self.start_size = 0
        self.min_data_for_estimate = 10 * 1024 * 1024

    def update(self, downloaded_size: int, current_time: float):
        if self.start_time is None:
            self.start_time = current_time
            self.start_size = downloaded_size
        if self.last_update_time is not None:
            dt = current_time - self.last_update_time
            dsize = downloaded_size - self.last_downloaded_size
            if dt > 0 and (dsize > 1024 * 1024 or dt >= 5.0):
                speed = dsize / dt
                if speed > 0:
                    self.speed_history.append(speed)
        self.last_update_time = current_time
        self.last_downloaded_size = downloaded_size

    def estimate_time(self, remaining_bytes: int) -> Optional[timedelta]:
        if self.last_downloaded_size - self.start_size < self.min_data_for_estimate:
            return None
        if not self.speed_history or len(self.speed_history) < 3:
            return None
        speeds = list(self.speed_history)
        if len(speeds) >= 5:
            recent = sorted(speeds[-5:])
            avg = recent[len(recent) // 2]
        else:
            avg = sum(speeds) / len(speeds)
        if avg <= 0:
            return None
        return timedelta(seconds=remaining_bytes / avg)

    def get_current_speed(self) -> float:
        if not self.speed_history or len(self.speed_history) < 2:
            if self.start_time and self.last_update_time:
                total_time = self.last_update_time - self.start_time
                total_size = self.last_downloaded_size - self.start_size
                if total_time > 0:
                    return total_size / total_time
            return 0.0
        recent = list(self.speed_history)[-5:]
        return sum(recent) / len(recent)


class GoogleDriveDownloader:
    """Downloads the entire Drive tree to a local path with MD5 verification."""

    def __init__(
        self,
        destination_path: str,
        source_folder_id: Optional[str] = None,
        pause_event: Optional[threading.Event] = None,
        max_retries: int = 5,
    ):
        self.destination_path = Path(destination_path).resolve()
        self.source_folder_id = source_folder_id  # None = walk entire My Drive
        self.requested_source_id = self.source_folder_id or 'root'
        self.service = None
        self.credentials = None
        self.checkpoint = DownloadCheckpoint()
        self.checkpoint.bind_scope(self.requested_source_id, self.destination_path)
        self.time_estimator = DownloadTimeEstimator()
        self.interrupted = False
        self.max_retries = max_retries
        self.retry_delay_base = 2
        self.progress_lock = threading.Lock()
        self.thread_local = threading.local()
        self.pause_event = pause_event if pause_event else threading.Event()
        self.pause_event.set()
        self.active_files: Dict[str, dict] = {}
        self.active_files_lock = threading.Lock()
        self.manifest: List[dict] = []
        self.manifest_folders: List[dict] = []
        self.manifest_lock = threading.Lock()
        self.total_manifest_size = 0
        self.manifest_page_token = None
        self.manifest_built_at = None
        self.source_changes: List[dict] = []
        self.known_folder_ids: set = set()
        self.folder_verification_problems: List[dict] = []

        try:
            if threading.current_thread() is threading.main_thread():
                signal.signal(signal.SIGINT, self._signal_handler)
                signal.signal(signal.SIGTERM, self._signal_handler)
        except (ValueError, AttributeError):
            pass

    def _signal_handler(self, signum, frame):
        print("\n\n⚠ Interruption detected. Saving checkpoint...")
        self.interrupted = True
        self.checkpoint.save()
        print("✓ Checkpoint saved. Resume by running the script again.")
        sys.exit(0)

    def authenticate(self):
        creds = None
        if os.path.exists(TOKEN_FILE):
            with open(TOKEN_FILE, 'rb') as f:
                creds = pickle.load(f)
        if not creds or not creds.valid:
            if creds and creds.expired and creds.refresh_token:
                try:
                    creds.refresh(Request())
                except Exception:
                    creds = None
            if not creds or not creds.valid:
                if not os.path.exists(CLIENT_FILE):
                    raise FileNotFoundError(
                        f"{CLIENT_FILE} not found. Download OAuth client from Google Cloud Console."
                    )
                flow = InstalledAppFlow.from_client_secrets_file(CLIENT_FILE, SCOPES)
                creds = flow.run_local_server(port=0)
            with open(TOKEN_FILE, 'wb') as f:
                pickle.dump(creds, f)
        self.credentials = creds
        self.service = build('drive', 'v3', credentials=creds)
        print("✓ Authenticated with Google Drive (readonly)")

    def get_thread_service(self):
        if not hasattr(self.thread_local, 'service'):
            if self.credentials is None:
                raise RuntimeError("Credentials not initialized. Call authenticate() first.")
            self.thread_local.service = build('drive', 'v3', credentials=self.credentials)
        return self.thread_local.service

    def _refresh_credentials_if_needed(self):
        if self.credentials and self.credentials.expired and self.credentials.refresh_token:
            try:
                self.credentials.refresh(Request())
                with open(TOKEN_FILE, 'wb') as f:
                    pickle.dump(self.credentials, f)
            except Exception as e:
                print(f"⚠ Token refresh failed: {e}")

    # ─────────────────────────── Manifest ───────────────────────────

    def _get_start_page_token(self) -> Optional[str]:
        try:
            resp = self.service.changes().getStartPageToken().execute()
            return resp.get('startPageToken')
        except HttpError as e:
            print(f"⚠ Could not fetch Drive start page token: {e}")
            return None

    @staticmethod
    def _split_name_suffix(name: str) -> Tuple[str, str]:
        suffixes = Path(name).suffixes
        ext = ''.join(suffixes)
        if ext and name.endswith(ext):
            return name[:-len(ext)], ext
        return name, ''

    @staticmethod
    def _canonical_rel_path(rel_path: str) -> str:
        parts = [part.casefold() for part in rel_path.replace('\\', '/').split('/') if part]
        return '/'.join(parts)

    def _make_unique_child_name(self, desired_name: str, item_id: str, used_names: set) -> str:
        candidate = self._sanitize_name(desired_name)
        if not candidate:
            candidate = '_unnamed_'

        key = candidate.casefold()
        if key not in used_names:
            used_names.add(key)
            return candidate

        stem, ext = self._split_name_suffix(candidate)
        base = f"{stem}__{item_id[:8]}"
        candidate = f"{base}{ext}"
        key = candidate.casefold()
        serial = 2
        while key in used_names:
            candidate = f"{base}_{serial}{ext}"
            key = candidate.casefold()
            serial += 1
        used_names.add(key)
        return candidate

    def _output_name_for_item(self, item: dict) -> Tuple[str, bool, bool]:
        mime = item['mimeType']
        name = item['name']
        is_shortcut = mime == 'application/vnd.google-apps.shortcut'

        if is_shortcut:
            return f"{name}.shortcut.json", False, True

        if mime.startswith('application/vnd.google-apps.'):
            export = GOOGLE_EXPORT_MAP.get(mime)
            if export:
                _, ext = export
                return f"{name}{ext}", False, False
            return f"{name}.google-item.json", True, False

        return name, False, False

    def _fetch_live_metadata(self, file_id: str) -> Optional[dict]:
        try:
            return self.service.files().get(
                fileId=file_id,
                fields=(
                    'id, name, mimeType, size, md5Checksum, sha1Checksum, sha256Checksum, '
                    'modifiedTime, parents, trashed, '
                    'shortcutDetails(targetId,targetMimeType,targetResourceKey)'
                ),
            ).execute()
        except HttpError as e:
            status = getattr(e.resp, 'status', None)
            if status in (404, 410):
                return None
            print(f"⚠ Could not inspect live metadata for {file_id}: {e}")
            return None

    def _describe_source_drift(self, entry: dict) -> Optional[str]:
        live = self._fetch_live_metadata(entry['id'])
        if not live or live.get('trashed'):
            return 'source_missing: item is no longer available in Drive'

        diffs = []
        source_name = entry.get('source_name', entry.get('name'))
        if live.get('name') != source_name:
            diffs.append(f"name {source_name} -> {live.get('name')}")
        if live.get('mimeType') != entry.get('mime_type'):
            diffs.append(f"mimeType {entry.get('mime_type')} -> {live.get('mimeType')}")
        if live.get('modifiedTime') != entry.get('modified_time'):
            diffs.append('modifiedTime changed')

        live_parents = tuple(live.get('parents') or [])
        if live_parents != tuple(entry.get('parents') or []):
            diffs.append('parents changed')

        if not entry.get('is_google_doc'):
            live_size = int(live.get('size', 0) or 0)
            if live_size != entry.get('size', 0):
                diffs.append(f"size {entry.get('size', 0)} -> {live_size}")
            live_md5 = live.get('md5Checksum')
            if entry.get('md5') and live_md5 and live_md5 != entry.get('md5'):
                diffs.append('md5 changed')
            live_sha1 = live.get('sha1Checksum')
            if entry.get('sha1') and live_sha1 and live_sha1 != entry.get('sha1'):
                diffs.append('sha1 changed')
            live_sha256 = live.get('sha256Checksum')
            if entry.get('sha256') and live_sha256 and live_sha256 != entry.get('sha256'):
                diffs.append('sha256 changed')

        if diffs:
            return 'source_changed: ' + '; '.join(diffs)
        return None

    def build_manifest(self, force: bool = False) -> List[dict]:
        """Walk Drive tree and build manifest of every file with relative paths."""
        if not force and os.path.exists(MANIFEST_FILE):
            try:
                with open(MANIFEST_FILE, 'r') as f:
                    data = json.load(f)
                stored_source_id = data.get('source_folder_id')
                if stored_source_id is None:
                    if self.requested_source_id == 'root':
                        stored_source_id = 'root' if data.get('root_name') == 'My Drive' else data.get('root_id')
                    else:
                        stored_source_id = data.get('root_id')
                if stored_source_id != self.requested_source_id:
                    raise ValueError(
                        f"manifest scope mismatch: stored={stored_source_id} requested={self.requested_source_id}"
                    )
                self.manifest = data.get('files', [])
                self.manifest_folders = data.get('folders', [])
                self.total_manifest_size = data.get('total_size', 0)
                self.manifest_page_token = data.get('start_page_token')
                self.manifest_built_at = data.get('built_at')
                self.known_folder_ids = {folder['id'] for folder in self.manifest_folders if folder.get('id')}
                self.known_folder_ids.add(data.get('root_id'))
                with self.checkpoint.lock:
                    self.checkpoint.state['total_files'] = len(self.manifest)
                    self.checkpoint.state['total_size'] = self.total_manifest_size
                    if self.checkpoint.state['start_time'] is None:
                        self.checkpoint.state['start_time'] = time.time()
                    self.checkpoint.save()
                print(f"✓ Loaded existing manifest: {len(self.manifest)} files, "
                      f"{format_size(self.total_manifest_size)}")
                return self.manifest
            except Exception as e:
                print(f"⚠ Could not load manifest ({e}). Rebuilding.")

        print("🔍 Building Drive manifest (this may take a while for large Drives)...")
        service = self.service
        self.manifest_page_token = self._get_start_page_token()

        root_id = self.source_folder_id or 'root'
        try:
            root_meta = service.files().get(fileId=root_id, fields='id, name').execute()
            root_real_id = root_meta['id']
            root_name = root_meta['name'] if root_id != 'root' else 'My Drive'
        except HttpError as e:
            raise RuntimeError(f"Could not read source folder {root_id}: {e}")

        folders_by_id: Dict[str, dict] = {
            root_real_id: {
                'name': '',
                'parent': None,
                'local_rel': '',
                'drive_rel': '',
            }
        }
        child_names_by_parent: Dict[str, set] = {root_real_id: set()}
        files: List[dict] = []

        stack = [root_real_id]
        visited: set = set()
        scanned_items = 0

        while stack:
            parent_id = stack.pop()
            if parent_id in visited:
                continue
            visited.add(parent_id)

            page_token = None
            while True:
                list_attempt = 0
                try:
                    while True:
                        try:
                            resp = service.files().list(
                                q=f"'{parent_id}' in parents and trashed=false",
                                spaces='drive',
                                fields='nextPageToken, files(id, name, mimeType, size, md5Checksum, '
                                       'sha1Checksum, sha256Checksum, '
                                       'modifiedTime, parents, shortcutDetails(targetId,targetMimeType,targetResourceKey))',
                                orderBy='folder,name_natural',
                                pageSize=1000,
                                pageToken=page_token,
                            ).execute()
                            break
                        except HttpError as e:
                            list_attempt += 1
                            if list_attempt >= self.max_retries:
                                raise RuntimeError(
                                    f"Could not list Drive folder {parent_id} after {self.max_retries} attempts: {e}"
                                ) from e
                            print(
                                f"⚠ Error listing folder {parent_id}: {e}. "
                                f"Retrying ({list_attempt}/{self.max_retries})..."
                            )
                            time.sleep(self.retry_delay_base ** list_attempt)
                except RuntimeError:
                    raise

                for item in resp.get('files', []):
                    scanned_items += 1
                    if scanned_items % 500 == 0:
                        print(f"   scanned {scanned_items} items...")

                    parent_local_rel = folders_by_id[parent_id]['local_rel']
                    parent_drive_rel = folders_by_id[parent_id]['drive_rel']
                    used_names = child_names_by_parent.setdefault(parent_id, set())

                    if item['mimeType'] == 'application/vnd.google-apps.folder':
                        local_name = self._make_unique_child_name(item['name'], item['id'], used_names)
                        local_rel = os.path.join(parent_local_rel, local_name) if parent_local_rel else local_name
                        drive_rel = os.path.join(parent_drive_rel, item['name']) if parent_drive_rel else item['name']
                        folders_by_id[item['id']] = {
                            'name': item['name'],
                            'parent': parent_id,
                            'local_rel': local_rel,
                            'drive_rel': drive_rel,
                        }
                        child_names_by_parent.setdefault(item['id'], set())
                        stack.append(item['id'])
                    else:
                        output_name, metadata_stub, is_shortcut = self._output_name_for_item(item)
                        local_name = self._make_unique_child_name(output_name, item['id'], used_names)
                        local_rel = os.path.join(parent_local_rel, local_name) if parent_local_rel else local_name
                        drive_rel = os.path.join(parent_drive_rel, item['name']) if parent_drive_rel else item['name']
                        files.append({
                            **item,
                            '_parent': parent_id,
                            '_local_rel': local_rel,
                            '_drive_rel': drive_rel,
                            '_output_name': local_name,
                            '_metadata_stub': metadata_stub,
                            '_is_shortcut': is_shortcut,
                        })

                page_token = resp.get('nextPageToken')
                if not page_token:
                    break

        folder_manifest = []
        for folder_id, folder_info in folders_by_id.items():
            if folder_id == root_real_id:
                continue
            folder_manifest.append({
                'id': folder_id,
                'source_name': folder_info['name'],
                'relative_path': folder_info['local_rel'],
                'drive_relative_path': folder_info['drive_rel'],
                'parent_id': folder_info['parent'],
                'local_path_adjusted': (
                    self._canonical_rel_path(folder_info['local_rel'])
                    != self._canonical_rel_path(folder_info['drive_rel'])
                ),
            })

        manifest = []
        total_size = 0
        for f in files:
            mime = f['mimeType']
            is_google_doc = mime.startswith('application/vnd.google-apps.')
            is_shortcut = f.get('_is_shortcut', False)
            drive_rel = f['_drive_rel']
            local_rel = f['_local_rel']
            output_name = f['_output_name']
            source_name = f['name']
            metadata_stub = f.get('_metadata_stub', False) or is_shortcut

            if metadata_stub:
                export = GOOGLE_EXPORT_MAP.get(mime)
                manifest.append({
                    'id': f['id'],
                    'name': output_name,
                    'source_name': source_name,
                    'relative_path': local_rel,
                    'drive_relative_path': drive_rel,
                    'size': 0,
                    'md5': None,
                    'mime_type': mime,
                    'is_google_doc': is_google_doc,
                    'is_shortcut': is_shortcut,
                    'metadata_stub': True,
                    'exportable': False,
                    'parents': f.get('parents', []),
                    'parent_id': f['_parent'],
                    'shortcut_details': f.get('shortcutDetails'),
                    'note': (
                        'shortcut reference preserved as JSON metadata'
                        if is_shortcut else
                        'native Google item has no direct export via Drive API; metadata preserved as JSON'
                    ),
                    'local_path_adjusted': self._canonical_rel_path(local_rel) != self._canonical_rel_path(drive_rel),
                    'modified_time': f.get('modifiedTime'),
                })
            else:
                if is_google_doc:
                    manifest.append({
                        'id': f['id'],
                        'name': output_name,
                        'source_name': source_name,
                        'relative_path': local_rel,
                        'drive_relative_path': drive_rel,
                        'size': 0,
                        'md5': None,
                        'mime_type': mime,
                        'is_google_doc': True,
                        'is_shortcut': False,
                        'metadata_stub': False,
                        'exportable': True,
                        'parents': f.get('parents', []),
                        'parent_id': f['_parent'],
                        'local_path_adjusted': self._canonical_rel_path(local_rel) != self._canonical_rel_path(drive_rel),
                        'modified_time': f.get('modifiedTime'),
                    })
                else:
                    size = int(f.get('size', 0) or 0)
                    total_size += size
                    manifest.append({
                        'id': f['id'],
                        'name': output_name,
                        'source_name': source_name,
                        'relative_path': local_rel,
                        'drive_relative_path': drive_rel,
                        'size': size,
                        'md5': f.get('md5Checksum'),
                        'sha1': f.get('sha1Checksum'),
                        'sha256': f.get('sha256Checksum'),
                        'mime_type': mime,
                        'is_google_doc': False,
                        'is_shortcut': False,
                        'metadata_stub': False,
                        'exportable': False,
                        'parents': f.get('parents', []),
                        'parent_id': f['_parent'],
                        'local_path_adjusted': self._canonical_rel_path(local_rel) != self._canonical_rel_path(drive_rel),
                        'modified_time': f.get('modifiedTime'),
                    })

        self.manifest = manifest
        self.manifest_folders = sorted(folder_manifest, key=lambda item: item['relative_path'])
        self.total_manifest_size = total_size
        self.manifest_built_at = time.time()
        self.known_folder_ids = set(folders_by_id.keys())

        with open(MANIFEST_FILE, 'w') as out:
            json.dump({
                'source_folder_id': self.requested_source_id,
                'root_name': root_name,
                'root_id': root_real_id,
                'start_page_token': self.manifest_page_token,
                'folders': self.manifest_folders,
                'total_files': len(manifest),
                'total_size': total_size,
                'built_at': self.manifest_built_at,
                'files': manifest,
            }, out, indent=2)

        print(f"✓ Manifest built: {len(manifest)} files, {format_size(total_size)}")

        with self.checkpoint.lock:
            self.checkpoint.state['total_files'] = len(manifest)
            self.checkpoint.state['total_size'] = total_size
            if self.checkpoint.state['start_time'] is None:
                self.checkpoint.state['start_time'] = time.time()
            self.checkpoint.save()

        return manifest

    # ─────────────────────────── Safety helpers ───────────────────────────

    def _destination_probe_path(self) -> Path:
        if self.destination_path.exists():
            return self.destination_path
        if self.destination_path.parent.exists():
            return self.destination_path.parent
        return self.destination_path

    def _expected_mount_root(self) -> Optional[Path]:
        parts = self.destination_path.parts
        if len(parts) >= 3 and parts[1] == 'Volumes':
            return Path(parts[0], parts[1], parts[2])
        return None

    def _ensure_destination_ready(self) -> Tuple[bool, Optional[str]]:
        mount_root = self._expected_mount_root()
        if mount_root is not None and not mount_root.exists():
            return False, f"destination mount not available at {mount_root}"
        if mount_root is not None and not os.path.ismount(str(mount_root)):
            return False, f"destination path exists but is not a mounted volume: {mount_root}"

        if self.destination_path.exists():
            if self.destination_path.is_dir():
                return True, None
            return False, f"destination exists but is not a directory: {self.destination_path}"

        parent = self.destination_path.parent
        if not parent.exists() or not parent.is_dir():
            return False, f"destination parent is not available: {parent}"

        try:
            self.destination_path.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            return False, f"could not create destination directory {self.destination_path}: {e}"
        return True, None

    def _destination_available(self) -> bool:
        ready, _ = self._ensure_destination_ready()
        return ready

    def _check_free_space(self, needed_bytes: int) -> Tuple[bool, int]:
        try:
            usage = shutil.disk_usage(self._destination_probe_path())
            return usage.free >= needed_bytes + FREE_SPACE_BUFFER, usage.free
        except Exception:
            return True, 0

    def _wait_if_paused(self):
        while not self.pause_event.is_set() and not self.interrupted:
            time.sleep(0.5)

    def _sanitize_name(self, name: str) -> str:
        cleaned = name.replace('/', '_').replace('\\', '_').strip()
        return cleaned or '_unnamed_'

    def _resolve_local_path(self, entry: dict) -> Path:
        rel = entry['relative_path']
        parts = [self._sanitize_name(p) for p in rel.split(os.sep) if p]
        return self.destination_path.joinpath(*parts)

    def _write_metadata_stub(self, entry: dict, local_path: Path):
        ready, reason = self._ensure_destination_ready()
        if not ready:
            raise RuntimeError(reason)
        part_path = local_path.with_suffix(local_path.suffix + '.part')
        part_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            'type': 'google_drive_metadata_stub',
            'reason': entry.get('note'),
            'file_id': entry['id'],
            'source_name': entry.get('source_name'),
            'local_name': entry.get('name'),
            'drive_relative_path': entry.get('drive_relative_path'),
            'local_relative_path': entry.get('relative_path'),
            'mime_type': entry.get('mime_type'),
            'modified_time': entry.get('modified_time'),
            'shortcut_details': entry.get('shortcut_details'),
            'generated_at': time.time(),
        }
        with open(part_path, 'w', encoding='utf-8') as f:
            json.dump(payload, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(part_path, local_path)
        self._apply_modified_time(local_path, entry.get('modified_time'))

    @staticmethod
    def _modified_time_to_timestamp(modified_time: Optional[str]) -> Optional[int]:
        if not modified_time:
            return None
        try:
            return int(
                datetime.strptime(modified_time, '%Y-%m-%dT%H:%M:%S.%fZ')
                .replace(tzinfo=timezone.utc)
                .timestamp()
            )
        except ValueError:
            try:
                return int(
                    datetime.strptime(modified_time, '%Y-%m-%dT%H:%M:%SZ')
                    .replace(tzinfo=timezone.utc)
                    .timestamp()
                )
            except ValueError:
                return None

    @classmethod
    def _apply_modified_time(cls, path: Path, modified_time: Optional[str]):
        timestamp = cls._modified_time_to_timestamp(modified_time)
        if timestamp is None:
            return
        try:
            os.utime(path, (timestamp, timestamp))
        except OSError:
            return

    @classmethod
    def _path_matches_modified_time(cls, path: Path, modified_time: Optional[str]) -> bool:
        timestamp = cls._modified_time_to_timestamp(modified_time)
        if timestamp is None:
            return True
        try:
            return abs(int(path.stat().st_mtime) - timestamp) <= 1
        except OSError:
            return False

    def _metadata_stub_matches_manifest(self, entry: dict, local_path: Path) -> bool:
        try:
            if local_path.stat().st_size <= 0:
                return False
            with open(local_path, 'r', encoding='utf-8') as f:
                payload = json.load(f)
            if payload.get('type') != 'google_drive_metadata_stub':
                return False
            if payload.get('file_id') != entry.get('id'):
                return False
            if payload.get('modified_time') != entry.get('modified_time'):
                return False
            if payload.get('source_name') != entry.get('source_name'):
                return False
            if payload.get('local_name') != entry.get('name'):
                return False
            return True
        except Exception:
            return False

    # ─────────────────────────── Download + verify ───────────────────────────

    def _verify_file_checksum(self, entry: dict, path: Path) -> Tuple[bool, Optional[str]]:
        if entry.get('sha256'):
            local_sha256 = _hash_of_file(path, 'sha256')
            if local_sha256 != entry['sha256']:
                return False, f"sha256_mismatch: local={local_sha256} drive={entry['sha256']}"
            return True, None
        if entry.get('sha1'):
            local_sha1 = _hash_of_file(path, 'sha1')
            if local_sha1 != entry['sha1']:
                return False, f"sha1_mismatch: local={local_sha1} drive={entry['sha1']}"
            return True, None
        if entry.get('md5'):
            local_md5 = _hash_of_file(path, 'md5')
            if local_md5 != entry['md5']:
                return False, f"md5_mismatch: local={local_md5} drive={entry['md5']}"
            return True, None
        return True, None

    def _ensure_manifest_folders(self):
        for folder in self.manifest_folders:
            local_path = self._resolve_local_path(folder)
            if local_path.exists():
                if local_path.is_dir():
                    continue
                raise RuntimeError(f"folder path is blocked by a file: {local_path}")
            local_path.mkdir(parents=True, exist_ok=True)

    def _register_active(self, entry: dict, info: dict):
        with self.active_files_lock:
            self.active_files[entry['id']] = info

    def _update_active(self, file_id: str, **kw):
        with self.active_files_lock:
            if file_id in self.active_files:
                self.active_files[file_id].update(kw)

    def _clear_active(self, file_id: str):
        with self.active_files_lock:
            self.active_files.pop(file_id, None)

    def _test_chunk_delay(self):
        if TEST_CHUNK_DELAY_SECONDS > 0:
            time.sleep(TEST_CHUNK_DELAY_SECONDS)

    def audit_source_changes(self) -> List[dict]:
        if not self.manifest_page_token:
            self.source_changes = []
            return self.source_changes

        manifest_ids = {entry['id'] for entry in self.manifest}
        scoped_folder_ids = set(self.known_folder_ids)
        page_token = self.manifest_page_token
        changes: List[dict] = []

        while page_token:
            try:
                resp = self.service.changes().list(
                    pageToken=page_token,
                    spaces='drive',
                    pageSize=1000,
                    includeRemoved=True,
                    fields=(
                        'nextPageToken, newStartPageToken, '
                        'changes(fileId, removed, time, file(id, name, mimeType, size, md5Checksum, '
                        'sha1Checksum, sha256Checksum, '
                        'modifiedTime, trashed, parents, shortcutDetails(targetId,targetMimeType,targetResourceKey)))'
                    ),
                ).execute()
            except HttpError as e:
                print(f"⚠ Could not audit Drive changes since manifest: {e}")
                break

            for change in resp.get('changes', []):
                file_meta = change.get('file') or {}
                removed = bool(change.get('removed')) or bool(file_meta.get('trashed'))
                file_id = change.get('fileId')
                parents = file_meta.get('parents', [])
                in_scope = (
                    self.source_folder_id is None
                    or file_id in manifest_ids
                    or file_id in scoped_folder_ids
                    or any(parent_id in scoped_folder_ids for parent_id in parents)
                )
                if not in_scope:
                    continue
                if file_meta.get('mimeType') == 'application/vnd.google-apps.folder' and file_id:
                    scoped_folder_ids.add(file_id)
                if removed:
                    change_type = 'removed'
                elif file_id not in manifest_ids:
                    change_type = 'new'
                else:
                    change_type = 'changed'

                changes.append({
                    'file_id': file_id,
                    'change_type': change_type,
                    'time': change.get('time'),
                    'name': file_meta.get('name'),
                    'mime_type': file_meta.get('mimeType'),
                    'size': int(file_meta.get('size', 0) or 0),
                    'md5': file_meta.get('md5Checksum'),
                    'sha1': file_meta.get('sha1Checksum'),
                    'sha256': file_meta.get('sha256Checksum'),
                    'modified_time': file_meta.get('modifiedTime'),
                    'parents': parents,
                    'removed': removed,
                })

            page_token = resp.get('nextPageToken')
            if not page_token:
                break

        self.source_changes = changes
        return changes

    def _download_binary(self, entry: dict, local_path: Path) -> Tuple[bool, Optional[str]]:
        """Download a binary file with byte-range resume to .part, then atomic rename."""
        ready, reason = self._ensure_destination_ready()
        if not ready:
            return False, f"destination_unavailable: {reason}"
        part_path = local_path.with_suffix(local_path.suffix + '.part')
        existing = part_path.stat().st_size if part_path.exists() else 0
        total = entry['size']

        if total == 0:
            part_path.parent.mkdir(parents=True, exist_ok=True)
            part_path.touch()
            os.replace(part_path, local_path)
            return True, None

        if existing > total:
            part_path.unlink()
            existing = 0

        self._update_active(entry['id'], uploaded=existing, size=total,
                            progress=(existing / total * 100) if total else 0)

        self._refresh_credentials_if_needed()
        url = f"https://www.googleapis.com/drive/v3/files/{entry['id']}?alt=media"
        headers = {'Authorization': f'Bearer {self.credentials.token}'}
        if existing > 0:
            headers['Range'] = f'bytes={existing}-'

        part_path.parent.mkdir(parents=True, exist_ok=True)
        mode = 'ab' if existing > 0 else 'wb'

        try:
            with requests.get(url, headers=headers, stream=True, timeout=300) as r:
                if r.status_code == 416:
                    if part_path.exists() and part_path.stat().st_size == total:
                        pass
                    else:
                        drift = self._describe_source_drift(entry)
                        part_path.unlink(missing_ok=True)
                        if drift:
                            return False, drift
                        return False, "download_mismatch: HTTP 416 with unexpected size; retry from scratch"
                elif r.status_code in (404, 410):
                    drift = self._describe_source_drift(entry)
                    part_path.unlink(missing_ok=True)
                    return False, drift or 'source_missing: item is no longer available in Drive'
                elif r.status_code not in (200, 206):
                    return False, f"HTTP {r.status_code}: {r.text[:200]}"
                else:
                    downloaded = existing
                    chunk_idx = 0
                    with open(part_path, mode) as f:
                        for chunk in r.iter_content(chunk_size=CHUNK_SIZE):
                            if self.interrupted:
                                return False, "interrupted"
                            if not self.pause_event.is_set():
                                self._update_active(entry['id'], status='paused')
                                self._wait_if_paused()
                                self._update_active(entry['id'], status='downloading')
                            ready, reason = self._ensure_destination_ready()
                            if not ready:
                                return False, f"destination_unavailable: {reason}"
                            if not chunk:
                                continue
                            try:
                                f.write(chunk)
                            except OSError as e:
                                ready, reason = self._ensure_destination_ready()
                                if not ready:
                                    return False, f"destination_unavailable: {reason}"
                                return False, f"write error: {e}"
                            downloaded += len(chunk)
                            chunk_idx += 1
                            pct = (downloaded / total * 100) if total else 100
                            self._update_active(
                                entry['id'],
                                uploaded=downloaded,
                                progress=pct,
                                chunk=chunk_idx,
                                status='downloading',
                            )
                            self.time_estimator.update(
                                self.checkpoint.state.get('verified_size', 0) + downloaded,
                                time.time(),
                            )
                            self._test_chunk_delay()
                        try:
                            f.flush()
                            os.fsync(f.fileno())
                        except OSError as e:
                            ready, reason = self._ensure_destination_ready()
                            if not ready:
                                return False, f"destination_unavailable: {reason}"
                            return False, f"write error: {e}"
        except (requests.exceptions.RequestException, ssl.SSLError, socket.error) as e:
            return False, f"network error: {e}"

        if part_path.stat().st_size != total:
            return False, f"size mismatch after download: got {part_path.stat().st_size}, expected {total}"

        self._update_active(entry['id'], status='verifying')
        checksum_ok, checksum_error = self._verify_file_checksum(entry, part_path)
        if not checksum_ok:
            drift = self._describe_source_drift(entry)
            part_path.unlink(missing_ok=True)
            if drift:
                return False, drift
            return False, checksum_error

        try:
            os.replace(part_path, local_path)
        except OSError as e:
            ready, reason = self._ensure_destination_ready()
            if not ready:
                return False, f"destination_unavailable: {reason}"
            return False, f"rename error: {e}"
        self._apply_modified_time(local_path, entry.get('modified_time'))
        return True, None

    def _export_google_doc(self, entry: dict, local_path: Path) -> Tuple[bool, Optional[str]]:
        """Export a Google native doc (no md5 available)."""
        if not entry.get('exportable'):
            return False, f"no export format for {entry['mime_type']}"
        ready, reason = self._ensure_destination_ready()
        if not ready:
            return False, f"destination_unavailable: {reason}"

        export_mime, _ = GOOGLE_EXPORT_MAP[entry['mime_type']]
        part_path = local_path.with_suffix(local_path.suffix + '.part')
        part_path.parent.mkdir(parents=True, exist_ok=True)

        try:
            service = self.get_thread_service()
            request = service.files().export_media(fileId=entry['id'], mimeType=export_mime)
            buf = io.FileIO(part_path, 'wb')
            downloader = MediaIoBaseDownload(buf, request, chunksize=CHUNK_SIZE)
            done = False
            while not done:
                if self.interrupted:
                    buf.close()
                    return False, "interrupted"
                if not self.pause_event.is_set():
                    self._update_active(entry['id'], status='paused')
                    self._wait_if_paused()
                    self._update_active(entry['id'], status='exporting')
                ready, reason = self._ensure_destination_ready()
                if not ready:
                    buf.close()
                    return False, f"destination_unavailable: {reason}"
                try:
                    status, done = downloader.next_chunk()
                except OSError as e:
                    ready, reason = self._ensure_destination_ready()
                    if not ready:
                        buf.close()
                        return False, f"destination_unavailable: {reason}"
                    raise e
                if status:
                    self._update_active(
                        entry['id'],
                        uploaded=status.resumable_progress,
                        size=status.total_size or 0,
                        progress=(status.progress() * 100),
                        status='exporting',
                    )
                self._test_chunk_delay()
            try:
                buf.flush()
                os.fsync(buf.fileno())
            except OSError as e:
                ready, reason = self._ensure_destination_ready()
                if not ready:
                    buf.close()
                    return False, f"destination_unavailable: {reason}"
                return False, f"write error: {e}"
            buf.close()
        except HttpError as e:
            drift = self._describe_source_drift(entry)
            return False, drift or f"export error: {e}"
        except Exception as e:
            return False, f"export error: {e}"

        final_size = part_path.stat().st_size
        try:
            os.replace(part_path, local_path)
        except OSError as e:
            ready, reason = self._ensure_destination_ready()
            if not ready:
                return False, f"destination_unavailable: {reason}"
            return False, f"rename error: {e}"
        entry['size'] = final_size
        self._apply_modified_time(local_path, entry.get('modified_time'))
        return True, None

    def _process_file(self, entry: dict) -> str:
        file_id = entry['id']
        if self.checkpoint.is_done(file_id):
            return self.checkpoint.get_state(file_id)

        local_path = self._resolve_local_path(entry)

        # Already-verified local file? (e.g. from a previous run or re-run)
        if local_path.exists() and not entry.get('is_google_doc'):
            try:
                if local_path.stat().st_size == entry['size']:
                    checksum_ok, _ = self._verify_file_checksum(entry, local_path)
                    if checksum_ok:
                        self.checkpoint.set_state(
                            file_id,
                            STATE_VERIFIED,
                            path=str(local_path),
                            size=entry['size'],
                            name=entry['name'],
                        )
                        return STATE_VERIFIED
            except Exception:
                pass
        elif local_path.exists() and entry.get('metadata_stub'):
            try:
                if not self._metadata_stub_matches_manifest(entry, local_path):
                    raise ValueError("metadata stub does not match manifest")
                self.checkpoint.set_state(
                    file_id,
                    STATE_SKIPPED,
                    path=str(local_path),
                    size=local_path.stat().st_size,
                    name=entry['name'],
                    error=entry.get('note'),
                )
                return STATE_SKIPPED
            except Exception:
                pass
        elif local_path.exists() and entry.get('is_google_doc'):
            try:
                exported_size = local_path.stat().st_size
                if exported_size <= 0:
                    raise ValueError("exported file is empty")
                if not self._path_matches_modified_time(local_path, entry.get('modified_time')):
                    raise ValueError("exported file timestamp does not match manifest")
                self.checkpoint.set_state(
                    file_id,
                    STATE_EXPORTED,
                    path=str(local_path),
                    size=exported_size,
                    name=entry['name'],
                )
                return STATE_EXPORTED
            except Exception:
                pass

        needed = max(entry.get('size', 0), 1024 * 1024)
        ok, free = self._check_free_space(needed)
        if not ok:
            self.checkpoint.set_state(
                file_id, STATE_FAILED,
                name=entry['name'], size=entry.get('size', 0),
                error=f"insufficient free space: {format_size(free)} free, "
                      f"{format_size(needed)} needed",
            )
            return STATE_FAILED

        if not self._destination_available():
            return STATE_PENDING

        self._register_active(entry, {
            'name': entry['name'],
            'size': entry.get('size', 0),
            'uploaded': 0,
            'progress': 0,
            'status': 'starting',
            'chunk': 0,
            'is_google_doc': entry.get('is_google_doc', False),
        })
        self.checkpoint.set_state(
            file_id, STATE_DOWNLOADING, name=entry['name'], size=entry.get('size', 0)
        )

        attempt = 0
        last_err = None
        while attempt < self.max_retries:
            if self.interrupted:
                self._clear_active(file_id)
                return STATE_PENDING
            ready, reason = self._ensure_destination_ready()
            if not ready:
                self._update_active(file_id, status='paused')
                print(f"⚠ {reason} — pausing until destination returns")
                self.pause_event.clear()
                self._wait_if_paused()
                self._update_active(file_id, status='starting')
                continue
            try:
                if entry.get('metadata_stub'):
                    self._write_metadata_stub(entry, local_path)
                    ok, err = True, None
                elif entry.get('is_google_doc'):
                    ok, err = self._export_google_doc(entry, local_path)
                else:
                    ok, err = self._download_binary(entry, local_path)
            except Exception as e:
                ok, err = False, f"unexpected error: {e}"
            if ok:
                if entry.get('metadata_stub'):
                    self.checkpoint.set_state(
                        file_id,
                        STATE_SKIPPED,
                        path=str(local_path),
                        size=local_path.stat().st_size if local_path.exists() else 0,
                        name=entry['name'],
                        error=entry.get('note'),
                    )
                    self._clear_active(file_id)
                    return STATE_SKIPPED
                if entry.get('is_google_doc'):
                    self.checkpoint.set_state(
                        file_id, STATE_EXPORTED,
                        path=str(local_path), size=entry.get('size', 0),
                        name=entry['name'],
                    )
                    self._clear_active(file_id)
                    return STATE_EXPORTED
                self.checkpoint.set_state(
                    file_id, STATE_VERIFIED,
                    path=str(local_path), size=entry.get('size', 0),
                    name=entry['name'],
                )
                self._clear_active(file_id)
                return STATE_VERIFIED

            if err and str(err).startswith('destination_unavailable:'):
                self._update_active(file_id, status='paused')
                print(f"⚠ {err.removeprefix('destination_unavailable: ')} — pausing until destination returns")
                self.pause_event.clear()
                self._wait_if_paused()
                self._update_active(file_id, status='starting')
                continue

            last_err = err
            attempt += 1
            if attempt < self.max_retries:
                delay = self.retry_delay_base ** attempt + random.uniform(0, 1)
                print(f"   retry {attempt}/{self.max_retries} for {entry['name']} in {delay:.1f}s: {err}")
                time.sleep(delay)

        final_state = STATE_CORRUPT if (
            last_err and str(last_err).startswith(('md5_mismatch:', 'sha1_mismatch:', 'sha256_mismatch:'))
        ) else STATE_FAILED
        self.checkpoint.set_state(
            file_id, final_state,
            name=entry['name'], size=entry.get('size', 0), error=last_err,
        )
        self._clear_active(file_id)
        return final_state

    def download_all(self):
        if not self.manifest:
            self.build_manifest()

        self.checkpoint.reset_in_progress()

        ready, reason = self._ensure_destination_ready()
        if not ready:
            print(f"⚠ {reason}")
            print("   Connect the destination drive and resume/restart.")
            self.pause_event.clear()
            self._wait_if_paused()
            ready, reason = self._ensure_destination_ready()
            if not ready:
                raise RuntimeError(reason)
        self._ensure_manifest_folders()

        print(f"📥 Downloading to: {self.destination_path}")
        print(f"   Files in manifest: {len(self.manifest)}")
        print(f"   Total size:        {format_size(self.total_manifest_size)}")

        remaining = [e for e in self.manifest if not self.checkpoint.is_done(e['id'])]
        print(f"   Remaining to process: {len(remaining)}")
        print("=" * 60)

        for i, entry in enumerate(remaining, 1):
            if self.interrupted:
                break
            self._wait_if_paused()
            if not self._destination_available():
                print(f"⚠ Destination {self.destination_path} not available — pausing")
                self.pause_event.clear()
                self._wait_if_paused()
            try:
                result = self._process_file(entry)
            except Exception as e:
                print(f"✗ Unexpected error on {entry['name']}: {e}")
                self.checkpoint.set_state(
                    entry['id'], STATE_FAILED,
                    name=entry['name'], size=entry.get('size', 0), error=str(e),
                )
                result = STATE_FAILED

            if i % 10 == 0 or result in (STATE_CORRUPT, STATE_FAILED):
                with self.checkpoint.lock:
                    v = self.checkpoint.state['verified_count']
                    c = self.checkpoint.state['corrupt_count']
                    f = self.checkpoint.state['failed_count']
                print(f"   [{i}/{len(remaining)}] {result}: {entry['name']} "
                      f"(verified={v}, corrupt={c}, failed={f})")

        self.print_final_report()

    def verify_only(self):
        """Re-check every already-downloaded file's MD5 against the manifest."""
        if not self.manifest:
            self.build_manifest()
        ready, reason = self._ensure_destination_ready()
        if not ready:
            raise RuntimeError(f"verify-only requires the destination drive to be mounted: {reason}")
        print("🔎 Verify-only mode: re-checking MD5 of every downloaded file")
        checked = 0
        fixed = 0
        broken = 0
        self.folder_verification_problems = []
        for entry in self.manifest:
            local_path = self._resolve_local_path(entry)
            if not local_path.exists():
                if self.checkpoint.get_state(entry['id']) in (STATE_VERIFIED, STATE_EXPORTED, STATE_SKIPPED):
                    broken += 1
                    self.checkpoint.set_state(
                        entry['id'],
                        STATE_FAILED,
                        name=entry['name'],
                        size=entry.get('size', 0),
                        error="verify-only: missing local file",
                    )
                continue
            if entry.get('metadata_stub'):
                checked += 1
                try:
                    if not self._metadata_stub_matches_manifest(entry, local_path):
                        broken += 1
                        self.checkpoint.set_state(
                            entry['id'],
                            STATE_FAILED,
                            name=entry['name'],
                            size=0,
                            error="verify-only: metadata stub does not match manifest",
                        )
                        continue
                    if self.checkpoint.get_state(entry['id']) != STATE_SKIPPED:
                        self.checkpoint.set_state(
                            entry['id'],
                            STATE_SKIPPED,
                            path=str(local_path),
                            size=local_path.stat().st_size,
                            name=entry['name'],
                            error=entry.get('note'),
                        )
                        fixed += 1
                except Exception as e:
                    broken += 1
                    self.checkpoint.set_state(
                        entry['id'],
                        STATE_FAILED,
                        name=entry['name'],
                        size=0,
                        error=f"verify-only: invalid metadata stub ({e})",
                    )
                continue
            if entry.get('is_google_doc'):
                checked += 1
                try:
                    if local_path.stat().st_size <= 0:
                        broken += 1
                        self.checkpoint.set_state(
                            entry['id'],
                            STATE_FAILED,
                            name=entry['name'],
                            size=0,
                            error="verify-only: exported file is empty",
                        )
                    elif not self._path_matches_modified_time(local_path, entry.get('modified_time')):
                        broken += 1
                        self.checkpoint.set_state(
                            entry['id'],
                            STATE_FAILED,
                            name=entry['name'],
                            size=local_path.stat().st_size,
                            error="verify-only: exported file timestamp does not match manifest",
                        )
                    elif self.checkpoint.get_state(entry['id']) != STATE_EXPORTED:
                        self.checkpoint.set_state(
                            entry['id'],
                            STATE_EXPORTED,
                            path=str(local_path),
                            size=local_path.stat().st_size,
                            name=entry['name'],
                        )
                        fixed += 1
                except Exception as e:
                    broken += 1
                    self.checkpoint.set_state(
                        entry['id'],
                        STATE_FAILED,
                        name=entry['name'],
                        size=0,
                        error=f"verify-only: could not inspect exported file ({e})",
                    )
                continue
            checked += 1
            try:
                if local_path.stat().st_size != entry['size']:
                    broken += 1
                    self.checkpoint.set_state(
                        entry['id'], STATE_CORRUPT,
                        name=entry['name'], size=entry.get('size', 0),
                        error="verify-only: size mismatch",
                    )
                    continue
                checksum_ok, checksum_error = self._verify_file_checksum(entry, local_path)
                if checksum_ok:
                    if self.checkpoint.get_state(entry['id']) != STATE_VERIFIED:
                        self.checkpoint.set_state(
                            entry['id'], STATE_VERIFIED,
                            path=str(local_path), size=entry['size'],
                            name=entry['name'],
                        )
                        fixed += 1
                else:
                    broken += 1
                    self.checkpoint.set_state(
                        entry['id'], STATE_CORRUPT,
                        name=entry['name'], size=entry.get('size', 0),
                        error=f"verify-only: {checksum_error}",
                    )
            except Exception as e:
                broken += 1
                print(f"⚠ Could not verify {local_path}: {e}")

        for folder in self.manifest_folders:
            checked += 1
            local_path = self._resolve_local_path(folder)
            if not local_path.exists():
                broken += 1
                self.folder_verification_problems.append({
                    'folder_id': folder.get('id'),
                    'source_name': folder.get('source_name'),
                    'drive_relative_path': folder.get('drive_relative_path'),
                    'local_relative_path': folder.get('relative_path'),
                    'error': 'verify-only: folder missing',
                })
                continue
            if not local_path.is_dir():
                broken += 1
                self.folder_verification_problems.append({
                    'folder_id': folder.get('id'),
                    'source_name': folder.get('source_name'),
                    'drive_relative_path': folder.get('drive_relative_path'),
                    'local_relative_path': folder.get('relative_path'),
                    'error': 'verify-only: expected folder but found file',
                })
        print(f"✓ Verify-only done: checked={checked}, newly_verified={fixed}, broken={broken}")

    def write_report(self):
        source_changes = self.source_changes if self.source_changes else self.audit_source_changes()
        source_change_summary = {
            'new': sum(1 for change in source_changes if change.get('change_type') == 'new'),
            'changed': sum(1 for change in source_changes if change.get('change_type') == 'changed'),
            'removed': sum(1 for change in source_changes if change.get('change_type') == 'removed'),
        }
        manifest_index = {entry['id']: entry for entry in self.manifest}
        folder_problems = list(self.folder_verification_problems)
        with self.checkpoint.lock:
            state = self.checkpoint.state
            problems = []
            for fid, entry in state['files'].items():
                if entry.get('state') in (STATE_CORRUPT, STATE_FAILED):
                    manifest_entry = manifest_index.get(fid, {})
                    problems.append({
                        'file_id': fid,
                        'name': entry.get('name'),
                        'source_name': manifest_entry.get('source_name'),
                        'state': entry.get('state'),
                        'size': entry.get('size', 0),
                        'path': entry.get('path'),
                        'drive_relative_path': manifest_entry.get('drive_relative_path'),
                        'local_relative_path': manifest_entry.get('relative_path'),
                        'error': entry.get('error'),
                        'updated_at': entry.get('updated_at'),
                    })
            report = {
                'generated_at': time.time(),
                'destination': str(self.destination_path),
                'manifest_file': MANIFEST_FILE,
                'checkpoint_file': CHECKPOINT_FILE,
                'manifest_built_at': self.manifest_built_at,
                'manifest_page_token': self.manifest_page_token,
                'summary': {
                    'total_files': state['total_files'],
                    'total_size': state['total_size'],
                    'verified_count': state['verified_count'],
                    'verified_size': state['verified_size'],
                    'exported_count': state['exported_count'],
                    'corrupt_count': state['corrupt_count'],
                    'failed_count': state['failed_count'],
                    'skipped_count': state['skipped_count'],
                    'remaining_count': max(
                        0,
                        state['total_files']
                        - state['verified_count']
                        - state['exported_count']
                        - state['corrupt_count']
                        - state['failed_count']
                        - state['skipped_count'],
                    ),
                },
                'source_changes_since_snapshot_start': {
                    'summary': source_change_summary,
                    'changes': source_changes,
                },
                'folder_verification': {
                    'folder_count': len(self.manifest_folders),
                    'problems': folder_problems,
                },
                'problems': problems,
            }
        with open(REPORT_FILE, 'w') as f:
            json.dump(report, f, indent=2)

    def print_final_report(self):
        with self.checkpoint.lock:
            s = self.checkpoint.state
            total = s['total_files']
            v = s['verified_count']
            e = s['exported_count']
            c = s['corrupt_count']
            fl = s['failed_count']
            sk = s['skipped_count']
        print("=" * 60)
        print("📊 DOWNLOAD REPORT")
        print(f"   Total files in manifest: {total}")
        print(f"   ✓ Verified (MD5 ok):    {v}")
        print(f"   ✓ Exported (Google doc): {e}")
        print(f"   ✗ Corrupt (md5 failed): {c}")
        print(f"   ✗ Failed (other):       {fl}")
        print(f"   – Skipped:              {sk}")
        print(f"   ? Remaining:            {max(0, total - v - e - c - fl - sk)}")
        print("=" * 60)
        self.write_report()
        print(f"   Report file:            {REPORT_FILE}")
        if self.source_changes:
            new_count = sum(1 for change in self.source_changes if change.get('change_type') == 'new')
            changed_count = sum(1 for change in self.source_changes if change.get('change_type') == 'changed')
            removed_count = sum(1 for change in self.source_changes if change.get('change_type') == 'removed')
            print(
                f"   Drive changes since snapshot start: new={new_count}, "
                f"changed={changed_count}, removed={removed_count}"
            )
        if self.folder_verification_problems:
            print(f"   Folder verification problems: {len(self.folder_verification_problems)}")

        problems = []
        with self.checkpoint.lock:
            for fid, entry in self.checkpoint.state['files'].items():
                if entry.get('state') in (STATE_CORRUPT, STATE_FAILED):
                    problems.append((fid, entry))
        if problems:
            print(f"⚠ {len(problems)} files need attention:")
            for fid, entry in problems[:20]:
                print(f"   [{entry.get('state')}] {entry.get('name')} — {entry.get('error', '')}")
            if len(problems) > 20:
                print(f"   ... and {len(problems) - 20} more (see checkpoint)")


def main(argv=None):
    import argparse

    parser = argparse.ArgumentParser(
        description="Google Drive bulk downloader with MD5 verification and resume."
    )
    parser.add_argument('--destination', default=DEFAULT_DOWNLOAD_DESTINATION,
                        help=f'Local destination directory (default: {DEFAULT_DOWNLOAD_DESTINATION})')
    parser.add_argument('--source-id', default=None,
                        help='Drive folder ID to download (default: entire My Drive)')
    parser.add_argument('--manifest-only', action='store_true',
                        help='Only build/update the manifest, do not download')
    parser.add_argument('--verify-only', action='store_true',
                        help='Re-verify MD5 of already-downloaded files')
    parser.add_argument('--rebuild-manifest', action='store_true',
                        help='Force rebuild the manifest')
    parser.add_argument('--reset', action='store_true',
                        help='Reset checkpoint and start fresh')
    args = parser.parse_args(argv)

    downloader = GoogleDriveDownloader(
        destination_path=args.destination,
        source_folder_id=args.source_id,
    )
    if args.reset:
        downloader.checkpoint.reset()
        if os.path.exists(MANIFEST_FILE):
            os.remove(MANIFEST_FILE)
        print("✓ Reset checkpoint and manifest")

    downloader.authenticate()
    downloader.build_manifest(force=args.rebuild_manifest)

    if args.manifest_only:
        return
    if args.verify_only:
        downloader.verify_only()
        downloader.print_final_report()
        return
    downloader.download_all()


if __name__ == '__main__':
    main()
