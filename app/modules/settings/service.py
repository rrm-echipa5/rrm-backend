from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import FieldError, NotFoundError, ValidationFailedError
from app.modules.resources.schemas import UserRef
from app.modules.settings.models import AppSetting
from app.modules.settings.schemas import AppSettingOut
from app.modules.settings.store import (
    SETTING_DEFAULTS,
    expects_list,
    is_positive_int,
    is_positive_int_list,
)
from app.modules.users.models import User


class SettingsAdminService:
    """Ecranul de setări al administratorului de sistem (`GET /settings`, `PUT /settings/{key}`).

    Rolul (`SYSTEM_ADMIN`) este verificat de router.

    Args:
        session: Sesiunea bazei de date a cererii.
        current_user: Administratorul care face modificarea.
    """

    def __init__(self, session: Session, current_user: User) -> None:
        self._session = session
        self._current_user = current_user

    def list_settings(self) -> list[AppSettingOut]:
        """Setările cunoscute, în ordinea cheilor."""
        rows = self._session.scalars(
            select(AppSetting).where(AppSetting.key.in_(SETTING_DEFAULTS)).order_by(AppSetting.key)
        ).all()
        return [self._to_out(row) for row in rows]

    def update_setting(self, key: str, value: Any) -> AppSettingOut:
        """Salvează valoarea nouă, cu data modificării și administratorul care a făcut-o."""
        if key not in SETTING_DEFAULTS:
            raise NotFoundError(f"Setarea {key} nu există.")
        if expects_list(key):
            if not is_positive_int_list(value):
                raise _invalid("Valoarea trebuie să fie o listă de numere întregi pozitive.")
        elif not is_positive_int(value):
            raise _invalid("Valoarea trebuie să fie un număr întreg pozitiv.")
        row = self._session.get(AppSetting, key, with_for_update=True)
        if row is None:
            row = AppSetting(key=key)
            self._session.add(row)
        row.value = value
        row.updated_at = datetime.now(UTC)
        row.updated_by = self._current_user.id
        self._session.commit()
        return self._to_out(row)

    def _to_out(self, row: AppSetting) -> AppSettingOut:
        author = self._session.get(User, row.updated_by) if row.updated_by is not None else None
        return AppSettingOut(
            key=row.key,
            value=row.value,
            updated_at=row.updated_at,
            updated_by=UserRef(id=author.id, name=author.name) if author else None,
        )


def _invalid(message: str) -> ValidationFailedError:
    return ValidationFailedError([FieldError(field="value", message=message)])
