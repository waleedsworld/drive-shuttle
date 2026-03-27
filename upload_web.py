#!/usr/bin/env python3
"""
Google Drive Uploader with Flask Web UI
Provides REST API for real-time monitoring, auto-pause, and detailed statistics
"""

from flask import Flask, render_template, jsonify, request
from flask_cors import CORS
import threading
import time
import psutil
import os
from pathlib import Path
from typing import Dict, Optional
from upload_to_drive import GoogleDriveUploader, DEFAULT_UPLOAD_ROOT_NAME
import traceback

app = Flask(__name__)
CORS(app)  # Enable CORS for all routes

DEFAULT_SOURCE_PATH = os.environ.get("UPLOAD_SOURCE_PATH", "/Volumes/SourceDrive")
DEFAULT_PORT = int(os.environ.get("UPLOAD_WEB_PORT", "5001"))
DEFAULT_RECOVERY_FOLDER_NAME = os.environ.get("UPLOAD_RECOVERY_FOLDER_NAME", "recovery")

# Global state
uploader_instance = None
monitor_instance = None
upload_thread = None
pause_event = threading.Event()
pause_event.set()  # Start unpaused
error_message = None
error_lock = threading.Lock()
monitoring_active = False
current_source_path = DEFAULT_SOURCE_PATH
current_destination_folder_id = None
current_root_folder_name = DEFAULT_UPLOAD_ROOT_NAME
current_recovery_folder_name = DEFAULT_RECOVERY_FOLDER_NAME


class UploadMonitor:
    """Monitors upload progress and system resources for REST API display."""
    
    def __init__(self, uploader: GoogleDriveUploader):
        self.uploader = uploader
        self.stats = {
            'total_files': 0,        # absolute total found on disk
            'completed': 0,           # absolute completed (from checkpoint)
            'remaining': 0,           # total_files - completed
            'active': 0,              # currently uploading
            'uploaded_size': 0,       # bytes uploaded so far (completed + in-progress)
            'total_size': 0,          # total bytes to upload
            'current_speed': 0.0,
            'eta': None,
            'active_files': [],
            'failed_files': [],
            'ram_usage': 0.0,
            'cpu_usage': 0.0,
            'network_sent': 0,
            'is_paused': False,
            'is_running': False,
            'start_time': None,
            'elapsed_time': 0.0,
            'pause_reason': '',
            'drive_available': True,
            'current_source_path': str(uploader.source_path),
            'current_destination_folder_id': uploader.destination_folder_id,
            'current_root_folder_name': uploader.root_folder_name,
        }
        self.net_io_start = psutil.net_io_counters()
        self.last_net_io = psutil.net_io_counters()
        self.last_net_time = time.time()
        self.smooth_speed = 0.0  # Smoothed network speed (bytes/sec)
        self.process = psutil.Process()
        # Snapshot at session start (set once, never changes)
        self._session_start_uploaded = 0
        self._session_start_completed = 0
    
    def update_stats(self):
        """Update statistics from uploader and system."""
        drive_path = str(self.uploader.source_path)
        
        try:
            # Check if drive is available
            drive_available = os.path.exists(drive_path) and os.path.isdir(drive_path)
            
            if not drive_available and hasattr(self.uploader, 'pause_event'):
                # Auto-pause if drive is not available
                if self.uploader.pause_event.is_set():
                    self.uploader.pause_event.clear()
                    self.stats['is_paused'] = True
                    self.stats['pause_reason'] = f"Drive ejected — source path missing at {drive_path}"
                    with self.uploader.active_files_lock:
                        for fp in self.uploader.active_files:
                            self.uploader.active_files[fp]['status'] = 'error'
                elif not self.uploader.pause_event.is_set():
                    self.stats['is_paused'] = True
                    self.stats['pause_reason'] = f"Drive ejected — waiting for {drive_path}"
            elif drive_available:
                # Drive is back / was never gone — clear any drive-related pause reason
                if self.stats.get('pause_reason', '').startswith('Drive ejected'):
                    self.stats['pause_reason'] = ''
            
            # Update system stats
            self.stats['ram_usage'] = self.process.memory_info().rss / (1024 * 1024 * 1024)  # GB
            self.stats['cpu_usage'] = self.process.cpu_percent(interval=0.1)
            
            # Network stats
            net_io = psutil.net_io_counters()
            if self.net_io_start:
                self.stats['network_sent'] = (net_io.bytes_sent - self.net_io_start.bytes_sent) / (1024 * 1024 * 1024)  # GB
            
            # Store drive status
            self.stats['drive_available'] = drive_available
            self.stats['current_source_path'] = drive_path
            self.stats['current_destination_folder_id'] = self.uploader.destination_folder_id
            self.stats['current_root_folder_name'] = self.uploader.root_folder_name
            
            # ── File counts (absolute, from checkpoint + file list) ──
            completed_bytes = 0
            in_progress_bytes = 0
            completed_count = 0
            
            if hasattr(self.uploader, 'checkpoint'):
                checkpoint = self.uploader.checkpoint
                with checkpoint.lock:
                    completed_count = checkpoint.state.get('processed_files', 0)
                    completed_bytes = checkpoint.state.get('uploaded_size', 0)
                    total_files_from_checkpoint = checkpoint.state.get('total_files', 0)
            
            self.stats['completed'] = completed_count
            # Use total_files from stats (set at start), or from checkpoint, whichever is larger
            total_files = self.stats.get('total_files', 0)
            if total_files_from_checkpoint > total_files:
                total_files = total_files_from_checkpoint
                self.stats['total_files'] = total_files
            
            # ── Active files (currently uploading) ──
            active_list = []
            active_count = 0
            now = time.time()
            if hasattr(self.uploader, 'active_files'):
                with self.uploader.active_files_lock:
                    active_count = len(self.uploader.active_files)
                    for file_path, info in self.uploader.active_files.items():
                        uploaded_so_far = info.get('uploaded', 0)
                        in_progress_bytes += uploaded_so_far
                        
                        file_info = {
                            'name': info.get('name', ''),
                            'progress': info.get('progress', 0),
                            'uploaded': uploaded_so_far,
                            'size': info.get('size', 0),
                            'speed': info.get('speed', 0),
                            'eta': info.get('eta'),
                            'chunk': info.get('chunk', 0),
                            'status': info.get('status', 'starting'),
                        }
                        
                        # Estimate chunk progress in real-time
                        chunk_start = info.get('chunk_start')
                        est_chunk_time = info.get('est_chunk_time')
                        if chunk_start and est_chunk_time and est_chunk_time > 0:
                            elapsed = now - chunk_start
                            raw_pct = (elapsed / est_chunk_time) * 100
                            if raw_pct > 90:
                                file_info['chunk_progress'] = 90
                                file_info['status'] = 'buffering'
                            else:
                                file_info['chunk_progress'] = min(90, int(raw_pct))
                        else:
                            file_info['chunk_progress'] = info.get('chunk_progress', 0)
                        
                        active_list.append(file_info)
            
            self.stats['active_files'] = active_list
            self.stats['active'] = active_count
            self.stats['remaining'] = max(0, total_files - completed_count)
            
            # ── Uploaded size (completed + partial in-progress) ──
            session_completed_bytes = max(0, completed_bytes - self._session_start_uploaded)
            total_real_uploaded = session_completed_bytes + in_progress_bytes
            self.stats['uploaded_size'] = total_real_uploaded
            
            # ── Speed (smoothed from network I/O — no burst spikes) ──
            total_size = self.stats.get('total_size', 0)
            now = time.time()
            try:
                cur_net = psutil.net_io_counters()
                net_dt = now - self.last_net_time
                if net_dt > 0 and self.last_net_io:
                    net_speed = (cur_net.bytes_sent - self.last_net_io.bytes_sent) / net_dt
                    if self.smooth_speed > 0:
                        self.smooth_speed = self.smooth_speed * 0.7 + net_speed * 0.3
                    else:
                        self.smooth_speed = net_speed
                self.last_net_io = cur_net
                self.last_net_time = now
            except Exception:
                # Fallback: overall average
                elapsed = self.stats.get('elapsed_time', 0)
                if elapsed > 0 and total_real_uploaded > 0:
                    self.smooth_speed = total_real_uploaded / elapsed
            
            self.stats['current_speed'] = self.smooth_speed
            
            # ── ETA (remaining bytes / smoothed speed) ──
            if self.smooth_speed > 0 and total_size > 0:
                remaining_bytes = max(0, total_size - total_real_uploaded)
                self.stats['eta'] = remaining_bytes / self.smooth_speed
            else:
                self.stats['eta'] = None
            
            # Check pause state
            if hasattr(self.uploader, 'pause_event'):
                self.stats['is_paused'] = not self.uploader.pause_event.is_set()
            
            # Elapsed time (always calculated server-side, using checkpoint start_time if available)
            if hasattr(self.uploader, 'checkpoint'):
                checkpoint = self.uploader.checkpoint
                with checkpoint.lock:
                    checkpoint_start_time = checkpoint.state.get('start_time')
                    if checkpoint_start_time:
                        # Use checkpoint start_time for persistence across restarts
                        self.stats['elapsed_time'] = time.time() - checkpoint_start_time
                        self.stats['start_time'] = checkpoint_start_time  # Store for reference
                    elif self.stats.get('is_running', False):
                        # If no checkpoint start_time but running, set it now
                        current_time = time.time()
                        self.stats['start_time'] = current_time
                        self.stats['elapsed_time'] = 0.0
                    elif self.stats.get('start_time'):
                        # Use session start_time if checkpoint doesn't have one
                        self.stats['elapsed_time'] = time.time() - self.stats['start_time']
                    else:
                        self.stats['elapsed_time'] = 0.0
            else:
                # Fallback if no checkpoint
                if self.stats.get('start_time'):
                    self.stats['elapsed_time'] = time.time() - self.stats['start_time']
                elif self.stats.get('is_running', False):
                    self.stats['start_time'] = time.time()
                    self.stats['elapsed_time'] = 0.0
                else:
                    self.stats['elapsed_time'] = 0.0
                
        except Exception as e:
            print(f"Monitor error: {e}")
    
    def get_stats(self) -> Dict:
        """Get current statistics."""
        if self.uploader:
            self.update_stats()
        return self.stats.copy()


def format_size(size_bytes: float) -> str:
    """Format bytes to human-readable size."""
    for unit in ['B', 'KB', 'MB', 'GB', 'TB']:
        if size_bytes < 1024.0:
            return f"{size_bytes:.2f} {unit}"
        size_bytes /= 1024.0
    return f"{size_bytes:.2f} PB"


def format_time(seconds: float) -> str:
    """Format seconds to human-readable time."""
    if seconds < 60:
        return f"{int(seconds)}s"
    elif seconds < 3600:
        return f"{int(seconds // 60)}m {int(seconds % 60)}s"
    else:
        hours = int(seconds // 3600)
        minutes = int((seconds % 3600) // 60)
        secs = int(seconds % 60)
        return f"{hours}h {minutes}m {secs}s"


@app.route('/')
def index():
    """Serve the main page."""
    return render_template('upload_ui.html')


@app.route('/api/start', methods=['POST'])
def start_upload():
    """Start the upload process."""
    global uploader_instance, monitor_instance, upload_thread, error_message
    global monitoring_active, current_source_path, current_destination_folder_id, current_root_folder_name
    
    data = request.json
    source_path = data.get('source_path', current_source_path or DEFAULT_SOURCE_PATH)
    destination_id = (data.get('destination_id') or '').strip() or None
    root_folder_value = data.get('root_folder_name')
    if root_folder_value is None:
        root_folder_name = current_root_folder_name
    else:
        root_folder_name = root_folder_value.strip()
    workers = int(data.get('workers', 8))
    auto_pause_ram = float(data.get('auto_pause_ram', 0))
    
    if upload_thread and upload_thread.is_alive():
        return jsonify({'success': False, 'message': 'Upload already in progress!'})
    
    try:
        path = Path(source_path)
        if not path.exists():
            return jsonify({'success': False, 'message': f'Source path not found at {source_path}. Please connect the drive or choose another folder.'})
        
        if not os.path.isdir(path):
            return jsonify({'success': False, 'message': f'Path is not a directory: {source_path}'})

        current_source_path = str(path)
        current_destination_folder_id = destination_id
        current_root_folder_name = root_folder_name
        
        # Reset pause event
        pause_event.clear()
        pause_event.set()  # Start unpaused
        
        # Create uploader
        print("Creating GoogleDriveUploader instance...")
        uploader_instance = GoogleDriveUploader(
            str(path),
            destination_folder_id=destination_id,
            max_workers=min(workers, 15),
            pause_event=pause_event,
            root_folder_name=root_folder_name,
        )
        
        # Authenticate
        print("Authenticating with Google Drive...")
        try:
            uploader_instance.authenticate()
            print("✓ Authentication successful")
        except Exception as e:
            error_msg = f'Authentication failed: {e}'
            print(f"✗ {error_msg}")
            return jsonify({'success': False, 'message': error_msg})
        
        # Initialize monitor
        monitor_instance = UploadMonitor(uploader_instance)
        
        # Get file list for stats
        print("Getting file list...")
        files = uploader_instance.get_file_list()
        print(f"Found {len(files)} total files")
        
        total_file_count = len(files)
        
        with uploader_instance.checkpoint.lock:
            already_completed = uploader_instance.checkpoint.state.get('processed_files', 0)
            already_uploaded_bytes = uploader_instance.checkpoint.state.get('uploaded_size', 0)
            checkpoint_start_time = uploader_instance.checkpoint.state.get('start_time')
            if not checkpoint_start_time:
                uploader_instance.checkpoint.state['start_time'] = time.time()
                uploader_instance.checkpoint.save()
                checkpoint_start_time = time.time()
        
        remaining_files = [f for f, _ in files if not uploader_instance.checkpoint.is_uploaded(str(f))]
        remaining_size = sum(size for f, size in files if not uploader_instance.checkpoint.is_uploaded(str(f)))
        
        # Store total_files in checkpoint so it persists across restarts
        with uploader_instance.checkpoint.lock:
            uploader_instance.checkpoint.state['total_files'] = total_file_count
            uploader_instance.checkpoint.save()
        
        # Set FIXED totals (these never change)
        monitor_instance.stats['total_files'] = total_file_count
        monitor_instance.stats['completed'] = already_completed
        monitor_instance.stats['remaining'] = max(0, total_file_count - already_completed)
        monitor_instance.stats['total_size'] = remaining_size
        monitor_instance.stats['start_time'] = checkpoint_start_time
        monitor_instance.stats['is_running'] = True
        # Session snapshot — used for uploaded_size delta
        monitor_instance._session_start_uploaded = already_uploaded_bytes
        monitor_instance._session_start_completed = already_completed
        
        print(f"Starting stats:")
        print(f"  Total files on disk: {total_file_count}")
        print(f"  Already completed:   {already_completed}")
        print(f"  Remaining to upload: {len(remaining_files)}")
        print(f"  Remaining size:      {format_size(remaining_size)}")
        
        monitoring_active = True
        
        # Start upload in background thread
        def upload_worker():
            global error_message
            try:
                # Ensure we're not paused
                if not pause_event.is_set():
                    print("Warning: Pause event was not set, setting it now...")
                    pause_event.set()
                
                # Check RAM before starting
                ram_usage = psutil.Process().memory_info().rss / (1024 * 1024 * 1024)
                if auto_pause_ram > 0 and ram_usage > auto_pause_ram:
                    pause_event.clear()
                    with error_lock:
                        error_message = f"RAM usage ({ram_usage:.2f} GB) exceeds threshold ({auto_pause_ram} GB). Upload paused."
                    monitor_instance.stats['is_paused'] = True
                    monitor_instance.stats['pause_reason'] = "High RAM usage"
                    print(f"⚠ {error_message}")
                    return
                
                print("=" * 60)
                print("Starting upload_all()...")
                print(f"Source path: {uploader_instance.source_path}")
                print(f"Service available: {uploader_instance.service is not None}")
                print(f"Credentials available: {uploader_instance.credentials is not None}")
                print(f"Pause event is set: {pause_event.is_set()}")
                print(f"Max workers: {uploader_instance.max_workers}")
                
                # Check checkpoint state before starting
                with uploader_instance.checkpoint.lock:
                    print(f"Checkpoint state before upload:")
                    print(f"  Processed files: {uploader_instance.checkpoint.state.get('processed_files', 0)}")
                    print(f"  Uploaded size: {format_size(uploader_instance.checkpoint.state.get('uploaded_size', 0))}")
                    print(f"  Uploaded files count: {len(uploader_instance.checkpoint.state.get('uploaded_files', set()))}")
                
                print("=" * 60)
                
                uploader_instance.upload_all()
                
                # Check checkpoint state after upload
                print("=" * 60)
                print("After upload_all() completion:")
                with uploader_instance.checkpoint.lock:
                    print(f"  Processed files: {uploader_instance.checkpoint.state.get('processed_files', 0)}")
                    print(f"  Uploaded size: {format_size(uploader_instance.checkpoint.state.get('uploaded_size', 0))}")
                    print(f"  Uploaded files count: {len(uploader_instance.checkpoint.state.get('uploaded_files', set()))}")
                print("=" * 60)
                monitor_instance.stats['is_running'] = False
                with error_lock:
                    error_message = None
            except Exception as e:
                error_trace = traceback.format_exc()
                print("=" * 60)
                print(f"❌ Upload error: {e}")
                print(f"Traceback:\n{error_trace}")
                print("=" * 60)
                monitor_instance.stats['is_running'] = False
                with error_lock:
                    error_message = f"Upload failed: {str(e)}"
        
        upload_thread = threading.Thread(target=upload_worker, daemon=True)
        upload_thread.start()
        print("Upload thread started")
        
        return jsonify({'success': True, 'message': 'Upload started!'})
        
    except Exception as e:
        error_trace = traceback.format_exc()
        print(f"Error in start_upload: {e}\n{error_trace}")
        return jsonify({'success': False, 'message': f'Error: {e}'})


def _get_or_create_child_folder(service, name: str, parent_id: Optional[str]) -> str:
    query = f"name='{name}' and mimeType='application/vnd.google-apps.folder' and trashed=false"
    if parent_id:
        query += f" and '{parent_id}' in parents"
    else:
        query += " and 'root' in parents"
    res = service.files().list(q=query, spaces='drive', fields='files(id)').execute()
    items = res.get('files', [])
    if items:
        return items[0]['id']

    folder_meta = {
        'name': name,
        'mimeType': 'application/vnd.google-apps.folder',
    }
    if parent_id:
        folder_meta['parents'] = [parent_id]
    folder = service.files().create(body=folder_meta, fields='id').execute()
    return folder.get('id')


@app.route('/api/start_recovery', methods=['POST'])
def start_recovery_upload():
    """Upload remaining files into a dedicated recovery subfolder."""
    global uploader_instance, monitor_instance, upload_thread, error_message
    global monitoring_active, current_source_path, current_destination_folder_id
    global current_root_folder_name, current_recovery_folder_name

    data = request.json or {}
    source_path = data.get('source_path', current_source_path or DEFAULT_SOURCE_PATH)
    destination_id = (data.get('destination_id') or current_destination_folder_id or '').strip() or None
    root_folder_value = data.get('root_folder_name')
    if root_folder_value is None:
        root_folder_name = current_root_folder_name
    else:
        root_folder_name = root_folder_value.strip()
    recovery_folder_value = data.get('recovery_folder_name')
    if recovery_folder_value is None:
        recovery_folder_name = current_recovery_folder_name
    else:
        recovery_folder_name = recovery_folder_value.strip()
    workers = int(data.get('workers', 8))

    if upload_thread and upload_thread.is_alive():
        return jsonify({'success': False, 'message': 'Upload already in progress!'})

    if not os.path.exists(source_path):
        return jsonify({'success': False, 'message': f'Source path not found at {source_path}. Please reconnect it first.'})

    try:
        current_source_path = str(Path(source_path))
        current_destination_folder_id = destination_id
        current_root_folder_name = root_folder_name
        current_recovery_folder_name = recovery_folder_name

        # Reset pause event
        pause_event.clear()
        pause_event.set()

        # Create uploader
        print(f"Creating uploader for recovery folder '{recovery_folder_name}'...")
        uploader_instance = GoogleDriveUploader(
            source_path,
            destination_folder_id=destination_id,
            max_workers=min(workers, 15),
            pause_event=pause_event,
            root_folder_name=root_folder_name,
        )

        # Authenticate
        print("Authenticating...")
        uploader_instance.authenticate()
        print("✓ Authenticated")

        service = uploader_instance.service
        parent_id = uploader_instance.destination_folder_id or uploader_instance.default_root_folder_id
        recovery_folder_id = _get_or_create_child_folder(service, recovery_folder_name, parent_id)
        print(f"✓ Using recovery folder: {recovery_folder_name} ({recovery_folder_id})")

        # Route all folder creation and file uploads into the recovery folder.
        uploader_instance.destination_folder_id = recovery_folder_id
        uploader_instance.default_root_folder_id = None

        # Initialize monitor
        monitor_instance = UploadMonitor(uploader_instance)

        # Get file list and remaining
        files = uploader_instance.get_file_list()
        total_file_count = len(files)

        with uploader_instance.checkpoint.lock:
            already_completed = uploader_instance.checkpoint.state.get('processed_files', 0)
            already_uploaded_bytes = uploader_instance.checkpoint.state.get('uploaded_size', 0)
            checkpoint_start_time = uploader_instance.checkpoint.state.get('start_time')
            if not checkpoint_start_time:
                uploader_instance.checkpoint.state['start_time'] = time.time()
                uploader_instance.checkpoint.save()
                checkpoint_start_time = time.time()

        remaining_files = [f for f, _ in files if not uploader_instance.checkpoint.is_uploaded(str(f))]
        remaining_size = sum(size for f, size in files if not uploader_instance.checkpoint.is_uploaded(str(f)))

        with uploader_instance.checkpoint.lock:
            uploader_instance.checkpoint.state['total_files'] = total_file_count
            uploader_instance.checkpoint.save()

        monitor_instance.stats['total_files'] = total_file_count
        monitor_instance.stats['completed'] = already_completed
        monitor_instance.stats['remaining'] = len(remaining_files)
        monitor_instance.stats['total_size'] = remaining_size
        monitor_instance.stats['start_time'] = checkpoint_start_time
        monitor_instance.stats['is_running'] = True
        monitor_instance._session_start_uploaded = already_uploaded_bytes
        monitor_instance._session_start_completed = already_completed

        print(f"recovery upload: {len(remaining_files)} files, {format_size(remaining_size)}")
        monitoring_active = True

        def upload_worker():
            global error_message
            try:
                pause_event.set()
                print("=" * 60)
                print(f"Starting recovery upload ({len(remaining_files)} files)...")
                print("=" * 60)
                uploader_instance.upload_all()
                print("=" * 60)
                print("recovery upload complete!")
                print("=" * 60)
                monitor_instance.stats['is_running'] = False
                with error_lock:
                    error_message = None
            except Exception as e:
                error_trace = traceback.format_exc()
                print(f"❌ recovery upload error: {e}\n{error_trace}")
                monitor_instance.stats['is_running'] = False
                with error_lock:
                    error_message = f"Upload failed: {str(e)}"

        upload_thread = threading.Thread(target=upload_worker, daemon=True)
        upload_thread.start()
        print("recovery upload thread started")

        return jsonify({
            'success': True,
            'message': f'Uploading {len(remaining_files)} files ({format_size(remaining_size)}) to recovery folder {recovery_folder_name}'
        })

    except Exception as e:
        error_trace = traceback.format_exc()
        print(f"Error in start_recovery_upload: {e}\n{error_trace}")
        return jsonify({'success': False, 'message': f'Error: {e}'})


@app.route('/api/pause', methods=['POST'])
def pause_upload():
    """Pause the upload."""
    global uploader_instance
    
    if not pause_event.is_set():
        return jsonify({'success': False, 'message': 'Already paused'})
    
    pause_event.clear()
    if uploader_instance:
        uploader_instance.interrupted = False
        # Mark all active files as paused in the UI
        with uploader_instance.active_files_lock:
            for fp in uploader_instance.active_files:
                uploader_instance.active_files[fp]['status'] = 'paused'
    
    print("Upload paused (will take effect after current chunks finish)")
    return jsonify({'success': True, 'message': 'Upload paused — active chunks will finish then stop'})


@app.route('/api/resume', methods=['POST'])
def resume_upload():
    """Resume the upload."""
    global uploader_instance
    
    if pause_event.is_set():
        return jsonify({'success': False, 'message': 'Already running'})
    
    pause_event.set()
    if uploader_instance:
        uploader_instance.interrupted = False
    
    print("Upload resumed")
    return jsonify({'success': True, 'message': 'Upload resumed'})


@app.route('/api/stats', methods=['GET'])
def get_stats():
    """Get current statistics."""
    global monitor_instance, error_message, current_source_path, current_destination_folder_id, current_root_folder_name
    
    if not monitor_instance:
        return jsonify({
            'total_files': 0, 'completed': 0, 'remaining': 0, 'active': 0,
            'uploaded_size': 0, 'total_size': 0, 'current_speed': 0.0,
            'is_running': False, 'is_paused': False, 'error': error_message,
            'active_files': [], 'failed_files': [],
            'ram_usage': 0, 'cpu_usage': 0, 'network_sent': 0,
            'drive_available': os.path.exists(current_source_path), 'elapsed_time': 0, 'eta': None,
            'pause_reason': '',
            'current_source_path': current_source_path,
            'current_destination_folder_id': current_destination_folder_id,
            'current_root_folder_name': current_root_folder_name,
        })
    
    stats = monitor_instance.get_stats()
    
    with error_lock:
        stats['error'] = error_message
    
    return jsonify(stats)


def main():
    print("=" * 60)
    print("Google Drive Uploader - Web UI")
    print("=" * 60)
    print(f"Starting server on http://localhost:{DEFAULT_PORT}")
    print("Open your browser and navigate to the URL above")
    print("=" * 60)
    app.run(host='0.0.0.0', port=DEFAULT_PORT, debug=False, threaded=True)


if __name__ == '__main__':
    main()
