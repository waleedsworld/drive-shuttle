#!/usr/bin/env python3
"""
Google Drive Bulk Uploader with Resume Support
Maintains folder structure, file quality, and provides accurate time predictions.
"""

import os
import sys
import json
import time
import signal
import pickle
import threading
import random
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from datetime import datetime, timedelta
from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
import psutil
from drive_shuttle_config import config_path, resolve_client_file

try:
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from google.auth.transport.requests import Request
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaFileUpload
    from googleapiclient.errors import HttpError
    import ssl
    import socket
except ImportError:
    print("ERROR: Required packages not installed. Run: pip install -r requirements.txt")
    sys.exit(1)

# Google Drive API scopes
SCOPES = ['https://www.googleapis.com/auth/drive.file']
DEFAULT_UPLOAD_ROOT_NAME = os.environ.get('UPLOAD_ROOT_FOLDER_NAME', 'Drive Shuttle Uploads')

# Checkpoint file to store upload progress
CHECKPOINT_FILE = '.upload_checkpoint.pkl'
CONFIG_FILE = 'config.json'
TOKEN_FILE = config_path('token.pickle')
CLIENT_FILE = resolve_client_file('client.json')


class UploadCheckpoint:
    """Manages upload checkpoint state for resume functionality."""
    
    def __init__(self, checkpoint_file: str = CHECKPOINT_FILE):
        self.checkpoint_file = checkpoint_file
        self.lock = threading.Lock()  # Thread-safe checkpoint updates
        self.state = {
            'uploaded_files': set(),
            'created_folders': {},
            'total_files': 0,
            'processed_files': 0,
            'total_size': 0,
            'uploaded_size': 0,
            'start_time': None,
            'file_list': [],
            'file_sizes': {}  # Store file sizes for integrity verification: {file_path: size}
        }
        self.load()
    
    def load(self):
        """Load checkpoint from file if it exists."""
        if os.path.exists(self.checkpoint_file):
            try:
                with open(self.checkpoint_file, 'rb') as f:
                    self.state = pickle.load(f)
                
                # Backward compatibility: ensure 'file_sizes' exists
                if 'file_sizes' not in self.state:
                    self.state['file_sizes'] = {}
                    # Try to populate from uploaded_files if possible
                    # (we can't get sizes retroactively, but at least prevent KeyError)
                    self.save()
                
                print(f"✓ Loaded checkpoint: {self.state['processed_files']}/{self.state['total_files']} files processed")
            except Exception as e:
                print(f"⚠ Warning: Could not load checkpoint: {e}")
                self.state = self._default_state()
        else:
            self.state = self._default_state()
    
    def save(self):
        """Save checkpoint to file."""
        try:
            with open(self.checkpoint_file, 'wb') as f:
                pickle.dump(self.state, f)
        except Exception as e:
            print(f"⚠ Warning: Could not save checkpoint: {e}")
    
    def _default_state(self):
        return {
            'uploaded_files': set(),
            'created_folders': {},
            'total_files': 0,
            'processed_files': 0,
            'total_size': 0,
            'uploaded_size': 0,
            'start_time': None,
            'file_list': [],
            'file_sizes': {}
        }
    
    def is_uploaded(self, file_path: str) -> bool:
        """Check if a file has already been uploaded."""
        return file_path in self.state['uploaded_files']
    
    def verify_file_integrity(self, file_path: str) -> Tuple[bool, Optional[str]]:
        """Verify file integrity by checking size matches stored size."""
        # Ensure file_sizes dict exists (backward compatibility)
        if 'file_sizes' not in self.state:
            self.state['file_sizes'] = {}
        
        if file_path not in self.state['file_sizes']:
            # First time seeing this file, store its size
            try:
                file_size = Path(file_path).stat().st_size
                self.state['file_sizes'][file_path] = file_size
                self.save()
                return True, None
            except (OSError, FileNotFoundError) as e:
                return False, f"File not accessible: {e}"
        
        # Verify size matches
        try:
            current_size = Path(file_path).stat().st_size
            stored_size = self.state['file_sizes'][file_path]
            
            if current_size != stored_size:
                return False, f"File size mismatch! Stored: {stored_size}, Current: {current_size}. File may be corrupted."
            
            return True, None
        except (OSError, FileNotFoundError) as e:
            return False, f"File not accessible: {e}"
    
    def mark_uploaded(self, file_path: str, size: int):
        """Mark a file as uploaded (thread-safe)."""
        with self.lock:
            self.state['uploaded_files'].add(file_path)
            self.state['file_sizes'][file_path] = size  # Store size for integrity check
            self.state['processed_files'] += 1
            self.state['uploaded_size'] += size
            self.save()
    
    def get_folder_id(self, folder_path: str) -> Optional[str]:
        """Get Google Drive folder ID for a local folder path."""
        return self.state['created_folders'].get(folder_path)
    
    def set_folder_id(self, folder_path: str, folder_id: str):
        """Store Google Drive folder ID for a local folder path."""
        self.state['created_folders'][folder_path] = folder_id
        self.save()
    
    def reset(self):
        """Reset checkpoint (start fresh)."""
        if os.path.exists(self.checkpoint_file):
            os.remove(self.checkpoint_file)
        self.state = self._default_state()


class TimeEstimator:
    """Estimates remaining time based on upload speed history."""
    
    def __init__(self, window_size: int = 20):
        self.window_size = window_size
        self.speed_history = deque(maxlen=window_size)
        self.last_update_time = None
        self.last_uploaded_size = 0
        self.start_time = None
        self.start_size = 0
        self.min_data_for_estimate = 10 * 1024 * 1024  # Need at least 10MB uploaded before showing estimates
    
    def update(self, uploaded_size: int, current_time: float):
        """Update speed estimation with current progress."""
        if self.start_time is None:
            self.start_time = current_time
            self.start_size = uploaded_size
        
        if self.last_update_time is not None:
            time_delta = current_time - self.last_update_time
            size_delta = uploaded_size - self.last_uploaded_size
            
            # Only add to history if we have meaningful data (at least 1MB or 5 seconds)
            if time_delta > 0 and (size_delta > 1024*1024 or time_delta >= 5.0):
                speed = size_delta / time_delta  # bytes per second
                if speed > 0:  # Only add positive speeds
                    self.speed_history.append(speed)
        
        self.last_update_time = current_time
        self.last_uploaded_size = uploaded_size
    
    def estimate_time(self, remaining_bytes: int) -> Optional[timedelta]:
        """Estimate time remaining based on average speed."""
        # Don't estimate until we have enough data
        if self.last_uploaded_size - self.start_size < self.min_data_for_estimate:
            return None
        
        if not self.speed_history or len(self.speed_history) < 3:
            return None
        
        # Use weighted average (more recent speeds weighted higher)
        speeds = list(self.speed_history)
        if len(speeds) >= 5:
            # Use median of recent speeds for more stability
            recent_speeds = speeds[-5:]
            recent_speeds.sort()
            avg_speed = recent_speeds[len(recent_speeds) // 2]  # Median
        else:
            avg_speed = sum(speeds) / len(speeds)
        
        if avg_speed <= 0:
            return None
        
        seconds = remaining_bytes / avg_speed
        return timedelta(seconds=seconds)
    
    def get_current_speed(self) -> float:
        """Get current upload speed in bytes per second."""
        if not self.speed_history or len(self.speed_history) < 2:
            # If we don't have enough history, calculate from overall progress
            if self.start_time and self.last_update_time:
                total_time = self.last_update_time - self.start_time
                total_size = self.last_uploaded_size - self.start_size
                if total_time > 0:
                    return total_size / total_time
            return 0.0
        
        # Use recent speeds (last 5) for current speed
        recent_speeds = list(self.speed_history)[-5:]
        return sum(recent_speeds) / len(recent_speeds)


class GoogleDriveUploader:
    """Main class for uploading files to Google Drive."""
    
    def __init__(
        self,
        source_path: str,
        destination_folder_id: Optional[str] = None,
        max_workers: int = 8,
        pause_event: Optional[threading.Event] = None,
        root_folder_name: Optional[str] = DEFAULT_UPLOAD_ROOT_NAME,
    ):
        self.source_path = Path(source_path).resolve()
        self.destination_folder_id = destination_folder_id
        self.root_folder_name = root_folder_name.strip() if root_folder_name else None
        self.service = None
        self.credentials = None  # Store credentials for thread-local services
        self.checkpoint = UploadCheckpoint()
        self.time_estimator = TimeEstimator()
        self.interrupted = False
        self.max_workers = max_workers
        self.folder_cache_lock = threading.Lock()
        self.folder_cache = {}  # Cache for folder IDs to avoid redundant API calls
        self.max_retries = 5  # Maximum retry attempts for failed uploads
        self.retry_delay_base = 2  # Base delay in seconds for exponential backoff
        self.progress_lock = threading.Lock()  # Lock for thread-safe progress printing
        self.thread_local = threading.local()  # Thread-local storage for service instances
        self.pause_event = pause_event if pause_event else threading.Event()
        self.pause_event.set()  # Start unpaused
        self.active_files = {}  # Track currently uploading files: {file_path: progress_info}
        self.active_files_lock = threading.Lock()
        self.default_root_folder_id = None  # Will be set after authentication
        
        # Setup signal handlers for graceful interruption (only in main thread)
        try:
            # Check if we're in the main thread
            if threading.current_thread() is threading.main_thread():
                signal.signal(signal.SIGINT, self._signal_handler)
                signal.signal(signal.SIGTERM, self._signal_handler)
        except (ValueError, AttributeError):
            # Signal handlers can only be set in main thread, skip if not in main thread
            pass
    
    def _signal_handler(self, signum, frame):
        """Handle interruption signals (Ctrl+C)."""
        print("\n\n⚠ Interruption detected. Saving checkpoint...")
        self.interrupted = True
        self.checkpoint.save()
        print("✓ Checkpoint saved. You can resume later by running the script again.")
        sys.exit(0)
    
    def authenticate(self):
        """Authenticate with Google Drive API."""
        creds = None

        # Load existing credentials
        if os.path.exists(TOKEN_FILE):
            with open(TOKEN_FILE, 'rb') as token:
                creds = pickle.load(token)
        
        # If no valid credentials, get new ones
        if not creds or not creds.valid:
            if creds and creds.expired and creds.refresh_token:
                creds.refresh(Request())
            else:
                if not os.path.exists(CLIENT_FILE):
                    print(f"ERROR: {CLIENT_FILE} not found!")
                    print("Please download it from Google Cloud Console.")
                    sys.exit(1)
                
                flow = InstalledAppFlow.from_client_secrets_file(
                    CLIENT_FILE, SCOPES)
                creds = flow.run_local_server(port=0)
            
            # Save credentials for next run
            with open(TOKEN_FILE, 'wb') as token:
                pickle.dump(creds, token)
        
        # Store credentials for thread-local service creation
        self.credentials = creds
        self.service = build('drive', 'v3', credentials=creds)
        print("✓ Authenticated with Google Drive")
        
        if self.destination_folder_id:
            print(f"✓ Using destination folder ID: {self.destination_folder_id}")
        elif self.root_folder_name:
            self.default_root_folder_id = self._get_or_create_root_folder(self.root_folder_name)
            if self.default_root_folder_id:
                print(f"✓ Using managed root folder: {self.root_folder_name}")
            else:
                print(f"⚠ Warning: Could not create/find managed root folder '{self.root_folder_name}', uploading to Drive root")
        else:
            print("✓ Uploading directly into Google Drive root")
    
    def _get_or_create_root_folder(self, folder_name: str) -> Optional[str]:
        """Get or create a managed top-level folder in Google Drive root."""
        if not self.service:
            return None

        try:
            # Check if folder already exists in root
            query = f"name='{folder_name}' and mimeType='application/vnd.google-apps.folder' and 'root' in parents and trashed=false"
            results = self.service.files().list(
                q=query,
                spaces='drive',
                fields='files(id, name)'
            ).execute()
            items = results.get('files', [])
            
            if items:
                # Folder exists, return its ID
                return items[0]['id']
            else:
                # Create the folder
                folder_metadata = {
                    'name': folder_name,
                    'mimeType': 'application/vnd.google-apps.folder'
                }
                folder = self.service.files().create(
                    body=folder_metadata,
                    fields='id'
                ).execute()
                return folder.get('id')
        except HttpError as error:
            print(f"⚠ Error creating/finding root folder '{folder_name}': {error}")
            return None

    def get_thread_service(self):
        """Get a thread-local Google Drive service instance (thread-safe)."""
        if not hasattr(self.thread_local, 'service'):
            # Ensure credentials are available
            if self.credentials is None:
                raise RuntimeError("Credentials not initialized. Call authenticate() first.")
            # Create a new service instance for this thread
            self.thread_local.service = build('drive', 'v3', credentials=self.credentials)
        return self.thread_local.service
    
    def format_size(self, size_bytes: int) -> str:
        """Format bytes to human-readable size."""
        for unit in ['B', 'KB', 'MB', 'GB', 'TB']:
            if size_bytes < 1024.0:
                return f"{size_bytes:.2f} {unit}"
            size_bytes /= 1024.0
        return f"{size_bytes:.2f} PB"
    
    def format_time(self, seconds: float) -> str:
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
    
    def get_file_list(self) -> List[Tuple[Path, int]]:
        """Get list of all files to upload with their sizes."""
        files = []
        if self.source_path.is_file():
            files.append((self.source_path, self.source_path.stat().st_size))
        else:
            for root, dirs, filenames in os.walk(self.source_path):
                for filename in filenames:
                    file_path = Path(root) / filename
                    try:
                        size = file_path.stat().st_size
                        files.append((file_path, size))
                    except OSError:
                        continue
        
        return files
    
    def create_folder_structure(self, folder_path: Path, parent_folder_id: Optional[str] = None) -> str:
        """Create folder structure in Google Drive, returning folder ID (thread-safe with caching)."""
        # Check thread-safe cache first
        relative_path = str(folder_path.relative_to(self.source_path.parent if self.source_path.is_file() else self.source_path))
        
        with self.folder_cache_lock:
            if relative_path in self.folder_cache:
                return self.folder_cache[relative_path]
        
        # Check checkpoint
        cached_id = self.checkpoint.get_folder_id(relative_path)
        if cached_id:
            with self.folder_cache_lock:
                self.folder_cache[relative_path] = cached_id
            return cached_id
        
        # Start from destination folder, managed root folder, or Drive root.
        if parent_folder_id:
            current_parent = parent_folder_id
        elif self.destination_folder_id:
            current_parent = self.destination_folder_id
        elif self.default_root_folder_id:
            current_parent = self.default_root_folder_id
        else:
            current_parent = None  # Will use root
        
        # Build folder path components
        if self.source_path.is_file():
            # If source is a file, use its parent directory
            parts = folder_path.parent.parts
        else:
            # If source is a directory, use relative parts
            parts = folder_path.relative_to(self.source_path).parts
        
        # Create each folder in the path
        for part in parts:
            folder_name = part
            
            # Check if folder already exists
            query = f"name='{folder_name}' and mimeType='application/vnd.google-apps.folder'"
            if current_parent:
                query += f" and '{current_parent}' in parents"
            elif self.default_root_folder_id:
                # Use the managed root folder as base if no parent specified.
                query += f" and '{self.default_root_folder_id}' in parents"
                current_parent = self.default_root_folder_id
            else:
                query += " and 'root' in parents"
            
            # Use thread-local service for thread safety
            service = self.get_thread_service()
            
            try:
                results = service.files().list(
                    q=query,
                    spaces='drive',
                    fields='files(id, name)'
                ).execute()
                items = results.get('files', [])
                
                if items:
                    current_parent = items[0]['id']
                else:
                    # Create new folder
                    folder_metadata = {
                        'name': folder_name,
                        'mimeType': 'application/vnd.google-apps.folder'
                    }
                    if current_parent:
                        folder_metadata['parents'] = [current_parent]
                    
                    folder = service.files().create(
                        body=folder_metadata,
                        fields='id'
                    ).execute()
                    current_parent = folder.get('id')
            except HttpError as error:
                print(f"⚠ Error creating folder {folder_name}: {error}")
                return current_parent or 'root'
        
        # Cache the folder ID (both checkpoint and thread cache)
        self.checkpoint.set_folder_id(relative_path, current_parent)
        with self.folder_cache_lock:
            self.folder_cache[relative_path] = current_parent
        return current_parent
    
    def is_retryable_error(self, error: Exception) -> bool:
        """Check if an error is retryable (network/SSL issues)."""
        error_str = str(error).lower()
        error_type = type(error).__name__
        
        # SSL errors
        if 'ssl' in error_str or 'SSLError' in error_type:
            return True
        # Network errors
        if any(term in error_str for term in ['connection', 'timeout', 'network', 'socket', 'broken pipe']):
            return True
        # HTTP 5xx errors (server errors)
        if isinstance(error, HttpError):
            if error.resp and error.resp.status >= 500:
                return True
        # Rate limiting (429)
        if isinstance(error, HttpError):
            if error.resp and error.resp.status == 429:
                return True
        
        return False
    
    def upload_file(self, file_path: Path, folder_id: Optional[str] = None) -> bool:
        """Upload a single file to Google Drive with retry logic."""
        file_path_str = str(file_path)
        
        # Check if already uploaded
        if self.checkpoint.is_uploaded(file_path_str):
            return True
        
        # Verify file integrity before uploading
        integrity_ok, integrity_error = self.checkpoint.verify_file_integrity(file_path_str)
        if not integrity_ok:
            print(f"\n  ⚠ Integrity check failed for {file_path.name}: {integrity_error}")
            print(f"  ⚠ Skipping file to prevent corruption. Please verify the file manually.")
            return False
        
        # Check if drive is still available
        if not os.path.exists(file_path_str):
            print(f"\n  ⚠ Drive not found: {file_path.name} - File path no longer accessible")
            return False
        
        try:
            file_size = file_path.stat().st_size
        except (OSError, FileNotFoundError) as e:
            print(f"\n  ⚠ Cannot access file: {file_path.name} - {e}")
            return False
        
        file_name = file_path.name
        last_progress_print = 0  # Track last progress percentage printed to avoid spam
        
        # Create folder structure if needed (only if not provided, for backward compatibility)
        if not self.source_path.is_file() and folder_id is None:
            folder_id = self.create_folder_structure(file_path.parent)
        
        # Prepare file metadata (MUST be outside the if block)
        file_metadata = {'name': file_name}
        if folder_id:
            file_metadata['parents'] = [folder_id]
        elif self.destination_folder_id:
            file_metadata['parents'] = [self.destination_folder_id]
        elif self.default_root_folder_id:
            # Use the managed root folder as the default upload base.
            file_metadata['parents'] = [self.default_root_folder_id]
        # If no parent specified, file goes to root (no 'parents' key)
        
        # Dynamic chunk sizing for optimal performance
        # Larger files get larger chunks for faster upload
        if file_size > 1024*1024*1024:  # > 1GB
            chunk_size = 1024*1024*256  # 256MB chunks (Google's max)
        elif file_size > 1024*1024*100:  # > 100MB
            chunk_size = 1024*1024*100  # 100MB chunks
        elif file_size > 1024*1024*10:  # > 10MB
            chunk_size = 1024*1024*50   # 50MB chunks
        else:
            chunk_size = 1024*1024*10   # 10MB for small files
        
        # Retry logic with exponential backoff
        for attempt in range(self.max_retries):
            try:
                # Upload file with resumable upload for large files
                # Use thread-local service for thread safety
                service = self.get_thread_service()
                
                media = MediaFileUpload(
                    file_path_str,
                    resumable=True,
                    chunksize=chunk_size
                )
                
                request = service.files().create(
                    body=file_metadata,
                    media_body=media,
                    fields='id'
                )
                
                # Execute upload with progress tracking
                response = None
                # Show initial progress for large files
                if file_size > 10*1024*1024:
                    with self.progress_lock:
                        print(f"  📤 {file_name}: 0% (Starting upload...)", flush=True)
                
                # Track this file as active with chunk-level detail
                file_start_time = time.time()
                file_speed_mbps = 0.0
                chunk_count = 0
                
                with self.active_files_lock:
                    self.active_files[file_path_str] = {
                        'name': file_name,
                        'size': file_size,
                        'progress': 0,
                        'uploaded': 0,
                        'speed': 0.0,
                        'eta': None,
                        'chunk': 0,
                        'chunk_progress': 0,
                        'status': 'starting',  # starting, uploading, buffering, complete
                        'start_time': file_start_time
                    }
                
                while response is None:
                    # ── Drive availability check ──
                    drive_missing = not os.path.exists(str(self.source_path))
                    file_missing = not os.path.exists(file_path_str)
                    if drive_missing or file_missing:
                        reason = f"Source path missing ({self.source_path})" if drive_missing else "File removed"
                        with self.progress_lock:
                            print(f"\n  ⚠ {reason}: {file_name} — pausing all uploads")
                        with self.active_files_lock:
                            if file_path_str in self.active_files:
                                self.active_files[file_path_str]['status'] = 'error'
                            self.active_files.pop(file_path_str, None)
                        self.pause_event.clear()  # pause everything
                        return False
                    
                    # ── Pause gate: block here until resumed ──
                    if not self.pause_event.is_set():
                        with self.active_files_lock:
                            if file_path_str in self.active_files:
                                self.active_files[file_path_str]['status'] = 'paused'
                        self.pause_event.wait()  # blocks until set()
                        # After resume, re-check drive
                        if not os.path.exists(str(self.source_path)) or not os.path.exists(file_path_str):
                            with self.active_files_lock:
                                self.active_files.pop(file_path_str, None)
                            return False
                    
                    # ── Interruption check ──
                    if self.interrupted:
                        with self.active_files_lock:
                            self.active_files.pop(file_path_str, None)
                        return False
                    
                    chunk_count += 1
                    chunk_start = time.time()
                    
                    # Estimate chunk time for progress prediction
                    if file_speed_mbps > 0:
                        est_chunk_time = (chunk_size / (1024 * 1024)) / file_speed_mbps * 1.1
                    else:
                        est_chunk_time = (chunk_size / (1024 * 1024)) / 2.0 * 1.1
                    
                    # Update status to uploading with chunk info
                    with self.active_files_lock:
                        if file_path_str in self.active_files:
                            self.active_files[file_path_str]['chunk'] = chunk_count
                            self.active_files[file_path_str]['chunk_progress'] = 0
                            self.active_files[file_path_str]['status'] = 'uploading'
                            self.active_files[file_path_str]['est_chunk_time'] = est_chunk_time
                            self.active_files[file_path_str]['chunk_start'] = chunk_start
                    
                    try:
                        status, response = request.next_chunk()
                        
                        now = time.time()
                        chunk_elapsed = now - chunk_start
                        
                        # ── After chunk completes, re-check pause (respond within 1 chunk) ──
                        if not self.pause_event.is_set():
                            with self.active_files_lock:
                                if file_path_str in self.active_files:
                                    self.active_files[file_path_str]['status'] = 'paused'
                            self.pause_event.wait()
                        
                        if status:
                            progress = int(status.progress() * 100)
                            uploaded = status.resumable_progress
                            
                            # Calculate speed from this chunk
                            if chunk_elapsed > 0:
                                chunk_bytes = min(chunk_size, file_size)
                                chunk_speed = (chunk_bytes / chunk_elapsed) / (1024 * 1024)
                                if file_speed_mbps > 0:
                                    file_speed_mbps = file_speed_mbps * 0.4 + chunk_speed * 0.6
                                else:
                                    file_speed_mbps = chunk_speed
                            
                            # Calculate file-level ETA
                            remaining = file_size - uploaded
                            if file_speed_mbps > 0:
                                eta_secs = remaining / (file_speed_mbps * 1024 * 1024)
                            else:
                                eta_secs = None
                            
                            # Update active files tracking
                            with self.active_files_lock:
                                if file_path_str in self.active_files:
                                    self.active_files[file_path_str]['progress'] = progress
                                    self.active_files[file_path_str]['uploaded'] = uploaded
                                    self.active_files[file_path_str]['speed'] = file_speed_mbps
                                    self.active_files[file_path_str]['eta'] = eta_secs
                                    self.active_files[file_path_str]['chunk_progress'] = 100
                                    self.active_files[file_path_str]['status'] = 'uploading'
                            
                    except (ssl.SSLError, socket.error, ConnectionError, OSError) as chunk_error:
                        # Check if this is a drive-ejection I/O error
                        if not os.path.exists(str(self.source_path)):
                            with self.progress_lock:
                                print(f"\n  ⚠ Source path disappeared during chunk upload: {file_name}")
                            with self.active_files_lock:
                                self.active_files.pop(file_path_str, None)
                            self.pause_event.clear()
                            return False
                        if self.is_retryable_error(chunk_error) and attempt < self.max_retries - 1:
                            time.sleep(self.retry_delay_base * (2 ** attempt) + random.uniform(0, 1))
                            continue
                        error_msg = f"{type(chunk_error).__name__}: {str(chunk_error)}"
                        print(f"\n  ⚠ Chunk error {file_name}: {error_msg}")
                        raise
                
                # Remove from active files
                with self.active_files_lock:
                    self.active_files.pop(file_path_str, None)
                
                # Suppress individual file completion messages during parallel uploads
                # Progress is shown by the monitor thread instead
                self.checkpoint.mark_uploaded(file_path_str, file_size)
                return True
                
            except HttpError as error:
                error_details = f"HTTP {error.resp.status}: {error.error_details if hasattr(error, 'error_details') else str(error)}"
                # Check if it's a retryable error
                if self.is_retryable_error(error) and attempt < self.max_retries - 1:
                    delay = self.retry_delay_base * (2 ** attempt) + random.uniform(0, 1)
                    time.sleep(delay)
                    continue
                else:
                    # Non-retryable HTTP error
                    if attempt == self.max_retries - 1:
                        print(f"\n  ✗ Error uploading {file_name} after {self.max_retries} attempts: {error_details}")
                    return False
                    
            except (ssl.SSLError, socket.error, ConnectionError, OSError) as error:
                # Network/SSL errors - retry with exponential backoff
                if attempt < self.max_retries - 1:
                    delay = self.retry_delay_base * (2 ** attempt) + random.uniform(0, 1)
                    time.sleep(delay)
                    continue
                else:
                    error_msg = f"{type(error).__name__}: {str(error)}"
                    print(f"\n  ✗ Network error uploading {file_name} after {self.max_retries} attempts: {error_msg}")
                    return False
                    
            except Exception as error:
                # Other errors - only retry if it's a retryable error
                error_msg = f"{type(error).__name__}: {str(error)}"
                if self.is_retryable_error(error) and attempt < self.max_retries - 1:
                    delay = self.retry_delay_base * (2 ** attempt) + random.uniform(0, 1)
                    time.sleep(delay)
                    continue
                else:
                    if attempt == self.max_retries - 1:
                        print(f"\n  ✗ Unexpected error uploading {file_name} after {self.max_retries} attempts: {error_msg}")
                    return False
        
        return False
    
    def upload_all(self):
        """Upload all files maintaining folder structure."""
        print("🔍 Scanning files...")
        
        # Get file list
        all_files = self.get_file_list()
        
        # Filter out already uploaded files
        files_to_upload = [
            (fp, size) for fp, size in all_files
            if not self.checkpoint.is_uploaded(str(fp))
        ]
        
        if not files_to_upload:
            print("✓ All files already uploaded!")
            return
        
        # Calculate totals
        total_files = len(all_files)
        remaining_files = len(files_to_upload)
        total_size = sum(size for _, size in all_files)
        remaining_size = sum(size for _, size in files_to_upload)
        uploaded_size = self.checkpoint.state['uploaded_size']
        
        print(f"\n📊 Upload Summary:")
        print(f"   Total files: {total_files}")
        print(f"   Already uploaded: {total_files - remaining_files}")
        print(f"   Remaining: {remaining_files}")
        print(f"   Total size: {self.format_size(total_size)}")
        print(f"   Remaining size: {self.format_size(remaining_size)}")
        print()
        
        # Initialize time tracking
        start_time = time.time()
        if self.checkpoint.state['start_time'] is None:
            self.checkpoint.state['start_time'] = start_time
        else:
            start_time = self.checkpoint.state['start_time']
        
        # Pre-create all folder structures (thread-safe, done sequentially)
        print("📁 Creating folder structure...")
        folder_map = {}
        if not self.source_path.is_file():
            unique_folders = set()
            for file_path, _ in files_to_upload:
                folder_path = file_path.parent
                unique_folders.add(folder_path)
            
            for folder_path in sorted(unique_folders):  # Sort for consistent order
                folder_map[folder_path] = self.create_folder_structure(folder_path)
        
        print(f"✓ Prepared {len(folder_map)} folders\n")
        print(f"🚀 Starting parallel uploads with {self.max_workers} workers...\n")
        
        # Upload files in parallel with thread-safe progress tracking
        completed_count = 0
        failed_files = []
        current_uploaded_size = uploaded_size
        last_progress_update = time.time()
        progress_lock = threading.Lock()
        stats_lock = threading.Lock()
        
        def upload_with_progress(file_info):
            """Wrapper function for parallel uploads with progress tracking."""
            file_path, file_size = file_info
            folder_id = folder_map.get(file_path.parent) if not self.source_path.is_file() else None
            
            try:
                file_name = file_path.name
                # Show starting message for all files (helps track what's happening)
                with progress_lock:
                    print(f"\n  → Starting: {file_name} ({self.format_size(file_size)})", flush=True)
                
                success = self.upload_file(file_path, folder_id)
                
                if success:
                    # Clear the individual file progress line and show completion
                    with progress_lock:
                        # Clear the progress line and show completion
                        print(f"\r  ✓ Completed: {file_name} ({self.format_size(file_size)})" + " " * 50, flush=True)
                        print()  # New line after completion
                
                return (file_path, file_size, success, None)
            except Exception as e:
                # Always show errors with full details
                error_msg = f"{type(e).__name__}: {str(e)}"
                with progress_lock:
                    print(f"\n  ✗ Error in {file_path.name}: {error_msg}", flush=True)
                return (file_path, file_size, False, error_msg)
        
        def progress_monitor():
            """Background thread to periodically update progress display."""
            nonlocal last_progress_update
            monitor_start = time.time()
            last_net_io = psutil.net_io_counters()
            last_net_time = monitor_start
            smooth_speed = 0.0  # Smoothed speed in bytes/sec
            
            # Show initial message
            with progress_lock:
                print("\r[0/{}] Starting uploads...".format(remaining_files), end='', flush=True)
            
            while completed_count < remaining_files and not self.interrupted:
                time.sleep(1.0)  # Update every 1 second for more responsive display
                with stats_lock:
                    local_completed = completed_count
                    local_uploaded = current_uploaded_size
                
                with progress_lock:
                    current_time = time.time()
                    session_uploaded = local_uploaded - uploaded_size
                    
                    # SIZE-based progress (not file-count)
                    if remaining_size > 0:
                        progress_pct = min(100.0, (session_uploaded / remaining_size) * 100)
                    else:
                        progress_pct = 0.0
                    
                    # Calculate speed from network I/O (psutil) for accuracy
                    try:
                        cur_net = psutil.net_io_counters()
                        net_dt = current_time - last_net_time
                        if net_dt > 0 and last_net_io:
                            net_speed = (cur_net.bytes_sent - last_net_io.bytes_sent) / net_dt
                            # Smooth the speed (EMA: 30% new, 70% old)
                            if smooth_speed > 0:
                                smooth_speed = smooth_speed * 0.7 + net_speed * 0.3
                            else:
                                smooth_speed = net_speed
                        last_net_io = cur_net
                        last_net_time = current_time
                    except Exception:
                        # Fallback: overall average speed
                        elapsed_session = current_time - monitor_start
                        if elapsed_session > 0 and session_uploaded > 0:
                            smooth_speed = session_uploaded / elapsed_session
                    
                    # Also update the time estimator (for ETA)
                    if local_completed > 0:
                        self.time_estimator.update(local_uploaded, current_time)
                    
                    # Build progress string
                    progress_str = (f"\r[{local_completed}/{remaining_files}] "
                                  f"Progress: {progress_pct:.1f}% | "
                                  f"Uploaded: {self.format_size(session_uploaded)}/{self.format_size(remaining_size)}")
                    
                    # Show speed (use smoothed network speed)
                    if smooth_speed > 1024:  # At least 1KB/s
                        progress_str += f" | Speed: {self.format_size(smooth_speed)}/s"
                    
                    # ETA based on smooth speed
                    remaining_bytes = max(0, remaining_size - session_uploaded)
                    if smooth_speed > 1024 and remaining_bytes > 0:
                        eta_secs = remaining_bytes / smooth_speed
                        if eta_secs < 86400 * 7:
                            progress_str += f" | ETA: ~{self.format_time(eta_secs)}"
                        else:
                            progress_str += f" | ETA: ~{int(eta_secs / 86400)} days"
                    
                    print(progress_str, end='', flush=True)
                    last_progress_update = current_time
        
        # Start progress monitor thread
        monitor_thread = threading.Thread(target=progress_monitor, daemon=True)
        monitor_thread.start()
        
        # Use ThreadPoolExecutor for parallel uploads
        with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
            # Submit all upload tasks
            future_to_file = {
                executor.submit(upload_with_progress, (fp, size)): (fp, size, idx)
                for idx, (fp, size) in enumerate(files_to_upload, 1)
            }
            
            print(f"✓ Submitted {len(future_to_file)} upload tasks to {self.max_workers} workers\n")
            
            # Process completed uploads as they finish
            futures_processed = 0
            for future in as_completed(future_to_file):
                # Check if drive is still available
                if not os.path.exists(str(self.source_path)):
                    print(f"\n⚠ Source path not found at {self.source_path} - Auto-pausing upload")
                    self.pause_event.clear()
                    executor.shutdown(wait=False, cancel_futures=True)
                    break
                
                futures_processed += 1
                if self.interrupted:
                    executor.shutdown(wait=False, cancel_futures=True)
                    break
                
                file_path, file_size, idx = future_to_file[future]
                try:
                    # Get result (no timeout - as_completed handles this)
                    result_file_path, result_file_size, success, error = future.result()
                    
                    with stats_lock:
                        completed_count += 1
                        if success:
                            current_uploaded_size += result_file_size
                            # Update time estimator immediately
                            current_time = time.time()
                            self.time_estimator.update(current_uploaded_size, current_time)
                        else:
                            failed_files.append((result_file_path, error))
                            with progress_lock:
                                # Show the actual error message
                                error_msg = error if error else "Unknown error"
                                print(f"\n  ⚠ Failed: {result_file_path.name} - {error_msg}")
                    
                    # Save checkpoint periodically (every 10 files or on completion)
                    if completed_count % 10 == 0 or completed_count == remaining_files:
                        self.checkpoint.save()
                        
                except Exception as e:
                    with stats_lock:
                        failed_files.append((file_path, str(e)))
                        completed_count += 1  # Count failed as completed to avoid infinite loop
                    with progress_lock:
                        error_msg = str(e)
                        if "timeout" in error_msg.lower():
                            print(f"\n  ⏱ Timeout: {file_path.name} (upload took >5 minutes, will retry on next run)")
                        else:
                            print(f"\n  ✗ Error processing {file_path.name}: {error_msg}")
                    
                    # Save checkpoint even on error
                    if completed_count % 10 == 0:
                        self.checkpoint.save()
        
        print()  # New line after progress updates
        
        # Final summary
        elapsed_total = time.time() - start_time
        print(f"\n{'='*60}")
        if failed_files:
            print(f"⚠ Upload completed with {len(failed_files)} failures")
            print(f"   Failed files will be retried on next run")
        else:
            print(f"✓ Upload completed successfully!")
        print(f"   Total time: {self.format_time(elapsed_total)}")
        print(f"   Files uploaded: {self.checkpoint.state['processed_files']}/{total_files}")
        print(f"   Total size uploaded: {self.format_size(self.checkpoint.state['uploaded_size'])}")
        if elapsed_total > 0:
            avg_speed = self.checkpoint.state['uploaded_size'] / elapsed_total
            print(f"   Average speed: {self.format_size(avg_speed)}/s")
        
        # Clean up checkpoint if everything is done
        if self.checkpoint.state['processed_files'] == total_files and not failed_files:
            if os.path.exists(CHECKPOINT_FILE):
                os.remove(CHECKPOINT_FILE)
            print("   Checkpoint file cleaned up.")


def main(argv=None):
    """Main entry point."""
    import argparse
    
    parser = argparse.ArgumentParser(
        description='Upload files to Google Drive with resume support'
    )
    parser.add_argument(
        'source',
        help='Source file or directory to upload'
    )
    parser.add_argument(
        '--destination-id',
        dest='destination_id',
        help='Google Drive folder ID to upload into directly'
    )
    parser.add_argument(
        '--root-folder-name',
        dest='root_folder_name',
        default=DEFAULT_UPLOAD_ROOT_NAME,
        help=(
            'Managed top-level Google Drive folder name to create/use when --destination-id '
            'is not provided (default: %(default)s). Use "" to upload directly to Drive root.'
        )
    )
    parser.add_argument(
        '--reset',
        action='store_true',
        help='Reset checkpoint and start fresh'
    )
    parser.add_argument(
        '--workers',
        type=int,
        default=8,
        help='Number of parallel upload workers (default: 8, max recommended: 15 to avoid SSL errors)'
    )
    
    args = parser.parse_args(argv)
    
    # Validate source path
    source_path = Path(args.source)
    if not source_path.exists():
        print(f"ERROR: Source path does not exist: {source_path}")
        sys.exit(1)
    
    # Create uploader with parallel workers
    max_workers = min(args.workers, 15)  # Cap at 15 to avoid SSL/connection issues
    if max_workers != args.workers:
        print(f"⚠ Warning: Workers capped at {max_workers} to avoid connection issues")
    uploader = GoogleDriveUploader(
        str(source_path),
        args.destination_id,
        max_workers=max_workers,
        root_folder_name=args.root_folder_name,
    )
    
    # Reset checkpoint if requested
    if args.reset:
        print("🔄 Resetting checkpoint...")
        uploader.checkpoint.reset()
        print("✓ Checkpoint reset")
    
    # Authenticate
    uploader.authenticate()
    
    # Start upload
    uploader.upload_all()


if __name__ == '__main__':
    main()
