"""The web interface: server-rendered pages over the same core as the API.

``install(app)`` adds the pages, the static files and the handlers that turn
the page guards' refusals into pages — sign-in, "not found", "not allowed".
"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import quote, urlparse

from fastapi import Request
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles

from .bulk import router as bulk_router
from .merit import router as merit_router
from .pages import LoginRequired, PageForbidden, PageNotFound, page, public_base_url, router
from .reports import router as reports_router
from .review import router as review_router
from .scratch import router as scratch_router
from .settings import router as settings_router

STATIC = Path(__file__).parent / "static"


def install(app) -> None:
    # First: its /projects/new would otherwise be read as a project id.
    app.include_router(settings_router)
    app.include_router(router)
    app.include_router(review_router)
    app.include_router(merit_router)
    app.include_router(reports_router)
    app.include_router(scratch_router)
    app.include_router(bulk_router)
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

    @app.middleware("http")
    async def _one_address(request: Request, call_next):
        # The pages live at one address, PUBLIC_BASE_URL. Opened at another
        # (127.0.0.1 for localhost, the host's own name for a custom domain)
        # the session cookies would not be there and every form would be
        # refused as coming from another site. So go to the right address
        # first. Pages only: the API and the health check are not browsed.
        base = public_base_url()
        path = request.url.path
        if (
            request.method in ("GET", "HEAD")
            and request.url.netloc != urlparse(base).netloc
            and not path.startswith(("/api/", "/health", "/static/"))
        ):
            query = f"?{request.url.query}" if request.url.query else ""
            return RedirectResponse(f"{base}{path}{query}", status_code=307)
        return await call_next(request)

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
