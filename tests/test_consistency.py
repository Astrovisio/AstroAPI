"""Duplicates keep the file settings; failed requests leave no partial change (S10, S17)."""

import copy
import os

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, create_engine, select

from api.error_handlers import FileProcessingError
from api.main import app
from api.models import FileProjectLink
from api.services.file import FileService
from api.utils import DataProcessor

from .conftest import TEST_DATABASE_URL
from .test_errors import real_client  # noqa: F401 - fixture
from .test_processing import project_with_axes, stub_read_data  # noqa: F401 - fixture


@pytest.fixture
def api(real_client):  # noqa: F811
    """Real per-request sessions, server errors returned as 500 instead of raised."""
    return TestClient(app, raise_server_exceptions=False)


def links(pid: int) -> dict:
    engine = create_engine(TEST_DATABASE_URL, connect_args={"check_same_thread": False})
    with Session(engine) as check:
        rows = check.exec(select(FileProjectLink).where(FileProjectLink.project_id == pid))
        return {link.file_id: link for link in rows}


def mark_processed(pid: int, fid: int, path: str):
    with open(path, "wb") as f:
        f.write(b"avd")
    engine = create_engine(TEST_DATABASE_URL, connect_args={"check_same_thread": False})
    with Session(engine) as db:
        link = db.get(FileProjectLink, (pid, fid))
        link.processed, link.processed_path = True, path
        db.add(link)
        db.commit()


@pytest.mark.order(5)
class TestDuplicate:
    def test_duplicate_keeps_order_and_downsampling(self, api: TestClient):
        project = api.post(
            "/api/projects/", json={"name": "dup", "paths": ["cs_a.hdf5", "cs_b.hdf5"]}
        ).json()
        pid = project["id"]
        settings = {}
        for order, file in zip((1, 0), project["files"]):
            url = f"/api/projects/{pid}/file/{file['id']}"
            body = api.get(url).json()
            body.update(order=order, downsampling=0.5 if order else 0.2)
            assert api.put(url, json=body).status_code == 200
            settings[file["id"]] = (body["order"], body["downsampling"])

        copy = api.post(
            f"/api/projects/{pid}/duplicate", json={"name": "copy", "description": ""}
        ).json()

        copied = links(copy["id"])
        assert {fid: (l.order, l.downsampling) for fid, l in copied.items()} == settings
        assert not any(l.processed for l in copied.values())


@pytest.mark.order(5)
class TestNoPartialChange:
    def test_failed_file_update_changes_nothing(self, monkeypatch, api: TestClient):
        pid, fid = project_with_axes(api, "cs_put.hdf5")
        avd = f"./data/astrovisio_files/project_{pid}_file_{fid}_processed.avd"
        mark_processed(pid, fid, avd)
        url = f"/api/projects/{pid}/file/{fid}"
        before = api.get(url).json()

        def fail(self, project_id, file_id):
            raise RuntimeError("fails after the variables are updated")

        monkeypatch.setattr(FileService, "delete_renders", fail)
        edit = copy.deepcopy(before) | {"downsampling": 0.3}
        for var in edit["variables"]:
            var["thr_min_sel"] = 4.0

        try:
            assert api.put(url, json=edit).status_code == 500

            after = api.get(url).json()
            assert [v["thr_min_sel"] for v in after["variables"]] == [
                v["thr_min_sel"] for v in before["variables"]
            ]
            assert links(pid)[fid].processed is True
            assert links(pid)[fid].downsampling == before["downsampling"]
            assert os.path.exists(avd)
        finally:
            if os.path.exists(avd):
                os.remove(avd)

    def test_failed_file_replace_changes_nothing(self, monkeypatch, api: TestClient):
        project = api.post(
            "/api/projects/", json={"name": "rep", "paths": ["cs_old.hdf5", "cs_keep.hdf5"]}
        ).json()
        pid = project["id"]
        old = next(f["id"] for f in project["files"] if f["path"] == "cs_old.hdf5")
        avd = f"./data/astrovisio_files/project_{pid}_file_{old}_processed.avd"
        mark_processed(pid, old, avd)
        read = DataProcessor.read_data

        def read_data(paths):
            if "cs_broken.hdf5" in paths:
                raise FileProcessingError(paths, "unreadable")
            return read(paths)

        monkeypatch.setattr(DataProcessor, "read_data", staticmethod(read_data))

        try:
            response = api.put(
                f"/api/projects/{pid}/files", json={"paths": ["cs_keep.hdf5", "cs_broken.hdf5"]}
            )

            assert response.status_code == 422
            files = api.get(f"/api/projects/{pid}").json()["files"]
            assert sorted(f["path"] for f in files) == ["cs_keep.hdf5", "cs_old.hdf5"]
            assert links(pid)[old].processed is True
            assert os.path.exists(avd)
        finally:
            if os.path.exists(avd):
                os.remove(avd)
