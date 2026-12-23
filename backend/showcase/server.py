"""Web server of the showcase display. Read-only: nothing here can control the rig."""
from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles

from .config import REPO_ROOT
from .display import Showcase, ShowcaseState

logger = logging.getLogger(__name__)

DIST = REPO_ROOT / "frontend" / "dist"
_NO_CACHE = {"Cache-Control": "no-cache"}


def create_app(showcase: Showcase) -> FastAPI:
    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        task = asyncio.create_task(showcase.run(), name="showcase")
        task.add_done_callback(_report_crash)
        try:
            yield
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    app = FastAPI(title="Showcase display", lifespan=lifespan)

    @app.get("/api/showcase/state")
    async def state() -> ShowcaseState:
        return showcase.state()

    @app.get("/api/showcase/files/{name}")
    async def file(name: str) -> FileResponse:
        """A clip or a time-lapse, whose names change with their content."""
        path = showcase.file(name)
        if path is None or not path.is_file():
            raise HTTPException(404, "Unknown file")
        media_type = "video/mp4" if path.suffix == ".mp4" else "application/json"
        return FileResponse(
            path, media_type=media_type, headers={"Cache-Control": "private, max-age=3600"}
        )

    @app.get("/api/showcase/logo")
    async def logo() -> FileResponse:
        path = showcase.settings.logo
        if path is None or not path.is_file():
            raise HTTPException(404, "No logo configured")
        return FileResponse(path, headers=_NO_CACHE)

    @app.get("/")
    async def page() -> Response:
        html = DIST / "display.html"
        if not html.is_file():
            return PlainTextResponse(
                "Die Anzeige ist noch nicht gebaut: cd frontend && npm run build", 503
            )
        return FileResponse(html, headers=_NO_CACHE)

    if (DIST / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=DIST / "assets"), name="assets")
    return app


def _report_crash(task: asyncio.Task[None]) -> None:
    if not task.cancelled() and task.exception() is not None:
        logger.critical("The display no longer updates itself", exc_info=task.exception())
