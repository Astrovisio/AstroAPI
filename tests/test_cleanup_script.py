"""The one-off orphan cleanup: dry run changes nothing, --apply removes only orphans."""

import pytest
from sqlmodel import Session, SQLModel, create_engine, func, select

from api.cleanup import cleanup
from api.models import (
    File,
    FileProjectLink,
    HistogramBin,
    Project,
    ProjectFileVariableConfig,
    RenderSettings,
    Variable,
    VariableHistogram,
)

TABLES = [
    File,
    FileProjectLink,
    HistogramBin,
    ProjectFileVariableConfig,
    RenderSettings,
    Variable,
    VariableHistogram,
]


def add_file(session: Session, path: str) -> File:
    file = File(type="hdf5", name=path, path=path, size=1)
    file.variables.append(Variable(var_name="x", unit="u"))
    session.add(file)
    session.flush()
    hist = VariableHistogram(variable_id=file.variables[0].id)
    session.add(hist)
    session.flush()
    session.add(HistogramBin(histogram_id=hist.id, bin_index=0, bin_min=0, bin_max=1, count=1))
    return file


def add_config(session: Session, project_id: int, file: File):
    config = ProjectFileVariableConfig(
        project_id=project_id, file_id=file.id, variable_id=file.variables[0].id
    )
    session.add(config)
    session.flush()
    session.add(RenderSettings(config_id=config.id))


@pytest.fixture
def legacy(tmp_path):
    """A database and data folder as an old version left them."""
    engine = create_engine(f"sqlite:///{tmp_path / 'legacy.db'}")
    SQLModel.metadata.create_all(engine)
    data = tmp_path / "data"
    data.mkdir()
    with Session(engine) as session:
        project = Project(name="p")
        session.add(project)
        session.flush()
        kept = add_file(session, "kept.hdf5")
        gone = add_file(session, "gone.hdf5")  # removed from the project long ago
        session.add(
            FileProjectLink(
                project_id=project.id,
                file_id=kept.id,
                processed_path=f"./data/astrovisio_files/project_{project.id}_file_{kept.id}_processed.avd",
            )
        )
        add_config(session, project.id, kept)
        add_config(session, project.id, gone)
        session.commit()
        names = {
            "used": f"project_{project.id}_file_{kept.id}_processed.avd",
            "unused": f"project_{project.id}_file_{gone.id}_processed.avd",
        }
    for name in names.values():
        (data / name).write_bytes(b"AVD1")
    (data / "prod.db").write_bytes(b"")  # never matched
    yield engine, data, names
    engine.dispose()


def counts(engine):
    with Session(engine) as session:
        return {t.__name__: session.exec(select(func.count()).select_from(t)).one() for t in TABLES}


def test_dry_run_reports_and_deletes_nothing(legacy):
    engine, data, names = legacy
    before = counts(engine)

    with Session(engine) as session:
        rows, payloads = cleanup(session, str(data))

    assert counts(engine) == before
    assert all((data / n).exists() for n in names.values())
    assert rows == {
        "configs of files no longer in their project": 1,
        "render settings": 1,
        "files in no project": 1,
        "variables": 1,
        "histograms": 1,
        "histogram bins": 1,
    }
    assert list(payloads) == [str(data / names["unused"])]


def test_apply_deletes_only_orphans(legacy):
    engine, data, names = legacy
    before = counts(engine)

    with Session(engine) as session:
        cleanup(session, str(data), apply=True)

    after = counts(engine)
    assert {t: before[t] - after[t] for t in before} == {
        "File": 1,
        "FileProjectLink": 0,
        "HistogramBin": 1,
        "ProjectFileVariableConfig": 1,
        "RenderSettings": 1,
        "Variable": 1,
        "VariableHistogram": 1,
    }
    with Session(engine) as session:
        assert session.exec(select(File.path)).all() == ["kept.hdf5"]
    assert (data / names["used"]).exists()
    assert not (data / names["unused"]).exists()
    assert (data / "prod.db").exists()
