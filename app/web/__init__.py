"""The web interface: server-rendered pages over the same core as the API.

``install(app)`` adds the pages, the static files and the handlers that turn
the page guards' refusals into pages — sign-in, "not found", "not allowed".
"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import quote

from fastapi import Request
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles

from .merit import router as merit_router
from .pages import LoginRequired, PageForbidden, PageNotFound, page, router
from .review import router as review_router

STATIC = Path(__file__).parent / "static"


def install(app) -> None:
    app.include_router(router)
    app.include_router(review_router)
    app.include_router(merit_router)
    app.mount("/static", StaticFiles(directory=str(STATIC)), name="static")

    @app.middleware("http")
    async def _server_timing(request: Request, call_next):
        # How long the server took, visible in the browser's network panel.
        # Slowness is fixed by measuring where it is, not by guessing.
        import time

        started = time.perf_counter()
        response = await call_next(request)
        took = (time.perf_counter() - started) * 1000
        response.headers["Server-Timing"] = f"app;dur={took:.0f}"
        return response

    @app.exception_handler(LoginRequired)
    async def _login(request: Request, exc: LoginRequired):
        return RedirectResponse(f"/login?next={quote(exc.next_path)}", status_code=303)

    @app.exception_handler(PageNotFound)
    async def _not_found(request: Request, exc: PageNotFound):
        # The same answer for "does not exist" and "not yours" (ADR-0006).
        return page(
            request,
            "error.html",
            status_code=404,
            title="Not found",
            message="There is no such page, or it is not shared with you.",
        )

    @app.exception_handler(PageForbidden)
    async def _forbidden(request: Request, exc: PageForbidden):
        return page(
            request, "error.html", status_code=403, title="Not allowed", message=exc.message
        )
