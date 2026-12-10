"""Acordarea, modificarea și retragerea certificărilor (KAN-93, cazul „Gestionare certificări”)."""

import math
from datetime import UTC, date, datetime

from app.core.errors import BusinessRuleError, ConflictError, ForbiddenError, NotFoundError
from app.modules.certifications.models import Certification
from app.modules.certifications.repository import CertificationFilter, CertificationRepository
from app.modules.certifications.schemas import (
    CertificationGrantRequest,
    CertificationPage,
    CertificationUpdateRequest,
    certification_from_row,
)
from app.modules.notifications.models import NotificationType
from app.modules.notifications.service import NotificationService
from app.modules.reservations.service import LOCAL_TIMEZONE
from app.modules.resources.models import Resource
from app.modules.resources.schemas import CertificationOut, PageMeta
from app.modules.users.models import Role


def format_day(day: date) -> str:
    """Data pentru mesaje: `31.10.2027`."""
    return day.strftime("%d.%m.%Y")


class CertificationService:
    """Regulile pentru certificările unei resurse, după `rrm-api.yaml`.

    Doar administratorul resursei și `SYSTEM_ADMIN` văd și modifică certificările (altfel 403).
    Starea (`ACTIVE`, `EXPIRED`, `REVOKED`) vine din vederea `certification_statuses`. Cererile
    în așteptare ale unui utilizator căruia i s-a retras certificarea nu mai pot fi aprobate,
    pentru că aprobarea verifică din nou certificarea (cazul 2.2).

    Args:
        repository: Accesul la certificări, utilizatori și resurse.
        notifications: Serviciul de notificări (KAN-112), în tranzacția cererii.
        current_user_id: Id-ul utilizatorului care face cererea.
    """

    def __init__(
        self,
        repository: CertificationRepository,
        notifications: NotificationService,
        current_user_id: int,
    ) -> None:
        self._repository = repository
        self._notifications = notifications
        self._current_user_id = current_user_id

    def list_certifications(
        self, certification_filter: CertificationFilter, page: int, size: int
    ) -> CertificationPage:
        """Întoarce o pagină cu certificările resursei, cu starea lor."""
        self._get_resource_to_manage(certification_filter.resource_id)
        rows, total = self._repository.find_page(certification_filter, page, size)
        return CertificationPage(
            content=[certification_from_row(row) for row in rows],
            page=PageMeta(
                page=page, size=size, total_elements=total, total_pages=math.ceil(total / size)
            ),
        )

    def grant(self, resource_id: int, request: CertificationGrantRequest) -> CertificationOut:
        """Certifică un utilizator activ; utilizatorul primește notificarea in-app și pe e-mail."""
        resource = self._get_resource_to_manage(resource_id)
        user = self._repository.find_user(request.user_id)
        if user is None or not user.is_active:
            raise BusinessRuleError(
                "USER_NOT_FOUND", "Utilizatorul nu există sau are contul dezactivat."
            )
        self._check_expiry(request.expires_at)
        if self._repository.has_open_certification(user.id, resource_id):
            raise ConflictError(
                "CERTIFICATION_EXISTS",
                f"{user.name} are deja o certificare pentru „{resource.name}”; "
                "modific-o pe cea existentă.",
            )
        certification = Certification(
            user_id=user.id,
            resource_id=resource_id,
            level=request.level,
            granted_by=self._current_user_id,
            expires_at=request.expires_at,
        )
        self._repository.add(certification)
        expiry = (
            f", valabilă până la {format_day(request.expires_at)}" if request.expires_at else ""
        )
        self._notifications.notify(
            user.id,
            NotificationType.CERTIFICATION_GRANTED,
            f"Certificare pentru {resource.name}",
            f"Ai primit certificarea de nivel {request.level} pentru „{resource.name}”{expiry}. "
            "Acum poți rezerva resursa.",
            email=True,
        )
        self._repository.commit()
        return self._to_out(certification.id)

    def update(
        self, resource_id: int, certification_id: int, request: CertificationUpdateRequest
    ) -> CertificationOut:
        """Schimbă nivelul sau data de expirare; o certificare expirată se poate prelungi."""
        self._get_resource_to_manage(resource_id)
        certification = self._get_open(resource_id, certification_id)
        self._check_expiry(request.expires_at)
        certification.level = request.level
        certification.expires_at = request.expires_at
        self._repository.commit()
        return self._to_out(certification.id)

    def revoke(self, resource_id: int, certification_id: int, reason: str) -> CertificationOut:
        """Retrage certificarea, cu motiv; utilizatorul e notificat in-app și pe e-mail.

        Rezervările deja confirmate nu se anulează automat.
        """
        resource = self._get_resource_to_manage(resource_id)
        certification = self._get_open(resource_id, certification_id)
        certification.revoked_at = datetime.now(UTC)
        certification.revoked_by = self._current_user_id
        certification.revoke_reason = reason
        self._notifications.notify(
            certification.user_id,
            NotificationType.CERTIFICATION_REVOKED,
            f"Certificare retrasă: {resource.name}",
            f"Certificarea ta pentru „{resource.name}” a fost retrasă. Motiv: {reason} "
            "Cererile tale în așteptare pentru resursă nu mai pot fi aprobate.",
            email=True,
        )
        self._repository.commit()
        return self._to_out(certification.id)

    def _get_resource_to_manage(self, resource_id: int) -> Resource:
        resource = self._repository.find_resource(resource_id)
        if resource is None:
            raise NotFoundError(f"Resursa {resource_id} nu există.")
        if resource.administrator_id != self._current_user_id:
            user = self._repository.find_user(self._current_user_id)
            if user is None or user.role != Role.SYSTEM_ADMIN:
                raise ForbiddenError(
                    "Doar administratorul resursei poate gestiona certificările ei."
                )
        return resource

    def _get_open(self, resource_id: int, certification_id: int) -> Certification:
        certification = self._repository.find(resource_id, certification_id)
        if certification is None:
            raise NotFoundError(
                f"Certificarea {certification_id} nu există pentru resursa {resource_id}."
            )
        if certification.revoked_at is not None:
            raise ConflictError(
                "INVALID_STATE",
                "Certificarea a fost retrasă și nu se mai modifică; acordă una nouă.",
            )
        return certification

    @staticmethod
    def _check_expiry(expires_at: date | None) -> None:
        # Data se compară cu ziua de azi din fusul orar al universității.
        today = datetime.now(LOCAL_TIMEZONE).date()
        if expires_at is not None and expires_at < today:
            raise BusinessRuleError("INTERVAL_IN_PAST", "Data de expirare nu poate fi în trecut.")

    def _to_out(self, certification_id: int) -> CertificationOut:
        row = self._repository.find_row(certification_id)
        if row is None:
            raise NotFoundError(f"Certificarea {certification_id} nu există.")
        return certification_from_row(row)
