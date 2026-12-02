"""Removing a file or deleting a project leaves nothing behind (S3, S8)."""

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from api.models import (
    File,
    FileCreate,
    FileProjectLink,
    HistogramBin,
    ProjectFileVariableConfig,
    RenderSettings,
    Variable,
    VariableBase,
    VariableHistogram,
)
from api.services.file import FileService
from api.utils import DataProcessor


@pytest.fixture(autouse=True)
def stub_read_data(monkeypatch):
    # Same two variables in every file, like a series of snapshots: the case
    # where reused ids line up exactly.
    def read_data(paths):
        files, histos = {}, {}
        for path in paths:
            file = FileCreate(type="hdf5", name=path, path=path, size=1)
            for name in ("v0", "v1"):
                file.variables.append(
                    VariableBase(var_name=name, unit="u", thr_min=0, thr_max=10)
                )
            files[path] = file
            histos[path] = {
                name: [{"bin_index": 0, "bin_min": 0, "bin_max": 10, "count": 1}]
                for name in ("v0", "v1")
            }
        return files, histos

    monkeypatch.setattr(DataProcessor, "read_data", staticmethod(read_data))


def create(client: TestClient, *paths: str) -> dict:
    response = client.post("/api/projects/", json={"name": "c", "paths": list(paths)})
    assert response.status_code == 200
    return response.json()


def configure_and_render(client: TestClient, session: Session, pid: int, fid: int):
    """Select v0 as x axis with a narrow range, then create its render settings."""
    url = f"/api/projects/{pid}/file/{fid}"
    file = client.get(url).json()
    file["variables"][0].update(
        {"selected": True, "x_axis": True, "thr_min_sel": 7.0, "thr_max_sel": 8.0}
    )
    assert client.put(url, json=file).status_code == 200
    FileService(session).create_render(pid, fid)


def mark_processed(session: Session, pid: int, fid: int, path) -> None:
    path.write_bytes(b"AVD1")
    link = session.exec(
        select(FileProjectLink).where(
            FileProjectLink.project_id == pid, FileProjectLink.file_id == fid
        )
    ).one()
    link.processed = True
    link.processed_path = str(path)
    session.add(link)
    session.commit()


def file_id(project: dict, path: str) -> int:
    return next(f["id"] for f in project["files"] if f["path"] == path)


@pytest.mark.order(5)
class TestReplacedFileLeavesNothing:
    def test_new_file_inherits_no_settings(self, client: TestClient, session: Session):
        project = create(client, "cl_a.hdf5", "cl_b.hdf5")
        pid = project["id"]
        configure_and_render(client, session, pid, file_id(project, "cl_b.hdf5"))

        replaced = client.put(
            f"/api/projects/{pid}/files", json={"paths": ["cl_a.hdf5", "cl_new.hdf5"]}
        ).json()

        new = next(f for f in replaced["files"] if f["path"] == "cl_new.hdf5")
        for var in new["variables"]:
            assert var["selected"] is False
            assert var["x_axis"] is False
            assert var["thr_min_sel"] is None
        render = client.get(f"/api/projects/{pid}/file/{new['id']}/render").json()
        assert render["variables"] == []

    def test_removed_file_processed_payload_is_deleted(
        self, client: TestClient, session: Session, tmp_path
    ):
        project = create(client, "cl_c.hdf5", "cl_d.hdf5")
        pid = project["id"]
        payload = tmp_path / "d.avd"
        mark_processed(session, pid, file_id(project, "cl_d.hdf5"), payload)

        client.put(f"/api/projects/{pid}/files", json={"paths": ["cl_c.hdf5"]})

        assert not payload.exists()


@pytest.mark.order(5)
class TestDeletedProjectLeavesNothing:
    def test_rows_and_payloads_are_gone(
        self, client: TestClient, session: Session, tmp_path
    ):
        project = create(client, "cl_only.hdf5")
        pid = project["id"]
        fid = file_id(project, "cl_only.hdf5")
        configure_and_render(client, session, pid, fid)
        payload = tmp_path / "only.avd"
        mark_processed(session, pid, fid, payload)
        variable_ids = [
            v.id for v in session.exec(select(Variable).where(Variable.file_id == fid))
        ]

        assert client.delete(f"/api/projects/{pid}").status_code == 200

        session.expire_all()
        assert not payload.exists()
        assert session.get(File, fid) is None
        assert session.exec(select(Variable).where(Variable.file_id == fid)).all() == []
        hists = session.exec(
            select(VariableHistogram).where(
                VariableHistogram.variable_id.in_(variable_ids)
            )
        ).all()
        assert hists == []
        assert session.exec(
            select(ProjectFileVariableConfig).where(
                ProjectFileVariableConfig.project_id == pid
            )
        ).all() == []
        assert session.exec(
            select(FileProjectLink).where(FileProjectLink.project_id == pid)
        ).all() == []

    def test_file_shared_with_another_project_is_kept(
        self, client: TestClient, session: Session, tmp_path
    ):
        first = create(client, "cl_shared.hdf5")
        second = create(client, "cl_shared.hdf5")
        fid = file_id(first, "cl_shared.hdf5")
        kept = tmp_path / "second.avd"
        mark_processed(session, second["id"], fid, kept)

        client.delete(f"/api/projects/{first['id']}")

        session.expire_all()
        assert session.get(File, fid) is not None
        assert kept.exists()
        response = client.get(f"/api/projects/{second['id']}")
        assert [f["id"] for f in response.json()["files"]] == [fid]


def test_render_and_bins_tables_have_no_orphans(session: Session):
    # Global check after the scenarios above: every render setting points to a
    # config, every bin to a histogram.
    configs = {c.id for c in session.exec(select(ProjectFileVariableConfig))}
    histograms = {h.id for h in session.exec(select(VariableHistogram))}
    assert all(r.config_id in configs for r in session.exec(select(RenderSettings)))
    assert all(b.histogram_id in histograms for b in session.exec(select(HistogramBin)))
