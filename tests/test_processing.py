"""Processing jobs: merged duplicates, settings checked, bounded, refused early (S4, S5, S13)."""

import os
import threading
import time

import numpy as np
import polars as pl
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, create_engine, select

import api.datapack as datapack
from api.models import FileCreate, FileProjectLink, ProcessJob, VariableBase
from api.services import job as job_module
from api.services.job import ProcessJobService
from api.utils import DataProcessor

from .conftest import TEST_DATABASE_URL
from .test_errors import real_client  # noqa: F401 - fixture

AXES = ("x", "y", "z")


@pytest.fixture(autouse=True)
def stub_read_data(monkeypatch):
    def read_data(paths):
        files, histos = {}, {}
        for path in paths:
            file = FileCreate(type="hdf5", name=path, path=path, size=1)
            for name in (*AXES, "m"):
                file.variables.append(
                    VariableBase(var_name=name, unit="u", thr_min=0, thr_max=10)
                )
            files[path] = file
            histos[path] = {
                name: [{"bin_index": 0, "bin_min": 0, "bin_max": 10, "count": 1}]
                for name in (*AXES, "m")
            }
        return files, histos

    monkeypatch.setattr(DataProcessor, "read_data", staticmethod(read_data))


@pytest.fixture
def jobs_db(monkeypatch, session: Session):
    """Point the job's own sessions at the test database."""
    session.commit()
    engine = create_engine(TEST_DATABASE_URL, connect_args={"check_same_thread": False})
    monkeypatch.setattr(job_module, "SessionLocal", lambda: Session(engine))
    return engine


class NoThread:
    """Keeps jobs pending: the request side is tested without running them."""

    def __init__(self, target, args, daemon):
        pass

    def start(self):
        pass


def project_with_axes(client: TestClient, path: str, axes=AXES) -> tuple:
    project = client.post("/api/projects/", json={"name": path, "paths": [path]}).json()
    pid, fid = project["id"], project["files"][0]["id"]
    url = f"/api/projects/{pid}/file/{fid}"
    file = client.get(url).json()
    for var in file["variables"]:
        name = var["var_name"]
        var["selected"] = name in axes
        if name in AXES:
            var[f"{name}_axis"] = True
    assert client.put(url, json=file).status_code == 200
    return pid, fid


def set_threshold(client: TestClient, pid: int, fid: int, value: float):
    url = f"/api/projects/{pid}/file/{fid}"
    file = client.get(url).json()
    file["variables"][0].update({"thr_min_sel": value, "thr_max_sel": 10.0})
    assert client.put(url, json=file).status_code == 200


def new_job(session: Session, pid: int, fid: int) -> ProcessJob:
    job = ProcessJob(project_id=pid, file_id=fid, status="pending", progress=0.0)
    session.add(job)
    session.commit()
    session.refresh(job)
    return job


def stored(engine, job_id: int) -> ProcessJob:
    with Session(engine) as check:
        return check.get(ProcessJob, job_id)


def link(engine, pid: int, fid: int) -> FileProjectLink:
    with Session(engine) as check:
        return check.exec(
            select(FileProjectLink).where(
                FileProjectLink.project_id == pid, FileProjectLink.file_id == fid
            )
        ).one()


def result_path(pid: int, fid: int) -> str:
    return f"./data/astrovisio_files/project_{pid}_file_{fid}_processed.avd"


FRAME = pl.DataFrame({a: np.float32([1.0, 2.0]) for a in AXES})


@pytest.mark.order(5)
class TestResultMatchesSettings:
    def test_duplicate_request_joins_the_active_job(
        self, monkeypatch, client: TestClient, session: Session
    ):
        monkeypatch.setattr(job_module, "Thread", NoThread)
        pid, fid = project_with_axes(client, "pr_dup.hdf5")

        first = client.post(f"/api/projects/{pid}/file/{fid}/process").json()["job_id"]
        second = client.post(f"/api/projects/{pid}/file/{fid}/process").json()["job_id"]

        assert second == first
        jobs = session.exec(
            select(ProcessJob).where(
                ProcessJob.project_id == pid, ProcessJob.file_id == fid
            )
        ).all()
        assert len(jobs) == 1

    def test_settings_changed_while_running_fail_the_job(
        self, monkeypatch, client: TestClient, session: Session, jobs_db
    ):
        pid, fid = project_with_axes(client, "pr_changed.hdf5")
        job = new_job(session, pid, fid)

        def edit_during_processing(file_config, progress_callback):
            set_threshold(client, pid, fid, 5.0)
            return FRAME

        monkeypatch.setattr(job_module.data_processor, "process_data", edit_during_processing)

        ProcessJobService(session)._run_file_processing(job.id, pid, fid)

        done = stored(jobs_db, job.id)
        assert done.status == "error"
        assert done.error == job_module.SETTINGS_CHANGED
        assert link(jobs_db, pid, fid).processed is False
        assert not os.path.exists(result_path(pid, fid))
        assert not os.path.exists(f"{result_path(pid, fid)}.{job.id}.tmp")

    def test_settings_are_read_when_the_job_starts(
        self, monkeypatch, client: TestClient, session: Session, jobs_db
    ):
        pid, fid = project_with_axes(client, "pr_start.hdf5")
        job = new_job(session, pid, fid)
        set_threshold(client, pid, fid, 3.0)  # after the request, before the start
        used, written = [], []

        def process(file_config, progress_callback):
            used.append(file_config.variables[0].thr_min_sel)
            return FRAME

        write = ProcessJobService._write_result

        def record_write(path, df):
            written.append(path)
            write(path, df)

        monkeypatch.setattr(job_module.data_processor, "process_data", process)
        monkeypatch.setattr(ProcessJobService, "_write_result", staticmethod(record_write))

        try:
            ProcessJobService(session)._run_file_processing(job.id, pid, fid)

            assert used == [3.0]
            assert written == [f"{result_path(pid, fid)}.{job.id}.tmp"]
            assert stored(jobs_db, job.id).status == "done"
            assert link(jobs_db, pid, fid).processed is True
            assert os.path.exists(result_path(pid, fid))
        finally:
            if os.path.exists(result_path(pid, fid)):
                os.remove(result_path(pid, fid))


@pytest.mark.order(5)
class TestBoundedQueue:
    def test_jobs_run_one_at_a_time_and_a_failure_does_not_block(
        self, monkeypatch, session: Session, jobs_db
    ):
        monkeypatch.setattr(job_module, "_slots", threading.BoundedSemaphore(1))
        running, peak, lock = [0], [0], threading.Lock()

        def process(self, job_id, project_id, file_id, tmp_path, result_path):
            with lock:
                running[0] += 1
                peak[0] = max(peak[0], running[0])
            time.sleep(0.05)
            with lock:
                running[0] -= 1
            if file_id == 0:
                raise RuntimeError("first job fails")

        monkeypatch.setattr(ProcessJobService, "_process", process)
        jobs = [new_job(session, 950, fid) for fid in range(3)]
        threads = [
            threading.Thread(
                target=ProcessJobService(session)._run_file_processing,
                args=(job.id, 950, job.file_id),
            )
            for job in jobs
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert peak[0] == 1
        assert [stored(jobs_db, j.id).status for j in jobs] == ["error", "done", "done"]

    @pytest.mark.parametrize(
        "value, expected", [(None, 1), ("2", 2), ("0", 1), ("-1", 1), ("x", 1)]
    )
    def test_max_jobs_setting(self, monkeypatch, value, expected):
        if value is None:
            monkeypatch.delenv("API_MAX_JOBS", raising=False)
        else:
            monkeypatch.setenv("API_MAX_JOBS", value)

        assert job_module._max_jobs() == expected


@pytest.mark.order(5)
class TestRefusedEarly:
    def test_missing_axis_is_422_and_creates_no_job(
        self, real_client: TestClient, session: Session  # noqa: F811
    ):
        # z flagged but not selected: it would not be a column, so it is missing.
        pid, fid = project_with_axes(real_client, "pr_axes.hdf5", axes=("x", "y"))

        response = real_client.post(f"/api/projects/{pid}/file/{fid}/process")

        assert response.status_code == 422
        body = response.json()
        assert body["error_code"] == "MISSING_AXES"
        assert body["context"]["missing_axes"] == ["z"]
        assert session.exec(select(ProcessJob).where(ProcessJob.file_id == fid)).all() == []

    def test_datapack_limit_is_the_clients(self):
        # One float32 column must fit a .NET array under 2 GB (DataPackReader.cs).
        assert datapack.MAX_ROWS == 536_870_911

    def test_too_many_rows_are_refused_before_writing(self, monkeypatch, tmp_path):
        monkeypatch.setattr(datapack, "MAX_ROWS", 2)
        out = tmp_path / "d.avd"

        datapack.write_datapack(str(out), FRAME)  # exactly the limit
        assert out.exists()

        big = tmp_path / "big.avd"
        with pytest.raises(ValueError, match="more than the 2 the viewer can load"):
            datapack.write_datapack(str(big), pl.concat([FRAME, FRAME[:1]]))
        assert not big.exists()

    def test_no_columns_is_refused_before_writing(self, tmp_path):
        out = tmp_path / "d.avd"

        with pytest.raises(ValueError, match="no columns"):
            datapack.write_datapack(str(out), pl.DataFrame())
        assert not out.exists()
