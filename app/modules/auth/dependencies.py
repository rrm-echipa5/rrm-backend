"""Verificarea token-ului și a rolului pe endpoint-uri (componenta Security Filter, KAN-66).

Un endpoint se protejează cu o singură dependență:

- `CurrentUser`: utilizatorul autentificat (401 `TOKEN_INVALID` fără token valid);
- `require_roles(...)`: în plus, rolul trebuie să fie unul dintre cele date (403 `ACCESS_DENIED`).
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated

import jwt
from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.errors import ForbiddenError, TokenInvalidError
from app.db.session import get_session
from app.modules.auth.models import RefreshToken
from app.modules.users.models import User

# `auto_error=False`: lipsa antetului ajunge la noi și primește tot Problem JSON (401).
bearer_scheme = HTTPBearer(auto_error=False, description="Token-ul de acces (JWT).")


@dataclass(frozen=True)
class AuthContext:
    """Cine face cererea și în ce sesiune.

    Attributes:
        user: Utilizatorul din token, citit din baza de date (rolul de acum, nu cel din token).
        session_id: Token-ul de reînnoire al sesiunii (`sid` din JWT), retras la logout.
    """

    user: User
    session_id: int


def get_auth_context(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    session: Annotated[Session, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> AuthContext:
    """Validează `Authorization: Bearer <JWT>` și întoarce utilizatorul și sesiunea lui.

    Token-ul trebuie să fie semnat cu cheia serverului (doar algoritmul configurat, deci nu
    `none`), neexpirat, cu `sub` și `sid`. Contul trebuie să fie activ, iar sesiunea neînchisă:
    după logout sau după reînnoire, token-ul de acces vechi nu mai e acceptat.

    Raises:
        TokenInvalidError: În oricare dintre cazurile de mai sus.
    """
    if credentials is None:
        raise TokenInvalidError
    try:
        claims = jwt.decode(
            credentials.credentials,
            settings.jwt_secret,
            algorithms=[settings.jwt_algorithm],
            options={"require": ["exp", "iat", "sub", "sid"]},
        )
        user_id = int(claims["sub"])
        session_id = int(claims["sid"])
    except (jwt.PyJWTError, ValueError, TypeError) as error:
        raise TokenInvalidError from error

    user = session.get(User, user_id)
    if user is None or not user.is_active:
        raise TokenInvalidError
    open_session = session.scalar(
        select(RefreshToken.id).where(
            RefreshToken.id == session_id,
            RefreshToken.user_id == user_id,
            RefreshToken.revoked_at.is_(None),
            RefreshToken.expires_at > datetime.now(UTC),
        )
    )
    if open_session is None:
        raise TokenInvalidError
    return AuthContext(user=user, session_id=session_id)


def get_current_user(context: Annotated[AuthContext, Depends(get_auth_context)]) -> User:
    """Utilizatorul autentificat al cererii."""
    return context.user


CurrentAuth = Annotated[AuthContext, Depends(get_auth_context)]
CurrentUser = Annotated[User, Depends(get_current_user)]


def require_roles(*roles: str) -> Callable[[User], User]:
    """Dependență care lasă doar rolurile date; celelalte primesc 403 `ACCESS_DENIED`.

    Exemplu: `user: Annotated[User, Depends(require_roles("STUDENT", "RESEARCHER"))]`.
    """
    allowed = frozenset(roles)

    def check(user: CurrentUser) -> User:
        if user.role not in allowed:
            raise ForbiddenError
        return user

    return check
