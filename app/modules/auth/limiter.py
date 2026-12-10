"""Limitarea încercărilor de login greșite (KAN-228), cu o fereastră glisantă în memorie.

Eșecurile se numără separat pe e-mail (scris cu litere mici, existent sau nu) și pe adresa IP.
Starea e în memoria procesului: aplicația rulează într-un singur proces uvicorn, iar o
repornire golește contoarele, ceea ce e acceptabil pentru o limită de câteva minute.
"""

import math
import threading
from collections import deque
from datetime import datetime, timedelta
from functools import lru_cache

from app.core.config import get_settings


class LoginLimiter:
    """Numără login-urile greșite și spune cât mai trebuie așteptat când s-a atins limita."""

    def __init__(self, max_per_email: int, max_per_ip: int, window: timedelta) -> None:
        self._limits = {"email": max_per_email, "ip": max_per_ip}
        self._window = window
        self._failures: dict[tuple[str, str], deque[datetime]] = {}
        self._lock = threading.Lock()

    def retry_after(self, email: str, ip: str | None, now: datetime) -> int | None:
        """Secundele de așteptare dacă e-mailul sau IP-ul a atins limita, altfel `None`."""
        waits = []
        with self._lock:
            for key in self._keys(email, ip):
                failures = self._recent(key, now)
                if failures is not None and len(failures) >= self._limits[key[0]]:
                    # Se eliberează când iese din fereastră eșecul care a atins limita.
                    oldest = failures[len(failures) - self._limits[key[0]]]
                    waits.append((oldest + self._window - now).total_seconds())
        return max(1, math.ceil(max(waits))) if waits else None

    def record_failure(self, email: str, ip: str | None, now: datetime) -> None:
        """Înregistrează un login greșit pentru e-mail și pentru IP."""
        with self._lock:
            for key in self._keys(email, ip):
                self._recent(key, now)
                self._failures.setdefault(key, deque()).append(now)

    def reset(self, email: str) -> None:
        """Șterge eșecurile e-mailului după un login reușit (IP-ul rămâne numărat)."""
        with self._lock:
            self._failures.pop(("email", email.strip().lower()), None)

    def clear(self) -> None:
        """Golește toate contoarele (folosit în teste)."""
        with self._lock:
            self._failures.clear()

    def _keys(self, email: str, ip: str | None) -> list[tuple[str, str]]:
        keys = [("email", email.strip().lower())]
        if ip:
            keys.append(("ip", ip))
        return keys

    def _recent(self, key: tuple[str, str], now: datetime) -> deque[datetime] | None:
        """Eșecurile din fereastră pentru cheie; cheile fără eșecuri recente se șterg.

        Citirea nu creează intrări, ca e-mailurile încercate o dată să nu rămână în memorie.
        """
        failures = self._failures.get(key)
        if failures is None:
            return None
        while failures and failures[0] <= now - self._window:
            failures.popleft()
        if not failures:
            del self._failures[key]
            return None
        return failures

    def tracked_keys(self) -> int:
        """Câte e-mailuri și adrese IP au eșecuri păstrate (folosit în teste)."""
        with self._lock:
            return len(self._failures)


@lru_cache
def get_login_limiter() -> LoginLimiter:
    """Limitatorul comun al aplicației, cu valorile din configurare."""
    settings = get_settings()
    return LoginLimiter(
        settings.login_max_failures_per_email,
        settings.login_max_failures_per_ip,
        timedelta(minutes=settings.login_failure_window_minutes),
    )
