from datetime import datetime
from typing import Dict, List, Optional

from sqlalchemy.orm import selectinload
from sqlmodel import Session, select

from api.error_handlers import ProjectNotFoundError
from api.models import (
    File,
    FileCreate,
    FileProjectLink,
    Project,
    ProjectCreate,
    ProjectDuplicate,
    ProjectFileVariableConfig,
    ProjectRead,
    ProjectUpdate,
    Variable,
)
from api.utils import data_processor

from .file import FileService
from .variable import VariableService


def _with_skipped(
    project_read: ProjectRead, file_variables_map: Dict[str, FileCreate]
) -> ProjectRead:
    """Tell the client which variables of the files just read were left out."""
    for file in project_read.files:
        created = file_variables_map.get(file.path)
        if created is not None:
            file.skipped_variables = created.skipped_variables
    return project_read


class ProjectService:
    """API-tied service for the Project entity.

    Purpose:
    - Provide CRUD operations consumed by API routes (create/read/update/delete projects).
    - Orchestrate ingestion of files/variables and persistence of histograms.

    Responsibilities:
    - List/read single/all projects; update metadata and file order; duplicate/delete projects.
    - Replace a project’s file set and reconcile adds/removals.
    - Collaborates with FileService and VariableService.
    """

    def _read_new_files(self, paths: List[str]):
        """Read only the paths the server does not know yet.

        A known file keeps its stored variables, point count and histograms:
        reading it again costs minutes and gigabytes for the same answer.
        """
        known = set(self.session.exec(select(File.path).where(File.path.in_(paths))))
        new = [path for path in paths if path not in known]
        return data_processor.read_data(new) if new else ({}, {})

    def __init__(self, session: Session):
        self.session = session

    def create_project(self, project_data: ProjectCreate) -> ProjectRead:
        """
        Create a project with files and their variables in one transaction.
        Implements caching - reuses existing processed files.
        """
        file_variables_map, file_histos_map = self._read_new_files(project_data.paths)

        db_project = Project(
            name=project_data.name,
            favourite=project_data.favourite,
            description=project_data.description,
        )
        self.session.add(db_project)
        self.session.flush()  # Get the project ID without committing

        file_service = FileService(self.session)
        file_service.add_files_to_project(
            db_project.id, project_data.paths, file_variables_map
        )

        file_service.add_histos_to_file(file_histos_map)

        self.session.commit()
        self.session.refresh(db_project)
        return _with_skipped(self.get_project(db_project.id), file_variables_map)

    def _build_project_read(self, project: Project) -> ProjectRead:
        """Assemble the read model for an already-loaded project.

        Pure reads, no commit. The previous version called FileService.get_file per
        file, which committed each time; every commit expired the File instances
        this loop iterates, and the refresh that followed raised
        ObjectDeletedError whenever a concurrent request had removed the row.

        The link and variable-config lookups are batched into one query each
        instead of one per file and one per variable.
        """
        project_read = ProjectRead.model_validate(project)

        links = {
            link.file_id: link
            for link in self.session.exec(
                select(FileProjectLink).where(
                    FileProjectLink.project_id == project.id
                )
            ).all()
        }
        configs = {
            (cfg.file_id, cfg.variable_id): cfg
            for cfg in self.session.exec(
                select(ProjectFileVariableConfig).where(
                    ProjectFileVariableConfig.project_id == project.id
                )
            ).all()
        }

        variable_service = VariableService(self.session)
        files_by_id = {f.id: f for f in project_read.files}

        for file in project.files:
            file_read = files_by_id.get(file.id)
            if file_read is None:
                continue

            link = links.get(file.id)
            if link is not None:
                file_read.downsampling = link.downsampling
                file_read.processed = link.processed
                file_read.processed_path = link.processed_path
                file_read.order = link.order

            for var in file.variables:
                cfg = configs.get((file.id, var.id))
                for j, v in enumerate(file_read.variables):
                    if v.var_name == var.var_name:
                        file_read.variables[j] = variable_service.build_variable_read(
                            var, cfg
                        )

        # Re-validated on purpose, not redundantly: ProjectRead.order_files sorts by
        # FileRead.order, and order is only known once the links above are applied.
        return ProjectRead.model_validate(project_read)

    def get_project(self, project_id: int, touch: bool = True) -> ProjectRead:
        """Get project with all files and variables loaded.

        ``touch`` marks it as opened; off for reads that only echo back an edit.
        """

        statement = (
            select(Project)
            .options(selectinload(Project.files).selectinload(File.variables))
            .where(Project.id == project_id)
        )
        project = self.session.exec(statement).first()
        if not project:
            raise ProjectNotFoundError(project_id)

        # Assigned before building the read so the response carries the new value,
        # but committed only once every read is done: a commit mid-read expires the
        # instances still being iterated.
        if touch:
            project.last_opened = datetime.utcnow()
        project_read = self._build_project_read(project)

        if touch:
            self.session.add(project)
            self.session.commit()

        return project_read

    def get_projects(self) -> List[ProjectRead]:
        """Get all projects with files and variables loaded."""

        statement = select(Project).options(
            selectinload(Project.files).selectinload(File.variables)
        )
        projects = self.session.exec(statement).all()

        # Listing does not mark every project as opened: that only used to happen
        # as a side effect of the per-file commit removed above.
        return [self._build_project_read(project) for project in projects]

    def replace_project_files(
        self, project_id: int, new_file_paths: List[str]
    ) -> Optional[ProjectRead]:
        """Replace all files in a project with new ones."""

        db_project = self.session.get(Project, project_id)
        if not db_project:
            raise ProjectNotFoundError(project_id)

        current_file_paths = {f.path for f in db_project.files}
        new_file_paths_set = set(new_file_paths)
        files_to_remove = current_file_paths - new_file_paths_set
        files_to_add = new_file_paths_set - current_file_paths

        # Read the new files first: one that fails leaves the project untouched.
        file_variables_map = None
        if files_to_add:
            file_variables_map, file_histos_map = self._read_new_files(
                list(files_to_add)
            )

        file_service = FileService(self.session)
        processed = []
        if files_to_remove:
            processed = file_service.remove_files_from_project(
                project_id, list(files_to_remove)
            )
        if files_to_add:
            file_service.add_files_to_project(
                project_id, list(files_to_add), file_variables_map
            )
            file_service.add_histos_to_file(file_histos_map)

        self.session.commit()
        FileService.remove_processed_files(processed)

        if file_variables_map is not None:
            return _with_skipped(self.get_project(project_id), file_variables_map)
        return self.get_project(project_id)

    def update_project(
        self, project_id: int, project_update: ProjectUpdate
    ) -> Optional[ProjectRead]:
        """Update project metadata and variable configurations only."""

        db_project = self.session.get(Project, project_id)
        if not db_project:
            raise ProjectNotFoundError(project_id)

        # No last_opened bump: editing metadata (favourite, name, ...) is not opening it.

        for field, value in project_update.model_dump(exclude_unset=True).items():
            if field != "order":
                setattr(db_project, field, value)
            else:
                fpls = self.session.exec(
                    select(FileProjectLink).where(
                        FileProjectLink.project_id == project_id
                    )
                ).all()
                for fpl in fpls:
                    if fpl.file_id in value:
                        fpl.order = value.index(fpl.file_id)
                    else:
                        fpl.order = -1
                    self.session.add(fpl)

        self.session.commit()
        return self.get_project(project_id, touch=False)

    def delete_project(self, project_id: int) -> None:
        """Delete project and handle cascading deletes."""
        db_project = self.session.get(Project, project_id)
        if not db_project:
            raise ProjectNotFoundError(project_id)

        file_service = FileService(self.session)
        processed = [
            path
            for db_file in list(db_project.files)
            if (path := file_service.detach_file(project_id, db_file)) is not None
        ]

        # Configs whose link was already gone (left by older versions).
        cfgs = self.session.exec(
            select(ProjectFileVariableConfig).where(
                ProjectFileVariableConfig.project_id == project_id
            )
        ).all()
        for cfg in cfgs:
            self.session.delete(cfg)

        # The links were deleted above: reload the relationship so deleting the
        # project does not try to delete them a second time.
        self.session.flush()
        self.session.expire(db_project, ["files"])
        self.session.delete(db_project)
        self.session.commit()
        FileService.remove_processed_files(processed)

    def duplicate_project(
        self, project_id: int, project: ProjectDuplicate
    ) -> ProjectRead:
        """Duplicate a project along with its files and variable configurations."""
        db_project = self.session.get(Project, project_id)
        if not db_project:
            raise ProjectNotFoundError(project_id)

        new_project = Project(
            name=project.name,
            favourite=False,
            description=project.description,
            last_opened=datetime.utcnow(),
        )
        self.session.add(new_project)
        self.session.flush()

        for file in db_project.files:
            source = self.session.get(FileProjectLink, (project_id, file.id))
            # The copy starts unprocessed: the processed file belongs to the source.
            new_link = FileProjectLink(
                project_id=new_project.id,
                file_id=file.id,
                order=source.order,
                downsampling=source.downsampling,
            )
            self.session.add(new_link)

            variables = self.session.exec(
                select(Variable).where(Variable.file_id == file.id)
            ).all()
            for var in variables:
                existing_cfg = self.session.exec(
                    select(ProjectFileVariableConfig).where(
                        ProjectFileVariableConfig.project_id == db_project.id,
                        ProjectFileVariableConfig.file_id == file.id,
                        ProjectFileVariableConfig.variable_id == var.id,
                    )
                ).first()
                if existing_cfg:
                    new_cfg = ProjectFileVariableConfig(
                        project_id=new_project.id,
                        file_id=file.id,
                        variable_id=var.id,
                        thr_min_sel=existing_cfg.thr_min_sel,
                        thr_max_sel=existing_cfg.thr_max_sel,
                        selected=existing_cfg.selected,
                        x_axis=existing_cfg.x_axis,
                        y_axis=existing_cfg.y_axis,
                        z_axis=existing_cfg.z_axis,
                    )
                    self.session.add(new_cfg)

        self.session.commit()
        self.session.refresh(new_project)
        return self.get_project(new_project.id)
