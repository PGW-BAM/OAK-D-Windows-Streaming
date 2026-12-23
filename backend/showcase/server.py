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

    @app.get("/api/showcase/clips/{clip_id}.mp4")
    async def clip(clip_id: str) -> FileResponse:
        path = showcase.preview_file(clip_id)
        if path is None or not path.is_file():
            raise HTTPException(404, "Unknown clip")
        return FileResponse(
            path, media_type="video/mp4", headers={"Cache-Control": "private, max-age=3600"}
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
