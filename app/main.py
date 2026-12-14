from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import register_exception_handlers
from app.core.frontend import mount_frontend
from app.db.session import get_session, is_database_available
from app.modules.approvals.router import router as approvals_router
from app.modules.auth.router import router as auth_router
from app.modules.certifications.router import router as certifications_router
from app.modules.dashboard.router import router as dashboard_router
from app.modules.maintenance.router import router as maintenance_router
from app.modules.maintenance.scheduler import maintenance_lifespan
from app.modules.notifications.router import router as notifications_router
from app.modules.notifications.scheduler import email_retry_lifespan
from app.modules.reports.router import router as reports_router
from app.modules.reservations.router import router as reservations_router
from app.modules.reservations.scheduler import reservation_jobs_lifespan
from app.modules.resources.file_router import router as resource_files_router
from app.modules.resources.router import router as resources_router
from app.modules.settings.router import router as settings_router
from app.modules.teams.project_router import router as projects_router
from app.modules.teams.router import router as teams_router
from app.modules.users.admin_router import router as user_admin_router
from app.modules.users.router import router as users_router


class HealthStatus(BaseModel):
    """Răspunsul endpoint-ului de verificare a stării serverului."""

    status: Literal["ok"]
    database: Literal["ok", "unavailable"]


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Joburile de fundal: reîncercarea e-mailurilor, rezervările rămase în urmă și mentenanța."""
    async with (
        email_retry_lifespan(app),
        reservation_jobs_lifespan(app),
        maintenance_lifespan(app),
    ):
        yield


def create_app() -> FastAPI:
    """Construiește aplicația FastAPI cu toate routerele sub prefixul `/api`."""
    settings = get_settings()
    app = FastAPI(
        title=settings.app_name,
        docs_url=f"{settings.api_prefix}/docs",
        openapi_url=f"{settings.api_prefix}/openapi.json",
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["Location"],
    )
    register_exception_handlers(app)

    api_router = APIRouter(prefix=settings.api_prefix)

    @api_router.get("/health", tags=["Sistem"])
    def get_health(session: Annotated[Session, Depends(get_session)]) -> HealthStatus:
        """Verifică dacă serverul rulează și dacă baza de date este disponibilă."""
        if is_database_available(session):
            return HealthStatus(status="ok", database="ok")
        return HealthStatus(status="ok", database="unavailable")

    api_router.include_router(auth_router)
    api_router.include_router(users_router)
    api_router.include_router(dashboard_router)
    api_router.include_router(notifications_router)
    api_router.include_router(user_admin_router)
    api_router.include_router(resources_router)
    api_router.include_router(resource_files_router)
    api_router.include_router(certifications_router)
    api_router.include_router(maintenance_router)
    api_router.include_router(reservations_router)
    api_router.include_router(approvals_router)
    api_router.include_router(reports_router)
    api_router.include_router(settings_router)
    api_router.include_router(teams_router)
    api_router.include_router(projects_router)
    app.include_router(api_router)
    if settings.frontend_dir is not None:
        mount_frontend(app, settings.frontend_dir, settings.api_prefix)
    return app


app = create_app()
