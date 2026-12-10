"""Schemele JSON ale certificărilor, cu aceleași nume și limite ca în `rrm-api.yaml`."""

from datetime import date
from typing import Annotated

from pydantic import Field, StringConstraints
from sqlalchemy import RowMapping

from app.modules.resources.schemas import (
    ApiModel,
    CertificationOut,
    PageMeta,
    ResourceRef,
    UserRef,
)

Level = Annotated[int, Field(ge=1, le=5)]


class CertificationGrantRequest(ApiModel):
    """Certificarea nouă a unui utilizator pentru resursă (`CertificationGrantRequest`)."""

    user_id: int = Field(ge=1)
    level: Level
    expires_at: date | None = None


class CertificationUpdateRequest(ApiModel):
    """Nivelul și data de expirare noi (`CertificationUpdateRequest`)."""

    level: Level
    expires_at: date | None = None


class RevokeCertificationRequest(ApiModel):
    """Motivul retragerii certificării (`RevokeCertificationRequest`)."""

    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=500)]


class CertificationPage(ApiModel):
    """O pagină de certificări (`CertificationPage`)."""

    content: list[CertificationOut]
    page: PageMeta


def certification_from_row(row: RowMapping) -> CertificationOut:
    """Transformă un rând din `certification_statuses` (cu numele celor implicați) în răspuns."""
    return CertificationOut(
        id=row["id"],
        user=UserRef(id=row["user_id"], name=row["user_name"], email=row["user_email"]),
        resource=ResourceRef(id=row["resource_id"], name=row["resource_name"]),
        level=row["level"],
        status=row["status"],
        granted_at=row["granted_at"],
        granted_by=UserRef(
            id=row["granted_by_id"], name=row["granted_by_name"], email=row["granted_by_email"]
        ),
        expires_at=row["expires_at"],
        revoked_at=row["revoked_at"],
        revoke_reason=row["revoke_reason"],
    )
