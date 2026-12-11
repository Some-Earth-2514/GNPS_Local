"""
GNPS Local - FastAPI application
Replaces the ProteoSAFe web frontend for single-user local use.
"""

import json
import os
import re
import sys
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


@app.post("/api/libraries/upload")
async def api_upload_libraries(files: List[UploadFile] = File(...)):
    """Handle library uploads and trigger background index builds."""
    library_dir = Path(os.environ.get("GNPS_LIBRARIES_DIR", orc.LIBRARIES_ROOT))
    library_dir.mkdir(exist_ok=True, parents=True)

    # Lock every valid filename up front so none can be deleted mid-upload
    valid = []
    for f in files:
        if not f.filename:
            continue
        safe_name = Path(f.filename).name
        if not safe_name.lower().endswith(".mgf"):
            continue
        valid.append((f, safe_name))
    _uploading.update(name for _, name in valid)

    saved = []
    try:
        for f, safe_name in valid:
            dest = library_dir / safe_name
            await run_in_threadpool(_copy_upload, f.file, dest)
            saved.append(safe_name)
    finally:
        _uploading.difference_update(name for _, name in valid)

    if not saved:
        return {"saved": [], "message": "No valid .mgf library files uploaded."}

    # Trigger background index build
    task_id = str(uuid.uuid4())
    task_info = {
        "status": "queued",
        "files": saved,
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

    return {
        "saved": saved,
        "task_id": task_id,
        "message": f"Indexing {len(saved)} library file(s) in background..."
    }


@app.get("/api/libraries/index-status/{task_id}")
async def get_index_status(task_id: str):
    """Poll status of background index build. Reloads from disk to handle server restarts."""
    # Reload task state from disk in case server was restarted
    _restore_task_state()
    task = _index_build_tasks.get(task_id)
    if not task:
        return {"status": "not_found"}

    # Check if task is stuck (building for > 30 mins = likely killed process, 100 libs take max 15 mins)
    if task.get("status") == "building":
        try:
            start_time = datetime.fromisoformat(task.get("start_time", ""))
            elapsed_sec = (datetime.now() - start_time).total_seconds()
            if elapsed_sec > 1800:  # 30 minutes
                task["status"] = "error"
                task["error"] = "Indexing timed out (process likely killed). Please retry the upload."
                _persist_task_state()
        except (ValueError, AttributeError):
            pass

    library_dir = Path(os.environ.get("GNPS_LIBRARIES_DIR", orc.LIBRARIES_ROOT))
    indexed = sum(1 for n in task.get("files", []) if orc.index_ready(library_dir / n))
    return {**task, "indexed": indexed}


@app.get("/api/libraries/latest-upload-status")
async def get_latest_upload_status():
    """Get the most recent upload task status (for global notifications across pages)."""
    _restore_task_state()
    if not _index_build_tasks:
        return {"task_id": None, "status": "none"}
    # Return the most recent task by start_time
    latest = max(_index_build_tasks.items(),
                 key=lambda x: x[1].get("start_time", ""),
                 default=(None, {}))
    if latest[0] is None:
        return {"task_id": None, "status": "none"}
    return {"task_id": latest[0], **latest[1]}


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
    try:
        _index_build_tasks[task_id]["status"] = "building"
        _persist_task_state()
        subprocess.run([
            sys.executable,
            str(Path(__file__).parent / "workflows" / "getGNPS_library_annotations_local.py"),
            "--build_indexes",
            "--library_dir", str(library_dir),
        ], check=True, capture_output=True, timeout=3600)
        _index_build_tasks[task_id]["status"] = "done"
        _persist_task_state()
    except Exception as e:
        _index_build_tasks[task_id]["status"] = "error"
        _index_build_tasks[task_id]["error"] = str(e)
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