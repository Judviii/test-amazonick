from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse

from app.application.errors import NotFound
from app.bootstrap import Container, build_container
from app.domain.errors import (
    ConfirmationRequired,
    DomainError,
    InvalidTransition,
    PayloadConflict,
    VersionConflict,
)
from app.entrypoints.api import intake, operator

ERROR_STATUS: dict[type[Exception], int] = {
    NotFound: status.HTTP_404_NOT_FOUND,
    PayloadConflict: status.HTTP_409_CONFLICT,
    VersionConflict: status.HTTP_409_CONFLICT,
    InvalidTransition: status.HTTP_409_CONFLICT,
    ConfirmationRequired: status.HTTP_422_UNPROCESSABLE_CONTENT,
}


async def error_handler(_: Request, error: Exception) -> JSONResponse:
    code = ERROR_STATUS.get(type(error), status.HTTP_400_BAD_REQUEST)
    return JSONResponse({"error": type(error).__name__, "detail": str(error)}, status_code=code)


@asynccontextmanager
async def own_container(app: FastAPI) -> AsyncIterator[None]:
    app.state.container = build_container()
    yield
    await app.state.container.close()


def create_app(container: Container | None = None) -> FastAPI:
    """Build the API. Pass a container to reuse its resources (tests do this)."""
    app = FastAPI(title="Handoff sync", lifespan=own_container if container is None else None)
    if container is not None:
        app.state.container = container
    app.add_exception_handler(DomainError, error_handler)
    app.add_exception_handler(NotFound, error_handler)
    app.include_router(intake.router)
    app.include_router(operator.router)
    return app
