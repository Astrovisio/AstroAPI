"""Error contract through the real get_session dependency.

The shared client fixture overrides get_session, which hid that the real one
rewrapped every APIException into a 500.
"""

import pytest
from fastapi.testclient import TestClient
from sqlmodel import SQLModel, create_engine

import api.deps
from api.main import app

from .conftest import TEST_DATABASE_URL


@pytest.fixture
def real_client(monkeypatch) -> TestClient:
    engine = create_engine(TEST_DATABASE_URL, connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(api.deps, "engine", engine)
    return TestClient(app)


def create(client: TestClient, path: str) -> dict:
    response = client.post("/api/projects/", json={"name": path, "paths": [path]})
    assert response.status_code == 200
    return response.json()


@pytest.mark.order(5)
class TestErrorContract:
    def test_missing_project_is_404(self, real_client: TestClient):
        response = real_client.get("/api/projects/999999")

        assert response.status_code == 404
        assert response.json()["error_code"] == "PROJECT_NOT_FOUND"

    def test_invalid_extension_is_422(self, real_client: TestClient):
        response = real_client.post(
            "/api/projects/", json={"name": "x", "paths": ["a.txt"]}
        )

        assert response.status_code == 422
        assert response.json()["error_code"] == "INVALID_FILE_EXTENSION"


@pytest.mark.order(5)
class TestUpperCaseExtension:
    def test_upper_case_hdf5_is_stored_as_hdf5(self, real_client: TestClient):
        # The validator lower-cases extensions; the stored type used not to.
        project = create(real_client, "UPPER.HDF5")

        assert project["files"][0]["type"] == "hdf5"


@pytest.mark.order(5)
class TestFileNotInProject:
    @pytest.fixture
    def ids(self, real_client: TestClient) -> tuple:
        project = create(real_client, "err_a.hdf5")
        other = create(real_client, "err_other.hdf5")
        return project["id"], project["files"][0]["id"], other["files"][0]["id"]

    def test_download_is_404(self, real_client: TestClient, ids):
        project_id, _, foreign_file = ids

        response = real_client.get(
            f"/api/projects/{project_id}/file/{foreign_file}/process"
        )

        assert response.status_code == 404

    def test_update_is_404(self, real_client: TestClient, ids):
        project_id, _, foreign_file = ids

        response = real_client.put(
            f"/api/projects/{project_id}/file/{foreign_file}",
            json={"type": "hdf5", "name": "x", "path": "err_other.hdf5"},
        )

        assert response.status_code == 404
        assert response.json()["error_code"] == "FILE_NOT_FOUND"

    def test_render_update_before_processing_is_404(
        self, real_client: TestClient, ids
    ):
        project_id, file_id, _ = ids
        url = f"/api/projects/{project_id}/file/{file_id}"
        file = real_client.get(url).json()
        file["variables"][0]["selected"] = True
        assert real_client.put(url, json=file).status_code == 200

        response = real_client.put(
            f"{url}/render",
            json={"variables": [{"var_name": file["variables"][0]["var_name"]}]},
        )

        assert response.status_code == 404
        assert response.json()["error_code"] == "RENDER_NOT_FOUND"
