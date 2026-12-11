import logging
import os
from contextlib import nullcontext
from threading import BoundedSemaphore, Thread
from typing import Dict, List, Optional

import polars as pl
from sqlmodel import Session, select

from api.datapack import SUFFIX, is_datapack, write_datapack
from api.db import SessionLocal
from api.error_handlers import MissingAxesError
from api.models import FileProjectLink, FileRead, ProcessJob
from api.utils import data_processor

from .file import FileService

logger = logging.getLogger(__name__)

ACTIVE = ("pending", "processing")
SETTINGS_CHANGED = (
    "The file settings changed while it was being processed. Process it again."
)


def _max_jobs() -> int:
    try:
        return max(1, int(os.getenv("API_MAX_JOBS", "1")))
    except ValueError:
        return 1


# Processing peaks add up, so at most API_MAX_JOBS jobs process at once whatever
# the client sends; the others wait here, still "pending". Waiters are woken in
# arrival order. A semaphore, not a ThreadPoolExecutor: its workers are not
# daemon threads, so shutdown would wait for the whole queue.
_slots = BoundedSemaphore(_max_jobs())


def _settings(file: FileRead) -> dict:
    """What decides a file's processed result."""
    return file.model_dump(include={"downsampling", "variables"})


class ProcessJobService:
    def __init__(self, session: Session):
        self.session = session

    def get_job(self, job_id: int) -> ProcessJob:
        """Get a process job by ID"""
        return self.session.get(ProcessJob, job_id)

    def get_job_progress(self, job_id: int) -> Dict:
        """Get job progress information"""
        job = self.get_job(job_id)
        if not job:
            return {"error": "Job not found"}

        return {
            "status": job.status,
            "progress": job.progress,
            "error": job.error,
        }

    def get_job_result_path(self, job_id: int) -> Optional[str]:
        """Get job result path if completed"""
        job = self.get_job(job_id)
        if job and job.status == "done" and job.result_path:
            return job.result_path
        return None

    def start_file_processing(self, project_id: int, file_id: int) -> int:
        """Start processing a single file in the background"""
        file_service = FileService(self.session)
        file_data = file_service.get_file(project_id, file_id)

        # Only selected variables become columns, so an axis must be both.
        missing = [
            axis
            for axis in ("x", "y", "z")
            if not any(v.selected and getattr(v, f"{axis}_axis") for v in file_data.variables)
        ]
        if missing:
            raise MissingAxesError(missing)

        # Committed with the job, or alone when the request joins an active one.
        file_service.create_render(project_id, file_id)

        # A second request for the same file joins the active job: the job reads
        # the settings when it starts and fails if they change while it runs.
        active = self.session.exec(
            select(ProcessJob).where(
                ProcessJob.project_id == project_id,
                ProcessJob.file_id == file_id,
                ProcessJob.status.in_(ACTIVE),
            )
        ).first()
        if active:
            self.session.commit()
            return active.id

        new_job = ProcessJob(
            project_id=project_id, file_id=file_id, status="pending", progress=0.0
        )
        self.session.add(new_job)
        self.session.commit()
        self.session.refresh(new_job)

        job_id = new_job.id

        thread = Thread(
            target=self._run_file_processing,
            args=(job_id, project_id, file_id),
            daemon=True,
        )
        thread.start()

        return job_id

    def _run_file_processing(self, job_id: int, project_id: int, file_id: int):
        """Run the actual file processing in background thread"""
        result_path = (
            f"./data/astrovisio_files/"
            f"project_{project_id}_file_{file_id}_processed{SUFFIX}"
        )
        # Per job: two jobs for the same file must never write the same file.
        tmp_path = f"{result_path}.{job_id}.tmp"

        try:
            with _slots:
                self._process(job_id, project_id, file_id, tmp_path, result_path)
            self._update_job_completion(job_id, result_path)

        except Exception as e:
            # The job row keeps only the message; the traceback goes to the log.
            logger.exception("Processing job %d failed", job_id)
            self._discard(tmp_path)
            self._update_job_error(job_id, str(e))

    def _process(
        self, job_id: int, project_id: int, file_id: int, tmp_path: str, result_path: str
    ) -> None:
        # Read when the job starts, not when it was requested: it may have waited.
        with SessionLocal() as session:
            file_data = FileService(session).get_file(project_id, file_id)

        def progress_callback(progress: float):
            self._update_job_progress(job_id, round(progress, 2))

        self._update_job_status(job_id, "processing")

        processed_file_data = data_processor.process_data(
            file_config=file_data,
            progress_callback=progress_callback,
        )

        # Write to a temporary path first: a crash mid-write must not destroy
        # the previous good result, since result_path is deterministic.
        self._write_result(tmp_path, processed_file_data)
        del processed_file_data

        with SessionLocal() as session:
            link = session.exec(
                select(FileProjectLink).where(
                    FileProjectLink.project_id == project_id,
                    FileProjectLink.file_id == file_id,
                )
            ).first()
            if link is None:
                raise RuntimeError(
                    "The file was removed from the project while it was being processed."
                )
            link.processed = True
            link.processed_path = result_path
            session.add(link)
            # The flush takes SQLite's write lock: an edit of this file now waits
            # until the comparison below and the commit are done.
            session.flush()
            current = FileService(session).get_file(project_id, file_id)
            if _settings(current) != _settings(file_data):
                raise RuntimeError(SETTINGS_CHANGED)
            os.replace(tmp_path, result_path)
            session.commit()

    @staticmethod
    def _write_result(path: str, df: pl.DataFrame) -> None:
        """Serialize the dataframe in the binary datapack format.

        See api/datapack.py for the layout and why it is column-major float32.
        """
        write_datapack(path, df)

    @staticmethod
    def _discard(path: str) -> None:
        """Remove a partial file, ignoring failures."""
        try:
            os.remove(path)
        except OSError:
            pass

    @staticmethod
    def invalidate_incompatible_results(
        session: Optional[Session] = None,
    ) -> List[int]:
        """Un-mark files whose stored payload is not in the current datapack format.

        Payloads written before the format switch are still on disk and still
        referenced by the database. Serving one would hand the client bytes it
        cannot parse, so the file is marked unprocessed and must be redone.
        """
        with nullcontext(session) if session is not None else SessionLocal() as db:
            statement = select(FileProjectLink).where(
                FileProjectLink.processed == True  # noqa: E712 - SQL, not Python
            )
            invalidated = []
            for link in db.exec(statement):
                if link.processed_path and is_datapack(link.processed_path):
                    continue
                link.processed = False
                link.processed_path = None
                db.add(link)
                invalidated.append(link.file_id)
            if invalidated:
                db.commit()
            return invalidated

    @staticmethod
    def reconcile_interrupted_jobs(session: Optional[Session] = None) -> List[int]:
        """Fail jobs left mid-flight by a server restart.

        Processing runs in daemon threads, so a restart kills them without
        touching the database. Such a job would stay in "processing" forever,
        and a client polling until progress reaches 1.0 would never stop.
        """
        with nullcontext(session) if session is not None else SessionLocal() as db:
            statement = select(ProcessJob).where(
                ProcessJob.status.in_(("pending", "processing"))
            )
            stale = list(db.exec(statement))
            stale_ids = [job.id for job in stale]
            for job in stale:
                job.status = "error"
                job.progress = 1.0
                job.error = "interrupted by server restart"
                db.add(job)
            if stale:
                db.commit()
            return stale_ids

    def _update_job_progress(self, job_id: int, progress: float):
        """Update job progress"""
        with SessionLocal() as session:
            job = session.get(ProcessJob, job_id)
            if job:
                job.progress = progress
                session.commit()

    def _update_job_status(self, job_id: int, status: str, progress: float = None):
        """Update job status and optionally progress"""
        with SessionLocal() as session:
            job = session.get(ProcessJob, job_id)
            if job:
                job.status = status
                if progress is not None:
                    job.progress = progress
                session.commit()

    def _update_job_completion(self, job_id: int, result_path: str):
        """Mark job as completed with result path"""
        with SessionLocal() as session:
            job = session.get(ProcessJob, job_id)
            if job:
                job.status = "done"
                job.progress = 1.0
                job.result_path = result_path
                session.commit()

    def _update_job_error(self, job_id: int, error_message: str):
        """Mark job as failed with error message"""
        with SessionLocal() as session:
            job = session.get(ProcessJob, job_id)
            if job:
                job.status = "error"
                job.progress = 1.0
                job.error = error_message
                session.commit()
