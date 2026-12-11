import os
from types import SimpleNamespace

import numpy as np
import polars as pl
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, create_engine, select

from api.datapack import SUFFIX, read_datapack, write_datapack
from api.models import FileProjectLink, ProcessJob
from api.services import job as job_module
from api.services.job import ProcessJobService

from .conftest import TEST_DATABASE_URL


def make_job(session: Session, **kwargs) -> ProcessJob:
    job = ProcessJob(project_id=901, file_id=902, status="pending", progress=0.0)
    for key, value in kwargs.items():
        setattr(job, key, value)
    session.add(job)
    session.commit()
    session.refresh(job)
    return job


@pytest.mark.order(5)
class TestJobResult:
    """GET /api/jobs/{id}/result must never claim success without a readable file."""

    def test_result_404_when_job_still_processing(
        self, client: TestClient, session: Session
    ):
        job = make_job(session, status="processing", progress=0.5)

        response = client.get(f"/api/jobs/{job.id}/result")

        assert response.status_code == 404

    def test_result_404_when_result_file_is_missing(
        self, client: TestClient, session: Session
    ):
        # A job marked done whose payload was deleted must not raise a 500.
        job = make_job(
            session,
            status="done",
            progress=1.0,
            result_path="./data/astrovisio_files/does_not_exist.msgpack",
        )

        response = client.get(f"/api/jobs/{job.id}/result")

        assert response.status_code == 404

    def test_result_streams_exact_bytes(
        self, client: TestClient, session: Session, tmp_path
    ):
        payload = bytes(range(256)) * 500
        result_file = tmp_path / "result.msgpack"
        result_file.write_bytes(payload)
        job = make_job(
            session, status="done", progress=1.0, result_path=str(result_file)
        )

        response = client.get(f"/api/jobs/{job.id}/result")

        assert response.status_code == 200
        assert response.headers["content-type"] == "application/octet-stream"
        assert response.headers["content-length"] == str(len(payload))
        assert response.content == payload


@pytest.mark.order(5)
class TestReconcileInterruptedJobs:
    """A restart kills the daemon threads; the DB must not keep claiming they run."""

    def test_pending_and_processing_become_error(self, session: Session):
        pending = make_job(session, status="pending", progress=0.0)
        processing = make_job(session, status="processing", progress=0.95)

        failed_ids = ProcessJobService.reconcile_interrupted_jobs(session)

        # Reconciliation is global, so other tests' unfinished jobs may appear too.
        assert {pending.id, processing.id} <= set(failed_ids)
        for job in (pending, processing):
            session.refresh(job)
            assert job.status == "error"
            # The client polls until progress reaches 1.0, so it must be moved.
            assert job.progress == 1.0
            assert job.error == "interrupted by server restart"

    def test_finished_jobs_are_untouched(self, session: Session):
        done = make_job(session, status="done", progress=1.0, result_path="somewhere")
        errored = make_job(session, status="error", progress=1.0, error="boom")

        failed_ids = ProcessJobService.reconcile_interrupted_jobs(session)

        assert done.id not in failed_ids
        assert errored.id not in failed_ids
        session.refresh(done)
        session.refresh(errored)
        assert done.status == "done"
        assert errored.error == "boom"


@pytest.mark.order(5)
class TestWriteResult:
    """Format specifics live in test_datapack.py; here we only check the hand-off."""

    def test_writes_a_readable_datapack(self, tmp_path):
        df = pl.DataFrame({"a": np.float32([1.5, 2.5]), "b": np.float32([3.5, 4.5])})
        out = tmp_path / f"out{SUFFIX}"

        ProcessJobService._write_result(str(out), df)
        names, data = read_datapack(str(out))

        assert names == ["a", "b"]
        assert data["a"].tolist() == [1.5, 2.5]
        assert data["b"].tolist() == [3.5, 4.5]


@pytest.mark.order(5)
class TestInvalidateIncompatibleResults:
    """Payloads from before the format switch must not be served to the client."""

    def test_legacy_payload_is_marked_unprocessed(self, session: Session, tmp_path):
        legacy = tmp_path / "project_1_file_1_processed.msgpack"
        legacy.write_bytes(b"\x82\xa7columns")
        link = FileProjectLink(
            project_id=801, file_id=802, processed=True, processed_path=str(legacy)
        )
        session.add(link)
        session.commit()

        invalidated = ProcessJobService.invalidate_incompatible_results(session)

        assert 802 in invalidated
        session.refresh(link)
        assert link.processed is False
        assert link.processed_path is None

    def test_current_payload_is_kept(self, session: Session, tmp_path):
        current = tmp_path / f"project_1_file_2_processed{SUFFIX}"
        write_datapack(str(current), pl.DataFrame({"a": np.float32([1.0])}))
        link = FileProjectLink(
            project_id=803, file_id=804, processed=True, processed_path=str(current)
        )
        session.add(link)
        session.commit()

        invalidated = ProcessJobService.invalidate_incompatible_results(session)

        assert 804 not in invalidated
        session.refresh(link)
        assert link.processed is True

    def test_missing_file_is_marked_unprocessed(self, session: Session, tmp_path):
        link = FileProjectLink(
            project_id=805,
            file_id=806,
            processed=True,
            processed_path=str(tmp_path / "gone.avd"),
        )
        session.add(link)
        session.commit()

        assert 806 in ProcessJobService.invalidate_incompatible_results(session)


@pytest.mark.order(5)
class TestFailedProcessing:
    """A job that raises must be reported as an error, never as done."""

    PROJECT_ID = 901
    FILE_ID = 902
    RESULT_PATH = f"./data/astrovisio_files/project_901_file_902_processed{SUFFIX}"

    @pytest.fixture
    def patched_session_factory(self, monkeypatch, session: Session):
        # _update_job_* open their own sessions via SessionLocal; point them at
        # the test database so the status transitions are observable.
        session.commit()
        engine = create_engine(
            TEST_DATABASE_URL, connect_args={"check_same_thread": False}
        )
        monkeypatch.setattr(job_module, "SessionLocal", lambda: Session(engine))
        # The job reads its settings when it starts; these tests fail before
        # they matter.
        monkeypatch.setattr(
            job_module,
            "FileService",
            lambda session: SimpleNamespace(get_file=lambda p, f: SimpleNamespace(id=f)),
        )
        return engine

    def run(self, session: Session, job: ProcessJob):
        ProcessJobService(session)._run_file_processing(
            job_id=job.id, project_id=self.PROJECT_ID, file_id=self.FILE_ID
        )

    def stored(self, engine, job_id: int) -> ProcessJob:
        with Session(engine) as check:
            return check.exec(select(ProcessJob).where(ProcessJob.id == job_id)).one()

    def test_error_is_recorded_and_job_not_marked_done(
        self, monkeypatch, session: Session, patched_session_factory, caplog
    ):
        job = make_job(session, status="pending", progress=0.0)
        session.commit()

        def explode(**kwargs):
            raise RuntimeError("processing blew up")

        monkeypatch.setattr(job_module.data_processor, "process_data", explode)

        self.run(session, job)

        stored = self.stored(patched_session_factory, job.id)
        assert stored.status == "error"
        assert "processing blew up" in stored.error
        # The old code called _update_job_completion inside the except block, so
        # the client saw "done" and downloaded a stale payload from a previous run.
        assert stored.result_path is None
        # The traceback must reach the log, not only the message in the job row.
        assert any(r.exc_info and "processing blew up" in str(r.exc_info[1]) for r in caplog.records)

    def test_partial_file_is_discarded_and_result_not_created(
        self, monkeypatch, session: Session, patched_session_factory
    ):
        job = make_job(session, status="pending", progress=0.0)
        session.commit()

        frame = pl.DataFrame({"a": np.float32([1.0, 2.0])})
        monkeypatch.setattr(
            job_module.data_processor, "process_data", lambda **kwargs: frame
        )

        # Crash after the temporary file exists but before the atomic rename.
        write_result = ProcessJobService._write_result

        def write_then_crash(path, df):
            write_result(path, df)
            assert os.path.exists(path)
            raise RuntimeError("crashed before rename")

        monkeypatch.setattr(
            ProcessJobService, "_write_result", staticmethod(write_then_crash)
        )

        self.run(session, job)

        assert not os.path.exists(f"{self.RESULT_PATH}.{job.id}.tmp")
        # The rename never ran, so no half-written payload takes the real path.
        assert not os.path.exists(self.RESULT_PATH)
        assert self.stored(patched_session_factory, job.id).status == "error"
