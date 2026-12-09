from typing import Annotated

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.db.session import get_session
from app.modules.auth.dependencies import CurrentAuth
from app.modules.auth.repository import AuthRepository
from app.modules.auth.schemas import (
    AuthTokens,
    LoginRequest,
    LoginResult,
    RefreshRequest,
    TwoFactorVerifyRequest,
)
from app.modules.auth.service import AuthService
from app.modules.resources.router import PROBLEM_RESPONSES

router = APIRouter(prefix="/auth", tags=["Autentificare"])

AUTH_RESPONSES: dict[int | str, dict[str, object]] = {
    status.HTTP_400_BAD_REQUEST: PROBLEM_RESPONSES[status.HTTP_400_BAD_REQUEST],
    status.HTTP_401_UNAUTHORIZED: PROBLEM_RESPONSES[status.HTTP_400_BAD_REQUEST]
    | {"description": "Datele de autentificare nu sunt corecte (`INVALID_CREDENTIALS`)."},
}

SESSION_RESPONSES: dict[int | str, dict[str, object]] = {
    status.HTTP_400_BAD_REQUEST: PROBLEM_RESPONSES[status.HTTP_400_BAD_REQUEST],
    status.HTTP_401_UNAUTHORIZED: PROBLEM_RESPONSES[status.HTTP_400_BAD_REQUEST]
    | {"description": "Token lipsă, expirat sau sesiune închisă (`TOKEN_INVALID`)."},
}


def get_auth_service(
    session: Annotated[Session, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> AuthService:
    """Construiește serviciul de autentificare pentru cererea curentă."""
    return AuthService(AuthRepository(session), settings)


Service = Annotated[AuthService, Depends(get_auth_service)]


@router.post(
    "/login",
    responses=AUTH_RESPONSES,
    response_model_exclude_none=True,
    response_model_by_alias=True,
)
def login(body: LoginRequest, service: Service) -> LoginResult:
    """Autentificare cu e-mail și parolă (primul pas).

    Dacă utilizatorul are verificarea în 2 pași activă și dispozitivul nu este memorat,
    răspunsul are `status: TWO_FACTOR_REQUIRED` și un `challengeId` valabil 5 minute.
    Altfel conține direct token-urile. Rol: public.
    """
    return service.login(body)


@router.post(
    "/2fa/verify",
    responses=AUTH_RESPONSES,
    response_model_exclude_none=True,
    response_model_by_alias=True,
)
def verify_two_factor(body: TwoFactorVerifyRequest, service: Service) -> AuthTokens:
    """Verificarea în 2 pași: codul de 6 cifre din aplicația de autentificare.

    `challengeId` vine de la `POST /auth/login` și e valabil 5 minute. Cu
    `rememberDevice: true`, răspunsul conține un `deviceToken` care scutește dispozitivul
    de cod timp de 5 zile. Rol: public (cu `challengeId`).
    """
    return service.verify_two_factor(body)


@router.post(
    "/refresh",
    responses=SESSION_RESPONSES,
    response_model_exclude_none=True,
    response_model_by_alias=True,
)
def refresh(body: RefreshRequest, service: Service) -> AuthTokens:
    """Reînnoirea token-ului de acces cu token-ul de reînnoire.

    Răspunsul conține și un token de reînnoire nou, valabil încă 60 de minute; cel vechi nu mai
    poate fi folosit. Fără activitate 60 de minute, sesiunea expiră (401 `TOKEN_INVALID`).
    Rol: public (cu token de reînnoire valid).
    """
    return service.refresh(body)


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={status.HTTP_401_UNAUTHORIZED: SESSION_RESPONSES[status.HTTP_401_UNAUTHORIZED]},
)
def logout(auth: CurrentAuth, service: Service) -> Response:
    """Logout: închide sesiunea curentă pe server. Rol: orice utilizator autentificat."""
    service.logout(auth.session_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
