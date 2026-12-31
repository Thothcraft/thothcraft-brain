"""File management endpoints."""

import base64
import json
import mimetypes
import os
import queue
import re
import threading
import time
import zipfile
from collections import OrderedDict
from datetime import datetime
from typing import Callable, Dict, Any, Iterator, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Response, Request, status, UploadFile, File as FastAPIFile, Form
from fastapi.responses import StreamingResponse
from sqlalchemy import or_
from sqlalchemy.orm import defer, Session

from server.db import get_db, SessionLocal
from server.auth import get_current_user
from server.entitlements import check_download_allowed
from server.storage import (
    check_egress_allowed,
    check_upload_allowed,
    record_egress,
)
from server.db import User, File, DeviceFile, Device, DeviceCommand, DatasetFile, TrainingDataset, FileDeviceUpdate
from server.utils.logging_utils import log_request_start, log_response, log_error
from server.utils.error_handler import (
    APIError, handle_api_error, file_error, validation_error, 
    not_found_error, ErrorCode
)
from .models import FileUploadSimpleRequest, FileUploadResponse

router = APIRouter(prefix="/file", tags=["files"])
SIMPLE_UPLOAD_MAX_BYTES = int(os.getenv("SIMPLE_UPLOAD_MAX_BYTES", str(250 * 1024 * 1024)))
CONTAINER_CACHE_MAX_BYTES = int(os.getenv("CONTAINER_CACHE_MAX_BYTES", str(128 * 1024 * 1024)))
CONTAINER_CACHE_TTL_SECONDS = int(os.getenv("CONTAINER_CACHE_TTL_SECONDS", "120"))
_container_cache: "OrderedDict[tuple[int, str, int], tuple[float, bytes]]" = OrderedDict()
_container_cache_lock = threading.Lock()
_container_cache_bytes = 0


def _original_filename(stored_filename: str) -> str:
    parts = stored_filename.split('_', 3)
    return parts[-1] if len(parts) >= 4 else stored_filename


def _generate_file_sample(content: bytes, filename: str, max_lines: int = 64):
    """Return (sample_text, data_type): the first lines of a text file.

    Replaces the removed server.ml_training preview helper. Binary files
    return (None, detected_type).
    """
    lower = (filename or "").lower()
    data_type = "unknown"
    if "csi" in lower:
        data_type = "csi"
    elif "imu" in lower:
        data_type = "imu"
    try:
        text = content.decode("utf-8", errors="strict")
    except (UnicodeDecodeError, ValueError):
        return None, data_type
    lines = text.splitlines()
    if data_type == "unknown" and lines:
        header = lines[0].lower()
        if header.startswith("type,seq") or "sig_len" in header or "subcarrier" in header:
            data_type = "csi"
        elif "accel" in header or "gyro" in header:
            data_type = "imu"
        elif "," in header:
            data_type = "csv"
    return "\n".join(lines[:max_lines]), data_type


def _get_file_sample_info(content: bytes, filename: str) -> Dict[str, Any]:
    """Minimal sample metadata (line/byte counts) for preview responses."""
    return {
        "total_lines": content.count(b"\n") + (0 if content.endswith(b"\n") or not content else 1),
        "file_size": len(content),
        "filename": filename,
    }


def _file_content(file_record: File, storage_client=None) -> Optional[bytes]:
    if file_record.storage_path:
        try:
            from server.utils.supabase_storage import download_file_sync
            path_parts = file_record.storage_path.split('/', 1)
            if len(path_parts) == 2:
                bucket, path = path_parts
                success, content = download_file_sync(bucket, path, client=storage_client)
                if success and content:
                    return content
        except Exception as storage_error:
            log_error(f"Failed to download from storage, trying DB: {storage_error}")
    return file_record.content


def _container_content(file_record: File) -> Optional[bytes]:
    """Cache immutable container bytes briefly across metadata/frame requests."""
    global _container_cache_bytes
    key = (int(file_record.fileId), str(file_record.storage_path or "db"), int(file_record.size or 0))
    now = time.monotonic()
    with _container_cache_lock:
        cached = _container_cache.get(key)
        if cached and now - cached[0] <= CONTAINER_CACHE_TTL_SECONDS:
            _container_cache.move_to_end(key)
            return cached[1]
        if cached:
            _container_cache_bytes -= len(cached[1])
            del _container_cache[key]

    content = _file_content(file_record)
    if content is None or len(content) > CONTAINER_CACHE_MAX_BYTES:
        return content

    with _container_cache_lock:
        existing = _container_cache.pop(key, None)
        if existing:
            _container_cache_bytes -= len(existing[1])
        _container_cache[key] = (now, content)
        _container_cache_bytes += len(content)
        while _container_cache and _container_cache_bytes > CONTAINER_CACHE_MAX_BYTES:
            _, (_, evicted) = _container_cache.popitem(last=False)
            _container_cache_bytes -= len(evicted)
    return content


class _StreamingZipWriter:
    """A non-seekable zip target that applies backpressure to the producer."""

    def __init__(self, chunks: "queue.Queue[object]", cancelled: threading.Event):
        self.chunks = chunks
        self.cancelled = cancelled

    def write(self, data: bytes) -> int:
        if not data:
            return 0
        while not self.cancelled.is_set():
            try:
                self.chunks.put(bytes(data), timeout=0.25)
                return len(data)
            except queue.Full:
                continue
        raise BrokenPipeError("Archive download was cancelled")

    def flush(self) -> None:
        return None


def _stream_zip(
    entries: list[tuple[int, str]],
    record_loader: Optional[Callable[[int], Optional[File]]] = None,
) -> Iterator[bytes]:
    """Build a ZIP concurrently so clients receive data as files are fetched."""
    chunks: "queue.Queue[object]" = queue.Queue(maxsize=16)
    cancelled = threading.Event()
    finished = object()

    def produce() -> None:
        writer = _StreamingZipWriter(chunks, cancelled)
        archive_db = None
        try:
            import httpx

            load_record = record_loader
            if load_record is None:
                archive_db = SessionLocal()
                load_record = lambda file_id: archive_db.query(File).filter(File.fileId == file_id).first()

            # Capture files are mostly MP4/BIN/CSV. Storing them avoids a long,
            # CPU-heavy preparation phase and lets the first bytes leave at once.
            with httpx.Client(timeout=300.0) as storage_client:
                with zipfile.ZipFile(writer, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as archive:
                    failed_names = []
                    for file_id, archive_name in entries:
                        if cancelled.is_set():
                            break
                        record = load_record(file_id)
                        if record is None:
                            failed_names.append(archive_name)
                            continue
                        try:
                            content = _file_content(record, storage_client=storage_client)
                            if content is not None:
                                archive.writestr(archive_name, content)
                            else:
                                failed_names.append(archive_name)
                        finally:
                            if archive_db is not None:
                                archive_db.expunge(record)
                    if failed_names:
                        archive.writestr(
                            "_DOWNLOAD_ERRORS.txt",
                            "The following cloud files could not be retrieved:\n"
                            + "\n".join(failed_names)
                            + "\n",
                        )
        except BrokenPipeError:
            pass
        except Exception as exc:
            log_error(f"Streaming ZIP failed: {exc}")
        finally:
            if archive_db is not None:
                archive_db.close()
            while not cancelled.is_set():
                try:
                    chunks.put(finished, timeout=0.25)
                    break
                except queue.Full:
                    continue

    producer = threading.Thread(target=produce, name="minute-zip-stream", daemon=True)
    producer.start()
    try:
        while True:
            chunk = chunks.get()
            if chunk is finished:
                break
            yield chunk  # type: ignore[misc]
    finally:
        cancelled.set()


def _device_file_for_upload(db: Session, device: Optional[Device], upload_filename: str) -> Optional[DeviceFile]:
    """Find the DeviceFile row matching a sanitized uploaded minute filename."""
    if not device or not upload_filename:
        return None

    upload_key = upload_filename.replace("/", "_")
    records = db.query(DeviceFile).filter(DeviceFile.device_id == device.deviceId).all()
    for record in records:
        stored = str(record.filename or "")
        if stored == upload_filename or stored.replace("/", "_") == upload_key:
            return record
    return None

@router.get("/files", response_model=Dict[str, Any], status_code=status.HTTP_200_OK)
async def list_files(
    limit: int = Query(50, ge=1, le=200, description="Maximum number of files to return"),
    offset: int = Query(0, ge=0, description="Number of files to skip"),
    device_id: Optional[str] = Query(None, description="Filter by source device"),
    content_type: Optional[str] = Query(None, description="Filter by content type"),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
) -> Dict[str, Any]:
    """List files uploaded to cloud storage.
    
    Purpose: Retrieve paginated list of user's uploaded files, optionally filtered by device
    
    Args:
        limit: Maximum number of files to return (1-200)
        offset: Number of files to skip
        device_id: Optional filter by source device
        content_type: Optional filter by content type
        
    Returns:
        Dict containing files array, count, and pagination info
    """
    try:
        log_request_start("/file/files", "GET", None, None, current_user.userId)
        
        # Build query
        query = db.query(File).filter(
            File.userId == current_user.userId,
            File.filename.like("file_%")  # Only get files uploaded via file endpoints
        )
        
        # Apply filters
        if device_id:
            query = query.filter(File.filename.like(f"file_{device_id}_%"))
        
        if content_type:
            query = query.filter(File.content_type == content_type)
        
        # Get files with pagination - exclude content column for performance
        files = query.with_entities(
            File.fileId,
            File.filename,
            File.size,
            File.content_type,
            File.uploaded_at,
            File.file_hash,
            File.labels,
            File.folder_id
        ).order_by(File.uploaded_at.desc()).offset(offset).limit(limit + 1).all()
        
        has_more = len(files) > limit
        if has_more:
            files = files[:limit]
        
        file_list = []
        for file in files:
            # file is now a tuple: (file_id, filename, size, content_type, uploaded_at, file_hash, labels, folder_id)
            file_id, filename, size, content_type, uploaded_at, file_hash, labels, folder_id = file
            
            # Extract original filename from stored filename
            parts = filename.split('_', 3)
            original_filename = parts[-1] if len(parts) >= 4 else filename
            
            # Extract device_id from filename
            extracted_device_id = None
            if len(parts) >= 4 and parts[1] != "user":
                extracted_device_id = parts[1]
            
            # Try to parse metadata from file_hash field
            metadata = {}
            if file_hash:
                try:
                    metadata = json.loads(file_hash)
                except (json.JSONDecodeError, TypeError):
                    pass
            
            # Parse labels from JSON string
            parsed_labels = []
            if labels:
                try:
                    parsed_labels = json.loads(labels)
                except (json.JSONDecodeError, TypeError):
                    pass
            
            file_info = {
                "file_id": file_id,
                "filename": original_filename,
                "size": size,
                "content_type": content_type,
                "uploaded_at": uploaded_at.isoformat(),
                "device_id": extracted_device_id,
                "on_cloud": True,  # Files in this list are always on cloud
                "metadata": metadata,
                "labels": parsed_labels,
                "folder_id": folder_id
            }
            file_list.append(file_info)
        
        log_response(200, f"Retrieved {len(file_list)} files", "/file/files")
        return {
            "success": True,
            "files": file_list,
            "total": len(file_list),
            "pagination": {
                "limit": limit,
                "offset": offset,
                "has_more": has_more,
                "next_offset": offset + limit if has_more else None
            },
            "operation": "list_files",
            "status": "completed"
        }
    except Exception as e:
        log_error(f"Error listing files: {str(e)}")
        # Return a consistent error response structure
        return {
            "success": False,
            "files": [],
            "pagination": {
                "total": 0,
                "limit": limit,
                "offset": offset,
                "has_more": False,
                "next_offset": None
            },
            "operation": "list_files",
            "status": "error",
            "error": str(e)
        }


@router.post("/upload", response_model=FileUploadResponse)
async def upload_file_simple(
    request: FileUploadSimpleRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    fastapi_request: Request = None
) -> Dict[str, Any]:
    """Upload a file with simplified interface.
    
    Purpose: Store files uploaded from devices or applications
    
    Args:
        request: File upload request with filename, content, and metadata
        
    Returns:
        FileUploadResponse: Upload confirmation with file_id and size
    """
    try:
        log_request_start(
            "/file/upload", 
            "POST", 
            fastapi_request, 
            remote_addr=None, 
            user_id=current_user.userId
        )
        
        # Decode content if base64
        if request.is_base64:
            try:
                content_bytes = base64.b64decode(request.content)
            except Exception as e:
                raise HTTPException(status_code=400, detail=f"Invalid base64 content: {str(e)}")
        else:
            content_bytes = request.content.encode('utf-8')
        
        if len(content_bytes) > SIMPLE_UPLOAD_MAX_BYTES:
            max_mb = SIMPLE_UPLOAD_MAX_BYTES // (1024 * 1024)
            raise HTTPException(status_code=413, detail=f"File too large (max {max_mb}MB)")

        check_upload_allowed(db, current_user, len(content_bytes))

        owned_device = None
        if request.device_id:
            owned_device = db.query(Device).filter(
                Device.device_uuid == request.device_id,
                Device.userId == current_user.userId,
            ).first()
            if not owned_device:
                # Do not reveal whether another account owns the identifier.
                raise HTTPException(status_code=404, detail="Device not found")
            scopes = current_user.get("scopes", []) if hasattr(current_user, "get") else []
            token_device_id = current_user.get("device_id") if hasattr(current_user, "get") else None
            if "device" in (scopes or []) and token_device_id != request.device_id:
                raise HTTPException(status_code=403, detail="Device token does not match upload device")
        
        # Generate unique filename
        timestamp = int(time.time())
        if request.device_id:
            unique_filename = f"file_{request.device_id}_{timestamp}_{request.filename}"
        else:
            unique_filename = f"file_user_{timestamp}_{request.filename}"
        
        # Determine content type
        content_type = request.content_type or mimetypes.guess_type(request.filename)[0] or "application/octet-stream"
        
        # Check for existing file with same name from same device (optional deduplication)
        timeline_only = isinstance(request.metadata, dict) and request.metadata.get("timeline_only") is True
        if request.device_id and not timeline_only:
            existing_file = db.query(File).filter(
                File.userId == current_user.userId,
                File.filename.like(f"file_{request.device_id}_%_{request.filename}")
            ).first()
            
            if existing_file:
                # Update DeviceFile record even if file already exists
                try:
                    device = owned_device
                    
                    if device:
                        device_file = _device_file_for_upload(db, device, request.filename)
                        
                        if device_file:
                            device_file.on_cloud = True
                            device_file.upload_requested = False
                            device_file.cloud_file_id = existing_file.fileId
                            db.commit()
                            log_response(200, f"DeviceFile updated (existing): {request.filename} now on cloud", "/file/upload")
                except Exception as e:
                    log_error(f"Error updating DeviceFile for existing file: {e}")
                
                log_response(200, f"File already exists: {request.filename}", "/file/upload")
                return {
                    "success": True,
                    "file_id": existing_file.fileId,
                    "filename": request.filename,
                    "size": existing_file.size,
                    "message": "File already exists"
                }
        
        # Detect file type using content-based analysis (extension + first-line)
        from server.file_type_detector import detect_file_type, DetectedFileType
        
        detection = detect_file_type(content_bytes[:8192], request.filename)
        
        # Map detected type to data_type string
        type_to_data_type = {
            DetectedFileType.CSI: "csi",
            DetectedFileType.GENERAL_CSV: "csv",
            DetectedFileType.IMU: "imu",
            DetectedFileType.IMAGE: "image",
            DetectedFileType.VIDEO: "video",
            DetectedFileType.AUDIO: "audio",
            DetectedFileType.NUMPY: "numpy",
        }
        data_type = type_to_data_type.get(detection.detected_type, "unknown")
        
        request_metadata = request.metadata if isinstance(request.metadata, dict) else {}
        file_metadata = {
            "original_filename": request.filename,
            "content_type": content_type,
            "upload_timestamp": datetime.now().isoformat(),
            "device_id": request.device_id,
            "user_id": current_user.userId,
            "is_base64_encoded": request.is_base64,
            # Detection metadata
            "detected_type": detection.detected_type.value,
            "detection_confidence": detection.confidence,
            "detection_method": detection.detection_method,
            "is_csi": detection.is_csi,
            # User-fillable fields (empty by default)
            "labels": [],
            "primary_label": "",
            "description": "",
            "subject_id": "",
            "environment": "",
            "activity": "",
            **request_metadata,
        }
        
        # Add CSI-specific metadata
        if detection.is_csi:
            file_metadata["csi_array_length"] = detection.csi_array_length
            file_metadata["header_columns"] = detection.header_columns
        
        # Add CSV column info for general CSV
        if detection.detected_type == DetectedFileType.GENERAL_CSV:
            file_metadata["header_columns"] = detection.header_columns
            file_metadata["column_types"] = detection.statistics.get("column_types", {})
        
        # Add validation statistics
        if detection.statistics:
            file_metadata["statistics"] = detection.statistics
        
        log_response(200, f"Detected type for {request.filename}: {detection.detected_type.value} (confidence={detection.confidence})", "/file/upload")
        
        # Generate sample content for quick preview
        sample_content = None
        try:
            sample_content, _ = _generate_file_sample(content_bytes, request.filename)
            log_response(200, f"Generated sample for {request.filename}: sample_len={len(sample_content) if sample_content else 0}", "/file/upload")
        except Exception as sample_err:
            log_error(f"Failed to generate file sample: {sample_err}")
        
        # Save file record first (without content if using storage)
        db_file = File(
            userId=current_user.userId,
            filename=unique_filename,
            size=len(content_bytes),
            content_type=content_type,
            uploaded_at=datetime.now(),
            file_hash=json.dumps(file_metadata),
            sample_content=sample_content,
            data_type=data_type
        )
        db.add(db_file)
        db.commit()
        db.refresh(db_file)
        
        # Try to upload to Supabase Storage first
        storage_path = None
        try:
            from server.utils.supabase_storage import upload_file_sync, generate_storage_path, is_storage_configured, BUCKET_FILES
            
            if is_storage_configured():
                path = generate_storage_path(current_user.userId, db_file.fileId, request.filename)
                success, result = upload_file_sync(BUCKET_FILES, path, content_bytes, content_type)
                
                if success:
                    storage_path = result
                    db_file.storage_path = storage_path
                    db_file.content = None  # Don't store in DB if in storage
                    db.commit()
                    log_response(200, f"File uploaded to Supabase Storage: {storage_path}", "/file/upload")
                else:
                    # Fall back to DB storage
                    log_error(f"Supabase Storage upload failed, falling back to DB: {result}")
                    db_file.content = content_bytes
                    db.commit()
            else:
                # No storage configured, use DB
                db_file.content = content_bytes
                db.commit()
        except Exception as storage_error:
            log_error(f"Storage error, falling back to DB: {storage_error}")
            db_file.content = content_bytes
            db.commit()
        
        # If this upload is from a device, update the DeviceFile record
        if request.device_id:
            try:
                # Find the device by UUID
                device = owned_device
                
                if device:
                    device_file = _device_file_for_upload(db, device, request.filename)
                    
                    if device_file:
                        device_file.on_cloud = True
                        device_file.upload_requested = False
                        device_file.cloud_file_id = db_file.fileId
                        db.commit()
                        log_response(200, f"DeviceFile updated: {request.filename} now on cloud (file_id={db_file.fileId})", "/file/upload")
            except Exception as e:
                log_error(f"Error updating DeviceFile record: {e}")
                # Don't fail the upload if DeviceFile update fails
        
        log_response(200, f"File uploaded: {request.filename} ({len(content_bytes)} bytes)", "/file/upload")
        return {
            "success": True,
            "file_id": db_file.fileId,
            "filename": request.filename,
            "size": len(content_bytes),
            "message": "File uploaded successfully"
        }
        
    except HTTPException as he:
        log_error(f"HTTPException in file upload: {str(he.detail)}")
        raise
    except Exception as e:
        import traceback
        error_details = traceback.format_exc()
        log_error(f"Error uploading file: {str(e)}\n{error_details}")
        raise HTTPException(status_code=500, detail=f"Failed to upload file: {str(e)}")


@router.post("/upload-multipart", response_model=FileUploadResponse)
async def upload_file_multipart(
    file: UploadFile = FastAPIFile(...),
    device_id: Optional[str] = Form(None),
    labels: Optional[str] = Form(None),
    folder_id: Optional[int] = Form(None),
    relative_path: Optional[str] = Form(None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    fastapi_request: Request = None
) -> Dict[str, Any]:
    """Upload a file using multipart form data.
    
    Purpose: Store files uploaded from web browser with progress support
    
    Args:
        file: The uploaded file (multipart form data)
        device_id: Optional device identifier
        labels: Optional JSON array of labels for the file
        folder_id: Optional folder ID to place the file in
        relative_path: Optional relative path within folder
        
    Returns:
        FileUploadResponse: Upload confirmation with file_id and size
    """
    import logging
    logger = logging.getLogger(__name__)
    
    try:
        log_request_start(
            "/file/upload-multipart", 
            "POST", 
            fastapi_request, 
            remote_addr=None, 
            user_id=current_user.userId
        )
        
        raw_filename = file.filename or "unnamed_file"
        logger.info(f"Starting multipart upload: {raw_filename}")

        # Quota check uses the declared size when available; the stream
        # is still bounded by SIMPLE_UPLOAD_MAX_BYTES downstream.
        check_upload_allowed(db, current_user, getattr(file, "size", None) or 0)
        
        # Extract base filename from path (frontend may send relative paths like "train/drink.csv")
        # Use the last component as the actual filename
        filename = os.path.basename(raw_filename.replace('\\', '/'))
        if not filename:
            filename = "unnamed_file"
        
        # Store the original relative path for folder organization
        if relative_path is None and '/' in raw_filename:
            relative_path = raw_filename
        
        # Basic security check on the base filename only
        if '..' in filename:
            raise HTTPException(status_code=400, detail="Invalid filename - path traversal not allowed")
        
        # Check for dangerous extensions
        dangerous_extensions = ['.exe', '.bat', '.cmd', '.scr', '.pif', '.com']
        if any(filename.lower().endswith(ext) for ext in dangerous_extensions):
            raise HTTPException(status_code=400, detail="File type not allowed")
        
        # Read file content in chunks to avoid memory issues
        logger.info(f"Reading file content: {filename}")
        chunks = []
        total_size = 0
        chunk_size = 1024 * 1024  # 1MB chunks
        while True:
            chunk = await file.read(chunk_size)
            if not chunk:
                break
            chunks.append(chunk)
            total_size += len(chunk)
            # Check size limit during read
            max_size = current_user.max_file_size if hasattr(current_user, 'max_file_size') else 104_857_600  # Default 100MB
            if total_size > max_size:
                max_size_mb = max_size / (1024 * 1024)
                raise HTTPException(status_code=413, detail=f"File too large (max {max_size_mb:.1f}MB)")
        
        content_bytes = b''.join(chunks)
        logger.info(f"File read complete: {filename} ({len(content_bytes)} bytes)")

        if device_id:
            owned_device = db.query(Device).filter(
                Device.device_uuid == device_id,
                Device.userId == current_user.userId,
            ).first()
            if not owned_device:
                raise HTTPException(status_code=404, detail="Device not found")
            scopes = current_user.get("scopes", []) if hasattr(current_user, "get") else []
            token_device_id = current_user.get("device_id") if hasattr(current_user, "get") else None
            if "device" in (scopes or []) and token_device_id != device_id:
                raise HTTPException(status_code=403, detail="Device token does not match upload device")
        
        # Generate unique filename
        timestamp = int(time.time())
        if device_id:
            unique_filename = f"file_{device_id}_{timestamp}_{filename}"
        else:
            unique_filename = f"file_user_{timestamp}_{filename}"
        
        # Determine content type
        content_type = file.content_type or mimetypes.guess_type(filename)[0] or "application/octet-stream"
        
        # Detect file type using content-based analysis (extension + first-line)
        from server.file_type_detector import detect_file_type, DetectedFileType
        
        detection = detect_file_type(content_bytes[:8192], filename)
        
        # Map detected type to data_type string
        type_to_data_type = {
            DetectedFileType.CSI: "csi",
            DetectedFileType.GENERAL_CSV: "csv",
            DetectedFileType.IMU: "imu",
            DetectedFileType.IMAGE: "image",
            DetectedFileType.VIDEO: "video",
            DetectedFileType.AUDIO: "audio",
            DetectedFileType.NUMPY: "numpy",
        }
        data_type = type_to_data_type.get(detection.detected_type, "unknown")
        
        # Parse labels from JSON string if provided
        parsed_labels = []
        if labels:
            try:
                parsed_labels = json.loads(labels)
                if not isinstance(parsed_labels, list):
                    parsed_labels = [str(parsed_labels)]
            except json.JSONDecodeError:
                parsed_labels = [labels]  # Use as single label if not valid JSON
        
        # Create file metadata with detection results
        file_metadata = {
            "original_filename": filename,
            "content_type": content_type,
            "upload_timestamp": datetime.now().isoformat(),
            "device_id": device_id,
            "user_id": current_user.userId,
            "upload_method": "multipart",
            "folder_id": folder_id,
            "relative_path": relative_path,
            # Detection metadata
            "detected_type": detection.detected_type.value,
            "detection_confidence": detection.confidence,
            "detection_method": detection.detection_method,
            "is_csi": detection.is_csi,
            # User-fillable fields
            "labels": parsed_labels,
            "primary_label": parsed_labels[0] if parsed_labels else "",
            "description": "",
            "subject_id": "",
            "environment": "",
            "activity": "",
        }
        
        # Add CSI-specific metadata
        if detection.is_csi:
            file_metadata["csi_array_length"] = detection.csi_array_length
            file_metadata["header_columns"] = detection.header_columns
        
        # Add CSV column info for general CSV
        if detection.detected_type == DetectedFileType.GENERAL_CSV:
            file_metadata["header_columns"] = detection.header_columns
            file_metadata["column_types"] = detection.statistics.get("column_types", {})
        
        # Add validation statistics
        if detection.statistics:
            file_metadata["statistics"] = detection.statistics
        
        logger.info(f"Detected type for {filename}: {detection.detected_type.value} (confidence={detection.confidence})")
        
        # Generate sample content for quick preview
        sample_content = None
        try:
            sample_content, _ = _generate_file_sample(content_bytes, filename)
            # Ensure no NUL characters in sample_content (PostgreSQL text fields can't contain NUL)
            if sample_content:
                sample_content = sample_content.replace('\x00', '')
            logger.info(f"Generated sample for {filename}: sample_len={len(sample_content) if sample_content else 0}")
        except Exception as sample_err:
            logger.warning(f"Failed to generate file sample: {sample_err}")
        
        # Save file to database
        logger.info(f"Saving to database: {filename}")
        
        # Sanitize file_hash JSON to remove any NUL characters
        file_hash_json = json.dumps(file_metadata)
        file_hash_json = file_hash_json.replace('\x00', '')
        
        # Sanitize sample_content one more time
        if sample_content:
            sample_content = sample_content.replace('\x00', '')
        
        db_file = File(
            userId=current_user.userId,
            filename=unique_filename,
            content=content_bytes,
            size=len(content_bytes),
            content_type=content_type,
            uploaded_at=datetime.now(),
            file_hash=file_hash_json,
            sample_content=sample_content,
            data_type=data_type,
            folder_id=folder_id,
            labels=json.dumps(parsed_labels) if parsed_labels else None
        )
        db.add(db_file)
        
        try:
            db.commit()
            logger.info(f"Database commit successful: {filename}")
        except Exception as db_error:
            db.rollback()
            logger.error(f"Database commit failed: {db_error}")
            raise HTTPException(status_code=500, detail=f"Database error: {str(db_error)}")
        
        db.refresh(db_file)
        
        log_response(200, f"File uploaded (multipart): {filename} ({len(content_bytes)} bytes)", "/file/upload-multipart")
        return {
            "success": True,
            "file_id": db_file.fileId,
            "filename": filename,
            "size": len(content_bytes),
            "message": "File uploaded successfully"
        }
        
    except HTTPException as he:
        log_error(f"HTTPException in multipart file upload: {str(he.detail)}")
        raise
    except Exception as e:
        import traceback
        error_details = traceback.format_exc()
        log_error(f"Error uploading file (multipart): {str(e)}\n{error_details}")
        raise HTTPException(status_code=500, detail=f"Failed to upload file: {str(e)}")


@router.get("/minute/{minute}/download")
async def download_minute_bundle(
    minute: str,
    device_id: Optional[str] = Query(None, description="Optional source device UUID"),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Download all cloud files for a minute as one zip archive."""
    check_download_allowed(current_user)
    try:
        query = db.query(File).options(defer(File.content)).filter(
            File.userId == current_user.userId,
            File.filename.like("file_%"),
            File.filename.like(f"%{minute}%"),
            or_(File.storage_path.isnot(None), File.content.isnot(None)),
        )
        if device_id:
            query = query.filter(File.filename.like(f"file_{device_id}_%"))

        files = query.order_by(File.filename.asc()).all()
        if not files:
            raise HTTPException(status_code=404, detail="No cloud files found for this minute")

        check_egress_allowed(db, current_user,
                             sum(int(f.size or 0) for f in files))
        used_names = set()
        entries = []
        for file_record in files:
            name = _original_filename(file_record.filename)
            if name in used_names:
                name = f"{file_record.fileId}_{name}"
            used_names.add(name)
            entries.append((file_record.fileId, name))

        if not entries:
            raise HTTPException(status_code=404, detail="Minute files have no downloadable content")

        filename = f"{minute}.zip"
        record_egress(db, current_user.userId,
                      sum(int(f.size or 0) for f in files), source="portal")
        return StreamingResponse(
            _stream_zip(entries),
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "X-Archive-Mode": "streaming",
            },
        )
    except HTTPException:
        raise
    except Exception as e:
        log_error(f"Error downloading minute bundle: {str(e)}")
        raise HTTPException(status_code=500, detail="Failed to download minute bundle")


@router.post("/minutes/download")
async def download_minute_bundles(
    payload: Dict[str, Any] = Body(default={}),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Download multiple selected cloud minutes in one ZIP archive."""
    check_download_allowed(current_user)
    raw_minutes = payload.get("minutes")
    if not isinstance(raw_minutes, list):
        raise HTTPException(status_code=422, detail="minutes must be a list")
    minutes = list(dict.fromkeys(str(value).strip() for value in raw_minutes if str(value).strip()))
    if not minutes or len(minutes) > 5000:
        raise HTTPException(status_code=422, detail="Select between 1 and 5000 minutes")
    for minute in minutes:
        if not re.fullmatch(r"\d{8}_\d{4}", minute):
            raise HTTPException(status_code=422, detail=f"Invalid minute: {minute}")

    query = db.query(File).options(defer(File.content)).filter(
        File.userId == current_user.userId,
        File.filename.like("file_%"),
        or_(File.storage_path.isnot(None), File.content.isnot(None)),
    )
    device_id = str(payload.get("device_id") or "").strip()
    if device_id:
        query = query.filter(File.filename.like(f"file_{device_id}_%"))
    records = query.order_by(File.filename.asc()).all()

    used_names: set[str] = set()
    entries = []
    minute_order = {minute: index for index, minute in enumerate(minutes)}
    minute_pattern = re.compile(r"\d{8}_\d{4}")
    for record in records:
        original = _original_filename(record.filename)
        matches = set(minute_pattern.findall(f"{record.filename} {original}")).intersection(minute_order)
        if not matches:
            continue
        minute = min(matches, key=minute_order.__getitem__)
        archive_name = f"{minute}/{original}"
        if archive_name in used_names:
            archive_name = f"{minute}/{record.fileId}_{original}"
        used_names.add(archive_name)
        entries.append((record.fileId, archive_name))
    if not entries:
        raise HTTPException(status_code=404, detail="Selected minutes have no downloadable cloud files")
    entry_sizes = {r.fileId: int(r.size or 0) for r in records}
    total_bytes = sum(entry_sizes.get(fid, 0) for fid, _ in entries)
    check_egress_allowed(db, current_user, total_bytes)
    record_egress(db, current_user.userId, total_bytes, source="portal")
    timestamp = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
    return StreamingResponse(
        _stream_zip(entries),
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="thoth-captures-{timestamp}.zip"',
            "X-Archive-Mode": "streaming",
            "X-Archive-Minutes": str(len(minutes)),
            "X-Archive-Files": str(len(entries)),
        },
    )


@router.post("/minutes/delete")
async def delete_minute_bundles(
    payload: Dict[str, Any] = Body(default={}),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Delete selected or all uploaded capture minutes for one owned device."""
    device_id = str(payload.get("device_id") or "").strip()
    if not device_id:
        raise HTTPException(status_code=422, detail="device_id is required")
    device = db.query(Device).filter(
        Device.device_uuid == device_id,
        Device.userId == current_user.userId,
    ).first()
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")

    delete_all = payload.get("all") is True
    raw_minutes = payload.get("minutes")
    minutes = list(dict.fromkeys(
        str(value).strip() for value in (raw_minutes if isinstance(raw_minutes, list) else [])
        if str(value).strip()
    ))
    if not delete_all and not minutes:
        raise HTTPException(status_code=422, detail="Select minutes or set all=true")
    if len(minutes) > 5000 or any(not re.fullmatch(r"\d{8}_\d{4}", value) for value in minutes):
        raise HTTPException(status_code=422, detail="Invalid minute selection")

    local_records = db.query(DeviceFile).filter(DeviceFile.device_id == device.deviceId).all()
    local_minutes = {
        str(record.filename) for record in local_records
        if re.fullmatch(r"\d{8}_\d{4}", str(record.filename or ""))
    }
    records = db.query(File).filter(
        File.userId == current_user.userId,
        File.filename.like(f"file_{device_id}_%"),
    ).all()
    minute_pattern = re.compile(r"\d{8}_\d{4}")
    selected_records = []
    selected_minutes: set[str] = set(local_minutes if delete_all else local_minutes.intersection(minutes))
    for record in records:
        found = set(minute_pattern.findall(f"{record.filename} {_original_filename(record.filename)}"))
        if not found:
            continue
        if delete_all or found.intersection(minutes):
            selected_records.append(record)
            selected_minutes.update(found if delete_all else found.intersection(minutes))
    if not selected_minutes:
        raise HTTPException(status_code=404, detail="No capture minutes matched")

    file_ids = [record.fileId for record in selected_records]
    referenced = db.query(DatasetFile).filter(DatasetFile.file_id.in_(file_ids)).first() if file_ids else None
    if referenced:
        raise HTTPException(status_code=409, detail="One or more selected files are used by a dataset")

    try:
        from server.utils.supabase_storage import delete_file as delete_storage_file
        deleted_records: list[File] = []
        storage_failures: list[str] = []
        for record in selected_records:
            if record.storage_path and "/" in record.storage_path:
                bucket, storage_key = record.storage_path.split("/", 1)
                if not await delete_storage_file(bucket, storage_key):
                    storage_failures.append(_original_filename(record.filename))
                    continue
            deleted_records.append(record)
        deleted_file_ids = [record.fileId for record in deleted_records]
        if deleted_file_ids:
            db.query(DeviceFile).filter(DeviceFile.cloud_file_id.in_(deleted_file_ids)).update(
                {DeviceFile.on_cloud: False, DeviceFile.cloud_file_id: None},
                synchronize_session=False,
            )
            # FileDeviceUpdate.fileId is a non-nullable FK with no cascade; clear
            # those rows first or the File delete violates the constraint -> 500.
            db.query(FileDeviceUpdate).filter(FileDeviceUpdate.fileId.in_(deleted_file_ids)).delete(
                synchronize_session=False,
            )
        for record in deleted_records:
            db.delete(record)
        # Collapse unclaimed delete requests into one latest command. The
        # device acknowledges this only after all local folders are removed.
        pending_delete_query = db.query(DeviceCommand).filter(
            DeviceCommand.device_id == device.deviceId,
            DeviceCommand.command == "delete_capture_minutes",
            DeviceCommand.status.in_(["pending", "delivered"]),
        )
        for pending_command in pending_delete_query.all():
            try:
                pending_payload = json.loads(pending_command.payload or "{}")
                selected_minutes.update(str(value) for value in (pending_payload.get("minutes") or []))
            except (TypeError, json.JSONDecodeError):
                continue
        pending_delete_query.delete(synchronize_session=False)
        command = DeviceCommand(
            device_id=device.deviceId,
            user_id=current_user.userId,
            command="delete_capture_minutes",
            payload=json.dumps({"minutes": sorted(selected_minutes)}, separators=(",", ":")),
        )
        db.add(command)
        db.commit()
    except Exception as exc:
        db.rollback()
        log_error(f"Bulk minute deletion failed: {exc}")
        raise HTTPException(status_code=500, detail="Failed to delete capture minutes")

    return {
        "success": not storage_failures,
        "minutes": sorted(selected_minutes),
        "minute_count": len(selected_minutes),
        "file_count": len(deleted_records),
        "storage_failures": storage_failures,
        "device_delete": "pending" if device.online else "queued_until_online",
    }


@router.get("/minute/{minute}/assets")
async def list_minute_assets(
    minute: str,
    device_id: Optional[str] = Query(None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Return cloud file IDs used by the capture viewer."""
    query = db.query(File).filter(File.userId == current_user.userId, File.filename.like(f"%{minute}%"))
    if device_id:
        query = query.filter(File.filename.like(f"file_{device_id}_%"))
    assets = []
    for record in query.order_by(File.uploaded_at.asc()).all():
        original = _original_filename(record.filename)
        kind = None
        try:
            metadata = json.loads(record.file_hash or "{}")
            kind = metadata.get("file_kind")
        except (TypeError, json.JSONDecodeError):
            metadata = {}
        assets.append({
            "file_id": record.fileId,
            "filename": original,
            "content_type": record.content_type,
            "kind": kind,
            "size": record.size,
        })
    return {"success": True, "minute": minute, "assets": assets}


def _minute_container_record(
    minute: str,
    device_id: Optional[str],
    user_id: int,
    db: Session,
) -> File:
    if not re.fullmatch(r"\d{8}_\d{4}", minute):
        raise HTTPException(status_code=422, detail="Invalid minute")
    query = db.query(File).filter(
        File.userId == user_id,
        File.filename.like(f"%{minute}%"),
        File.filename.like("%capture.npz"),
    )
    if device_id:
        query = query.filter(File.filename.like(f"file_{device_id}_%"))
    record = query.order_by(File.uploaded_at.desc()).first()
    if not record:
        raise HTTPException(status_code=404, detail="Synchronized capture container not found")
    return record


@router.get("/minute/{minute}/container/metadata")
async def get_minute_container_metadata(
    minute: str,
    device_id: Optional[str] = Query(None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Read safe JSON metadata without exposing NumPy pickle loading."""
    record = _minute_container_record(minute, device_id, current_user.userId, db)
    content = _container_content(record)
    if content is None:
        raise HTTPException(status_code=404, detail="Container content not available")
    try:
        from server.utils.capture_container import metadata
        return {"success": True, "minute": minute, "metadata": metadata(content)}
    except (ValueError, KeyError, OSError) as exc:
        raise HTTPException(status_code=422, detail=f"Invalid capture container: {exc}")


@router.get("/minute/{minute}/container/camera/{second_index}")
async def get_minute_container_camera_frame(
    minute: str,
    second_index: int,
    device_id: Optional[str] = Query(None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if second_index < 0 or second_index > 3599:
        raise HTTPException(status_code=422, detail="second_index is out of range")
    record = _minute_container_record(minute, device_id, current_user.userId, db)
    content = _container_content(record)
    if content is None:
        raise HTTPException(status_code=404, detail="Container content not available")
    try:
        from server.utils.capture_container import camera_frame
        frame = camera_frame(content, second_index)
    except (ValueError, KeyError, OSError) as exc:
        raise HTTPException(status_code=422, detail=f"Invalid capture container: {exc}")
    if not frame:
        raise HTTPException(status_code=404, detail="No camera frame for this second")
    return Response(content=frame, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=60"})


@router.get("/minute/{minute}/container/csi")
async def get_minute_container_csi(
    minute: str,
    second_index: Optional[int] = Query(None, ge=0, le=3599),
    limit: int = Query(2400, ge=1, le=10000),
    device_id: Optional[str] = Query(None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    record = _minute_container_record(minute, device_id, current_user.userId, db)
    content = _container_content(record)
    if content is None:
        raise HTTPException(status_code=404, detail="Container content not available")
    try:
        from server.utils.capture_container import csi_payload
        payload = csi_payload(content, second_index=second_index, limit=limit)
        return {"success": True, "minute": minute, **payload}
    except (ValueError, KeyError, OSError) as exc:
        raise HTTPException(status_code=422, detail=f"Invalid capture container: {exc}")


@router.get("/minute/{minute}/container/sense")
async def get_minute_container_sense(
    minute: str,
    second_index: Optional[int] = Query(None, ge=0, le=3599),
    limit: int = Query(3600, ge=1, le=20000),
    device_id: Optional[str] = Query(None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    record = _minute_container_record(minute, device_id, current_user.userId, db)
    content = _container_content(record)
    if content is None:
        raise HTTPException(status_code=404, detail="Container content not available")
    try:
        from server.utils.capture_container import sense_payload
        payload = sense_payload(content, second_index=second_index, limit=limit)
        return {"success": True, "minute": minute, **payload}
    except (ValueError, KeyError, OSError) as exc:
        raise HTTPException(status_code=422, detail=f"Invalid capture container: {exc}")


@router.get("/minute/{minute}/container/sensor/{sensor}")
async def get_minute_container_sensor_window(
    minute: str,
    sensor: str,
    t0: Optional[float] = Query(None),
    t1: Optional[float] = Query(None),
    device_id: Optional[str] = Query(None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Slice a sensor's resampled fixed-Hz grid to a time window.

    ``t0``/``t1`` are seconds offset into the minute (preferred) or absolute
    unix-ns. Powers the per-minute time-scrubber + per-sensor panels.
    """
    record = _minute_container_record(minute, device_id, current_user.userId, db)
    content = _container_content(record)
    if content is None:
        raise HTTPException(status_code=404, detail="Container content not available")

    origin_ns = 0
    if (t0 is not None and t0 < 1e12) or (t1 is not None and t1 < 1e12):
        try:
            from server.utils.capture_container import metadata
            origin_ns = int((metadata(content).get("timebase") or {}).get("capture_started_unix_ns") or 0)
        except (ValueError, KeyError, OSError):
            origin_ns = 0
        if t0 is not None and t0 < 1e12:
            t0 = origin_ns + t0 * 1e9
        if t1 is not None and t1 < 1e12:
            t1 = origin_ns + t1 * 1e9
    t0_ns = int(t0) if t0 is not None else None
    t1_ns = int(t1) if t1 is not None else None

    try:
        from server.utils.capture_container import sensor_window
        window = sensor_window(content, sensor, t0_ns=t0_ns, t1_ns=t1_ns)
        return {"success": True, "minute": minute, "window": window}
    except KeyError:
        raise HTTPException(status_code=404, detail=f"Unsupported sensor: {sensor}")
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except OSError as exc:
        raise HTTPException(status_code=422, detail=f"Invalid capture container: {exc}")


@router.get("/{file_id}")
async def download_file_simple(
    file_id: int,
    download: bool = Query(True, description="Whether to download as attachment"),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Download a file by its ID.
    
    Purpose: Retrieve file content for download or viewing
    
    Args:
        file_id: The unique file identifier
        download: Whether to force download (vs inline viewing)
        
    Returns:
        File content with appropriate headers
    """
    # Inline viewing is allowed on all plans; attachment download is not.
    if download:
        check_download_allowed(current_user)
    try:
        log_request_start("GET", f"/file/{file_id}", current_user.userId)

        # Get file record
        file_record = db.query(File).filter(
            File.fileId == file_id,
            File.userId == current_user.userId
        ).first()

        if not file_record:
            raise HTTPException(status_code=404, detail="File not found")

        original_filename = _original_filename(file_record.filename)

        file_content = _file_content(file_record)

        if file_content is None:
            raise HTTPException(status_code=404, detail="File content not available")

        check_egress_allowed(db, current_user, len(file_content))
        
        # Prepare headers
        headers = {
            "Content-Length": str(len(file_content))
        }
        
        if download:
            headers["Content-Disposition"] = f'attachment; filename="{original_filename}"'
        else:
            headers["Content-Disposition"] = f'inline; filename="{original_filename}"'
        
        log_response(200, f"File {'downloaded' if download else 'viewed'}: {original_filename}", f"/file/{file_id}")
        record_egress(db, current_user.userId, len(file_content),
                      source="portal")

        return Response(
            content=file_content,
            media_type=file_record.content_type or "application/octet-stream",
            headers=headers
        )
        
    except HTTPException:
        raise
    except Exception as e:
        log_error(f"Error retrieving file: {str(e)}")
        raise HTTPException(status_code=500, detail="Failed to retrieve file")


@router.get("/{file_id}/sample")
async def get_file_sample(
    file_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
) -> Dict[str, Any]:
    """Get sample preview data for a file.
    
    Purpose: Retrieve quick preview data for preprocessing and training UI
    
    Args:
        file_id: The unique file identifier
        
    Returns:
        Dict containing sample content, data type, and format info
    """
    import logging
    logger = logging.getLogger(__name__)
    
    try:
        log_request_start("GET", f"/file/{file_id}/sample", current_user.userId)
        
        # Get file record
        file_record = db.query(File).filter(
            File.fileId == file_id,
            File.userId == current_user.userId
        ).first()
        
        if not file_record:
            raise HTTPException(status_code=404, detail="File not found")
        
        # If sample already exists in DB, return it
        if file_record.sample_content:
            return {
                "success": True,
                "file_id": file_id,
                "filename": file_record.filename,
                "sample_content": file_record.sample_content,
                "data_type": file_record.data_type or "unknown",
                "file_size": file_record.size,
                "cached": True
            }
        
        # Otherwise, generate sample from content
        file_content = file_record.content
        
        # Try to get from storage if not in DB
        if file_content is None and file_record.storage_path:
            try:
                from server.utils.supabase_storage import download_file_sync, BUCKET_FILES
                success, result = download_file_sync(BUCKET_FILES, file_record.storage_path)
                if success:
                    file_content = result
            except Exception as storage_err:
                logger.warning(f"Failed to download from storage for sample: {storage_err}")
        
        if file_content is None:
            raise HTTPException(status_code=404, detail="File content not available for preview")
        
        # Generate sample
        sample_content, data_type = _generate_file_sample(file_content, file_record.filename)
        sample_info = _get_file_sample_info(file_content, file_record.filename)
        
        # Cache the sample in DB for future requests
        try:
            file_record.sample_content = sample_content
            file_record.data_type = data_type
            db.commit()
            logger.info(f"Cached sample for file {file_id}")
        except Exception as cache_err:
            logger.warning(f"Failed to cache sample: {cache_err}")
        
        return {
            "success": True,
            "file_id": file_id,
            "filename": file_record.filename,
            "sample_content": sample_content,
            "data_type": data_type,
            "file_size": file_record.size,
            "sample_info": sample_info,
            "cached": False
        }
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error getting file sample: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to get file sample: {str(e)}")


@router.delete("/{file_id}")
async def delete_file_simple(
    file_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
) -> Dict[str, Any]:
    """Delete a file by its ID.
    
    Purpose: Remove a file from storage
    
    Args:
        file_id: The unique file identifier
        
    Returns:
        Dict containing deletion confirmation
    """
    try:
        log_request_start("DELETE", f"/file/{file_id}", current_user.userId)
        
        # Get file record
        file_record = db.query(File).filter(
            File.fileId == file_id,
            File.userId == current_user.userId
        ).first()
        
        if not file_record:
            raise handle_api_error(not_found_error("File", str(file_id)))
        
        # Extract original filename for logging
        parts = file_record.filename.split('_', 3)
        original_filename = parts[-1] if len(parts) >= 4 else file_record.filename
        
        # Check if file is used in any datasets
        dataset_refs = db.query(DatasetFile).filter(DatasetFile.file_id == file_id).all()
        if dataset_refs:
            # Get dataset names for error message
            dataset_ids = list(set(ref.dataset_id for ref in dataset_refs))
            datasets = db.query(TrainingDataset).filter(TrainingDataset.id.in_(dataset_ids)).all()
            dataset_names = [ds.name for ds in datasets]
            
            raise handle_api_error(file_error(
                ErrorCode.FILE_DELETE_FAILED,
                f"Cannot delete file '{original_filename}' - it is used in {len(dataset_refs)} dataset(s)",
                {
                    "file_id": file_id,
                    "datasets": dataset_names,
                    "hint": "Remove the file from all datasets first, or delete the datasets"
                }
            ))
        
        # Delete the file
        try:
            db.delete(file_record)
            db.commit()
        except Exception as db_error:
            db.rollback()
            raise handle_api_error(file_error(
                ErrorCode.FILE_DELETE_FAILED,
                f"Failed to delete file '{original_filename}'",
                {"file_id": file_id, "db_error": str(db_error)}
            ))
        
        log_response(200, f"File deleted: {original_filename} (ID: {file_id})", f"/file/{file_id}")
        return {
            "success": True,
            "message": f"File '{original_filename}' deleted successfully",
            "file_id": file_id
        }
        
    except APIError as ae:
        log_error(f"APIError in file deletion: {ae.message}")
        raise handle_api_error(ae)
    except Exception as e:
        log_error(f"Error deleting file: {str(e)}")
        raise HTTPException(status_code=500, detail="Failed to delete file")


@router.get("/check/{device_id}/{filename}")
async def check_file_on_cloud(
    device_id: str,
    filename: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
) -> Dict[str, Any]:
    """Check if a specific file from a device exists on cloud.
    
    Purpose: Check cloud availability before downloading from device
    
    Args:
        device_id: The device identifier
        filename: The original filename to check
        
    Returns:
        Dict containing on_cloud status and file_id if available
    """
    try:
        log_request_start("GET", f"/file/check/{device_id}/{filename}", current_user.userId)
        
        # Search for file with matching device_id and filename
        file_record = db.query(File).filter(
            File.userId == current_user.userId,
            File.filename.like(f"file_{device_id}_%_{filename}")
        ).first()
        
        if file_record:
            log_response(200, f"File found on cloud: {filename}", f"/file/check/{device_id}/{filename}")
            return {
                "success": True,
                "on_cloud": True,
                "file_id": file_record.fileId,
                "size": file_record.size,
                "uploaded_at": file_record.uploaded_at.isoformat()
            }
        else:
            log_response(200, f"File not on cloud: {filename}", f"/file/check/{device_id}/{filename}")
            return {
                "success": True,
                "on_cloud": False,
                "file_id": None
            }
            
    except Exception as e:
        log_error(f"Error checking file: {str(e)}")
        raise HTTPException(status_code=500, detail="Failed to check file status")


@router.get("/{file_id}/info")
async def get_file_info(
    file_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
) -> Dict[str, Any]:
    """Get file information without downloading content.
    
    Purpose: Retrieve file metadata and information
    
    Args:
        file_id: The unique file identifier
        
    Returns:
        Dict containing file metadata
    """
    try:
        log_request_start("GET", f"/file/{file_id}/info", current_user.userId)
        
        # Get file record
        file_record = db.query(File).filter(
            File.fileId == file_id,
            File.userId == current_user.userId
        ).first()
        
        if not file_record:
            raise HTTPException(status_code=404, detail="File not found")
        
        # Extract original filename and device_id
        parts = file_record.filename.split('_', 3)
        original_filename = parts[-1] if len(parts) >= 4 else file_record.filename
        device_id = parts[1] if len(parts) >= 4 and parts[1] != "user" else None
        
        # Parse metadata if available
        metadata = {}
        if file_record.file_hash:
            try:
                metadata = json.loads(file_record.file_hash)
            except (json.JSONDecodeError, TypeError):
                pass
        
        file_info = {
            "success": True,
            "file_id": file_record.fileId,
            "filename": original_filename,
            "size": file_record.size,
            "content_type": file_record.content_type,
            "uploaded_at": file_record.uploaded_at.isoformat(),
            "device_id": device_id,
            "on_cloud": True,
            "metadata": metadata
        }
        
        log_response(200, "File info retrieved", f"/file/{file_id}/info")
        return file_info
        
    except HTTPException:
        raise
    except Exception as e:
        log_error(f"Error getting file info: {str(e)}")
        raise HTTPException(status_code=500, detail="Failed to get file info")


@router.post("/upload-from-device")
async def upload_file_from_device(
    device_file_id: int = Query(..., description="ID of the DeviceFile record"),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
) -> Dict[str, Any]:
    """Upload a file from a device to cloud storage.
    
    This endpoint fetches the file content from the Thoth device and stores it in the cloud.
    The device must be online and reachable.
    
    Args:
        device_file_id: The ID of the DeviceFile record to upload
        
    Returns:
        Dict with success status and cloud file ID
    """
    import requests as http_requests
    from server.db import DeviceFile, Device
    from server import privacy
    privacy.require(current_user, "raw_upload")
    
    try:
        log_request_start("POST", "/file/upload-from-device", current_user.userId)
        
        # Get the DeviceFile record
        device_file = db.query(DeviceFile).filter(
            DeviceFile.id == device_file_id,
            DeviceFile.user_id == current_user.userId
        ).first()
        
        if not device_file:
            raise HTTPException(status_code=404, detail="Device file not found")
        
        if device_file.on_cloud:
            return {
                "success": True,
                "message": "File already on cloud",
                "cloud_file_id": device_file.cloud_file_id
            }

        check_upload_allowed(db, current_user, device_file.size or 0)

        # Get the device
        device = db.query(Device).filter(Device.deviceId == device_file.device_id).first()
        if not device:
            raise HTTPException(status_code=404, detail="Device not found")
        
        if not device.online or not device.ip_address:
            raise HTTPException(status_code=400, detail="Device is offline or IP address unknown")
        
        # Fetch file content from device
        device_url = f"http://{device.ip_address}:5000/api/files/download/{device_file.filename}"
        
        try:
            response = http_requests.get(device_url, timeout=60, stream=True)
            if response.status_code != 200:
                raise HTTPException(status_code=502, detail=f"Failed to fetch file from device: {response.status_code}")
            
            content_bytes = response.content
        except http_requests.exceptions.RequestException as e:
            raise HTTPException(status_code=502, detail=f"Could not reach device: {str(e)}")
        
        # Determine content type
        content_type = mimetypes.guess_type(device_file.filename)[0] or "application/octet-stream"
        
        # Generate unique filename
        timestamp = int(time.time())
        unique_filename = f"file_{device.device_uuid}_{timestamp}_{device_file.filename}"
        
        # Create file metadata
        file_metadata = {
            "original_filename": device_file.filename,
            "content_type": content_type,
            "upload_timestamp": datetime.now().isoformat(),
            "device_id": device.device_uuid,
            "device_file_id": device_file_id,
            "user_id": current_user.userId
        }
        
        # Save to database
        db_file = File(
            userId=current_user.userId,
            filename=unique_filename,
            content=content_bytes,
            size=len(content_bytes),
            content_type=content_type,
            uploaded_at=datetime.now(),
            file_hash=json.dumps(file_metadata)
        )
        db.add(db_file)
        
        # Update DeviceFile to mark as on_cloud
        device_file.on_cloud = True
        device_file.cloud_file_id = db_file.fileId
        
        db.commit()
        db.refresh(db_file)
        
        log_response(200, f"File uploaded from device: {device_file.filename}", "/file/upload-from-device")
        return {
            "success": True,
            "cloud_file_id": db_file.fileId,
            "filename": device_file.filename,
            "size": len(content_bytes),
            "message": "File uploaded to cloud successfully"
        }
        
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        log_error(f"Error uploading file from device: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to upload file: {str(e)}")


# ============================================================================
# FILE METADATA ENDPOINTS
# ============================================================================

from pydantic import BaseModel, Field
from typing import List

class FileMetadataRequest(BaseModel):
    """Request model for updating file metadata."""
    labels: Optional[List[str]] = Field(None, description="List of labels for the file")
    primary_label: Optional[str] = Field(None, description="Primary classification label")
    description: Optional[str] = Field(None, description="File description")
    subject_id: Optional[str] = Field(None, description="Subject identifier")
    environment: Optional[str] = Field(None, description="Environment description")
    activity: Optional[str] = Field(None, description="Activity label")


@router.get("/{file_id}/metadata")
async def get_file_metadata(
    file_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
) -> Dict[str, Any]:
    """Get metadata for a file including auto-detected type and user labels.
    
    Returns both auto-detected metadata (file type, statistics) and user-provided
    metadata (labels, description, etc.).
    
    Args:
        file_id: The file ID
        
    Returns:
        Dict containing file metadata
    """
    try:
        log_request_start(f"/file/{file_id}/metadata", "GET", None, None, current_user.userId)
        
        # Get the file
        file = db.query(File).filter(
            File.fileId == file_id,
            File.userId == current_user.userId
        ).first()
        
        if not file:
            raise HTTPException(status_code=404, detail="File not found")
        
        # Get file content for type detection
        content = None
        if file.content:
            content = file.content
        elif file.storage_path:
            # Try to get from storage
            try:
                from server.utils.supabase_storage import download_file_sync, BUCKET_FILES
                success, result = download_file_sync(BUCKET_FILES, file.storage_path)
                if success:
                    content = result
            except Exception as e:
                log_error(f"Failed to download file for metadata: {e}")
        
        # Detect file type
        from server.file_type_detector import detect_file_type
        
        metadata_response = {
            "file_id": file.fileId,
            "filename": file.filename,
            "size": file.size,
            "content_type": file.content_type,
            "uploaded_at": file.uploaded_at.isoformat() if file.uploaded_at else None,
            "data_type": file.data_type,
        }
        
        # Add detection results if we have content
        if content:
            detection = detect_file_type(content[:8192], file.filename)
            metadata_response["detected_type"] = detection.detected_type.value
            metadata_response["detection_confidence"] = detection.confidence
            metadata_response["detection_method"] = detection.detection_method
            metadata_response["is_csi"] = detection.is_csi
            
            if detection.header_columns:
                metadata_response["header_columns"] = detection.header_columns
            if detection.statistics:
                metadata_response["statistics"] = detection.statistics
        
        # Parse existing metadata from file_hash
        existing_metadata = {}
        if file.file_hash:
            try:
                existing_metadata = json.loads(file.file_hash)
            except (json.JSONDecodeError, TypeError):
                pass
        
        # Add user-provided metadata
        metadata_response["labels"] = existing_metadata.get("labels", [])
        metadata_response["primary_label"] = existing_metadata.get("primary_label", "")
        metadata_response["description"] = existing_metadata.get("description", "")
        metadata_response["subject_id"] = existing_metadata.get("subject_id", "")
        metadata_response["environment"] = existing_metadata.get("environment", "")
        metadata_response["activity"] = existing_metadata.get("activity", "")
        
        log_response(200, f"Retrieved metadata for file {file_id}", f"/file/{file_id}/metadata")
        return {
            "success": True,
            "metadata": metadata_response
        }
        
    except HTTPException:
        raise
    except Exception as e:
        log_error(f"Error getting file metadata: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to get file metadata: {str(e)}")


@router.put("/{file_id}/metadata")
async def update_file_metadata(
    file_id: int,
    request: FileMetadataRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
) -> Dict[str, Any]:
    """Update user-provided metadata for a file.
    
    Allows users to add labels, description, and other metadata to files.
    Labels can be used when adding files to datasets.
    
    Args:
        file_id: The file ID
        request: Metadata update request
        
    Returns:
        Dict containing updated metadata
    """
    try:
        log_request_start(f"/file/{file_id}/metadata", "PUT", None, None, current_user.userId)
        
        # Get the file
        file = db.query(File).filter(
            File.fileId == file_id,
            File.userId == current_user.userId
        ).first()
        
        if not file:
            raise HTTPException(status_code=404, detail="File not found")
        
        # Parse existing metadata
        existing_metadata = {}
        if file.file_hash:
            try:
                existing_metadata = json.loads(file.file_hash)
            except (json.JSONDecodeError, TypeError):
                existing_metadata = {}
        
        # Update metadata fields
        if request.labels is not None:
            existing_metadata["labels"] = request.labels
        if request.primary_label is not None:
            existing_metadata["primary_label"] = request.primary_label
        if request.description is not None:
            existing_metadata["description"] = request.description
        if request.subject_id is not None:
            existing_metadata["subject_id"] = request.subject_id
        if request.environment is not None:
            existing_metadata["environment"] = request.environment
        if request.activity is not None:
            existing_metadata["activity"] = request.activity
        
        # Add update timestamp
        existing_metadata["metadata_updated_at"] = datetime.now().isoformat()
        
        # Save back to file_hash
        file.file_hash = json.dumps(existing_metadata)
        db.commit()
        
        log_response(200, f"Updated metadata for file {file_id}", f"/file/{file_id}/metadata")
        return {
            "success": True,
            "message": "File metadata updated successfully",
            "metadata": existing_metadata
        }
        
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        log_error(f"Error updating file metadata: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to update file metadata: {str(e)}")


@router.post("/{file_id}/detect-type")
async def detect_file_type_endpoint(
    file_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
) -> Dict[str, Any]:
    """Detect and return the file type based on content analysis.
    
    Uses extension + first-line content analysis to determine file type.
    CSI files are identified by their specific header format.
    General CSV files have columns treated as time-dependent features.
    
    Args:
        file_id: The file ID
        
    Returns:
        Dict containing detection results
    """
    try:
        log_request_start(f"/file/{file_id}/detect-type", "POST", None, None, current_user.userId)
        
        # Get the file
        file = db.query(File).filter(
            File.fileId == file_id,
            File.userId == current_user.userId
        ).first()
        
        if not file:
            raise HTTPException(status_code=404, detail="File not found")
        
        # Get file content
        content = None
        if file.content:
            content = file.content
        elif file.storage_path:
            try:
                from server.utils.supabase_storage import download_file_sync, BUCKET_FILES
                success, result = download_file_sync(BUCKET_FILES, file.storage_path)
                if success:
                    content = result
            except Exception as e:
                log_error(f"Failed to download file for detection: {e}")
        
        if not content:
            raise HTTPException(status_code=400, detail="File content not available for detection")
        
        # Detect file type
        from server.file_type_detector import detect_file_type, DetectedFileType
        
        detection = detect_file_type(content[:8192], file.filename)
        
        # Update file's data_type field
        type_to_data_type = {
            DetectedFileType.CSI: "csi",
            DetectedFileType.GENERAL_CSV: "csv",
            DetectedFileType.IMU: "imu",
            DetectedFileType.IMAGE: "image",
            DetectedFileType.VIDEO: "video",
            DetectedFileType.AUDIO: "audio",
        }
        
        new_data_type = type_to_data_type.get(detection.detected_type, "unknown")
        if file.data_type != new_data_type:
            file.data_type = new_data_type
            db.commit()
        
        response = {
            "success": True,
            "file_id": file_id,
            "filename": file.filename,
            "detected_type": detection.detected_type.value,
            "confidence": detection.confidence,
            "detection_method": detection.detection_method,
            "is_csi": detection.is_csi,
        }
        
        if detection.header_columns:
            response["header_columns"] = detection.header_columns
        if detection.csi_array_length:
            response["csi_array_length"] = detection.csi_array_length
        if detection.statistics:
            response["statistics"] = detection.statistics
        if detection.errors:
            response["errors"] = detection.errors
        if detection.warnings:
            response["warnings"] = detection.warnings
        
        log_response(200, f"Detected type for file {file_id}: {detection.detected_type.value}", f"/file/{file_id}/detect-type")
        return response
        
    except HTTPException:
        raise
    except Exception as e:
        log_error(f"Error detecting file type: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to detect file type: {str(e)}")
