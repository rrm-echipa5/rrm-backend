import uuid
from datetime import datetime

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.modules.auth.models import RefreshToken, TrustedDevice, TwoFactorChallenge
from app.modules.users.models import User


class AuthRepository:
    """Accesul la baza de date pentru autentificare."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def find_user_by_email(self, email: str) -> User | None:
        """Utilizatorul cu e-mailul dat, fără să conteze majusculele."""
        return self.session.scalar(select(User).where(func.lower(User.email) == email.lower()))

    def is_trusted_device(self, user_id: int, token_hash: str, now: datetime) -> bool:
        """Dispozitivul a fost memorat pentru acest utilizator și memorarea nu a expirat."""
        found = self.session.scalar(
            select(TrustedDevice.id).where(
                TrustedDevice.user_id == user_id,
                TrustedDevice.token_hash == token_hash,
                TrustedDevice.expires_at > now,
            )
        )
        return found is not None

    def get_user(self, user_id: int) -> User | None:
        """Utilizatorul cu identificatorul dat."""
        return self.session.get(User, user_id)

    def lock_user(self, user_id: int) -> User | None:
        """Utilizatorul cu identificatorul dat, blocat până la finalul tranzacției."""
        return self.session.scalar(
            select(User)
            .where(User.id == user_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )

    def lock_challenge(self, challenge_id: uuid.UUID) -> TwoFactorChallenge | None:
        """Cererea de cod, blocată până la finalul tranzacției (încercări simultane)."""
        return self.session.scalar(
            select(TwoFactorChallenge)
            .where(TwoFactorChallenge.id == challenge_id)
            .with_for_update()
        )

    def lock_refresh_token(self, token_hash: str) -> RefreshToken | None:
        """Token-ul de reînnoire cu hash-ul dat, blocat până la finalul tranzacției.

        Blocarea împiedică două reînnoiri simultane cu același token.
        """
        return self.session.scalar(
            select(RefreshToken).where(RefreshToken.token_hash == token_hash).with_for_update()
        )

    def revoke_user_sessions(self, user_id: int, now: datetime) -> None:
        """Retrage toate token-urile de reînnoire încă active ale utilizatorului."""
        self.session.execute(
            update(RefreshToken)
            .where(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None))
            .values(revoked_at=now)
        )

    def get_refresh_token(self, token_id: int) -> RefreshToken | None:
        """Token-ul de reînnoire (sesiunea) cu identificatorul dat."""
        return self.session.get(RefreshToken, token_id)

    def flush(self) -> None:
        """Trimite modificările la baza de date, ca rândurile noi să primească id."""
        self.session.flush()

    def delete(self, entity: TwoFactorChallenge) -> None:
        """Șterge un rând."""
        self.session.delete(entity)

    def add(self, entity: User | RefreshToken | TwoFactorChallenge | TrustedDevice) -> None:
        """Adaugă un rând nou sau marchează unul modificat pentru salvare."""
        self.session.add(entity)

    def commit(self) -> None:
        """Salvează modificările cererii curente."""
        self.session.commit()
