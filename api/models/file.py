from typing import List, Optional

from pydantic import field_validator
from sqlmodel import SQLModel

from .variable import VariableBase, VariableRead, VariableUpdate


class FileBase(SQLModel):
    type: str
    name: str
    path: str
    size: Optional[int] = None
    total_points: Optional[int] = None


class FileCreate(FileBase):
    variables: List[VariableBase] = []
    skipped_variables: List[str] = []


class FileRead(FileBase):
    id: int
    processed: Optional[bool] = False
    downsampling: Optional[float] = 1.0
    processed_path: Optional[str] = None
    order: Optional[int] = -1
    variables: List[VariableRead] = []
    # Variables left out at ingestion because they have no finite value. Not
    # stored: only the answer that added the file (create, replace files) fills it.
    skipped_variables: List[str] = []


class FileUpdate(FileBase):
    processed: Optional[bool] = False
    downsampling: Optional[float] = 1.0
    processed_path: Optional[str] = None
    variables: List[VariableUpdate] = []
    order: Optional[int] = -1

    @field_validator("downsampling")
    @classmethod
    def validate_downsampling(cls, v: float) -> float:
        if not (0 < v <= 1):
            raise ValueError(
                "downsampling must be between 0 (exclusive) and 1 (inclusive)"
            )
        return v
