"""Citirea setărilor globale de către celelalte module, cu valorile din `seed.sql` ca rezervă."""

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.settings.models import AppSetting

# Valorile implicite (cele din `db/seed.sql`), folosite când rândul lipsește sau e invalid.
# Listele sunt setările de tip „listă de numere întregi pozitive”; restul sunt numere.
SETTING_DEFAULTS: dict[str, int | tuple[int, ...]] = {
    "reminders.hoursBefore": (24, 1),
    "auth.trustedDeviceDays": 5,
    "auth.accessTokenMinutes": 15,
    "calendar.maxRangeDays": 31,
    "reservations.maxAdvanceDays": 365,
    "notifications.emailRetryMinutes": (5, 15, 60),
}


def is_positive_int(value: Any) -> bool:
    """Număr întreg strict pozitiv (fără `bool`, care în Python e tot `int`)."""
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def is_positive_int_list(value: Any) -> bool:
    """Listă nevidă de numere întregi strict pozitive."""
    return isinstance(value, list) and bool(value) and all(is_positive_int(item) for item in value)


def expects_list(key: str) -> bool:
    """Setarea cu cheia dată este o listă (altfel e un număr)."""
    return isinstance(SETTING_DEFAULTS[key], tuple)


class SettingsStore:
    """Serviciul comun prin care modulele citesc setările globale (`app_settings`).

    O setare lipsă sau cu tip greșit nu oprește aplicația: se folosește valoarea implicită.

    Args:
        session: Sesiunea bazei de date a cererii.
    """

    def __init__(self, session: Session) -> None:
        self._session = session

    def _stored(self, key: str) -> Any:
        return self._session.scalar(select(AppSetting.value).where(AppSetting.key == key))

    def positive_int(self, key: str, default: int | None = None) -> int:
        """Setarea numerică `key`; `default` înlocuiește valoarea din seed, dacă e dat."""
        value = self._stored(key)
        if is_positive_int(value):
            return int(value)
        if default is not None:
            return default
        fallback = SETTING_DEFAULTS[key]
        assert isinstance(fallback, int)  # noqa: S101 - cheile numerice au valori numerice
        return fallback

    def positive_int_list(self, key: str) -> list[int]:
        """Setarea de tip listă `key`."""
        value = self._stored(key)
        if is_positive_int_list(value):
            return [int(item) for item in value]
        return list(SETTING_DEFAULTS[key])  # type: ignore[arg-type]
