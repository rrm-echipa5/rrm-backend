"""Parolele (Argon2, pwdlib) și token-urile (JWT de acces, token-uri opace de reînnoire)."""

import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta

import jwt
import pyotp
from pwdlib import PasswordHash

# Argon2id cu parametrii recomandați de pwdlib; hash-urile din seed.sql au același format.
password_hash = PasswordHash.recommended()

# Hash folosit când e-mailul nu există, ca verificarea să dureze la fel și să nu se poată afla
# ce conturi există după timpul de răspuns.
_DUMMY_HASH = password_hash.hash("parola-inexistenta-pentru-timp-constant")


@dataclass(frozen=True)
class PasswordCheck:
    """Rezultatul verificării parolei.

    Attributes:
        valid: Parola se potrivește cu hash-ul.
        new_hash: Hash-ul refăcut cu parametrii actuali, dacă cel salvat e învechit.
    """

    valid: bool
    new_hash: str | None = None


def verify_password(password: str, stored_hash: str | None) -> PasswordCheck:
    """Verifică parola față de hash-ul salvat; fără hash compară cu unul fictiv."""
    if stored_hash is None:
        password_hash.verify(password, _DUMMY_HASH)
        return PasswordCheck(valid=False)
    valid, new_hash = password_hash.verify_and_update(password, stored_hash)
    return PasswordCheck(valid=valid, new_hash=new_hash)


def create_access_token(  # noqa: PLR0913 - toate argumentele sunt numite (keyword-only)
    *,
    user_id: int,
    role: str,
    session_id: int,
    issued_at: datetime,
    lifetime: timedelta,
    secret: str,
    algorithm: str,
) -> str:
    """Creează token-ul JWT de acces: utilizatorul (`sub`), rolul și sesiunea (`sid`).

    `sid` este id-ul token-ului de reînnoire al sesiunii; după logout sau reînnoire, sesiunea e
    închisă și token-ul de acces nu mai e acceptat, chiar dacă nu a expirat (KAN-66).
    """
    claims = {
        "sub": str(user_id),
        "role": role,
        "sid": str(session_id),
        "iat": issued_at,
        "exp": issued_at + lifetime,
    }
    return jwt.encode(claims, secret, algorithm=algorithm)


def new_opaque_token() -> str:
    """Un token aleator (de reînnoire sau de dispozitiv), trimis clientului o singură dată."""
    return secrets.token_urlsafe(32)


def totp_step(secret: str, code: str, at: datetime) -> int | None:
    """Pasul de timp al codului TOTP de 6 cifre (RFC 6238, pași de 30 de secunde), sau `None`.

    Acceptă și codul din pasul anterior sau următor, pentru ceasuri ușor decalate. Pasul
    întors permite refuzul unui cod folosit deja (KAN-246).
    """
    totp = pyotp.TOTP(secret)
    current = totp.timecode(at)
    for step in (current - 1, current, current + 1):
        if secrets.compare_digest(totp.generate_otp(step), code):
            return step
    return None


def hash_token(token: str) -> str:
    """Hash-ul SHA-256 al unui token opac; în baza de date se salvează doar acesta."""
    return hashlib.sha256(token.encode()).hexdigest()
