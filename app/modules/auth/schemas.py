"""Schemele JSON ale autentificării, cu aceleași nume și limite ca în `rrm-api.yaml`."""

import uuid
from enum import StrEnum
from typing import Literal

from pydantic import Field

from app.modules.resources.schemas import ApiModel

# Verificare simplă a formatului de e-mail (`format: email` din rrm-api.yaml), fără o
# dependență în plus; contul se caută oricum după e-mail, deci formatul doar filtrează greșelile.
EMAIL_PATTERN = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"


class LoginRequest(ApiModel):
    """Corpul `POST /auth/login` (`LoginRequest`)."""

    email: str = Field(max_length=254, pattern=EMAIL_PATTERN)
    # Limita de sus evită hash-uri Argon2 pe texte foarte lungi.
    password: str = Field(min_length=8, max_length=128)
    device_token: str | None = Field(default=None, max_length=200)


class TwoFactorVerifyRequest(ApiModel):
    """Corpul `POST /auth/2fa/verify` (`TwoFactorVerifyRequest`)."""

    challenge_id: uuid.UUID
    code: str = Field(pattern=r"^[0-9]{6}$")
    remember_device: bool = False


class RefreshRequest(ApiModel):
    """Corpul `POST /auth/refresh` (`RefreshRequest`)."""

    refresh_token: str = Field(min_length=1, max_length=200)


class LoginStatus(StrEnum):
    """Rezultatul primului pas al autentificării."""

    AUTHENTICATED = "AUTHENTICATED"
    TWO_FACTOR_REQUIRED = "TWO_FACTOR_REQUIRED"


class AuthTokens(ApiModel):
    """Token-urile sesiunii (`AuthTokens`)."""

    access_token: str
    token_type: Literal["Bearer"] = "Bearer"  # noqa: S105 - tipul token-ului, nu o parolă
    expires_in: int
    refresh_token: str
    device_token: str | None = None


class LoginResult(ApiModel):
    """Răspunsul `POST /auth/login` (`LoginResult`)."""

    status: LoginStatus
    tokens: AuthTokens | None = None
    challenge_id: uuid.UUID | None = None
