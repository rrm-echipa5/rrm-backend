import uuid
from datetime import UTC, datetime, timedelta

from app.core.config import Settings
from app.core.errors import InvalidCredentialsError, TokenInvalidError, TooManyAttemptsError
from app.modules.auth.limiter import LoginLimiter
from app.modules.auth.models import RefreshToken, TrustedDevice, TwoFactorChallenge
from app.modules.auth.repository import AuthRepository
from app.modules.auth.schemas import (
    AuthTokens,
    LoginRequest,
    LoginResult,
    LoginStatus,
    RefreshRequest,
    TwoFactorVerifyRequest,
)
from app.modules.auth.security import (
    create_access_token,
    hash_token,
    new_opaque_token,
    totp_step,
    verify_password,
)
from app.modules.settings.store import SettingsStore
from app.modules.users.models import User

# Cât timp e valabil `challengeId` pentru `POST /auth/2fa/verify` (rrm-api.yaml).
CHALLENGE_LIFETIME = timedelta(minutes=5)
# După atâtea coduri greșite, `challengeId` nu mai poate fi folosit (limita din schema.sql).
MAX_CODE_ATTEMPTS = 5
INVALID_CODE = "Codul nu este corect sau a expirat. Autentifică-te din nou dacă a expirat."
ACCESS_TOKEN_MINUTES_SETTING = "auth.accessTokenMinutes"  # noqa: S105 - cheia setării
TRUSTED_DEVICE_DAYS_SETTING = "auth.trustedDeviceDays"
# Câte zile rămâne memorat un dispozitiv când lipsește setarea globală (rrm-api.yaml).
DEFAULT_TRUSTED_DEVICE_DAYS = 5


class AuthService:
    """Autentificarea: login cu e-mail și parolă, cu pasul 2 când e nevoie."""

    def __init__(
        self, repository: AuthRepository, settings: Settings, limiter: LoginLimiter
    ) -> None:
        self.repository = repository
        self.settings = settings
        self.limiter = limiter

    def login(self, request: LoginRequest, client_ip: str | None = None) -> LoginResult:
        """Verifică e-mailul și parola și întoarce token-urile sau cererea pentru codul din 2 pași.

        După prea multe încercări greșite pe același e-mail de pe aceeași adresă IP, sau de pe
        aceeași adresă IP în total, cererea e refuzată înainte de verificarea parolei, ca o
        parolă ghicită să nu mai fie acceptată. De pe altă adresă, contul rămâne accesibil
        (KAN-247).

        Raises:
            TooManyAttemptsError: S-a atins limita de încercări greșite (KAN-228).
            InvalidCredentialsError: E-mailul nu există, contul e dezactivat sau parola e greșită.
        """
        now = datetime.now(UTC)
        wait = self.limiter.retry_after(request.email, client_ip, now)
        if wait is not None:
            raise TooManyAttemptsError(wait)
        user = self.repository.find_user_by_email(request.email)
        check = verify_password(request.password, user.password_hash if user else None)
        if user is None or not check.valid or not user.is_active:
            self.limiter.record_failure(request.email, client_ip, now)
            raise InvalidCredentialsError
        self.limiter.reset(request.email, client_ip)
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

    def verify_two_factor(self, request: TwoFactorVerifyRequest) -> AuthTokens:
        """Verifică codul TOTP pentru `challengeId` și întoarce token-urile sesiunii.

        Un `challengeId` se folosește o singură dată și acceptă cel mult 5 coduri greșite. Un
        cod acceptat o dată (sau unul mai vechi decât el) nu mai este acceptat, nici pe altă
        cerere de cod (KAN-246).
        Cu `rememberDevice`, răspunsul conține și `deviceToken`, care scutește dispozitivul
        de cod la următoarele login-uri, timp de `auth.trustedDeviceDays` zile.

        Raises:
            InvalidCredentialsError: Cod greșit, `challengeId` inexistent, expirat sau epuizat.
        """
        now = datetime.now(UTC)
        challenge = self.repository.lock_challenge(request.challenge_id)
        if challenge is None:
            raise InvalidCredentialsError(INVALID_CODE)
        # Rândul utilizatorului rămâne blocat: două verificări simultane cu același cod, pe
        # cereri de cod diferite, nu pot trece amândouă.
        user = self.repository.lock_user(challenge.user_id)
        if (
            challenge.expires_at <= now
            or user is None
            or not user.is_active
            or user.totp_secret is None
        ):
            self._discard(challenge)
            raise InvalidCredentialsError(INVALID_CODE)

        step = totp_step(user.totp_secret, request.code, now)
        if step is None or (user.totp_last_step is not None and step <= user.totp_last_step):
            challenge.attempts += 1
            if challenge.attempts >= MAX_CODE_ATTEMPTS:
                self._discard(challenge)
            else:
                self.repository.commit()
            raise InvalidCredentialsError(INVALID_CODE)

        user.totp_last_step = step
        self.repository.delete(challenge)
        tokens = self.issue_tokens(user, now)
        if request.remember_device:
            tokens.device_token = self._remember_device(user, now)
        self.repository.commit()
        return tokens

    def refresh(self, request: RefreshRequest) -> AuthTokens:
        """Token-uri noi pe baza token-ului de reînnoire; cel vechi nu mai poate fi folosit.

        Fiecare reînnoire prelungește sesiunea cu `refresh_token_minutes` (60 de minute), deci
        sesiunea expiră doar după o oră fără activitate. Dacă un token deja retras (reînnoit
        sau închis la logout) e folosit din nou, înseamnă că a fost copiat: toate sesiunile
        utilizatorului se închid, inclusiv cea deschisă cu el (KAN-250).

        Raises:
            TokenInvalidError: Token necunoscut, deja folosit, retras la logout, expirat sau
                contul a fost dezactivat.
        """
        now = datetime.now(UTC)
        stored = self.repository.lock_refresh_token(hash_token(request.refresh_token))
        if stored is not None and stored.revoked_at is not None and stored.expires_at > now:
            # Un token retras folosit din nou a fost copiat de altcineva: sesiunile deschise cu
            # el (sau de cel care l-a copiat) nu mai sunt de încredere (KAN-250).
            self.repository.revoke_user_sessions(stored.user_id, now)
            self.repository.commit()
            raise TokenInvalidError
        if stored is None or stored.revoked_at is not None or stored.expires_at <= now:
            raise TokenInvalidError
        user = self.repository.get_user(stored.user_id)
        if user is None or not user.is_active:
            stored.revoked_at = now
            self.repository.commit()
            raise TokenInvalidError
        stored.revoked_at = now
        tokens = self.issue_tokens(user, now)
        self.repository.commit()
        return tokens

    def logout(self, session_id: int) -> None:
        """Închide sesiunea: retrage token-ul ei de reînnoire.

        După logout, nici token-ul de reînnoire, nici cel de acces al sesiunii nu mai sunt
        acceptate. Un logout repetat nu schimbă nimic.
        """
        stored = self.repository.get_refresh_token(session_id)
        if stored is not None and stored.revoked_at is None:
            stored.revoked_at = datetime.now(UTC)
            self.repository.commit()

    def issue_tokens(self, user: User, now: datetime) -> AuthTokens:
        """Salvează (ca hash) un token de reînnoire nou și creează token-ul de acces al sesiunii.

        Token-ul de reînnoire e și sesiunea: id-ul lui intră în token-ul de acces (`sid`).
        """
        minutes = self._positive_int_setting(
            ACCESS_TOKEN_MINUTES_SETTING, self.settings.access_token_minutes
        )
        lifetime = timedelta(minutes=minutes)
        refresh_token = new_opaque_token()
        stored = RefreshToken(
            user_id=user.id,
            token_hash=hash_token(refresh_token),
            expires_at=now + timedelta(minutes=self.settings.refresh_token_minutes),
        )
        self.repository.add(stored)
        self.repository.flush()
        access_token = create_access_token(
            user_id=user.id,
            role=user.role,
            session_id=stored.id,
            issued_at=now,
            lifetime=lifetime,
            secret=self.settings.jwt_secret,
            algorithm=self.settings.jwt_algorithm,
        )
        return AuthTokens(
            access_token=access_token,
            expires_in=int(lifetime.total_seconds()),
            refresh_token=refresh_token,
        )

    def _discard(self, challenge: TwoFactorChallenge) -> None:
        """Șterge definitiv cererea de cod (expirată sau cu prea multe încercări)."""
        self.repository.delete(challenge)
        self.repository.commit()

    def _remember_device(self, user: User, now: datetime) -> str:
        """Memorează dispozitivul și întoarce token-ul lui; în baza de date rămâne doar hash-ul."""
        days = self._positive_int_setting(TRUSTED_DEVICE_DAYS_SETTING, DEFAULT_TRUSTED_DEVICE_DAYS)
        device_token = new_opaque_token()
        self.repository.add(
            TrustedDevice(
                user_id=user.id,
                token_hash=hash_token(device_token),
                expires_at=now + timedelta(days=days),
            )
        )
        return device_token

    def _is_trusted(self, user: User, device_token: str | None, now: datetime) -> bool:
        if not device_token:
            return False
        return self.repository.is_trusted_device(user.id, hash_token(device_token), now)

    def _positive_int_setting(self, key: str, default: int) -> int:
        """O setare numerică pozitivă (prin serviciul comun), cu valoarea dată ca rezervă."""
        return SettingsStore(self.repository.session).positive_int(key, default)
