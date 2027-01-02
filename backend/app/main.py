from contextlib import asynccontextmanager
import os
from pathlib import Path
from typing import Optional
from urllib.parse import unquote

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

from . import config as app_config
from .auth import TrialAuthMiddleware
from .database import get_db, init_db
from .services.deletion_coordinator import reconcile_staged_deletions
from .routers import (
    cohorts_router,
    datasets_router,
    event_timelines_router,
    dataset_variables_router,
    define_xml_router,
    table1_results_router,
    survival_results_router,
    reports_router,
    ars_router,
    safety_ae_router,
    projects_router,
    references_router,
    project_references_router,
    scripts_router,
    chat_router,
    settings_router,
    harness_router,
    governance_audit_router,
    data_quality_router,
)


def resolve_static_dir(explicit_static_dir: Optional[Path] = None) -> Path:
    """Resolve active frontend static build directory dynamically."""
    if explicit_static_dir is not None:
        return Path(explicit_static_dir)
    env_static = os.getenv("ICDE_STATIC_DIR")
    if env_static:
        return Path(env_static)
    return Path(app_config.STATIC_DIR)


def _has_unsafe_path_segments(raw_path: str, decoded_path: str) -> bool:
    """Reject traversal, backslash, or null-byte segments before touching disk."""
    for candidate in (raw_path, unquote(raw_path), decoded_path, unquote(decoded_path)):
        if "\x00" in candidate or "\\" in candidate:
            return True
        segments = [seg for seg in candidate.split("/") if seg]
        if any(seg == ".." for seg in segments):
            return True
    return False


def create_app(static_dir: Optional[Path] = None) -> FastAPI:
    """Create and configure the ICDE FastAPI application."""

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        init_db()
        db_dep = application.dependency_overrides.get(get_db, get_db)
        db_gen = db_dep()
        try:
            db = next(db_gen)
            reconcile_staged_deletions(db, upload_dir=app_config.UPLOAD_DIR)
        finally:
            try:
                next(db_gen)
            except StopIteration:
                pass
        yield

    application = FastAPI(
        title="ICDE API",
        description="Intelligent Clinical Data Environment API",
        version="0.1.0",
        lifespan=lifespan,
    )

    # CORS middleware (inner) + Pure ASGI TrialAuthMiddleware (outermost HTTP gate)
    application.add_middleware(
        CORSMiddleware,
        allow_origins=app_config.CORS_ORIGINS,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-ARS-Cohort-Draft", "X-ARS-Cohort-Snapshot"],
    )
    application.add_middleware(TrialAuthMiddleware)

    # Include API routers
    application.include_router(datasets_router)
    application.include_router(dataset_variables_router)
    application.include_router(define_xml_router)
    application.include_router(table1_results_router)
    application.include_router(survival_results_router)
    application.include_router(reports_router)
    application.include_router(ars_router)
    application.include_router(safety_ae_router)
    application.include_router(cohorts_router)
    application.include_router(event_timelines_router)
    application.include_router(projects_router)
    application.include_router(references_router)
    application.include_router(project_references_router)
    application.include_router(scripts_router)
    application.include_router(chat_router)
    application.include_router(settings_router)
    application.include_router(harness_router)
    application.include_router(governance_audit_router)
    application.include_router(data_quality_router)

    @application.api_route("/healthz", methods=["GET", "HEAD"])
    async def healthz_check():
        """Minimal zero-disclosure liveness probe for container healthchecks."""
        return {"status": "ok"}

    @application.get("/health")
    async def health_check():
        """Authenticated service health endpoint."""
        return {"status": "healthy", "service": "icde-api"}

    @application.api_route(
        "/{full_path:path}",
        methods=["GET", "HEAD"],
        include_in_schema=False,
    )
    async def serve_spa_or_404(request: Request, full_path: str):
        """
        Serve compiled frontend assets and SPA fallback when `STATIC_DIR/index.html` exists.
        Enforces strict `.resolve().is_relative_to(static_root)` path-traversal protection.
        """
        raw_path_bytes = request.scope.get("raw_path") or b""
        raw_path_str = raw_path_bytes.decode("latin-1", errors="replace")

        if _has_unsafe_path_segments(raw_path_str, full_path):
            return JSONResponse(status_code=404, content={"detail": "Not Found"})

        normalized = full_path.lstrip("/")
        if normalized == "api" or normalized.startswith("api/"):
            return JSONResponse(status_code=404, content={"detail": "Not Found"})

        current_static_dir = resolve_static_dir(static_dir)
        index_file = current_static_dir / "index.html"
        if not index_file.is_file():
            return JSONResponse(status_code=404, content={"detail": "Not Found"})

        static_root = current_static_dir.resolve()
        resolved_index = index_file.resolve()
        if not resolved_index.is_relative_to(static_root):
            return JSONResponse(status_code=404, content={"detail": "Not Found"})

        if not normalized:
            return FileResponse(resolved_index)

        candidate = (static_root / normalized).resolve()
        if not candidate.is_relative_to(static_root):
            return JSONResponse(status_code=404, content={"detail": "Not Found"})

        if candidate.is_file():
            return FileResponse(candidate)

        # Missing static assets (under /assets/* or paths with file extensions) must 404, not return HTML
        if normalized == "assets" or normalized.startswith("assets/") or Path(normalized).suffix:
            return JSONResponse(status_code=404, content={"detail": "Not Found"})

        return FileResponse(resolved_index)

    return application


app = create_app()
