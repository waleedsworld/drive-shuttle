#!/usr/bin/env python3
"""
Google Drive Downloader with Flask Web UI.

Provides a resumable backup dashboard for pulling all of My Drive to
a local backup folder with manifest, verification, and checkpoint status.
"""

import json
import os
import pickle
import shutil
import threading
import time
import traceback
from pathlib import Path
from typing import Dict, Optional

import psutil
from flask import Flask, jsonify, render_template, request
from flask_cors import CORS

from download_from_drive import (
    CHECKPOINT_FILE,
    MANIFEST_FILE,
    REPORT_FILE,
    GoogleDriveDownloader,
)

DEFAULT_DESTINATION = os.environ.get('DOWNLOAD_DEFAULT_DESTINATION', './drive-shuttle-backup')
DEFAULT_SOURCE_ID = None
DEFAULT_PORT = int(os.environ.get('DOWNLOAD_WEB_PORT', '5002'))

app = Flask(__name__)
CORS(app)

downloader_instance: Optional[GoogleDriveDownloader] = None
monitor_instance = None
download_thread = None
pause_event = threading.Event()
pause_event.set()
error_message = None
error_lock = threading.Lock()
current_destination = DEFAULT_DESTINATION
current_source_id = DEFAULT_SOURCE_ID


def normalize_source_id(source_id: Optional[str]) -> str:
    return source_id or 'root'


def resolved_destination(destination: str) -> str:
    return str(Path(destination).resolve())


def mount_root_for_destination(destination: str) -> Optional[str]:
    target = Path(destination)
    parts = target.parts
    if len(parts) >= 3 and parts[1] == 'Volumes':
        return str(Path(parts[0], parts[1], parts[2]))
    return None


def format_size(size_bytes: float) -> str:
    for unit in ['B', 'KB', 'MB', 'GB', 'TB']:
        if size_bytes < 1024.0:
            return f"{size_bytes:.2f} {unit}"
        size_bytes /= 1024.0
    return f"{size_bytes:.2f} PB"


def resolve_probe_path(destination: str) -> Path:
    target = Path(destination)
    if target.exists():
        return target
    if target.parent.exists():
        return target.parent
    mount_root = mount_root_for_destination(destination)
    if mount_root:
        return Path(mount_root)
    return target.parent


def is_destination_ready(destination: str) -> bool:
    target = Path(destination)
    parts = target.parts
    if len(parts) >= 3 and parts[1] == 'Volumes':
        mount_root = Path(parts[0], parts[1], parts[2])
        if not mount_root.exists() or not os.path.ismount(str(mount_root)):
            return False
    probe = resolve_probe_path(destination)
    return probe.exists() and probe.is_dir()


def load_persisted_stats(destination: str = DEFAULT_DESTINATION, source_id: Optional[str] = DEFAULT_SOURCE_ID) -> Dict:
    requested_source_id = normalize_source_id(source_id)
    destination = resolved_destination(destination)
    stats = {
        'total_files': 0,
        'total_size': 0,
        'verified': 0,
        'verified_size': 0,
        'exported': 0,
        'corrupt': 0,
        'failed': 0,
        'skipped': 0,
        'remaining': 0,
        'active': 0,
        'downloaded_size': 0,
        'current_speed': 0.0,
        'eta': None,
        'active_files': [],
        'ram_usage': 0.0,
        'cpu_usage': 0.0,
        'network_received': 0,
        'is_paused': False,
        'is_running': False,
        'pause_reason': '',
        'start_time': None,
        'elapsed_time': 0.0,
        'free_space': None,
        'drive_available': is_destination_ready(destination),
        'current_destination': destination,
        'current_source_id': source_id,
        'mount_root': mount_root_for_destination(destination),
        'mode': 'idle',
        'phase': 'idle',
        'manifest_exists': os.path.exists(MANIFEST_FILE),
        'checkpoint_exists': os.path.exists(CHECKPOINT_FILE),
        'report_exists': os.path.exists(REPORT_FILE),
    }

    if os.path.exists(MANIFEST_FILE):
        try:
            with open(MANIFEST_FILE, 'r') as f:
                manifest = json.load(f)
            manifest_source_id = manifest.get('source_folder_id')
            if manifest_source_id is None:
                if requested_source_id == 'root':
                    manifest_source_id = 'root' if manifest.get('root_name') == 'My Drive' else manifest.get('root_id')
                else:
                    manifest_source_id = manifest.get('root_id')
            if manifest_source_id == requested_source_id:
                stats['total_files'] = manifest.get('total_files', 0)
                stats['total_size'] = manifest.get('total_size', 0)
                stats['phase'] = 'manifest_ready'
        except Exception:
            pass

    if os.path.exists(CHECKPOINT_FILE):
        try:
            with open(CHECKPOINT_FILE, 'rb') as f:
                checkpoint = pickle.load(f)
            checkpoint_source_id = checkpoint.get('requested_source_id')
            checkpoint_destination = checkpoint.get('destination_path')
            if checkpoint_source_id == requested_source_id and checkpoint_destination == destination:
                stats['verified'] = checkpoint.get('verified_count', 0)
                stats['verified_size'] = checkpoint.get('verified_size', 0)
                stats['exported'] = checkpoint.get('exported_count', 0)
                stats['corrupt'] = checkpoint.get('corrupt_count', 0)
                stats['failed'] = checkpoint.get('failed_count', 0)
                stats['skipped'] = checkpoint.get('skipped_count', 0)
                stats['start_time'] = checkpoint.get('start_time')
                stats['total_files'] = max(stats['total_files'], checkpoint.get('total_files', 0))
                stats['total_size'] = max(stats['total_size'], checkpoint.get('total_size', 0))
        except Exception:
            pass

    accounted = (
        stats['verified']
        + stats['exported']
        + stats['corrupt']
        + stats['failed']
        + stats['skipped']
    )
    stats['remaining'] = max(0, stats['total_files'] - accounted)
    stats['downloaded_size'] = stats['verified_size']

    probe = resolve_probe_path(destination)
    if probe.exists():
        try:
            stats['free_space'] = shutil.disk_usage(probe).free
        except OSError:
            stats['free_space'] = None

    if stats['start_time']:
        stats['elapsed_time'] = max(0.0, time.time() - stats['start_time'])

    return stats


class DownloadMonitor:
    """Maps downloader + checkpoint state into UI-friendly stats."""

    def __init__(self, downloader: GoogleDriveDownloader):
        self.downloader = downloader
        self.stats = load_persisted_stats(str(downloader.destination_path), downloader.source_folder_id)
        self.stats['current_destination'] = str(downloader.destination_path)
        self.stats['current_source_id'] = downloader.source_folder_id
        self.stats['mount_root'] = mount_root_for_destination(str(downloader.destination_path))
        self.process = psutil.Process()
        self.net_start = psutil.net_io_counters()
        self.last_net = self.net_start
        self.last_net_time = time.time()
        self.smooth_speed = 0.0

    def _set_drive_pause_if_needed(self, drive_available: bool, probe: Path):
        if not drive_available and self.stats.get('is_running'):
            if self.downloader.pause_event.is_set():
                self.downloader.pause_event.clear()
            self.stats['is_paused'] = True
            self.stats['pause_reason'] = (
                f"Destination drive missing — reconnect {probe} and resume."
            )
            with self.downloader.active_files_lock:
                for info in self.downloader.active_files.values():
                    info['status'] = 'paused'
        elif drive_available and self.stats.get('pause_reason', '').startswith('Destination drive missing'):
            if self.downloader.pause_event.is_set():
                self.stats['pause_reason'] = ''

    def update_stats(self):
        probe = resolve_probe_path(str(self.downloader.destination_path))
        drive_available = is_destination_ready(str(self.downloader.destination_path))
        self._set_drive_pause_if_needed(drive_available, probe)

        try:
            self.stats['ram_usage'] = self.process.memory_info().rss / (1024 * 1024 * 1024)
            self.stats['cpu_usage'] = self.process.cpu_percent(interval=0.05)
        except Exception:
            pass

        try:
            net_io = psutil.net_io_counters()
            self.stats['network_received'] = (
                net_io.bytes_recv - self.net_start.bytes_recv
            ) / (1024 * 1024 * 1024)
            dt = time.time() - self.last_net_time
            if dt > 0:
                current_speed = (net_io.bytes_recv - self.last_net.bytes_recv) / dt
                if self.smooth_speed > 0:
                    self.smooth_speed = self.smooth_speed * 0.7 + current_speed * 0.3
                else:
                    self.smooth_speed = current_speed
            self.last_net = net_io
            self.last_net_time = time.time()
        except Exception:
            pass

        self.stats['drive_available'] = drive_available
        self.stats['mount_root'] = mount_root_for_destination(str(self.downloader.destination_path))
        try:
            self.stats['free_space'] = shutil.disk_usage(probe).free
        except OSError:
            self.stats['free_space'] = None

        with self.downloader.checkpoint.lock:
            state = self.downloader.checkpoint.state
            self.stats['verified'] = state.get('verified_count', 0)
            self.stats['verified_size'] = state.get('verified_size', 0)
            self.stats['exported'] = state.get('exported_count', 0)
            self.stats['corrupt'] = state.get('corrupt_count', 0)
            self.stats['failed'] = state.get('failed_count', 0)
            self.stats['skipped'] = state.get('skipped_count', 0)
            self.stats['total_files'] = max(
                self.stats.get('total_files', 0),
                state.get('total_files', 0),
            )
            self.stats['total_size'] = max(
                self.stats.get('total_size', 0),
                state.get('total_size', 0),
            )
            self.stats['start_time'] = state.get('start_time')

        partial_bytes = 0
        active_files = []
        with self.downloader.active_files_lock:
            for file_id, info in self.downloader.active_files.items():
                partial_bytes += info.get('uploaded', 0)
                active_files.append({
                    'id': file_id,
                    'name': info.get('name', ''),
                    'size': info.get('size', 0),
                    'uploaded': info.get('uploaded', 0),
                    'progress': info.get('progress', 0),
                    'status': info.get('status', 'starting'),
                    'chunk': info.get('chunk', 0),
                    'is_google_doc': info.get('is_google_doc', False),
                })

        self.stats['active_files'] = active_files
        self.stats['active'] = len(active_files)
        self.stats['downloaded_size'] = self.stats['verified_size'] + partial_bytes

        accounted = (
            self.stats['verified']
            + self.stats['exported']
            + self.stats['corrupt']
            + self.stats['failed']
            + self.stats['skipped']
        )
        self.stats['remaining'] = max(0, self.stats['total_files'] - accounted)
        self.stats['current_speed'] = max(
            self.smooth_speed,
            self.downloader.time_estimator.get_current_speed(),
        )

        if self.stats['current_speed'] > 0 and self.stats['total_size'] > 0:
            remaining_bytes = max(0, self.stats['total_size'] - self.stats['downloaded_size'])
            self.stats['eta'] = remaining_bytes / self.stats['current_speed']
        else:
            self.stats['eta'] = None

        if self.stats.get('start_time'):
            self.stats['elapsed_time'] = max(0.0, time.time() - self.stats['start_time'])
        else:
            self.stats['elapsed_time'] = 0.0

        self.stats['is_paused'] = not self.downloader.pause_event.is_set()
        self.stats['manifest_exists'] = os.path.exists(MANIFEST_FILE)
        self.stats['checkpoint_exists'] = os.path.exists(CHECKPOINT_FILE)
        self.stats['report_exists'] = os.path.exists(REPORT_FILE)

    def get_stats(self) -> Dict:
        self.update_stats()
        return self.stats.copy()


def _ensure_start_time(downloader: GoogleDriveDownloader):
    with downloader.checkpoint.lock:
        if downloader.checkpoint.state.get('start_time') is None:
            downloader.checkpoint.state['start_time'] = time.time()
            downloader.checkpoint.save()


def _start_job(
    mode: str,
    force_manifest: bool = False,
    destination: str = DEFAULT_DESTINATION,
    source_id: Optional[str] = DEFAULT_SOURCE_ID,
):
    global downloader_instance, monitor_instance, download_thread, error_message, current_destination, current_source_id

    if download_thread and download_thread.is_alive():
        return False, 'A download job is already running.'

    pause_event.set()
    with error_lock:
        error_message = None

    current_destination = destination
    current_source_id = source_id
    downloader_instance = GoogleDriveDownloader(
        destination_path=destination,
        source_folder_id=source_id,
        pause_event=pause_event,
    )
    monitor_instance = DownloadMonitor(downloader_instance)
    monitor_instance.stats['is_running'] = True
    monitor_instance.stats['mode'] = mode
    monitor_instance.stats['phase'] = 'queued'

    def worker():
        global error_message
        try:
            monitor_instance.stats['phase'] = 'authenticating'
            downloader_instance.authenticate()
            _ensure_start_time(downloader_instance)

            if mode in ('download', 'verify', 'manifest'):
                monitor_instance.stats['phase'] = 'building_manifest'
                downloader_instance.build_manifest(force=force_manifest)
                monitor_instance.stats['total_files'] = len(downloader_instance.manifest)
                monitor_instance.stats['total_size'] = downloader_instance.total_manifest_size

            if mode == 'download':
                monitor_instance.stats['phase'] = 'downloading'
                downloader_instance.download_all()
                monitor_instance.stats['phase'] = 'completed'
            elif mode == 'verify':
                monitor_instance.stats['phase'] = 'verifying'
                downloader_instance.verify_only()
                downloader_instance.print_final_report()
                monitor_instance.stats['phase'] = 'completed'
            else:
                monitor_instance.stats['phase'] = 'manifest_ready'

            monitor_instance.stats['is_running'] = False
            if not pause_event.is_set():
                monitor_instance.stats['is_paused'] = True
        except Exception as exc:
            error_trace = traceback.format_exc()
            print(error_trace)
            monitor_instance.stats['is_running'] = False
            monitor_instance.stats['phase'] = 'error'
            with error_lock:
                error_message = f'{exc}'

    download_thread = threading.Thread(target=worker, daemon=True)
    download_thread.start()
    return True, f'{mode.replace("_", " ").title()} started.'


@app.route('/')
def index():
    return render_template('download_ui.html')


@app.route('/api/start', methods=['POST'])
def start_download():
    data = request.get_json(silent=True) or {}
    rebuild_manifest = bool(data.get('rebuild_manifest', False))
    destination = data.get('destination', current_destination or DEFAULT_DESTINATION)
    source_id = data.get('source_id', current_source_id)
    success, message = _start_job('download', force_manifest=rebuild_manifest, destination=destination, source_id=source_id)
    return jsonify({'success': success, 'message': message})


@app.route('/api/verify', methods=['POST'])
def start_verify():
    data = request.get_json(silent=True) or {}
    destination = data.get('destination', current_destination or DEFAULT_DESTINATION)
    source_id = data.get('source_id', current_source_id)
    success, message = _start_job('verify', force_manifest=False, destination=destination, source_id=source_id)
    return jsonify({'success': success, 'message': message})


@app.route('/api/rebuild_manifest', methods=['POST'])
def rebuild_manifest():
    data = request.get_json(silent=True) or {}
    destination = data.get('destination', current_destination or DEFAULT_DESTINATION)
    source_id = data.get('source_id', current_source_id)
    success, message = _start_job('manifest', force_manifest=True, destination=destination, source_id=source_id)
    return jsonify({'success': success, 'message': message})


@app.route('/api/pause', methods=['POST'])
def pause_download():
    if download_thread is None or not download_thread.is_alive():
        return jsonify({'success': False, 'message': 'No active job to pause.'})
    if not pause_event.is_set():
        return jsonify({'success': False, 'message': 'Already paused.'})

    pause_event.clear()
    if downloader_instance:
        with downloader_instance.active_files_lock:
            for info in downloader_instance.active_files.values():
                info['status'] = 'paused'
    return jsonify({'success': True, 'message': 'Download paused.'})


@app.route('/api/resume', methods=['POST'])
def resume_download():
    if download_thread is None or not download_thread.is_alive():
        return jsonify({'success': False, 'message': 'No active job to resume.'})
    if pause_event.is_set():
        return jsonify({'success': False, 'message': 'Already running.'})

    pause_event.set()
    if monitor_instance and monitor_instance.stats.get('pause_reason', '').startswith('Destination drive missing'):
        monitor_instance.stats['pause_reason'] = ''
    return jsonify({'success': True, 'message': 'Download resumed.'})


@app.route('/api/stats', methods=['GET'])
def get_stats():
    global error_message, current_destination, current_source_id

    if monitor_instance:
        stats = monitor_instance.get_stats()
    else:
        stats = load_persisted_stats(current_destination or DEFAULT_DESTINATION, current_source_id)

    with error_lock:
        stats['error'] = error_message

    return jsonify(stats)


def main():
    print('=' * 60)
    print('Google Drive Downloader - Web UI')
    print('=' * 60)
    print(f'Starting server on http://localhost:{DEFAULT_PORT}')
    print('=' * 60)
    app.run(host='0.0.0.0', port=DEFAULT_PORT, debug=False, threaded=True)


if __name__ == '__main__':
    main()
