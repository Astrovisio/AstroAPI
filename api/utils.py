import logging
import os
from typing import Dict, List, Tuple

import polars as pl

from api.models import FileCreate, FileRead, HistoBase, VariableBase
from src import gets, processors, utils

logger = logging.getLogger(__name__)


class DataProcessor:

    @staticmethod
    def read_data(
        file_paths: List[str],
    ) -> Tuple[Dict[str, FileCreate], Dict[str, Dict[str, List[HistoBase]]]]:
        """
        Reads data from given file paths and extracts variables with their thresholds.
        Returns a mapping of file paths to FileCreate objects containing variable info.
        """
        mapping_files = {}
        mapping_histos = {}
        for file_path in file_paths:
            file_type = utils.getFileType(file_path)
            file_name = os.path.basename(file_path).rsplit(".", 1)[0]
            file_size = os.path.getsize(file_path)
            file = FileCreate(
                type=file_type, name=file_name, path=file_path, size=file_size
            )
            file_stats = gets.get_file_stats(file_path)
            variables = file_stats["thresholds"]
            file.total_points = file_stats["total_points"]
            file.skipped_variables = file_stats["skipped"]
            histos = file_stats["histograms"]
            for key, value in variables.items():
                value.thr_min_sel = value.thr_min
                value.thr_max_sel = value.thr_max
                variable = VariableBase(**value.model_dump())
                file.variables.append(variable)
            mapping_files[file.path] = file
            mapping_histos[file.path] = histos
        return mapping_files, mapping_histos

    @staticmethod
    def process_data(file_config: FileRead, progress_callback=None) -> pl.DataFrame:

        def scaled_callback(progress):
            if progress_callback:
                progress_callback(progress * 0.8)

        df = processors.convertToDataframe(
            file=file_config, progress_callback=scaled_callback
        )
        if progress_callback:
            progress_callback(0.95)
        return df


data_processor = DataProcessor()
