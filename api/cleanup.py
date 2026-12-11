"""One-off cleanup of what older versions left behind on project and file removal.

Dry run by default: reports what would be deleted and changes nothing.

    docker compose exec astroapi uv run python -m api.cleanup           # report
    docker compose exec astroapi uv run python -m api.cleanup --apply   # delete

Only processed payloads named project_*_file_*_processed.avd are ever deleted
from disk, and only those no project points to.
"""

import argparse
import glob
import os
from typing import Dict, Tuple

from sqlmodel import Session, delete, exists, select

from api.models import (
    File,
    FileProjectLink,
    HistogramBin,
    ProjectFileVariableConfig,
    RenderSettings,
    Variable,
    VariableHistogram,
)

DATA_DIR = "./data/astrovisio_files"
PAYLOAD_PATTERN = "project_*_file_*_processed.avd"

Link, Config = FileProjectLink, ProjectFileVariableConfig

# In order: each step removes what the previous ones left without a parent.
STEPS = [
    (
        "configs of files no longer in their project",
        delete(Config).where(
            ~exists().where(
                Link.project_id == Config.project_id, Link.file_id == Config.file_id
            )
        ),
    ),
    (
        "render settings",
        delete(RenderSettings).where(RenderSettings.config_id.not_in(select(Config.id))),
    ),
    ("files in no project", delete(File).where(File.id.not_in(select(Link.file_id)))),
    ("variables", delete(Variable).where(Variable.file_id.not_in(select(File.id)))),
    (
        "histograms",
        delete(VariableHistogram).where(
            VariableHistogram.variable_id.not_in(select(Variable.id))
        ),
    ),
    (
        "histogram bins",
        delete(HistogramBin).where(
            HistogramBin.histogram_id.not_in(select(VariableHistogram.id))
        ),
    ),
]


def cleanup(
    session: Session, data_dir: str = DATA_DIR, apply: bool = False
) -> Tuple[Dict[str, int], Dict[str, int]]:
    """Return orphan row counts per step and unused payload sizes by path.

    Deletes them all if apply.
    """
    # Run the deletes either way so later steps count what earlier ones orphan,
    # then roll back on a dry run.
    rows = {name: session.execute(stmt).rowcount for name, stmt in STEPS}

    used = {
        os.path.basename(path)
        for path in session.exec(select(Link.processed_path))
        if path
    }
    payloads = {
        path: os.path.getsize(path)
        for path in sorted(glob.glob(os.path.join(data_dir, PAYLOAD_PATTERN)))
        if os.path.basename(path) not in used
    }

    if not apply:
        session.rollback()
        return rows, payloads

    session.commit()
    for path in payloads:
        os.remove(path)
    return rows, payloads


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--apply", action="store_true", help="delete, not just report")
    apply = parser.parse_args().apply

    from api.db import engine

    with Session(engine) as session:
        rows, payloads = cleanup(session, apply=apply)

    verb = "Deleted" if apply else "Would delete"
    for name, count in rows.items():
        print(f"{verb} {count} {name}")
    for path in payloads:
        print(f"{verb} {path}")
    print(f"{verb} {len(payloads)} payloads, {sum(payloads.values()) / 1e9:.2f} GB")
    if not apply:
        print("Dry run: nothing deleted. Run again with --apply to delete.")


if __name__ == "__main__":
    main()
