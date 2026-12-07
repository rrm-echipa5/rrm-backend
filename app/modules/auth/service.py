import uuid
from datetime import UTC, datetime, timedelta

from app.core.config import Settings
from app.core.errors import InvalidCredentialsError
from app.modules.auth.models import RefreshToken, TwoFactorChallenge
from app.modules.auth.repository import AuthRepository
from app.modules.auth.schemas import AuthTokens, LoginRequest, LoginResult, LoginStatus
from app.modules.auth.security import (
    create_access_token,
    hash_token,
    new_opaque_token,
    verify_password,
)
from app.modules.users.models import User

# Cât timp e valabil `challengeId` pentru `POST /auth/2fa/verify` (rrm-api.yaml).
CHALLENGE_LIFETIME = timedelta(minutes=5)
ACCESS_TOKEN_MINUTES_SETTING = "auth.accessTokenMinutes"  # noqa: S105 - cheia setării


class AuthService:
    """Autentificarea: login cu e-mail și parolă, cu pasul 2 când e nevoie."""

    def __init__(self, repository: AuthRepository, settings: Settings) -> None:
        self.repository = repository
        self.settings = settings

    def login(self, request: LoginRequest) -> LoginResult:
        """Verifică e-mailul și parola și întoarce token-urile sau cererea pentru codul din 2 pași.

        Raises:
            InvalidCredentialsError: E-mailul nu există, contul e dezactivat sau parola e greșită.
        """
        now = datetime.now(UTC)
        user = self.repository.find_user_by_email(request.email)
        check = verify_password(request.password, user.password_hash if user else None)
        if user is None or not check.valid or not user.is_active:
            raise InvalidCredentialsError
        if check.new_hash is not None:
            user.password_hash = check.new_hash
            self.repository.add(user)

        if user.two_factor_enabled and not self._is_trusted(user, request.device_token, now):
            challenge = TwoFactorChallenge(
                id=uuid.uuid4(), user_id=user.id, expires_at=now + CHALLENGE_LIFETIME
            )
            self.repository.add(challenge)
            self.repository.commit()
            return LoginResult(status=LoginStatus.TWO_FACTOR_REQUIRED, challenge_id=challenge.id)

        tokens = self.issue_tokens(user, now)
        self.repository.commit()
        return LoginResult(status=LoginStatus.AUTHENTICATED, tokens=tokens)

    def issue_tokens(self, user: User, now: datetime) -> AuthTokens:
        """Creează token-ul de acces și salvează (ca hash) un token de reînnoire nou."""
        lifetime = timedelta(minutes=self._access_token_minutes())
        access_token = create_access_token(
            user_id=user.id,
            role=user.role,
            issued_at=now,
            lifetime=lifetime,
            secret=self.settings.jwt_secret,
            algorithm=self.settings.jwt_algorithm,
        )
        refresh_token = new_opaque_token()
        self.repository.add(
            RefreshToken(
                user_id=user.id,
                token_hash=hash_token(refresh_token),
                expires_at=now + timedelta(days=self.settings.refresh_token_days),
            )
        )
        return AuthTokens(
            access_token=access_token,
            expires_in=int(lifetime.total_seconds()),
            refresh_token=refresh_token,
        )

    def _is_trusted(self, user: User, device_token: str | None, now: datetime) -> bool:
        if not device_token:
            return False
        return self.repository.is_trusted_device(user.id, hash_token(device_token), now)

    def _access_token_minutes(self) -> int:
        """Durata token-ului de acces din setarea globală, cu valoarea din config ca rezervă."""
        value = self.repository.get_setting(ACCESS_TOKEN_MINUTES_SETTING)
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            return value
        return self.settings.access_token_minutes
