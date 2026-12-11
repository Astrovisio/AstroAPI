import logging
import os
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from api.db import create_db_and_tables
from api.exceptions import APIException
from api.routes.jobs import router as jobs_router
from api.routes.projects import router as projects_router
from api.services.job import ProcessJobService

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    create_db_and_tables()
    stale = ProcessJobService.reconcile_interrupted_jobs()
    if stale:
        logger.warning("Failed %d job(s) interrupted by restart: %s", len(stale), stale)
    outdated = ProcessJobService.invalidate_incompatible_results()
    if outdated:
        logger.warning(
            "Marked %d file(s) unprocessed: payload predates the datapack format: %s",
            len(outdated),
            outdated,
        )
    yield


app = FastAPI(lifespan=lifespan)


@app.exception_handler(APIException)
async def api_exception_handler(request: Request, exc: APIException):
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "error_code": exc.error_code,
            "detail": exc.detail,
            "context": exc.context,
        },
    )


@app.get("/api/health")
def health():
    return {"status": "OK"}


app.include_router(projects_router, prefix="/api")
app.include_router(jobs_router, prefix="/api")

if __name__ == "__main__":
    # reload must stay off: the reloader restarts the worker on any *.py change,
    # silently killing in-flight processing threads.
    uvicorn.run(
        app,
        host=os.getenv("API_HOST", "0.0.0.0"),
        port=int(os.getenv("API_PORT", "8000")),
        log_level=os.getenv("API_LOG_LEVEL", "info"),
    )
