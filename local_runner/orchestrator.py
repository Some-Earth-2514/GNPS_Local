"""
Orchestrator - replaces ProteoSAFe job engine for single-user local use.
Manages job lifecycle: queued -> running -> done/failed
All subprocess calls run in WSL2/Linux context (repo is on /mnt/d/).
"""

import os
import shutil
import uuid
import json
import subprocess
import threading
import traceback
import psutil
from datetime import datetime, timezone
from pathlib import Path
from enum import Enum
from typing import Optional

REPO_ROOT = Path(__file__).resolve().parents[1]

JOBS_ROOT = Path(os.environ.get("GNPS_JOBS_DIR", Path.home() / "gnps_jobs"))
JOBS_ROOT.mkdir(parents=True, exist_ok=True)

LIBRARIES_ROOT = Path(os.environ.get(
    "GNPS_LIBRARIES_DIR",
    REPO_ROOT / "libraries"
))
LIBRARIES_ROOT.mkdir(parents=True, exist_ok=True)


class JobStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    CANCELED = "canceled"


class Job:
    def __init__(self, workflow: str, params: dict):
        self.id = str(uuid.uuid4())[:8]
        self.workflow = workflow
        self.params = params
        self.status = JobStatus.QUEUED
        self.created_at = datetime.now(timezone.utc).isoformat()
        self.started_at: Optional[str] = None
        self.finished_at: Optional[str] = None
        self.error: Optional[str] = None

        # Directories
        self.job_dir = JOBS_ROOT / self.id
        self.input_dir = self.job_dir / "input"
        self.output_dir = self.job_dir / "output"
        self.log_file = self.job_dir / "run.log"

        self.job_dir.mkdir(parents=True, exist_ok=True)
        self.input_dir.mkdir(exist_ok=True)
        self.output_dir.mkdir(exist_ok=True)

        self.process: Optional[subprocess.Popen] = None

        self._save_state()

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "workflow": self.workflow,
            "params": self.params,
            "status": self.status,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "error": self.error,
        }

    def _save_state(self):
        with open(self.job_dir / "state.json", "w") as f:
            json.dump(self.to_dict(), f, indent=2)

    def log(self, msg: str):
        ts = datetime.now(timezone.utc).strftime("%H:%M:%S")
        line = f"[{ts}] {msg}\n"
        with open(self.log_file, "a") as f:
            f.write(line)

    def run_step(self, step_name: str, cmd: list[str], cwd: Optional[Path] = None, timeout: int = 3600) -> bool:
        """Run a single pipeline step. Returns True on success."""
        # Cancelled between steps: kill_job only kills the running process, so don't spawn the next one.
        if self.status == JobStatus.CANCELED:
            self.log(f"Job canceled, skipping step: {step_name}")
            return False
        self.log(f"--- STEP: {step_name} ---")
        self.log(f"CMD: {' '.join(str(c) for c in cmd)}")
        try:
            self.process = subprocess.Popen(
                cmd,
                cwd=str(cwd or REPO_ROOT),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=True
            )

            try:
                stdout, stderr = self.process.communicate(timeout=timeout)

                if stdout:
                    self.log(stdout)
                if stderr:
                    self.log(f"STDERR: {stderr}")
                if self.process.returncode != 0:
                    if self.status == JobStatus.CANCELED:
                        self.log("STEP TERMINATED BY USER")
                        return False
                    self.log(f"STEP FAILED (exit {self.process.returncode})")
                    return False
                self.log(f"STEP OK")
                return True
            except subprocess.TimeoutExpired:
                self.log(f"STEP TIMED OUT after {timeout} seconds. Killing process group...")
                self.kill_job(reason="Timeout")
                return False
        except Exception as e:
            self.log(f"STEP EXECUTION ERROR: {e}")
            return False
        finally:
            self.process = None

    def kill_job(self, reason: str = "Killed by user"):
        """Force-kill the current process and all its children."""
        if self.process and self.process.poll() is None:
            try:
                # Use psutil to kill the whole process tree (important for WSL/Shell scripts)
                parent = psutil.Process(self.process.pid)
                for child in parent.children(recursive=True):
                    child.kill()
                parent.kill()
                self.log(f"Process {self.process.pid} and children terminated.")
            except psutil.NoSuchProcess:
                pass
            
        self.status = JobStatus.CANCELED if "user" in reason.lower() else JobStatus.FAILED
        self.error = reason
        self.finished_at = datetime.now(timezone.utc).isoformat()
        self._save_state()

    def mark_running(self):
        self.status = JobStatus.RUNNING
        self.started_at = datetime.now(timezone.utc).isoformat()
        self._save_state()

    def mark_done(self):
        if self.status != JobStatus.CANCELED:
            self.status = JobStatus.DONE
            self.finished_at = datetime.now(timezone.utc).isoformat()
            self._save_state()

    def mark_failed(self, error: str):
        if self.status != JobStatus.CANCELED:
            self.status = JobStatus.FAILED
            self.finished_at = datetime.now(timezone.utc).isoformat()
            self.error = error
            self._save_state()

    def reset_for_restart(self):
        """Reset job state to QUEUED so it can be re-run with the same inputs and params."""
        self.status = JobStatus.QUEUED
        self.started_at = None
        self.finished_at = None
        self.error = None
        self.process = None
        self._save_state()


# In-memory job registry (single-user, no DB needed)
_jobs: dict[str, Job] = {}
_lock = threading.Lock()


def create_job(workflow: str, params: dict) -> Job:
    """Create and register a job WITHOUT starting it.
    Call start_job() only after all input files have been saved to disk."""
    job = Job(workflow, params)
    with _lock:
        _jobs[job.id] = job
    return job


def start_job(job: Job):
    """Start a previously created job in a background thread."""
    thread = threading.Thread(target=_run_job, args=(job,), daemon=True)
    thread.start()


def submit_job(workflow: str, params: dict) -> Job:
    """Create, register, and immediately start a job.
    Only safe when there are no files to upload first (legacy callers)."""
    job = create_job(workflow, params)
    start_job(job)
    return job


def get_job(job_id: str) -> Optional[Job]:
    # Try memory first, then disk
    with _lock:
        if job_id in _jobs:
            return _jobs[job_id]
    # Reconstruct from disk if server restarted
    state_file = JOBS_ROOT / job_id / "state.json"
    if state_file.exists():
        with open(state_file) as f:
            data = json.load(f)
        job = Job.__new__(Job)
        job.__dict__.update(data)
        job.job_dir = JOBS_ROOT / job_id
        job.input_dir = job.job_dir / "input"
        job.output_dir = job.job_dir / "output"
        job.log_file = job.job_dir / "run.log"
        job.process = None  # not persisted in state.json; nothing is running after a restart
        with _lock:
            _jobs[job_id] = job
        return job
    return None


def reconcile_interrupted_jobs() -> int:
    """Mark jobs left queued/running on disk as failed. Call once at server startup:
    their worker threads and subprocesses died with the previous process."""
    count = 0
    for state_file in JOBS_ROOT.glob("*/state.json"):
        try:
            data = json.loads(state_file.read_text())
        except Exception:
            continue
        if data.get("status") not in (JobStatus.QUEUED.value, JobStatus.RUNNING.value):
            continue
        now = datetime.now(timezone.utc)
        data["status"] = JobStatus.FAILED.value
        data["error"] = "Interrupted by server restart"
        data["finished_at"] = now.isoformat()
        state_file.write_text(json.dumps(data, indent=2))
        with open(state_file.parent / "run.log", "a") as f:
            f.write(f"[{now.strftime('%H:%M:%S')}] Job interrupted by server restart; marked failed.\n")
        count += 1
    return count


def remove_job(job_id: str) -> bool:
    """Delete a job's directory and drop it from the registry.
    Refuses anything that does not resolve to a direct child of JOBS_ROOT."""
    root = JOBS_ROOT.resolve()
    job_dir = (JOBS_ROOT / job_id).resolve()
    if job_dir.parent != root or not job_dir.is_dir():
        return False
    shutil.rmtree(job_dir, ignore_errors=True)
    with _lock:
        _jobs.pop(job_id, None)
    return True


def list_jobs() -> list[dict]:
    """List all jobs from disk (survives restarts)."""
    jobs = []
    for state_file in sorted(JOBS_ROOT.glob("*/state.json"), reverse=True):
        try:
            with open(state_file) as f:
                jobs.append(json.load(f))
        except Exception:
            pass
    return jobs


def get_log(job_id: str) -> str:
    log_file = JOBS_ROOT / job_id / "run.log"
    if log_file.exists():
        return log_file.read_text()
    return ""


def get_output_files(job_id: str) -> list[dict]:
    output_dir = JOBS_ROOT / job_id / "output"
    if not output_dir.exists():
        return []
    files = []
    for f in sorted(output_dir.rglob("*")):
        if f.is_file():
            files.append({
                "name": f.name,
                "path": str(f.relative_to(output_dir)),
                "size": f.stat().st_size,
            })
    return files


def _run_job(job: Job):
    """Dispatch job to the correct workflow runner."""
    from workflows import molecular_networking, fbmn, mshub_gc, mcn

    job.mark_running()
    job.log(f"Starting workflow: {job.workflow}")

    try:
        runners = {
            "molecular_networking": molecular_networking.run,
            "fbmn": fbmn.run,
            "mshub_gc": mshub_gc.run,
            "mcn": mcn.run,
        }
        runner = runners.get(job.workflow)
        if not runner:
            raise ValueError(f"Unknown workflow: {job.workflow}")

        success = runner(job)
        if success:
            job.mark_done()
            job.log("Workflow completed successfully.")
        else:
            job.mark_failed("One or more steps failed. Check log for details.")
    except Exception as e:
        job.mark_failed(str(e))
        job.log(f"FATAL: {traceback.format_exc()}")

def _dir_size(path: Path) -> int:
    """Recursive size in bytes via os.scandir (far fewer syscalls than rglob + stat on bind mounts)."""
    total = 0
    stack = [str(path)]
    while stack:
        try:
            with os.scandir(stack.pop()) as it:
                for entry in it:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue  # vanished mid-walk
        except OSError:
            continue
    return total


# job id -> (state.json mtime, bytes). Only finished jobs are cached; a restart rewrites
# state.json, which changes its mtime and invalidates the entry.
_job_size_cache: dict[str, tuple[float, int]] = {}
_job_size_lock = threading.Lock()
_FINISHED = (JobStatus.DONE.value, JobStatus.FAILED.value, JobStatus.CANCELED.value)

def _job_size(job_dir: Path) -> int:
    state_file = job_dir / "state.json"
    try:
        mtime = state_file.stat().st_mtime
        status = json.loads(state_file.read_text()).get("status")
    except Exception:
        return _dir_size(job_dir)  # no readable state: don't cache
    if status in _FINISHED:
        with _job_size_lock:
            cached = _job_size_cache.get(job_dir.name)
        if cached and cached[0] == mtime:
            return cached[1]
        size = _dir_size(job_dir)
        with _job_size_lock:
            _job_size_cache[job_dir.name] = (mtime, size)
        return size
    return _dir_size(job_dir)  # queued/running: size is still changing
    
def get_storage_info() -> dict:
    """Return job + library storage usage for the UI (one call, finished jobs served from cache)."""
    job_dirs = [d for d in JOBS_ROOT.iterdir() if d.is_dir()] if JOBS_ROOT.exists() else []
    total_bytes = sum(_job_size(d) for d in job_dirs)

    with _job_size_lock:  # forget jobs whose directory is gone
        live = {d.name for d in job_dirs}
        for stale in set(_job_size_cache) - live:
            del _job_size_cache[stale]

    lib_count, lib_bytes = 0, 0
    if LIBRARIES_ROOT.exists():
        with os.scandir(LIBRARIES_ROOT) as it:
            for entry in it:
                if entry.name.endswith(".mgf") and entry.is_file():  # same match as list_libraries()'s glob
                    try:
                        lib_bytes += entry.stat().st_size
                        lib_count += 1
                    except OSError:
                        continue

    return {
        "jobs_dir": str(JOBS_ROOT),
        "libraries_dir": str(LIBRARIES_ROOT),
        "job_count": len(job_dirs),
        "total_bytes": total_bytes,
        "total_mb": round(total_bytes / (1024 * 1024), 1),
        "library_count": lib_count,
        "libraries_bytes": lib_bytes,
    }

def warm_caches() -> None:
    """Pre-compute job sizes so the first Settings visit after startup is fast."""
    try:
        get_storage_info()
    except Exception as e:
        print(f"Warning: cache warm-up failed: {e}")
    
def index_ready(mgf: Path) -> bool:
    """True if the sidecar index exists and is newer than the MGF
    (same validity rule as workflows/getGNPS_library_annotations_local.py)."""
    sidecar = mgf.parent / (mgf.name + ".idx")
    try:
        return sidecar.exists() and sidecar.stat().st_mtime >= mgf.stat().st_mtime
    except FileNotFoundError: # MGF or sidecar deleted between the check and the stat
        return False


def list_libraries() -> list:
    """Return all .mgf files in LIBRARIES_ROOT."""
    if not LIBRARIES_ROOT.exists():
        return []
    libs = []
    for f in sorted(LIBRARIES_ROOT.glob("*.mgf"), key=lambda p: (p.name.casefold(), p.name.swapcase())):
        try:
            size = f.stat().st_size
        except FileNotFoundError: # deleted between glob and stat
            continue
        libs.append({
            "name": f.name,
            "size_bytes": size,
            "size_mb": round(size / (1024 * 1024), 1),
            "indexed": index_ready(f),
        })
    return libs

def delete_library(filename: str) -> bool:
    safe_name = Path(filename).name
    target = LIBRARIES_ROOT / safe_name
    print(f"DEBUG delete_library: target={target} exists={target.exists()}")
    if target.exists() and target.suffix.lower() == ".mgf":
        target.unlink()
        idx = LIBRARIES_ROOT / (safe_name + ".idx")
        print(f"DEBUG idx: {idx} exists={idx.exists()}")
        if idx.exists():
            idx.unlink()
        return True
    return False