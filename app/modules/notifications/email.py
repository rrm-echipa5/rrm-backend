import asyncio
from email.message import EmailMessage
from functools import lru_cache
from typing import Protocol

import aiosmtplib

from app.core.config import Settings, get_settings


class EmailSender(Protocol):
    """Trimite un e-mail; o eroare de trimitere se semnalează printr-o excepție."""

    def send(self, to: str, subject: str, body: str) -> None:
        """Trimite mesajul text către adresa dată."""


class SmtpEmailSender:
    """Trimite e-mailurile prin serverul SMTP din configurare, cu aiosmtplib.

    Args:
        settings: Configurarea aplicației (`RRM_SMTP_*`).
    """

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def send(self, to: str, subject: str, body: str) -> None:
        """Trimite mesajul și așteaptă răspunsul serverului (rulează în afara cererii HTTP)."""
        message = EmailMessage()
        message["From"] = self._settings.smtp_from
        message["To"] = to
        # Un antet nu poate conține rânduri noi; titlul vine din date introduse de utilizatori.
        message["Subject"] = " ".join(subject.split())
        message.set_content(body)
        asyncio.run(
            aiosmtplib.send(
                message,
                hostname=self._settings.smtp_host,
                port=self._settings.smtp_port,
                username=self._settings.smtp_username,
                password=self._settings.smtp_password,
                start_tls=self._settings.smtp_starttls,
                timeout=self._settings.smtp_timeout_seconds,
            )
        )


@lru_cache
def get_email_sender() -> EmailSender | None:
    """Trimițătorul configurat sau `None` dacă lipsește `RRM_SMTP_HOST`."""
    settings = get_settings()
    if not settings.smtp_host:
        return None
    return SmtpEmailSender(settings)
