from typing import Any, Dict, List, Optional

from fastapi import HTTPException


class APIException(HTTPException):
    """Base API exception with enhanced error details"""

    def __init__(
        self,
        status_code: int,
        detail: str,
        error_code: Optional[str] = None,
        context: Optional[Dict[str, Any]] = None,
    ):
        super().__init__(status_code=status_code, detail=detail)
        self.error_code = error_code
        self.context = context or {}


class DataProcessingError(APIException):
    def __init__(self, detail: str, context: Optional[Dict[str, Any]] = None):
        super().__init__(
            status_code=422,
            detail=f"Data processing failed: {detail}",
            error_code="DATA_PROCESSING_ERROR",
            context=context or {},
        )


class InvalidFileExtensionError(APIException):
    def __init__(self, invalid_files: List[str], allowed_extensions: List[str]):
        super().__init__(
            status_code=422,
            detail=f"Invalid file extensions found. Only {', '.join(allowed_extensions)} files are allowed",
            error_code="INVALID_FILE_EXTENSION",
            context={
                "invalid_files": invalid_files,
                "allowed_extensions": allowed_extensions,
            },
        )


class MixedFileTypesError(APIException):
    def __init__(self, file_types: List[str]):
        super().__init__(
            status_code=422,
            detail="Cannot mix different file types in the same project",
            error_code="MIXED_FILE_TYPES",
            context={"file_types_found": file_types},
        )
