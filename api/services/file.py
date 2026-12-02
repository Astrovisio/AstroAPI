import logging
import os
from datetime import datetime
from typing import Dict, List, Optional

from sqlalchemy.orm import selectinload
from sqlmodel import Session, select

from api.error_handlers import (
    FileNotFoundError,
    ProjectNotFoundError,
    RenderNotFoundError,
)
from api.models import (
    File,
    FileCreate,
    FileProjectLink,
    FileRead,
    FileUpdate,
    HistogramBin,
    Project,
    ProjectFileVariableConfig,
    RenderBase,
    RenderRead,
    RenderSettings,
    RenderUpdate,
    Variable,
    VariableHistogram,
)

from src.utils import getFileType

from .variable import VariableService

logger = logging.getLogger(__name__)


class FileService:
    """API-tied service for the File entity within a Project.

    Purpose:
    - Provide CRUD operations consumed by API routes (add/read/update/remove project files).

    Responsibilities:
    - Read/update file links (processed flags, downsampling, order) and per-variable configs.
    - Manage processed artifact caching and resets on updates.
    - Create/delete File and related Variable rows as needed.
    - Persist/retrieve variable histograms; manage render settings and per-file noise.
    - Updates Project.last_opened on read/update; deletes renders and clears noise on updates.
    """

    def __init__(self, session: Session):
        self.session = session

    def get_file(
        self, project_id: int, file_id: int, touch_project: bool = False
    ) -> FileRead:
        """Get a single file in a project with its variable configurations.

        Reads only, unless ``touch_project`` is set. Committing while a caller is
        iterating ORM instances expires them, and the resulting refresh raises
        ObjectDeletedError if a concurrent request removed the row meanwhile, so
        the ``last_opened`` write happens once at the very end.
        """
        db_project = self.session.get(Project, project_id)
        if not db_project:
            raise ProjectNotFoundError(project_id=project_id)

        db_file = self.session.exec(
            select(File, FileProjectLink)
            .options(selectinload(File.variables))
            .join(FileProjectLink)
            .where(
                File.id == file_id,
                FileProjectLink.project_id == project_id,
            )
        ).first()

        if not db_file:
            raise FileNotFoundError(file_id=file_id)

        file_obj, file_project_link_obj = db_file
        file_read = FileRead.model_validate(file_obj)
        file_read.processed = file_project_link_obj.processed
        file_read.downsampling = file_project_link_obj.downsampling
        file_read.processed_path = file_project_link_obj.processed_path
        file_read.order = file_project_link_obj.order

        variable_service = VariableService(self.session)
        for var in file_obj.variables:
            cfg = self.session.exec(
                select(ProjectFileVariableConfig).where(
                    ProjectFileVariableConfig.project_id == project_id,
                    ProjectFileVariableConfig.file_id == file_id,
                    ProjectFileVariableConfig.variable_id == var.id,
                )
            ).first()
            for i, v in enumerate(file_read.variables):
                if v.var_name == var.var_name:
                    file_read.variables[i] = variable_service.build_variable_read(
                        var, cfg
                    )

        if touch_project:
            db_project.last_opened = datetime.utcnow()
            self.session.add(db_project)
            self.session.commit()

        return file_read

    def update_file(
        self, project_id: int, file_id: int, file_update: FileUpdate
    ) -> FileRead:
        """Update file and its variable configurations for a specific project."""

        db_file = self.session.get(File, file_id)
        if not db_file:
            raise FileNotFoundError(file_id=file_id)
        file_config = self.session.exec(
            select(FileProjectLink).where(
                FileProjectLink.project_id == project_id,
                FileProjectLink.file_id == file_id,
            )
        ).first()
        if not file_config:
            # The file exists but is not part of this project.
            raise FileNotFoundError(file_id=file_id)
        file_config.processed = False
        # The processed file may already be gone (deleted by hand, volume reset): that must
        # not make every later update of this file fail.
        if file_config.processed_path and os.path.exists(file_config.processed_path):
            os.remove(file_config.processed_path)
        file_config.processed_path = None
        file_config.order = file_update.order

        db_project = self.session.get(Project, project_id)
        if not db_project:
            raise ProjectNotFoundError(project_id=project_id)
        db_project.last_opened = datetime.utcnow()

        file_config.downsampling = file_update.downsampling

        if file_update.variables:
            variable_service = VariableService(self.session)
            variable_service.update_file_variable_configs(
                project_id, file_id, file_update
            )

        self.delete_renders(project_id, file_id)
        self.session.add(file_config)
        self.session.commit()
        self.session.refresh(file_config)
        file_read = FileRead.model_validate(db_file)
        file_read.processed = file_config.processed
        file_read.downsampling = file_config.downsampling
        file_read.processed_path = file_config.processed_path
        file_read.order = file_config.order

        variable_service = VariableService(self.session)
        for var in db_file.variables:
            cfg = self.session.exec(
                select(ProjectFileVariableConfig).where(
                    ProjectFileVariableConfig.project_id == project_id,
                    ProjectFileVariableConfig.file_id == file_id,
                    ProjectFileVariableConfig.variable_id == var.id,
                )
            ).first()
            for i, v in enumerate(file_read.variables):
                if v.var_name == var.var_name:
                    file_read.variables[i] = variable_service.build_variable_read(
                        var, cfg
                    )

        return FileRead.model_validate(file_read)

    def get_cached_file(self, project_id: int, file_id: int) -> Optional[FileRead]:
        """Return the file with its processed state, or None if not in the project."""
        db_file = self.session.exec(
            select(File, FileProjectLink)
            .join(FileProjectLink)
            .where(File.id == file_id, FileProjectLink.project_id == project_id)
        ).first()
        if not db_file:
            return None

        file_read = FileRead.model_validate(db_file[0])
        file_read.processed = db_file[1].processed
        file_read.downsampling = db_file[1].downsampling
        file_read.processed_path = db_file[1].processed_path
        return file_read

    def remove_files_from_project(
        self, project_id: int, file_paths_to_remove: List[str]
    ) -> List[str]:
        """Detach files from a project; returns processed files to delete after commit."""
        files_to_remove = self.session.exec(
            select(File).where(File.path.in_(file_paths_to_remove))
        ).all()
        return [
            path
            for db_file in files_to_remove
            if (path := self.detach_file(project_id, db_file)) is not None
        ]

    def detach_file(self, project_id: int, db_file: File) -> Optional[str]:
        """Remove a file from a project and everything that depends on the pair.

        Variable configs (and their render settings) of the pair go, the link
        goes, and the file with its variables and histograms goes too once no
        project uses it. Nothing may be left behind: SQLite reuses the highest
        id, so an orphan config would attach itself to the next file added.

        Returns the processed file to delete, which the caller removes only
        after committing (remove_processed_files).
        """
        configs = self.session.exec(
            select(ProjectFileVariableConfig).where(
                ProjectFileVariableConfig.project_id == project_id,
                ProjectFileVariableConfig.file_id == db_file.id,
            )
        ).all()
        for cfg in configs:
            for render in self.session.exec(
                select(RenderSettings).where(RenderSettings.config_id == cfg.id)
            ).all():
                self.session.delete(render)
            self.session.delete(cfg)

        processed_path = None
        link = self.session.exec(
            select(FileProjectLink).where(
                FileProjectLink.project_id == project_id,
                FileProjectLink.file_id == db_file.id,
            )
        ).first()
        if link:
            processed_path = link.processed_path
            self.session.delete(link)
        self.session.flush()

        still_used = self.session.exec(
            select(FileProjectLink).where(FileProjectLink.file_id == db_file.id)
        ).first()
        if not still_used:
            variable_ids = [v.id for v in db_file.variables]
            histograms = self.session.exec(
                select(VariableHistogram).where(
                    VariableHistogram.variable_id.in_(variable_ids)
                )
            ).all()
            for histogram in histograms:
                for bin_row in self.session.exec(
                    select(HistogramBin).where(
                        HistogramBin.histogram_id == histogram.id
                    )
                ).all():
                    self.session.delete(bin_row)
                self.session.delete(histogram)
            self.session.delete(db_file)  # variables cascade

        return processed_path

    @staticmethod
    def remove_processed_files(paths: List[str]) -> None:
        """Delete processed files once the commit that dropped them succeeded.

        Deleting before the commit would leave the database pointing at a
        missing file if the commit failed.
        """
        for path in paths:
            # Already gone (deleted by hand, volume reset) is fine. Not caught as
            # FileNotFoundError: in this module that name is the API error class.
            if not os.path.exists(path):
                continue
            try:
                os.remove(path)
            except OSError:
                logger.warning("Could not delete processed file %s", path, exc_info=True)

    def add_files_to_project(
        self,
        project_id: int,
        new_file_paths: List[str],
        file_variables_map: Dict[str, FileCreate],
    ) -> None:
        """Add new files to project with their variables."""
        for file_path in new_file_paths:
            existing_file = self.session.exec(
                select(File).where(File.path == file_path)
            ).first()

            if existing_file:
                db_file = existing_file
            else:
                file_type = getFileType(file_path)
                db_file = File(
                    type=file_type,
                    name=file_variables_map[file_path].name,
                    path=file_path,
                    size=file_variables_map[file_path].size,
                    total_points=file_variables_map[file_path].total_points,
                )
                self.session.add(db_file)
                self.session.flush()

                for var_data in file_variables_map[file_path].variables:
                    db_variable = Variable(
                        file_id=db_file.id,
                        var_name=var_data.var_name,
                        unit=var_data.unit,
                        thr_min=var_data.thr_min,
                        thr_max=var_data.thr_max,
                    )
                    self.session.add(db_variable)

            existing_link = self.session.exec(
                select(FileProjectLink).where(
                    FileProjectLink.project_id == project_id,
                    FileProjectLink.file_id == db_file.id,
                )
            ).first()

            if not existing_link:
                link = FileProjectLink(project_id=project_id, file_id=db_file.id)
                self.session.add(link)

    def add_histos_to_file(
        self, file_histos_map: Dict[str, Dict[str, List[dict]]]
    ) -> None:
        """
        Persist histograms for variables per file.

        file_histos_map structure example:
        {
            "/abs/path/file1": {
                "var_name1": [ {bin_index, bin_min, bin_max, count}, ... ],
                "var_name2": [ ... ],
            },
            ...
        }
        """
        for file_path, var_histos in file_histos_map.items():
            db_file = self.session.exec(
                select(File).where(File.path == file_path)
            ).first()
            if not db_file:
                continue  # Skip unknown files

            for var_name, bins in var_histos.items():
                db_var = self.session.exec(
                    select(Variable).where(
                        Variable.file_id == db_file.id,
                        Variable.var_name == var_name,
                    )
                ).first()
                if not db_var:
                    continue  # Skip unknown variables

                # Remove existing histograms for this variable (if any)
                existing_hists = self.session.exec(
                    select(VariableHistogram).where(
                        VariableHistogram.variable_id == db_var.id
                    )
                ).all()
                for eh in existing_hists:
                    existing_bins = self.session.exec(
                        select(HistogramBin).where(HistogramBin.histogram_id == eh.id)
                    ).all()
                    for eb in existing_bins:
                        self.session.delete(eb)
                    self.session.delete(eh)
                if existing_hists:
                    self.session.flush()

                # Create new histogram and bins
                vh = VariableHistogram(variable_id=db_var.id)
                self.session.add(vh)
                self.session.flush()  # get vh.id

                def _get(x, k):
                    return x.get(k) if isinstance(x, dict) else getattr(x, k)

                for b in bins or []:
                    hb = HistogramBin(
                        histogram_id=vh.id,
                        bin_index=int(_get(b, "bin_index")),
                        bin_min=float(_get(b, "bin_min")),
                        bin_max=float(_get(b, "bin_max")),
                        count=int(_get(b, "count")),
                    )
                    self.session.add(hb)

        self.session.commit()

    def get_histos(self, *, project_id: int, file_id: int) -> dict[str, list[dict]]:
        """
        Return histograms for all variables of a file in a project as:
        {
            "<var_name>": [ {bin_index, bin_min, bin_max, count}, ... ],
            ...
        }
        """
        # Validate project, file, and membership
        project = self.session.get(Project, project_id)
        if not project:
            raise ProjectNotFoundError(project_id)
        file = self.session.get(File, file_id)
        if not file:
            raise FileNotFoundError(file_id)
        link = self.session.exec(
            select(FileProjectLink).where(
                FileProjectLink.project_id == project_id,
                FileProjectLink.file_id == file_id,
            )
        ).first()
        if not link:
            # File not part of the project
            raise FileNotFoundError(file_id)

        out: dict[str, list[dict]] = {}
        variables = self.session.exec(
            select(Variable).where(Variable.file_id == file_id)
        ).all()
        if not variables:
            return out

        for var in variables:
            # Use the most recent histogram if multiple exist
            vh = self.session.exec(
                select(VariableHistogram)
                .where(VariableHistogram.variable_id == var.id)
                .order_by(VariableHistogram.id.desc())
            ).first()
            if not vh:
                continue

            bins = self.session.exec(
                select(HistogramBin)
                .where(HistogramBin.histogram_id == vh.id)
                .order_by(HistogramBin.bin_index)
            ).all()

            out[var.var_name] = [
                {
                    "bin_index": int(b.bin_index),
                    "bin_min": float(b.bin_min),
                    "bin_max": float(b.bin_max),
                    "count": int(b.count),
                }
                for b in bins
            ]

        return out

    def create_render(self, project_id: int, file_id: int) -> None:
        """Create default render settings for a specific file"""
        rows = self.session.exec(
            select(ProjectFileVariableConfig, Variable)
            .join(Variable, ProjectFileVariableConfig.variable_id == Variable.id)
            .where(
                ProjectFileVariableConfig.project_id == project_id,
                ProjectFileVariableConfig.file_id == file_id,
                ProjectFileVariableConfig.selected == 1,
            )
        ).all()
        existing_renders = self.session.exec(
            select(RenderSettings).where(
                RenderSettings.config_id.in_([cfg.id for cfg, _ in rows])
            )
        ).all()
        if existing_renders:
            return
        for cfg, var in rows:
            # The selected range is null until the client sets one: use the full range.
            render = RenderSettings(
                config_id=cfg.id,
                vis_thr_min=cfg.thr_min_sel
                if cfg.thr_min_sel is not None
                else var.thr_min,
                vis_thr_max=cfg.thr_max_sel
                if cfg.thr_max_sel is not None
                else var.thr_max,
            )
            self.session.add(render)

        self.session.commit()

    def get_render(self, project_id: int, file_id: int) -> RenderRead:
        """Get render settings for a specific file"""
        cfgs = self.session.exec(
            select(ProjectFileVariableConfig, Variable.var_name)
            .join(Variable, ProjectFileVariableConfig.variable_id == Variable.id)
            .where(
                ProjectFileVariableConfig.project_id == project_id,
                ProjectFileVariableConfig.file_id == file_id,
                ProjectFileVariableConfig.selected == 1,
            )
        ).all()
        renders = self.session.exec(
            select(RenderSettings).where(
                RenderSettings.config_id.in_([cfg[0].id for cfg in cfgs])
            )
        ).all()
        noise = self.session.exec(
            select(FileProjectLink.noise).where(
                FileProjectLink.project_id == project_id,
                FileProjectLink.file_id == file_id,
            )
        ).first()
        render_reads = []
        for render in renders:
            cfg_tuple = next((c for c in cfgs if c[0].id == render.config_id), None)
            if cfg_tuple:
                render_base = RenderBase(var_name=cfg_tuple[1], **render.model_dump())
                render_reads.append(render_base)
        return RenderRead(variables=render_reads, noise=noise)

    def update_render(
        self, project_id: int, file_id: int, render_data: RenderUpdate
    ) -> RenderRead:
        """Update render settings for a specific file"""
        cfgs = self.session.exec(
            select(ProjectFileVariableConfig, Variable.var_name)
            .join(Variable, ProjectFileVariableConfig.variable_id == Variable.id)
            .where(
                ProjectFileVariableConfig.project_id == project_id,
                ProjectFileVariableConfig.file_id == file_id,
                ProjectFileVariableConfig.selected == 1,
            )
        ).all()
        renders = self.session.exec(
            select(RenderSettings).where(
                RenderSettings.config_id.in_([cfg[0].id for cfg in cfgs])
            )
        ).all()
        noise = self.session.exec(
            select(FileProjectLink).where(
                FileProjectLink.project_id == project_id,
                FileProjectLink.file_id == file_id,
            )
        ).first()
        if not noise:
            raise FileNotFoundError(file_id=file_id)
        render_reads = []
        for variable in render_data.variables:
            cfg_tuple = next(
                (c for c in cfgs if c[1] == variable.var_name),
                None,
            )
            if not cfg_tuple:
                continue
            cfg = cfg_tuple[0]
            render = next((r for r in renders if r.config_id == cfg.id), None)
            if render is None:
                # Created when processing starts; nothing is committed on raise.
                raise RenderNotFoundError(file_id=file_id, var_name=variable.var_name)
            for key, value in variable.model_dump(exclude={"var_name"}).items():
                setattr(render, key, value)
            self.session.add(render)
            render_read = RenderBase(var_name=variable.var_name, **render.model_dump())
            render_reads.append(render_read)

        noise.noise = render_data.noise
        self.session.add(noise)
        self.session.commit()
        return RenderRead(variables=render_reads, noise=render_data.noise)

    def delete_renders(self, project_id: int, file_id: int) -> None:
        """Delete render settings for a specific file"""
        cfgs = self.session.exec(
            select(ProjectFileVariableConfig).where(
                ProjectFileVariableConfig.project_id == project_id,
                ProjectFileVariableConfig.file_id == file_id,
                ProjectFileVariableConfig.selected == 1,
            )
        ).all()
        renders = self.session.exec(
            select(RenderSettings).where(
                RenderSettings.config_id.in_([cfg.id for cfg in cfgs])
            )
        ).all()
        noise_link = self.session.exec(
            select(FileProjectLink).where(
                FileProjectLink.project_id == project_id,
                FileProjectLink.file_id == file_id,
            )
        ).first()
        noise_link.noise = 0
        self.session.add(noise_link)
        for render in renders:
            self.session.delete(render)
        self.session.commit()
