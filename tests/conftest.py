import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine

from api.deps import get_session
from api.main import app

TEST_DATABASE_URL = "sqlite:///test.db"


@pytest.fixture(name="session")
def session_fixture():
    engine = create_engine(TEST_DATABASE_URL, connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        yield session


@pytest.fixture(name="client")
def client_fixture(session: Session):
    def get_session_override():
        return session

    app.dependency_overrides[get_session] = get_session_override

    client = TestClient(app)
    yield client
    app.dependency_overrides.clear()


@pytest.fixture
def new_project():
    return {
        "name": "Test Project",
        "favourite": True,
        "description": "A test project",
        "paths": ["file1.hdf5", "file2.hdf5"],
    }


@pytest.fixture(scope="session", autouse=True)
def cleanup_database():
    yield
    import os

    if os.path.exists("test.db"):
        os.remove("test.db")


@pytest.fixture
def invalid_extension_project():
    return {
        "name": "Invalid Extension Project",
        "favourite": False,
        "description": "Project with invalid file extensions",
        "paths": ["file1.txt", "file2.csv", "file3.hdf5"],
    }


@pytest.fixture
def mixed_file_types_project():
    return {
        "name": "Mixed File Types Project",
        "favourite": False,
        "description": "Project with mixed file types",
        "paths": ["file1.hdf5", "file2.fits"],
    }


@pytest.fixture
def valid_hdf5_project():
    return {
        "name": "Valid HDF5 Project",
        "favourite": True,
        "description": "Project with only HDF5 files",
        "paths": ["file1.hdf5", "file2.hdf5"],
    }


@pytest.fixture
def valid_fits_project():
    return {
        "name": "Valid FITS Project",
        "favourite": True,
        "description": "Project with only FITS files",
        "paths": ["file1.fits", "file2.fits"],
    }


def fake_read_data(file_paths):
    """Stand-in for DataProcessor.read_data: tests have no real data files."""
    import os
    import random

    from api.models import FileCreate, VariableBase

    files, histos = {}, {}
    for path in file_paths:
        name = os.path.basename(path).rsplit(".", 1)[0]
        file = FileCreate(type="hdf5", name=name, path=path, size=1)
        file.total_points = random.randint(100, 10_000)
        histos[path] = {}
        for _ in range(random.randint(1, 3)):
            thr_min, thr_max = random.uniform(0.0, 10.0), random.uniform(10.0, 20.0)
            variable = VariableBase(
                var_name=f"variable_{random.randint(1, 100)}",
                unit=random.choice(["K", "m/s", "Jy"]),
                thr_min=thr_min,
                thr_max=thr_max,
                thr_min_sel=thr_min,
                thr_max_sel=thr_max,
                selected=random.choice([True, False]),
                x_axis=random.choice([True, False]),
                y_axis=random.choice([True, False]),
                z_axis=random.choice([True, False]),
            )
            file.variables.append(variable)
            histos[path][variable.var_name] = []
        files[path] = file
    return files, histos


@pytest.fixture(autouse=True)
def no_data_files(monkeypatch):
    from api.utils import DataProcessor

    monkeypatch.setattr(DataProcessor, "read_data", staticmethod(fake_read_data))
