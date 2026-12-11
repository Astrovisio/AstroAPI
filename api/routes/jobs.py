import os

from fastapi import APIRouter, Response
from fastapi.responses import FileResponse

from api.deps import ProcessJobServiceDep

router = APIRouter(prefix="/jobs", tags=["jobs"])


@router.get("/{job_id}/progress")
def process_progress(*, job_id: int, service: ProcessJobServiceDep):
    """Get processing progress"""
    return service.get_job_progress(job_id)


@router.get("/{job_id}/result", response_class=FileResponse)
def process_result(*, job_id: int, service: ProcessJobServiceDep):
    """Get processing result"""
    result_path = service.get_job_result_path(job_id)

    if not result_path or not os.path.isfile(result_path):
        return Response(
            content="Job not found or not completed",
            status_code=404,
            media_type="text/plain",
        )

    # FileResponse streams in chunks and takes Content-Length from stat, so a
    # multi-gigabyte result costs O(chunk) of memory instead of being read whole,
    # and the client gets the first byte immediately.
    return FileResponse(result_path, media_type="application/octet-stream")
