from typing import Annotated

from fastapi import APIRouter, Depends, Path
from sqlalchemy.orm import Session

from app.db.session import get_session
from app.modules.auth.dependencies import require_roles
from app.modules.resources.router import PROBLEM_RESPONSES
from app.modules.settings.schemas import AppSettingOut, AppSettingUpdateRequest
from app.modules.settings.service import SettingsAdminService
from app.modules.users.models import Role, User

router = APIRouter(prefix="/settings", tags=["Administrare"])


def get_settings_service(
    session: Annotated[Session, Depends(get_session)],
    user: Annotated[User, Depends(require_roles(Role.SYSTEM_ADMIN))],
) -> SettingsAdminService:
    """Serviciul setărilor, doar pentru `SYSTEM_ADMIN` (altfel 401 sau 403)."""
    return SettingsAdminService(session, user)


Service = Annotated[SettingsAdminService, Depends(get_settings_service)]


@router.get("", responses=PROBLEM_RESPONSES)
def list_settings(service: Service) -> list[AppSettingOut]:
    """Setările globale ale aplicației.

    Roluri: `SYSTEM_ADMIN`.
    """
    return service.list_settings()


@router.put("/{setting_key}", responses=PROBLEM_RESPONSES)
def update_setting(
    service: Service,
    setting_key: Annotated[str, Path(max_length=100, description="Cheia setării globale.")],
    body: AppSettingUpdateRequest,
) -> AppSettingOut:
    """Modifică o setare globală.

    Listele (`reminders.hoursBefore`, `notifications.emailRetryMinutes`) primesc numere întregi
    pozitive, celelalte un singur număr întreg pozitiv; altfel 400.

    Roluri: `SYSTEM_ADMIN`.
    """
    return service.update_setting(setting_key, body.value)
