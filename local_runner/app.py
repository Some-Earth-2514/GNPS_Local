"""
GNPS Local - FastAPI application
Replaces the ProteoSAFe web frontend for single-user local use.
"""

import errno
import json
import os
import re
import sys
import time
import uuid
import asyncio
import shutil
import zipfile
import threading
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Optional, List

from fastapi import FastAPI, File, Form, UploadFile, HTTPException
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from fastapi.templating import Jinja2Templates
from fastapi import Request

import orchestrator as orc

app = FastAPI(title="GNPS Local", version="1.0.0")

BASE_DIR = Path(__file__).parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

# Global task tracker for background index builds (persisted to disk)
_index_build_tasks: dict[str, dict] = {}  # task_id -> {status, error, start_time}
# Library filenames currently being written to disk by an upload request (locked against delete)
_uploading: set[str] = set()
_uploads: dict[str, dict] = {}
_uploads_lock = threading.Lock()
_UPLOAD_ID_RE = re.compile(r"^[A-Za-z0-9-]{8,64}$")
_UPLOAD_PATH = "/api/libraries/upload"
_UPLOAD_RECORD_TTL_S = 3600

_UPLOAD_ACTIVE = ("uploading", "saving")
_STAGING_DIRNAME = ".upload-staging"
_BUSY_MESSAGE = "Another library upload is still in progress. Wait for it to finish, then try again."
_INTERRUPTED_MESSAGE = ("Upload interrupted: the browser stopped sending the files "
                        "(tab closed or refreshed, or network lost). Please upload again.")
_index_build_lock = threading.Lock()

def _prune_upload_records():
    """Forget upload records older than the TTL. Caller holds _uploads_lock."""
    cutoff = time.time() - _UPLOAD_RECORD_TTL_S
    for uid in [u for u, r in _uploads.items() if r["start_ts"] < cutoff and r["status"] not in _UPLOAD_ACTIVE]:
        del _uploads[uid]

def _upload_busy() -> bool:
    """True while a library upload is transferring/saving or an index build is queued/running.
    Caller holds _uploads_lock."""
    if any(r["status"] in _UPLOAD_ACTIVE for r in _uploads.values()):
        return True
    return bool(_active_index_names())

async def _send_json(send, status: int, payload: dict):
    body = json.dumps(payload).encode()
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json"),
                            (b"content-length", str(len(body)).encode())]})
    await send({"type": "http.response.body", "body": body})

class _UploadProgressMiddleware:
    """Counts the body bytes of a library upload as they arrive.

    FastAPI only calls the upload handler once the whole body has been received, so the
    handler can't report transfer progress itself. This wraps the ASGI `receive` for that
    one route and records bytes received under the X-Upload-Id header. The request is
    otherwise untouched: FastAPI still parses it into UploadFile as before."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "POST" or scope["path"] != _UPLOAD_PATH:
            return await self.app(scope, receive, send)

        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        upload_id = headers.get("x-upload-id", "")
        if not _UPLOAD_ID_RE.match(upload_id):
            return await self.app(scope, receive, send)  # untracked upload
        try:
            total = max(0, int(headers.get("content-length", "0")))
        except ValueError:
            total = 0

        rec = {
            "upload_id": upload_id,
            "status": "uploading",
            "bytes_received": 0,
            "total_bytes": total,
            "task_id": None,
            "error": None,
            "skipped": [],
            "start_time": datetime.now().isoformat(),
            "start_ts": time.time(),
        }
        with _uploads_lock:
            _prune_upload_records()
            if upload_id in _uploads:
                return await self.app(scope, receive, send)  # id reused: don't clobber the record
            busy = _upload_busy()
            if busy:
                # Refuse before reading the body; the record carries the reason to the tracker
                rec["status"], rec["error"] = "error", _BUSY_MESSAGE
            _uploads[upload_id] = rec
        if busy:
            return await _send_json(send, 409, {"detail": _BUSY_MESSAGE, "upload_id": upload_id})

        body_done = False

        async def counting_receive():
            nonlocal body_done
            message = await receive()
            if message["type"] == "http.request":
                with _uploads_lock:
                    rec["bytes_received"] += len(message.get("body", b""))
                if not message.get("more_body", False):
                    body_done = True
            elif message["type"] == "http.disconnect" and not body_done:
                with _uploads_lock:
                    if rec["status"] == "uploading":
                        rec["status"] = "error"
                        rec["error"] = _INTERRUPTED_MESSAGE
            return message

        try:
            await self.app(scope, counting_receive, send)
        finally:
            # The handler moves the record on to indexing (or error); anything else is a failure
            with _uploads_lock:
                if rec["status"] in _UPLOAD_ACTIVE:
                    rec["status"] = "error"
                    rec["error"] = rec["error"] or "Upload failed on the server. Please retry."


app.add_middleware(_UploadProgressMiddleware)


def _get_index_tasks_file():
    """Get the path to the persisted task state file."""
    library_dir = Path(os.environ.get("GNPS_LIBRARIES_DIR", orc.LIBRARIES_ROOT))
    return library_dir / ".index_tasks.json"

@app.get("/icon.svg")
async def serve_favicon():
    return FileResponse(str(BASE_DIR / "templates" / "icon.svg"), media_type="image/svg+xml")

@app.get("/static/css/styles.css")
async def serve_css():
    resp = FileResponse(str(BASE_DIR / "templates" / "styles.css"), media_type="text/css")
    resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    return resp

@app.get("/static/js/functions.js")
async def serve_js():
    resp = FileResponse(str(BASE_DIR / "templates" / "functions.js"), media_type="application/javascript")
    resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    return resp

# ── Pages ──────────────────────────────────────────────────────────────────────

@app.get("/", response_class=HTMLResponse)
async def root(request: Request):
    return templates.TemplateResponse("home.html", {"request": request})


@app.get("/jobs", response_class=HTMLResponse)
async def jobs_page(request: Request):
    jobs = orc.list_jobs()
    return templates.TemplateResponse("index.html", {"request": request, "jobs": jobs})


@app.get("/submit/{workflow}", response_class=HTMLResponse)
async def submit_page(request: Request, workflow: str, clone_from:Optional[str] = None):
    if workflow not in ("molecular_networking", "fbmn", "mshub_gc", "mcn"):
        raise HTTPException(404, "Unknown workflow")
    return templates.TemplateResponse(f"submit_{workflow}.html", {
        "request": request,
        "prefill": _build_prefill(workflow, clone_from),
    })


@app.get("/job/{job_id}", response_class=HTMLResponse)
async def job_page(request: Request, job_id: str):
    job = orc.get_job(job_id)
    if not job:
        raise HTTPException(404, "Job not found")
    return templates.TemplateResponse("job.html", {
        "request": request,
        "job": job.to_dict(),
        "output_files": orc.get_output_files(job_id),
    })


# ── API endpoints ──────────────────────────────────────────────────────────────

@app.get("/api/jobs")
async def api_list_jobs():
    return orc.list_jobs()


@app.get("/api/job/{job_id}")
async def api_get_job(job_id: str):
    job = orc.get_job(job_id)
    if not job:
        raise HTTPException(404, "Job not found")
    return job.to_dict()


@app.get("/api/job/{job_id}/log")
async def api_get_log(job_id: str):
    return {"log": orc.get_log(job_id)}


@app.get("/api/job/{job_id}/files")
async def api_get_files(job_id: str):
    return orc.get_output_files(job_id)


@app.get("/api/job/{job_id}/download/{filename:path}")
async def download_file(job_id: str, filename: str):
    output_dir = (orc.JOBS_ROOT / job_id / "output").resolve()
    file_path = (output_dir / filename).resolve()

    if not file_path.is_relative_to(output_dir):
        raise HTTPException(403, "Access denied")
    if not file_path.exists() or not file_path.is_file():
        raise HTTPException(404, "File not found")
    return FileResponse(str(file_path), filename=file_path.name)

class _ChunkSink:
    """Write-only, non-seekable file object that collects bytes for the zip generator."""

    def __init__(self):
        self._chunks = []
        self._pos = 0

    def write(self, data):
        self._chunks.append(bytes(data))
        self._pos += len(data)
        return len(data)

    def tell(self):
        return self._pos

    def flush(self):
        pass

    def drain(self):
        data = b"".join(self._chunks)
        self._chunks.clear()
        return data


def _stream_zip(root: Path, chunk_size: int = 1024 * 1024):
    """Yield a zip archive of `root` incrementally; memory use stays ~chunk_size."""
    sink = _ChunkSink()
    with zipfile.ZipFile(sink, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in sorted(root.rglob("*")):
            if not f.is_file():
                continue
            with open(f, "rb") as src, zf.open(
                f.relative_to(root).as_posix(), "w", force_zip64=True
            ) as dst:
                while chunk := src.read(chunk_size):
                    dst.write(chunk)
                    data = sink.drain()
                    if data:
                        yield data
    tail = sink.drain()
    if tail:
        yield tail


@app.get("/api/job/{job_id}/download_all")
async def download_all_files(job_id: str):
    """Stream all output files for a job as a single zip archive."""
    job = orc.get_job(job_id)
    if not job:
        raise HTTPException(404, "Job not found")
    output_dir = orc.JOBS_ROOT / job_id / "output"
    if not output_dir.exists():
        raise HTTPException(404, "No outputs yet")

    zip_name = f"gnps_job_{job_id}.zip"
    return StreamingResponse(
        _stream_zip(output_dir),
        media_type="application/zip",
        headers={"Content-Disposition": f"attachment; filename={zip_name}"},
    )

@app.post("/api/job/{job_id}/cancel")
async def cancel_job(job_id: str):
    job = orc.get_job(job_id)
    if not job:
        raise HTTPException(404, "Job not found")
    
    if job.status not in [orc.JobStatus.RUNNING, orc.JobStatus.QUEUED]:
        return {"status": "error", "message": "Only running or queued jobs can be canceled"}
    
    job.kill_job(reason="Killed by user")
    return {"status": "canceled", "job_id": job_id}

@app.delete("/api/job/{job_id}")
async def delete_job(job_id: str):
    """Permanently remove a finished job (inputs, outputs, log). Active jobs must be cancelled first."""
    job = orc.get_job(job_id)
    if not job:
        raise HTTPException(404, "Job not found")
    if job.status in [orc.JobStatus.RUNNING, orc.JobStatus.QUEUED]:
        raise HTTPException(400, "Cancel the job before deleting it.")
    if not await run_in_threadpool(orc.remove_job, job_id):
        raise HTTPException(500, "Failed to delete the job folder.")
    return {"status": "deleted", "job_id": job_id}

@app.post("/api/job/{job_id}/restart")
async def restart_job(job_id: str):
    job = orc.get_job(job_id)
    if not job:
        raise HTTPException(404, "Job not found")

    # 1. Validation: only allow restart on terminal states
    if job.status not in [orc.JobStatus.DONE, orc.JobStatus.FAILED, orc.JobStatus.CANCELED]:
        raise HTTPException(400, "Only done, failed, or canceled jobs can be restarted.")

    # 2. Cleanup: clear output directory and log file
    #    Input directory is preserved — same files, same params, same job id
    try:
        if job.output_dir.exists():
            shutil.rmtree(job.output_dir)
        job.output_dir.mkdir(exist_ok=True)

        if job.log_file.exists():
            job.log_file.write_text("")

    except Exception as e:
        raise HTTPException(500, f"Failed to clean up job directories: {str(e)}")

    # 3. Reset job state to QUEUED, then start
    job.reset_for_restart()
    orc.start_job(job)

    return {"status": "restarted", "job_id": job_id}

_JOB_ID_RE = re.compile(r"^[0-9a-f]{8}$")
INPUTS_MANIFEST = "inputs.json"

# Upload fields that must end up with at least one file (uploaded or kept from a clone)
_REQUIRED_INPUTS = {
    "molecular_networking": {"input_spectra": "Input spectra are required."},
    "fbmn": {
        "input_spectra": "Input spectra (MGF) are required.",
        "quantification_table": "A quantification table is required.",
    },
    "mshub_gc": {"input_spectra": "Input spectra are required."},
    "mcn": {"input_spectra": "An input GraphML file is required."},
}

# Fallback for jobs created before inputs.json existed: fixed names the submit endpoints save under  # [truncated]
_FIXED_INPUT_NAMES = {
    "molecular_networking": {
        "groupmapping.csv": "groupmapping",
        "attributemapping.csv": "attributemapping",
        "metadata.tsv": "metadatafile",
    },
    "fbmn": {"metadata.tsv": "metadata_table"},
}
_SPECTRA_EXTS = {".mgf", ".mzml", ".mzxml", ".cdf", ".netcdf"}


def _write_inputs_manifest(job, manifest: dict):
    (job.job_dir / INPUTS_MANIFEST).write_text(json.dumps(manifest, indent=2))


def _guess_inputs(workflow: str, input_dir: Path) -> dict:
    """Best-effort field mapping for older jobs with no inputs.json.
    Ambiguous case: an uploaded library .mgf is indistinguishable from spectra and is
    treated as spectra."""
    manifest: dict[str, list[str]] = {}
    if not input_dir.exists():
        return manifest
    fixed = _FIXED_INPUT_NAMES.get(workflow, {})
    for f in sorted(input_dir.iterdir()):
        if not f.is_file():
            continue
        ext = f.suffix.lower()
        if f.name in fixed:
            field = fixed[f.name]
        elif workflow == "mcn" and ext == ".graphml":
            field = "input_spectra"
        elif ext in _SPECTRA_EXTS:
            field = "input_spectra"
        elif workflow == "fbmn" and ext in (".csv", ".txt", ".tsv"):
            field = "quantification_table"
        else:
            continue
        manifest.setdefault(field, []).append(f.name)
    return manifest


def _read_inputs_manifest(job) -> dict:
    """{form field: [file names in job.input_dir]}, from inputs.json or the fallback guess."""
    path = job.job_dir / INPUTS_MANIFEST
    if path.exists():
        try:
            data = json.loads(path.read_text())
            if isinstance(data, dict):
                return {str(k): [str(n) for n in v] for k, v in data.items() if isinstance(v, list)}
        except (OSError, ValueError):
            pass
    return _guess_inputs(job.workflow, job.input_dir)


def _load_clone_source(workflow: str, clone_from: Optional[str]):
    """Return the source job if clone_from is a well-formed id of an existing job of this workflow."""
    if not clone_from or not _JOB_ID_RE.match(clone_from):
        return None
    src = orc.get_job(clone_from)
    if not src or src.workflow != workflow:
        return None
    return src


def _build_prefill(workflow: str, clone_from: Optional[str]) -> Optional[dict]:
    """Data the submit form uses to pre-populate parameters and show kept input files."""
    src = _load_clone_source(workflow, clone_from)
    if not src:
        return None
    params = {k: str(v) for k, v in (src.params or {}).items() if isinstance(v, (str, int, float))}
    name = params.get("JOB_NAME", "").strip()
    params["JOB_NAME"] = f"{name} (clone)" if name else ""

    inputs = []
    for field, names in _read_inputs_manifest(src).items():
        for n in names:
            f = src.input_dir / Path(n).name
            if f.is_file():
                inputs.append({"field": field, "name": f.name, "size": f.stat().st_size})
    return {"source_id": src.id, "source_name": name, "params": params, "inputs": inputs}


def _apply_clone(job, manifest: dict, clone_from: str, keep_fields: List[str]):
    """Copy kept input fields from the source job into the new job (runs in a threadpool).
    A field the user uploaded new files for is replaced, never merged."""
    src = _load_clone_source(job.workflow, clone_from)
    if not src:
        return
    src_manifest = _read_inputs_manifest(src)
    for field in set(keep_fields):
        if manifest.get(field):
            continue
        copied = []
        for name in src_manifest.get(field, []):
            safe = Path(name).name
            source_file = src.input_dir / safe
            if source_file.is_file():
                shutil.copy2(source_file, job.input_dir / safe)
                copied.append(safe)
        if copied:
            manifest[field] = copied


async def _finalize_submission(job, manifest: dict, clone_from: str, keep_fields: List[str]):
    """Merge kept clone inputs, record the manifest, validate required inputs, start the job."""
    manifest = {k: v for k, v in manifest.items() if v}
    if clone_from:
        await run_in_threadpool(_apply_clone, job, manifest, clone_from, keep_fields)
    for field, message in _REQUIRED_INPUTS.get(job.workflow, {}).items():
        if not manifest.get(field):
            orc.remove_job(job.id)
            raise HTTPException(400, message)
    _write_inputs_manifest(job, manifest)
    orc.start_job(job)

# ── Submit endpoints ───────────────────────────────────────────────────────────

@app.post("/api/submit/molecular_networking")
async def submit_molecular_networking(
    input_spectra: Optional[List[UploadFile]] = File(default=None),
    JOB_NAME: str = Form(""),
    TOLERANCE: float = Form(0.02),
    MIN_MATCHED_PEAKS: int = Form(6),
    SCORE_THRESHOLD: float = Form(0.7),
    MAX_SHIFT: float = Form(500.0),
    TOPK: int = Form(10),
    MAX_COMPONENT_SIZE: int = Form(100),
    FILTER_G6_BLANKS: str = Form("0"),
    MIN_MATCHED_PEAKS_SEARCH: int = Form(6),
    SCORE_THRESHOLD_SEARCH: float = Form(0.7),
    ANALOG_SEARCH: str = Form("0"),
    MAXIMUM_NUMBER_OF_RESULTS: int = Form(1),
    library: Optional[UploadFile] = File(default=None),
    groupmapping: Optional[UploadFile] = File(default=None),
    attributemapping: Optional[UploadFile] = File(default=None),
    metadatafile: Optional[UploadFile] = File(default=None),
    CLONE_FROM: str = Form(""),
    CLONE_KEEP: List[str] = Form([]),
):
    params = {
        "JOB_NAME": JOB_NAME,
        "TOLERANCE": str(TOLERANCE),
        "MIN_MATCHED_PEAKS": str(MIN_MATCHED_PEAKS),
        "SCORE_THRESHOLD": str(SCORE_THRESHOLD),
        "MAX_SHIFT": str(MAX_SHIFT),
        "TOPK": str(TOPK),
        "MAX_COMPONENT_SIZE": str(MAX_COMPONENT_SIZE),
        "FILTER_G6_BLANKS": FILTER_G6_BLANKS,
        "MIN_MATCHED_PEAKS_SEARCH": str(MIN_MATCHED_PEAKS_SEARCH),
        "SCORE_THRESHOLD_SEARCH": str(SCORE_THRESHOLD_SEARCH),
        "ANALOG_SEARCH": ANALOG_SEARCH,
        "MAXIMUM_NUMBER_OF_RESULTS": str(MAXIMUM_NUMBER_OF_RESULTS),
    }
    job = orc.create_job("molecular_networking", params)
    manifest = {
        "input_spectra": await _save_uploads(job, input_spectra or [], subfolder=None),
        "library": await _save_single_upload(job, library, library.filename if library else ""),
        "groupmapping": await _save_single_upload(job, groupmapping, "groupmapping.csv"),
        "attributemapping": await _save_single_upload(job, attributemapping, "attributemapping.csv"),
        "metadatafile": await _save_single_upload(job, metadatafile, "metadata.tsv"),
    }
    await _finalize_submission(job, manifest, CLONE_FROM, CLONE_KEEP)
    return {"job_id": job.id, "status": job.status}


@app.post("/api/submit/fbmn")
async def submit_fbmn(
    input_spectra: Optional[List[UploadFile]] = File(default=None),
    quantification_table: Optional[UploadFile] = File(default=None),
    QUANT_TABLE_SOURCE: str = Form("mzmine2"),
    TOLERANCE_ION: float = Form(0.02),
    TOLERANCE_PM: float = Form(0.02),
    MIN_MATCHED_PEAKS: int = Form(6),
    SCORE_THRESHOLD: float = Form(0.7),
    PAIRS_MIN_COSINE: float = Form(0.1),
    MAX_SHIFT: float = Form(500.0),
    TOPK: int = Form(10),
    MAX_COMPONENT_SIZE: int = Form(100),
    FILTER_PRECURSOR_WINDOW: str = Form("1"),
    WINDOW_FILTER: str = Form("1"),
    QUANT_FILE_NORM: str = Form("None"),
    MIN_MATCHED_PEAKS_SEARCH: int = Form(6),
    SCORE_THRESHOLD_SEARCH: float = Form(0.7),
    ANALOG_SEARCH: str = Form("0"),
    RUN_STATS: str = Form("No"),
    METADATA_COLUMN: str = Form(""),
    METADATA_CONDITION_ONE: str = Form(""),
    METADATA_CONDITION_TWO: str = Form(""),
    JOB_NAME: str = Form(""),
    MOLECULAR_COMMUNITY_NETWORKING: str = Form("0"),
    MCN_K: float = Form(20.0),
    MCN_C: float = Form(0.75),
    library: Optional[UploadFile] = File(default=None),
    metadata_table: Optional[UploadFile] = File(default=None),
    CLONE_FROM: str = Form(""),
    CLONE_KEEP: List[str] = Form([]),
):
    params = {
        "JOB_NAME": JOB_NAME,
        "QUANT_TABLE_SOURCE": QUANT_TABLE_SOURCE,
        "TOLERANCE_ION": str(TOLERANCE_ION),
        "TOLERANCE_PM": str(TOLERANCE_PM),
        "MIN_MATCHED_PEAKS": str(MIN_MATCHED_PEAKS),
        "SCORE_THRESHOLD": str(SCORE_THRESHOLD),
        "PAIRS_MIN_COSINE": str(PAIRS_MIN_COSINE),
        "MAX_SHIFT": str(MAX_SHIFT),
        "TOPK": str(TOPK),
        "MAX_COMPONENT_SIZE": str(MAX_COMPONENT_SIZE),
        "FILTER_PRECURSOR_WINDOW": FILTER_PRECURSOR_WINDOW,
        "WINDOW_FILTER": WINDOW_FILTER,
        "QUANT_FILE_NORM": QUANT_FILE_NORM,
        "MIN_MATCHED_PEAKS_SEARCH": str(MIN_MATCHED_PEAKS_SEARCH),
        "SCORE_THRESHOLD_SEARCH": str(SCORE_THRESHOLD_SEARCH),
        "ANALOG_SEARCH": ANALOG_SEARCH,
        "RUN_STATS": RUN_STATS,
        "METADATA_COLUMN": METADATA_COLUMN,
        "METADATA_CONDITION_ONE": METADATA_CONDITION_ONE,
        "METADATA_CONDITION_TWO": METADATA_CONDITION_TWO,
        "MOLECULAR_COMMUNITY_NETWORKING": MOLECULAR_COMMUNITY_NETWORKING,
        "MCN_K": str(MCN_K),
        "MCN_C": str(MCN_C),
    }
    job = orc.create_job("fbmn", params)
    manifest = {
        "input_spectra": await _save_uploads(job, input_spectra or [], subfolder=None),
        "quantification_table": await _save_single_upload(
            job, quantification_table, quantification_table.filename if quantification_table else ""),
        "library": await _save_single_upload(job, library, library.filename if library else ""),
        "metadata_table": await _save_single_upload(job, metadata_table, "metadata.tsv"),
    }
    await _finalize_submission(job, manifest, CLONE_FROM, CLONE_KEEP)
    return {"job_id": job.id, "status": job.status}


@app.post("/api/submit/mshub_gc")
async def submit_mshub_gc(
    JOB_NAME: str = Form(""),
    input_spectra: Optional[List[UploadFile]] = File(default=None),
    FILTER_WINDOW: float = Form(0.5),
    MAX_SHIFT_SECONDS: float = Form(5.0),
    NUM_PEAKS: int = Form(5),
    NOISE_THRESHOLD: float = Form(0.0),
    COSINE_THRESHOLD: float = Form(0.8),
    CLUSTER_MIN_SIZE: int = Form(1),
    CLONE_FROM: str = Form(""),
    CLONE_KEEP: List[str] = Form([]),
):
    params = {
        "JOB_NAME": JOB_NAME,
        "FILTER_WINDOW": str(FILTER_WINDOW),
        "MAX_SHIFT_SECONDS": str(MAX_SHIFT_SECONDS),
        "NUM_PEAKS": str(NUM_PEAKS),
        "NOISE_THRESHOLD": str(NOISE_THRESHOLD),
        "COSINE_THRESHOLD": str(COSINE_THRESHOLD),
        "CLUSTER_MIN_SIZE": str(CLUSTER_MIN_SIZE),
    }
    job = orc.create_job("mshub_gc", params)
    manifest = {"input_spectra": await _save_uploads(job, input_spectra or [], subfolder=None)}
    await _finalize_submission(job, manifest, CLONE_FROM, CLONE_KEEP)
    return {"job_id": job.id, "status": job.status}

@app.post("/api/submit/mcn")
async def submit_mcn(
    JOB_NAME: str = Form(""),
    input_spectra: Optional[List[UploadFile]] = File(default=None),
    MCN_K: float = Form(20.0),
    MCN_C: float = Form(0.75),
    CLONE_FROM: str = Form(""),
    CLONE_KEEP: List[str] = Form([]),
):
    params = {
        "JOB_NAME": JOB_NAME,
        "MCN_K": str(MCN_K),
        "MCN_C": str(MCN_C),
    }
    job = orc.create_job("mcn", params)
    manifest = {"input_spectra": await _save_uploads(job, input_spectra or [], subfolder=None)}
    await _finalize_submission(job, manifest, CLONE_FROM, CLONE_KEEP)
    return {"job_id": job.id, "status": job.status}

# ── Helpers ────────────────────────────────────────────────────────────────────

def _copy_upload(src, dest_path: Path):
    with open(dest_path, "wb") as out:
        shutil.copyfileobj(src, out, length=1024 * 1024)

async def _save_uploads(job, files: List[UploadFile], subfolder: Optional[str]) -> list[str]:
    dest = job.input_dir / subfolder if subfolder else job.input_dir
    dest.mkdir(exist_ok=True)
    saved = []
    for f in files:
        if f.filename:
            name = Path(f.filename).name
            await run_in_threadpool(_copy_upload, f.file, dest / name)
            saved.append(name)
    return saved


async def _save_single_upload(job, file: Optional[UploadFile], name: str) -> list[str]:
    if file and file.filename:
        name = Path(name).name
        await run_in_threadpool(_copy_upload, file.file, job.input_dir / name)
        return [name]
    return []

# ── Libraries page ─────────────────────────────────────────────────────────────

@app.get("/settings", response_class=HTMLResponse)
async def settings_page(request: Request):
    return templates.TemplateResponse("settings.html", {
        "request": request,
        "libraries": await run_in_threadpool (_libraries_with_index_state),
    })


# ── Library API ────────────────────────────────────────────────────────────────

@app.get("/api/libraries")
async def api_list_libraries():
    return await run_in_threadpool (_libraries_with_index_state)


@app.post(_UPLOAD_PATH)
async def api_upload_libraries(request: Request, files: List[UploadFile] = File(...)):
    """Handle library uploads and trigger background index builds.
    Transfer progress is recorded by _UploadProgressMiddleware under X-Upload-Id."""
    upload_id = request.headers.get("x-upload-id", "")
    with _uploads_lock:
        rec = _uploads.get(upload_id)

    def _fail(message: str, status: int):
        if rec:
            with _uploads_lock:
                rec["status"], rec["error"] = "error", message
        raise HTTPException(status, message)
    
    library_dir = Path(os.environ.get("GNPS_LIBRARIES_DIR", orc.LIBRARIES_ROOT))
    library_dir.mkdir(exist_ok=True, parents=True)

    valid, skipped = [], []
    for f in files:
        if not f.filename:
            continue
        safe_name = Path(f.filename).name
        if not safe_name.lower().endswith(".mgf"):
            skipped.append(safe_name)
        elif any(n == safe_name for _, n in valid):
            skipped.append(f"{safe_name} (duplicate)")
        else:
            valid.append((f, safe_name))
    if rec:
        with _uploads_lock:
            rec["skipped"] = skipped

    if not valid:
        _fail("Only .mgf library files can be uploaded."
              + (f" Skipped: {', '.join(skipped)}." if skipped else ""), 400)

    # Lock every valid filename up front so none can be deleted mid-upload
    _uploading.update(name for _, name in valid)
    if rec:
        with _uploads_lock:
            rec["status"] = "saving"

    saved = []
    try:
        staging = library_dir / _STAGING_DIRNAME
        staging.mkdir(exist_ok=True)
        for f, safe_name in valid:
            try:
                await run_in_threadpool(_stage_library_file, f.file, staging, library_dir / safe_name)
            except OSError as e:
                if e.errno == errno.ENOSPC:
                    message = f"Not enough disk space to save {safe_name}."
                else:
                    message = f"Could not save {safe_name}: {e.strerror or e}."
                if saved:
                    message += f" Already saved (not indexed yet): {', '.join(saved)}."
                _fail(message, 507 if e.errno == errno.ENOSPC else 500)
            saved.append(safe_name)
    finally:
        _uploading.difference_update(name for _, name in valid)

    # Trigger background index build
    task_id = str(uuid.uuid4())
    task_info = {
        "status": "queued",
        "files": saved,
        "upload_id": upload_id,
        "start_time": datetime.now().isoformat(),
    }
    _index_build_tasks[task_id] = task_info
    _persist_task_state()

    thread = threading.Thread(
        target=_build_indexes_background,
        args=(library_dir, task_id),
        daemon=False,  # non-daemon so it survives UI navigation
    )
    thread.start()

    if rec:
        with _uploads_lock:
            rec["task_id"] = task_id
            rec["status"] = "indexing"

    return {
        "saved": saved,
        "skipped": skipped,
        "task_id": task_id,
        "upload_id": upload_id,
        "message": f"Indexing {len(saved)} library file(s) in background..."
    }


def _stage_library_file(src, staging: Path, dest: Path):
    """Write the upload to the staging folder, then rename it into place in one step."""
    part = staging / f"{uuid.uuid4().hex}.part"
    try:
        _copy_upload(src, part)
        os.replace(part, dest)
    except BaseException:
        part.unlink(missing_ok=True)
        raise


def _upload_view(rec: dict) -> dict:
    """Upload record merged with its index task: one status from transfer through indexing."""
    with _uploads_lock:
        view = dict(rec)
    view["saved"], view["indexed"] = [], 0
    task = _index_build_tasks.get(view.get("task_id") or "")
    if task:
        library_dir = Path(os.environ.get("GNPS_LIBRARIES_DIR", orc.LIBRARIES_ROOT))
        view["saved"] = list(task.get("files", []))
        ready = [n for n in view["saved"] if orc.index_ready(library_dir / n)]
        view["indexed"] = len(ready)
        ts = task.get("status")
        view["index_status"] = ts
        if ts in ("queued", "building"):
            view["status"] = "indexing"
        elif ts == "done" and len(ready) == len(view["saved"]):
            view["status"] = "done"
        elif ts == "done":
            # The build finished but some files have no index (it logs per-file errors and carries on)
            file_errors = task.get("file_errors", {})
            failed = [f"{n} ({file_errors[n]})" if n in file_errors else n
                      for n in view["saved"] if n not in ready]
            view["status"] = "error"
            view["error"] = f"Indexed {len(ready)}/{len(view['saved'])}. Failed: {', '.join(failed)}."
        else:
            view["status"] = "error"
            view["error"] = task.get("error") or "Unknown error during indexing."
    return view


@app.get("/api/libraries/upload-progress/{upload_id}")
async def get_upload_progress(upload_id: str):
    """Transfer + indexing progress for one upload (polled by every page)."""
    with _uploads_lock:
        rec = _uploads.get(upload_id)
    if not rec and _UPLOAD_ID_RE.match(upload_id):
        # In-memory record gone (server restarted): rebuild from the persisted index task
        task_id = next((tid for tid, t in list(_index_build_tasks.items())
                        if t.get("upload_id") == upload_id), None)
        if task_id:
            rec = {"upload_id": upload_id, "status": "indexing", "bytes_received": 0,
                   "total_bytes": 0, "task_id": task_id, "error": None, "skipped": []}
    if not rec:
        return {"upload_id": upload_id, "status": "not_found"}
    return await run_in_threadpool(_upload_view, rec)


@app.get("/api/libraries/upload-busy")
async def get_upload_busy():
    """Whether a new library upload would be refused (one is already transferring or indexing)."""
    with _uploads_lock:
        return {"busy": _upload_busy()}


@app.delete("/api/libraries/{filename}")
async def api_delete_library(filename: str):
    if Path(filename).name in _locked_library_names():
        raise HTTPException(409, "Library is being uploaded or indexed and cannot be deleted yet")
    ok = orc.delete_library(filename)
    if not ok:
        raise HTTPException(404, "Library not found")
    return {"deleted": filename}


# ── Storage info ───────────────────────────────────────────────────────────────

@app.get("/api/storage")
async def api_storage():
    return await run_in_threadpool (orc.get_storage_info)


# ── Timings API (parsed from run.log) ─────────────────────────────────────────

def _parse_log_timings(log_text: str) -> list[dict]:
    """
    Parse step timings from run.log.
    Log lines look like:
      [HH:MM:SS] --- STEP: stepname ---
      [HH:MM:SS] STEP OK
      [HH:MM:SS] STEP FAILED (exit N)
      [HH:MM:SS] STEP TIMED OUT ...
      [HH:MM:SS] STEP TERMINATED BY USER
    Duration is computed from the HH:MM:SS timestamps.
    Handles midnight wraparound.
    """
    import re

    step_re  = re.compile(r'^\[(\d{2}:\d{2}:\d{2})\] --- STEP: (.+?) ---')
    end_re   = re.compile(r'^\[(\d{2}:\d{2}:\d{2})\] STEP (OK|FAILED|TIMED OUT|TERMINATED)')

    def _to_secs(hms: str) -> int:
        h, m, s = map(int, hms.split(':'))
        return h * 3600 + m * 60 + s

    pending: dict | None = None
    results = []

    for line in log_text.splitlines():
        m = step_re.match(line)
        if m:
            pending = {"step": m.group(2), "start_s": _to_secs(m.group(1)), "start_hms": m.group(1)}
            continue
        if pending:
            m2 = end_re.match(line)
            if m2:
                end_s  = _to_secs(m2.group(1))
                start_s = pending["start_s"]
                # Midnight wraparound: if end < start, add 86400
                dur = end_s - start_s
                if dur < 0:
                    dur += 86400
                status_word = m2.group(2)
                status = "ok" if status_word == "OK" else (
                    "timeout" if "TIMED" in status_word else (
                    "canceled" if "TERMINATED" in status_word else "failed"))
                results.append({
                    "step":       pending["step"],
                    "duration_s": dur,
                    "status":     status,
                })
                pending = None

    return results


@app.get("/api/job/{job_id}/timings")
async def api_job_timings(job_id: str):
    """Parse and return per-step timings from run.log for one job."""
    log_file = orc.JOBS_ROOT / job_id / "run.log"
    if not log_file.exists():
        return []
    try:
        return _parse_log_timings(log_file.read_text(errors="replace"))
    except Exception:
        return []

# job id -> (run.log mtime, run.log size, parsed timings). Logs are only re-parsed when they change.
_timings_cache: dict[str, tuple[float, int, list]] = {}
_timings_lock = threading.Lock()


def _cached_job_timings(job_id: str, log_file: Path) -> list:
    try:
        st = log_file.stat()
    except OSError:
        return []
    with _timings_lock:
        hit = _timings_cache.get(job_id)
        if hit and hit[0] == st.st_mtime and hit[1] == st.st_size:
            return hit[2]
    timings = _parse_log_timings(log_file.read_text(errors="replace"))
    with _timings_lock:
        _timings_cache[job_id] = (st.st_mtime, st.st_size, timings)
    return timings

@app.get("/api/timings/aggregate")
async def api_timings_aggregate(workflow: str = "all"):
    """Aggregate step timings across all completed jobs, optionally filtered by workflow."""
    return await run_in_threadpool(_aggregate_timings, workflow)

def _aggregate_timings(workflow: str = "all") -> dict:
    from collections import defaultdict

    step_data: dict[str, list[float]] = defaultdict(list)
    job_totals: list[float] = []
    failure_counts: dict[str, int] = defaultdict(int)
    job_count = 0

    for state_file in orc.JOBS_ROOT.glob("*/state.json"):
        try:
            state = json.loads(state_file.read_text())
        except Exception:
            continue
        if state.get("status") not in ("done", "failed"):
            continue
        if workflow != "all" and state.get("workflow") != workflow:
            continue
        log_file = state_file.parent / "run.log"
        if not log_file.exists():
            continue
        try:
            timings = _cached_job_timings(state_file.parent.name, log_file)
        except Exception:
            continue
        if not timings:
            continue

        job_count += 1
        job_totals.append(sum(t["duration_s"] for t in timings))
        for t in timings:
            step_data[t["step"]].append(t["duration_s"])
            if t["status"] != "ok":
                failure_counts[t["step"]] += 1

    if not step_data:
        return {"job_count": 0, "steps": [], "avg_total_s": 0, "most_failed_step": None}

    steps = [
        {
            "step":          step,
            "avg_s":         round(sum(d) / len(d), 2),
            "max_s":         round(max(d), 2),
            "min_s":         round(min(d), 2),
            "count":         len(d),
            "failure_count": failure_counts.get(step, 0),
        }
        for step, d in step_data.items()
    ]
    steps.sort(key=lambda s: s["avg_s"], reverse=True)

    return {
        "job_count":       job_count,
        "steps":           steps,
        "avg_total_s":     round(sum(job_totals) / len(job_totals), 2) if job_totals else 0,
        "most_failed_step": max(failure_counts, key=failure_counts.get) if failure_counts else None,
    }


def _active_index_names() -> set[str]:
    """Library filenames belonging to queued/building index tasks."""
    active: set[str] = set()
    for t in _index_build_tasks.values():
        if t.get("status") in ("queued", "building"):
            active.update(t.get("files", []))
    return active


def _locked_library_names() -> set[str]:
    """Libraries that must not be deleted: mid-upload or mid-index-build."""
    return set(_uploading) | _active_index_names()


def _libraries_with_index_state() -> list:
    """Libraries plus index_state: 'uploading', 'ready' (valid sidecar), 'building' (in an active task) or 'missing'."""
    active = _active_index_names()
    uploading = set(_uploading)
    libs = orc.list_libraries()
    for lib in libs:
        if lib["name"] in uploading:
            lib["index_state"] = "uploading"
        elif lib["indexed"]:
            lib["index_state"] = "ready"
        elif lib["name"] in active:
            lib["index_state"] = "building"
        else:
            lib["index_state"] = "missing"
    return libs


def _build_indexes_background(library_dir: Path, task_id: str):
    """Run in background thread. Persists state to disk so progress survives server restarts."""
    task = _index_build_tasks[task_id]
    with _index_build_lock:  # stays "queued" while another build runs
        try:
            task["status"] = "building"
            _persist_task_state()
            result = subprocess.run([
                sys.executable,
                str(Path(__file__).parent / "workflows" / "getGNPS_library_annotations_local.py"),
                "--build_indexes",
                "--library_dir", str(library_dir),
            ], check=True, capture_output=True, text=True, timeout=3600)
            # The builder logs "  ERROR <file>: <reason>" per failed file and still exits 0
            file_errors = {}
            for line in (result.stderr or "").splitlines():
                m = re.match(r"\s*ERROR (.+?): (.*)$", line)
                if m:
                    file_errors[m.group(1)] = m.group(2)
            task["file_errors"] = file_errors
            task["status"] = "done"
        except subprocess.TimeoutExpired:
            task["status"] = "error"
            task["error"] = "Indexing took longer than 60 minutes and was stopped. Please retry the upload."
        except subprocess.CalledProcessError as e:
            tail = [l for l in (e.stderr or "").splitlines() if l.strip()][-3:]
            task["status"] = "error"
            task["error"] = ("Index build failed: " + " | ".join(tail)) if tail else \
                f"Index build failed (exit code {e.returncode})."
        except Exception as e:
            task["status"] = "error"
            task["error"] = f"Index build failed: {e}"
        finally:
            _persist_task_state()


def _persist_task_state():
    """Save task state to disk for persistence across server restarts."""
    try:
        task_file = _get_index_tasks_file()
        task_file.parent.mkdir(exist_ok=True, parents=True)
        task_file.write_text(json.dumps(_index_build_tasks, indent=2))
    except Exception as e:
        print(f"Warning: Failed to persist task state: {e}")


def _restore_task_state():
    """Load task state from disk on startup."""
    global _index_build_tasks
    task_file = _get_index_tasks_file()
    if task_file.exists():
        try:
            _index_build_tasks = json.loads(task_file.read_text())
        except Exception as e:
            print(f"Warning: Failed to restore task state: {e}")
            _index_build_tasks = {}


@app.on_event("startup")
def startup_event():
    """Restore task state and handle crashed tasks on server startup."""
    _restore_task_state()
    library_dir = Path(os.environ.get("GNPS_LIBRARIES_DIR", orc.LIBRARIES_ROOT))

    shutil.rmtree(library_dir / _STAGING_DIRNAME, ignore_errors=True)

    interrupted = orc.reconcile_interrupted_jobs()
    if interrupted:
        print(f"Marked {interrupted} interrupted job(s) as failed.")

    # Warm the storage-size and timings caches off the request path so the first
    # Settings visit after a restart is fast too.
    def _warm():
        orc.warm_caches()
        try:
            _aggregate_timings("all")
        except Exception as e:
            print(f"Warning: timings warm-up failed: {e}")

    threading.Thread(target=_warm, daemon=True).start()

    for task_id, task_info in list(_index_build_tasks.items()):
        if task_info.get("status") == "building":
            # Tasks in "building" state when server restarts = process was killed
            task_info["status"] = "error"
            task_info["error"] = "Process interrupted by container shutdown/restart. Please retry the upload."
            _persist_task_state()
        elif task_info.get("status") == "queued":
            # Queued tasks can be retried
            thread = threading.Thread(
                target=_build_indexes_background,
                args=(library_dir, task_id),
                daemon=False,
            )
            thread.start()