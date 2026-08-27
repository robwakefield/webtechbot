"""Hosting for the built frontend application."""

from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

WEB_DIST_DIR = Path(__file__).parent / "web" / "dist"
SCREENSHOT_DIR = Path(__file__).resolve().parent / "data" / "screenshots"


def mount_web_dist(application: FastAPI) -> None:
    """Mount the built Vite application after API routes when it is available."""
    SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
    application.mount(
        "/screenshots",
        StaticFiles(directory=SCREENSHOT_DIR),
        name="screenshots",
    )

    if WEB_DIST_DIR.is_dir():
        @application.get("/", include_in_schema=False)
        async def serve_web_app() -> FileResponse:
            """Serve the Vite entrypoint without replacing AgentOS's root route."""
            return FileResponse(WEB_DIST_DIR / "index.html")

        @application.get("/analyze", include_in_schema=False)
        @application.get("/analyze/", include_in_schema=False)
        async def serve_analysis_app() -> FileResponse:
            """Serve the dedicated analysis entrypoint without a redirect loop."""
            entrypoint = WEB_DIST_DIR / "analyze" / "index.html"
            return FileResponse(entrypoint if entrypoint.is_file() else WEB_DIST_DIR / "index.html")

        web_routes = application.routes[-3:]
        del application.routes[-3:]
        first_agent_os_route = next(
            (index for index, route in enumerate(application.routes) if getattr(route, "path", None) is None),
            len(application.routes),
        )
        application.routes[first_agent_os_route:first_agent_os_route] = web_routes
        application.mount("/", StaticFiles(directory=WEB_DIST_DIR, html=True), name="web")
