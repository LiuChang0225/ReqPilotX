"""Desktop launch target for the local V3 workbench."""

from fastapi import FastAPI
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from reqpilotx_server.api.routers.program import build
from reqpilotx_server.infrastructure.http_security import LocalRequestBoundaryMiddleware
from reqpilotx_server.resource_paths import configured_frontend_dir
from reqpilotx_server.runtime_paths import resolve_storage_dir


def create_app():
    app = FastAPI(title="ReqPilotX V3", docs_url=None, redoc_url=None)
    app.add_middleware(LocalRequestBoundaryMiddleware)
    app.include_router(build(resolve_storage_dir(None) / "program-v3"))
    frontend = configured_frontend_dir()
    app.mount("/assets", StaticFiles(directory=frontend / "assets"), name="assets")

    @app.get("/")
    def home():
        return RedirectResponse("/v3")

    @app.get("/v3")
    def workbench():
        return FileResponse(
            frontend / "index.html", headers={"Cache-Control": "no-store"}
        )

    return app
