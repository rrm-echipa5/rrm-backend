"""Creează contul inițial `SYSTEM_ADMIN` pe o bază de producție fără date de test (KAN-207).

Utilizare:
    uv run python -m scripts.create_admin --name "Administrator RRM" --email admin@usv.ro
    uv run python -m scripts.create_admin --name "Admin" --email admin@usv.ro --password "..."
"""

import argparse
import getpass
import re
import sys

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.session import get_session_factory
from app.modules.auth.security import password_hash
from app.modules.users.models import Role, User

MIN_PASSWORD_LENGTH = 12
EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class AdminCreationError(ValueError):
    """Datele de creare ale administratorului inițial nu sunt valide sau contul există deja."""


def create_system_admin(session: Session, name: str, email: str, password: str) -> User:
    """Validează datele și inserează un utilizator activ cu rol `SYSTEM_ADMIN`.

    Args:
        session: Sesiunea SQLAlchemy activă.
        name: Numele complet al administratorului.
        email: Adresa de e-mail unică (comparată fără majuscule).
        password: Parola în clar (minim 12 caractere), stocată ca hash Argon2id.

    Returns:
        Utilizatorul creat și salvat în baza de date.

    Raises:
        AdminCreationError: Dacă numele, e-mailul sau parola nu sunt valide ori e-mailul există.
    """
    clean_name = name.strip()
    clean_email = email.strip()
    if len(clean_name) < 2:
        raise AdminCreationError("Numele trebuie să aibă cel puțin 2 caractere.")
    if not EMAIL_PATTERN.match(clean_email):
        raise AdminCreationError("Adresa de e-mail nu este validă.")
    if len(password) < MIN_PASSWORD_LENGTH:
        raise AdminCreationError(
            f"Parola trebuie să aibă cel puțin {MIN_PASSWORD_LENGTH} caractere."
        )

    existing = session.scalar(select(User).where(func.lower(User.email) == clean_email.lower()))
    if existing is not None:
        raise AdminCreationError(f"Există deja un cont cu adresa {clean_email}.")

    admin = User(
        name=clean_name,
        email=clean_email,
        password_hash=password_hash.hash(password),
        role=Role.SYSTEM_ADMIN,
        two_factor_enabled=False,
        totp_secret=None,
        is_active=True,
    )
    session.add(admin)
    session.commit()
    session.refresh(admin)
    return admin


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Creează contul inițial SYSTEM_ADMIN în baza de date de producție."
    )
    parser.add_argument("--name", required=True, help="Numele complet al administratorului.")
    parser.add_argument("--email", required=True, help="Adresa de e-mail a administratorului.")
    parser.add_argument(
        "--password",
        default=None,
        help="Parola inițială (dacă lipsește, se cere interactiv în terminal).",
    )
    return parser.parse_args(argv)


def _read_password(provided: str | None) -> str:
    if provided is not None:
        return provided
    first = getpass.getpass("Parola inițială (minim 12 caractere): ")
    confirm = getpass.getpass("Confirmă parola: ")
    if first != confirm:
        raise AdminCreationError("Parolele introduse nu coincid.")
    return first


def main(argv: list[str] | None = None) -> int:
    """Punctul de intrare CLI pentru crearea contului inițial `SYSTEM_ADMIN`."""
    args = _parse_args(argv)
    try:
        password = _read_password(args.password)
        with get_session_factory()() as session:
            admin = create_system_admin(session, args.name, args.email, password)
    except AdminCreationError as exc:
        sys.stderr.write(f"Eroare: {exc}\n")
        return 1
    sys.stdout.write(f"Contul SYSTEM_ADMIN a fost creat: id={admin.id}, email={admin.email}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
