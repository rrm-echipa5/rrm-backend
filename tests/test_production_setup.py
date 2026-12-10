from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.modules.auth.security import verify_password
from app.modules.settings.store import SETTING_DEFAULTS
from app.modules.users.models import Role
from scripts.create_admin import AdminCreationError, create_system_admin

PRODUCTION_SQL = Path(__file__).resolve().parents[1] / "db" / "production.sql"
SAMPLE_SECRET = "Parola-Sigura-Prod-2026!"  # noqa: S105 - parola folosita doar in test


def test_production_sql_contains_only_reference_data() -> None:
    sql = PRODUCTION_SQL.read_text(encoding="utf-8")
    lowered = sql.lower()

    assert "insert into resource_categories" in lowered
    assert "insert into app_settings" in lowered
    for forbidden_table in (
        "insert into users",
        "insert into teams",
        "insert into projects",
        "insert into resources",
        "insert into reservations",
        "insert into approvals",
        "insert into notifications",
        "insert into certifications",
        "insert into maintenance_blocks",
    ):
        assert forbidden_table not in lowered

    for key in SETTING_DEFAULTS:
        assert f"'{key}'" in sql


def test_production_sql_is_idempotent(db_session: Session) -> None:
    sql = PRODUCTION_SQL.read_text(encoding="utf-8")
    # Executăm declarațiile fără BEGIN/COMMIT ca să rămânem în tranzacția testului.
    statements = [
        stmt.strip()
        for stmt in sql.split(";")
        if stmt.strip()
        and not stmt.strip().upper().startswith(("BEGIN", "COMMIT"))
        and not all(
            line.strip().startswith("--") or not line.strip() for line in stmt.splitlines()
        )
    ]
    for statement in statements:
        db_session.execute(text(statement))

    categories_count = db_session.execute(
        text("SELECT count(*) FROM resource_categories")
    ).scalar_one()
    settings_count = db_session.execute(text("SELECT count(*) FROM app_settings")).scalar_one()
    assert categories_count == 4
    assert settings_count == len(SETTING_DEFAULTS)


def test_create_system_admin_creates_active_admin_with_argon2_hash(db_session: Session) -> None:
    admin = create_system_admin(
        db_session,
        "  Administrator Beneficiar  ",
        "admin.prod@usv.ro",
        SAMPLE_SECRET,
    )
    assert admin.id > 0
    assert admin.name == "Administrator Beneficiar"
    assert admin.email == "admin.prod@usv.ro"
    assert admin.role == Role.SYSTEM_ADMIN
    assert admin.is_active is True
    assert admin.two_factor_enabled is False
    assert verify_password(SAMPLE_SECRET, admin.password_hash).valid is True


def test_create_system_admin_rejects_duplicate_email_case_insensitive(db_session: Session) -> None:
    create_system_admin(db_session, "Admin Unu", "unic.admin@usv.ro", SAMPLE_SECRET)
    with pytest.raises(AdminCreationError, match="Există deja"):
        create_system_admin(db_session, "Admin Doi", "UNIC.ADMIN@USV.RO", SAMPLE_SECRET)


def test_create_system_admin_validates_inputs(db_session: Session) -> None:
    with pytest.raises(AdminCreationError, match="Numele"):
        create_system_admin(db_session, "A", "ok@usv.ro", SAMPLE_SECRET)

    with pytest.raises(AdminCreationError, match="e-mail"):
        create_system_admin(db_session, "Admin", "email-invalid", SAMPLE_SECRET)

    with pytest.raises(AdminCreationError, match="12 caractere"):
        create_system_admin(db_session, "Admin", "ok@usv.ro", "scurta")
