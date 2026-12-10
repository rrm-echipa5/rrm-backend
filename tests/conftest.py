from collections.abc import Callable, Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.session import get_engine, get_session
from app.main import app
from app.modules.auth.dependencies import AuthContext, get_auth_context
from app.modules.auth.limiter import get_login_limiter
from app.modules.users.models import User

# Utilizatorul în numele căruia se fac cererile din teste: Mihai Ionescu (RESOURCE_ADMIN).
DEFAULT_USER_ID = 4

# Jobul rezervărilor scrie în baza comună, în afara tranzacției testului: în teste nu pornește,
# nici dacă .env-ul local îl pornește.
get_settings().reservation_jobs_enabled = False


@pytest.fixture(autouse=True)
def clear_login_limiter() -> Iterator[None]:
    """Fiecare test pornește fără login-uri greșite numărate (limitatorul e în memorie)."""
    get_login_limiter().clear()
    yield
    get_login_limiter().clear()


@pytest.fixture
def db_session() -> Iterator[Session]:
    """Sesiune într-o tranzacție anulată la final, ca testele să nu modifice datele de test."""
    connection = get_engine().connect()
    transaction = connection.begin()
    session = Session(
        bind=connection, join_transaction_mode="create_savepoint", expire_on_commit=False
    )
    try:
        yield session
    finally:
        session.close()
        transaction.rollback()
        connection.close()


def authenticate(db_session: Session, user_id: int) -> None:
    """Cererile clientului de test trec drept făcute de utilizatorul dat, fără token.

    Verificarea reală a token-ului are testele ei (`tests/test_auth_session.py`, fixture-ul
    `real_auth`); celelalte teste se ocupă doar de regulile modulului lor.
    """

    def override() -> AuthContext:
        user = db_session.get(User, user_id)
        assert user is not None
        return AuthContext(user=user, session_id=0)

    app.dependency_overrides[get_auth_context] = override


@pytest.fixture
def client(db_session: Session) -> Iterator[TestClient]:
    """Client HTTP pentru API, legat de sesiunea tranzacțională a testului.

    Cererile se fac în numele lui Mihai Ionescu (id 4); `as_user` schimbă utilizatorul.
    """

    def override_session() -> Iterator[Session]:
        yield db_session

    app.dependency_overrides[get_session] = override_session
    authenticate(db_session, DEFAULT_USER_ID)
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.clear()


@pytest.fixture
def as_user(db_session: Session) -> Callable[[int], None]:
    """Face cererile în numele altui utilizator decât cel implicit (Mihai Ionescu, id 4)."""

    def switch(user_id: int) -> None:
        authenticate(db_session, user_id)

    return switch


@pytest.fixture
def real_auth(client: TestClient) -> TestClient:
    """Clientul fără utilizatorul implicit: cererile trec prin verificarea reală a token-ului."""
    app.dependency_overrides.pop(get_auth_context, None)
    return client
