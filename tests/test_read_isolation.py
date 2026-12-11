"""Reads must not write.

A commit in the middle of a read expires the ORM instances the read is still
iterating; the refresh that follows raises ObjectDeletedError as soon as another
request has removed one of those rows. That is what made GET /api/projects/{id}
return 500 while a file deletion was in flight.
"""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlmodel import Session

from api.services.file import FileService
from api.services.project import ProjectService


@pytest.fixture
def project(client: TestClient) -> dict:
    response = client.post(
        "/api/projects/",
        json={
            "name": "Read isolation probe",
            "favourite": False,
            "description": "probe",
            "paths": ["iso1.hdf5", "iso2.hdf5", "iso3.hdf5"],
        },
    )
    assert response.status_code == 200
    created = response.json()
    assert len(created["files"]) == 3
    return created


def count_commits(session: Session):
    commits = []
    event.listen(session, "after_commit", lambda _: commits.append(1))
    return commits


@pytest.mark.order(5)
class TestCommitsDuringReads:
    def test_get_project_commits_at_most_once(self, session: Session, project: dict):
        commits = count_commits(session)

        ProjectService(session).get_project(project["id"])

        # One commit, for last_opened, after every read has finished. The previous
        # implementation committed once per file from inside the read loop.
        assert len(commits) <= 1

    def test_get_projects_does_not_commit(self, session: Session, project: dict):
        commits = count_commits(session)

        ProjectService(session).get_projects()

        assert commits == []

    def test_get_file_does_not_commit_by_default(
        self, session: Session, project: dict
    ):
        file_id = project["files"][0]["id"]
        commits = count_commits(session)

        FileService(session).get_file(project["id"], file_id)

        assert commits == []

    def test_get_file_commits_when_touching_project(
        self, session: Session, project: dict
    ):
        file_id = project["files"][0]["id"]
        commits = count_commits(session)

        FileService(session).get_file(project["id"], file_id, touch_project=True)

        assert len(commits) == 1


@pytest.mark.order(5)
class TestLastOpened:
    def test_reading_one_project_marks_it_opened(
        self, client: TestClient, project: dict
    ):
        response = client.get(f"/api/projects/{project['id']}")

        assert response.status_code == 200
        assert response.json()["last_opened"] is not None

    def test_listing_projects_does_not_mark_them_opened(
        self, client: TestClient, session: Session, project: dict
    ):
        # Listing is not opening. This only ever happened as a side effect of the
        # per-file commit that has been removed.
        before = client.get(f"/api/projects/{project['id']}").json()["last_opened"]

        client.get("/api/projects/")

        listed = next(
            p for p in client.get("/api/projects/").json() if p["id"] == project["id"]
        )
        assert listed["last_opened"] == before


@pytest.mark.order(5)
class TestReadSurvivesFileRemoval:
    def test_project_read_after_file_removal(self, client: TestClient, project: dict):
        remaining = [f["path"] for f in project["files"]][:2]

        assert (
            client.put(
                f"/api/projects/{project['id']}/files", json={"paths": remaining}
            ).status_code
            == 200
        )
        response = client.get(f"/api/projects/{project['id']}")

        assert response.status_code == 200
        assert [f["path"] for f in response.json()["files"]] == remaining
