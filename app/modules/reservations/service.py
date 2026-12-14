import math
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from secrets import compare_digest
from zoneinfo import ZoneInfo

from app.core.errors import (
    BusinessRuleError,
    ConflictError,
    FieldError,
    ForbiddenError,
    NotFoundError,
    SlotUnavailableError,
    ValidationFailedError,
)
from app.modules.notifications.models import Notification, NotificationChannel, NotificationType
from app.modules.notifications.service import NotificationService
from app.modules.projects.models import Project
from app.modules.reservations.models import CheckInMethod, Reservation, ReservationStatus
from app.modules.reservations.repository import (
    OverlapError,
    ReservationFilter,
    ReservationRepository,
)
from app.modules.reservations.schemas import (
    AlternativeSlot,
    CalendarEntry,
    CalendarEntryType,
    Cancellation,
    LabCalendar,
    ReservationCreateRequest,
    ReservationOut,
    ReservationSummary,
    ReservationSummaryPage,
    ResourceCalendar,
    ResourceRef,
    UsageRuleSummary,
)
from app.modules.resources.models import (
    DEFAULT_BREAK_BETWEEN_MINUTES,
    DEFAULT_CHECK_IN_DEADLINE_MINUTES,
    DEFAULT_MAX_DURATION_MINUTES,
    DEFAULT_MIN_DURATION_MINUTES,
    Resource,
)
from app.modules.resources.schemas import ApprovalFlow, PageMeta, ResourceStatus, UserRef
from app.modules.users.models import Role

# Rolurile care au rezervări proprii (`GET /users/me/reservations` din rrm-api.yaml).
REQUESTER_ROLES = frozenset({Role.STUDENT, Role.RESEARCHER})

# Stările din care se poate anula (extensia „Anulare rezervare” din rrm-api.yaml).
CANCELLABLE_STATUSES = frozenset(
    {ReservationStatus.PENDING, ReservationStatus.PENDING_ADMIN, ReservationStatus.CONFIRMED}
)

# Orele din textul notificărilor se afișează în ora României, ca în restul interfeței.
LOCAL_TIMEZONE = ZoneInfo("Europe/Bucharest")

SECONDS_PER_MINUTE = 60
MINUTES_PER_HOUR = 60
SECONDS_PER_HOUR = 3600

# Căutarea sloturilor alternative (KAN-74): pasul, fereastra din jurul intervalului cerut și
# numărul implicit de sloturi.
SLOT_STEP = timedelta(minutes=15)
SLOT_SEARCH_WINDOW = timedelta(days=7)
DEFAULT_ALTERNATIVE_SLOTS = 5

# Limitele datelor din Python (anii 1 și 9999): fereastra de căutare nu trece de ele (KAN-245).
EARLIEST = datetime.min.replace(tzinfo=UTC)
LATEST = datetime.max.replace(tzinfo=UTC)


def _shifted(moment: datetime, delta: timedelta) -> datetime:
    """`moment + delta`, oprit la limitele datelor din Python în loc de `OverflowError`."""
    try:
        return moment + delta
    except OverflowError:
        return LATEST if delta > timedelta(0) else EARLIEST


@dataclass(frozen=True)
class _Rules:
    """Regulile de utilizare ale resursei, cu valorile implicite dacă resursa nu le are."""

    min_duration_minutes: int = DEFAULT_MIN_DURATION_MINUTES
    max_duration_minutes: int = DEFAULT_MAX_DURATION_MINUTES
    break_between_minutes: int = DEFAULT_BREAK_BETWEEN_MINUTES
    check_in_deadline_minutes: int = DEFAULT_CHECK_IN_DEADLINE_MINUTES
    required_certification_level: int | None = None

    @classmethod
    def of(cls, resource: Resource) -> "_Rules":
        rule = resource.usage_rule
        if rule is None:
            return cls()
        return cls(
            min_duration_minutes=rule.min_duration_minutes,
            max_duration_minutes=rule.max_duration_minutes,
            break_between_minutes=rule.break_between_minutes,
            check_in_deadline_minutes=rule.check_in_deadline_minutes,
            required_certification_level=rule.required_certification_level,
        )


def _last_day(end: datetime, now: datetime) -> date:
    """Ziua în care o certificare trebuie să fie încă valabilă pentru un interval până la `end`.

    Certificarea trebuie să fie valabilă pe tot intervalul, deci și în ultima lui clipă
    (sfârșitul e exclus: un interval până la 00:00 se termină în ziua dinainte).
    """
    last_moment = max(end - timedelta(microseconds=1), now)
    return last_moment.astimezone(LOCAL_TIMEZONE).date()


def _interval(start: datetime, end: datetime) -> str:
    """Intervalul în ora României, ca în mesaje: `11.11.2026, 14:00-15:30`."""
    local_start = start.astimezone(LOCAL_TIMEZONE)
    local_end = end.astimezone(LOCAL_TIMEZONE)
    return f"{local_start:%d.%m.%Y, %H:%M}-{local_end:%H:%M}"


def format_minutes(minutes: int) -> str:
    """Durata pentru mesaje: `30 min`, `2 h`, `1 h 30 min`."""
    hours, rest = divmod(minutes, MINUTES_PER_HOUR)
    if hours == 0:
        return f"{rest} min"
    return f"{hours} h" if rest == 0 else f"{hours} h {rest} min"


def format_hours(hours: Decimal) -> str:
    """Orele pentru mesaje, fără zecimale inutile: `60`, `1.5`."""
    return f"{hours.normalize():f}"


class ReservationService:
    """Regulile de business pentru rezervările unui utilizator (KAN-77, KAN-78).

    Utilizatorul curent este cel din token-ul de acces (KAN-66). Drepturile urmează
    `rrm-api.yaml`: lista proprie o văd `STUDENT` și `RESEARCHER`, detaliile unei rezervări
    solicitantul, coordonatorul echipei proiectului, administratorul resursei și
    `SYSTEM_ADMIN`, iar rezervarea o anulează doar solicitantul și coordonatorul; altfel 403
    `ACCESS_DENIED`.

    Args:
        repository: Accesul la rezervările din baza de date.
        current_user_id: Id-ul utilizatorului care face cererea.
        notifications: Notification Service pentru coordonator (KAN-75); fără el, crearea
            unei cereri nu trimite notificări.
    """

    def __init__(
        self,
        repository: ReservationRepository,
        current_user_id: int,
        notifications: NotificationService | None = None,
    ) -> None:
        self._repository = repository
        self._current_user_id = current_user_id
        self._notifications = notifications
        self._current_role: Role | None = None

    @property
    def current_user_id(self) -> int:
        """Id-ul utilizatorului în numele căruia se face cererea."""
        return self._current_user_id

    def list_my_reservations(
        self, reservation_filter: ReservationFilter, page: int, size: int
    ) -> ReservationSummaryPage:
        """Întoarce o pagină din rezervările utilizatorului curent."""
        if self._role() not in REQUESTER_ROLES:
            raise ForbiddenError("Doar studenții și cercetătorii au rezervări proprii.")
        items, total = self._repository.find_page(reservation_filter, page, size)
        return ReservationSummaryPage(
            content=[ReservationSummary.model_validate(item) for item in items],
            page=PageMeta(
                page=page,
                size=size,
                total_elements=total,
                total_pages=math.ceil(total / size),
            ),
        )

    def get_reservation(self, reservation_id: int) -> ReservationOut:
        """Întoarce detaliile rezervării, 404 dacă nu există sau 403 fără drept de acces."""
        reservation = self._get_or_raise(reservation_id)
        if not self._can_view(reservation):
            raise ForbiddenError("Nu ai acces la această rezervare.")
        return self._to_out(reservation)

    def get_calendar(self, resource_id: int, start: datetime, end: datetime) -> ResourceCalendar:
        """Întoarce intervalele ocupate ale resursei în `[start, end)`, ordonate după început.

        Rezervările altor utilizatori apar fără id; `PENDING_ADMIN` apare ca `PENDING`.
        """
        resource = self._repository.find_resource(resource_id)
        if resource is None:
            raise NotFoundError(f"Resursa {resource_id} nu există.")
        entries = [
            self._reservation_entry(reservation)
            for reservation in self._repository.find_blocking_reservations(resource_id, start, end)
        ]
        entries += [
            CalendarEntry(
                start=block.start_at,
                # O mentenanță fără sfârșit ocupă tot restul intervalului cerut.
                end=block.end_at or end,
                type=CalendarEntryType.MAINTENANCE,
                own=False,
            )
            for block in self._repository.find_blocking_maintenance(resource_id, start, end)
        ]
        entries.sort(key=lambda entry: (entry.start, entry.end))
        return ResourceCalendar(
            resource=ResourceRef.model_validate(resource),
            start=start,
            end=end,
            rules=UsageRuleSummary.model_validate(resource.usage_rule),
            entries=entries,
        )

    def get_lab_calendar(
        self, location: str, category_id: int | None, start: datetime, end: datetime
    ) -> LabCalendar:
        """Calendarul fiecărei resurse din laborator, unul lângă altul (KAN-224).

        Pentru fiecare resursă se folosește aceeași logică de ocupare ca în `get_calendar`.
        """
        return LabCalendar(
            location=location,
            start=start,
            end=end,
            resources=[
                self.get_calendar(resource.id, start, end)
                for resource in self._repository.find_lab_resources(location, category_id)
            ],
        )

    def list_alternative_slots(
        self,
        resource_id: int,
        start: datetime,
        end: datetime,
        *,
        include_similar: bool = True,
        limit: int = DEFAULT_ALTERNATIVE_SLOTS,
    ) -> list[AlternativeSlot]:
        """Sloturile libere de aceeași durată, cele mai apropiate de `[start, end)` (KAN-74)."""
        if self._role() not in REQUESTER_ROLES:
            raise ForbiddenError("Doar studenții și cercetătorii pot solicita rezervări.")
        resource = self._repository.find_resource(resource_id)
        if resource is None:
            raise NotFoundError(f"Resursa {resource_id} nu există.")
        return self._alternative_slots(
            resource, start, end, include_similar=include_similar, limit=limit
        )

    def _alternative_slots(
        self,
        resource: Resource,
        start: datetime,
        end: datetime,
        *,
        include_similar: bool = True,
        limit: int = DEFAULT_ALTERNATIVE_SLOTS,
    ) -> list[AlternativeSlot]:
        """Caută din 15 în 15 minute, până la 7 zile înainte și după `start`, doar în viitor.

        Un slot e liber dacă resursa e activă, durata e în limitele ei și intervalul nu atinge
        o rezervare activă (cu pauza resursei) sau o mentenanță neanulată, ca la crearea
        cererii. Resursele se alternează (cel mai apropiat slot al fiecăreia, apoi al doilea),
        ca o resursă similară liberă să nu ascundă sloturile resursei cerute; în cadrul unei
        runde, ordinea e apropierea de `start`, aceeași resursă, începutul mai devreme.
        """
        duration = end - start
        minutes = duration.total_seconds() / SECONDS_PER_MINUTE
        candidates = [resource] if resource.status == ResourceStatus.ACTIVE else []
        if include_similar:
            candidates += [
                similar
                for similar in self._repository.find_similar_resources(resource)
                if self._is_certified_for(similar, end)
            ]
        rules = {candidate.id: _Rules.of(candidate) for candidate in candidates}
        candidates = [
            candidate
            for candidate in candidates
            if rules[candidate.id].min_duration_minutes
            <= minutes
            <= rules[candidate.id].max_duration_minutes
        ]
        if not candidates:
            return []
        now = datetime.now(UTC)
        margin = timedelta(
            minutes=max(rules[candidate.id].break_between_minutes for candidate in candidates)
        )
        busy = self._repository.busy_intervals(
            [candidate.id for candidate in candidates],
            _shifted(start, -(SLOT_SEARCH_WINDOW + margin)),
            _shifted(end, SLOT_SEARCH_WINDOW + margin),
        )
        steps = SLOT_SEARCH_WINDOW // SLOT_STEP
        offsets = sorted(range(-steps, steps + 1), key=lambda step: (abs(step), step))
        found: list[tuple[int, int, bool, int, int, AlternativeSlot]] = []
        for candidate in candidates:
            pause = timedelta(minutes=rules[candidate.id].break_between_minutes)
            blocked = [
                (busy_start - pause, busy_end + pause)
                if is_reservation
                else (busy_start, busy_end)
                for busy_start, busy_end, is_reservation in busy[candidate.id]
            ]
            same_resource = candidate.id == resource.id
            found_here = 0
            for step in offsets:
                try:
                    slot_start = start + step * SLOT_STEP
                    slot_end = slot_start + duration
                except OverflowError:
                    # Lângă anii 1 și 9999, sloturile din afara calendarului nu există.
                    continue
                if slot_start < now or any(
                    busy_start < slot_end and busy_end > slot_start
                    for busy_start, busy_end in blocked
                ):
                    continue
                slot = AlternativeSlot(
                    resource=ResourceRef.model_validate(candidate),
                    start=slot_start,
                    end=slot_end,
                    same_resource=same_resource,
                )
                found.append((found_here, abs(step), not same_resource, step, candidate.id, slot))
                found_here += 1
                if found_here == limit:
                    break
        found.sort(key=lambda item: item[:5])
        return [item[5] for item in found[:limit]]

    def _is_certified_for(self, resource: Resource, end: datetime) -> bool:
        """Dacă utilizatorul curent are certificarea cerută de resursă, valabilă până la `end`."""
        required = _Rules.of(resource).required_certification_level
        if required is None:
            return True
        valid_on = _last_day(end, datetime.now(UTC))
        level = self._repository.certification_level(self._current_user_id, resource.id, valid_on)
        return level is not None and level >= required

    def _slot_conflict(
        self, resource: Resource, request: ReservationCreateRequest
    ) -> SlotUnavailableError:
        """Eroarea 409 pentru intervalul ocupat, cu sloturile alternative."""
        slots = self._alternative_slots(resource, request.start, request.end)
        return SlotUnavailableError(
            self._slot_taken(request),
            [slot.model_dump(mode="json", by_alias=True) for slot in slots],
        )

    def _reservation_entry(self, reservation: Reservation) -> CalendarEntry:
        own = self._is_requester(reservation)
        if reservation.status == ReservationStatus.PENDING_ADMIN:
            entry_type = CalendarEntryType.PENDING
        else:
            entry_type = CalendarEntryType(reservation.status)
        return CalendarEntry(
            start=reservation.start_at,
            end=reservation.end_at,
            type=entry_type,
            own=own,
            reservation_id=reservation.id if own else None,
        )

    def cancel_reservation(self, reservation_id: int, reason: str | None) -> ReservationOut:
        """Anulează o cerere în așteptare sau o rezervare confirmată (KAN-78).

        Anularea se face doar înainte de începutul intervalului (422 `INTERVAL_IN_PAST`,
        KAN-249): după aceea, o rezervare confirmată fără check-in o închide jobul ca
        neprezentare (`AUTO_CANCELLED`), ca evidența neprezentărilor să nu poată fi ocolită.

        Intervalul se eliberează și orele unei rezervări confirmate revin în bugetul
        proiectului singure: constrângerea de suprapunere și vederea `project_budgets` iau în
        calcul doar rezervările active. Aprobatorii implicați primesc o notificare.
        """
        reservation = self._get_or_raise(reservation_id, for_update=True)
        if not (self._is_requester(reservation) or self._is_coordinator(reservation)):
            raise ForbiddenError(
                "Doar solicitantul și coordonatorul echipei pot anula rezervarea."
            )
        if reservation.status not in CANCELLABLE_STATUSES:
            raise ConflictError(
                "INVALID_STATE",
                f"Rezervarea are statusul {reservation.status} și nu mai poate fi anulată.",
            )
        if reservation.start_at <= datetime.now(UTC):
            raise BusinessRuleError(
                "INTERVAL_IN_PAST",
                "Intervalul rezervării a început deja, deci nu mai poate fi anulată.",
            )
        approvers = self._approvers_to_notify(reservation)
        # Numele celui care anulează se citește o singură dată, pentru toate notificările.
        canceller = self._repository.find_user(self._current_user_id)
        canceller_name = canceller.name if canceller else None
        reservation.status = ReservationStatus.CANCELLED
        reservation.cancelled_at = datetime.now(UTC)
        reservation.cancelled_by_id = self._current_user_id
        reservation.cancel_reason = reason or None
        self._repository.add_notifications(
            [
                self._cancellation_notice(reservation, approver_id, canceller_name)
                for approver_id in approvers
            ]
        )
        self._repository.commit_and_refresh(reservation)
        return self._to_out(reservation)

    def check_in(
        self, reservation_id: int, method: CheckInMethod, qr_code: str | None
    ) -> ReservationOut:
        """Începe rezervarea confirmată: `CONFIRMED` devine `IN_PROGRESS` (KAN-79).

        Check-in-ul se face de la începutul intervalului până la termenul din regulile
        resursei, din aplicație (`WEB`) sau cu codul QR de pe resursă (`QR`).
        """
        if method == CheckInMethod.QR and not qr_code:
            raise ValidationFailedError(
                [FieldError(field="qrCode", message="Codul QR este obligatoriu pentru metoda QR.")]
            )
        reservation = self._get_or_raise(reservation_id, for_update=True)
        if not self._is_requester(reservation):
            raise ForbiddenError("Doar solicitantul poate face check-in.")
        if reservation.status != ReservationStatus.CONFIRMED:
            raise ConflictError(
                "INVALID_STATE",
                f"Rezervarea are statusul {reservation.status} și nu permite check-in.",
            )
        now = datetime.now(UTC)
        if now < reservation.start_at:
            start = reservation.start_at.astimezone(LOCAL_TIMEZONE)
            raise BusinessRuleError(
                "CHECK_IN_TOO_EARLY", f"Check-in-ul se poate face de la {start:%d.%m.%Y, %H:%M}."
            )
        if now > reservation.check_in_deadline:
            deadline = reservation.check_in_deadline.astimezone(LOCAL_TIMEZONE)
            raise BusinessRuleError(
                "CHECK_IN_EXPIRED", f"Termenul de check-in a trecut la {deadline:%H:%M}."
            )
        if method == CheckInMethod.QR and not compare_digest(
            qr_code or "", reservation.resource.check_in_qr_code
        ):
            raise BusinessRuleError("INVALID_QR_CODE", "Codul QR nu este al resursei rezervate.")
        reservation.status = ReservationStatus.IN_PROGRESS
        reservation.check_in_at = now
        reservation.check_in_method = method
        self._repository.commit_and_refresh(reservation)
        return self._to_out(reservation)

    def check_out(self, reservation_id: int) -> ReservationOut:
        """Încheie rezervarea în desfășurare: `IN_PROGRESS` devine `COMPLETED` (KAN-79).

        Restul intervalului se eliberează singur: o rezervare încheiată nu mai ocupă resursa.
        """
        reservation = self._get_or_raise(reservation_id, for_update=True)
        if not self._is_requester(reservation):
            raise ForbiddenError("Doar solicitantul poate face check-out.")
        if reservation.status != ReservationStatus.IN_PROGRESS:
            raise ConflictError(
                "INVALID_STATE",
                f"Rezervarea are statusul {reservation.status} și nu permite check-out.",
            )
        reservation.status = ReservationStatus.COMPLETED
        reservation.check_out_at = min(datetime.now(UTC), reservation.end_at)
        self._repository.commit_and_refresh(reservation)
        return self._to_out(reservation)

    def create_reservation(self, request: ReservationCreateRequest) -> ReservationOut:
        """Creează cererea de rezervare după regulile resursei (KAN-73).

        Verificările merg în ordinea: starea resursei, intervalul din trecut, durata, cât de
        departe în viitor începe (`reservations.maxAdvanceDays`), suprapunerea (409
        `SLOT_UNAVAILABLE`, înaintea pauzei), pauza față de rezervările active, certificarea,
        apartenența la echipa proiectului și bugetul. Cererea devine `CONFIRMED` dacă resursa are
        fluxul `AUTO` sau solicitantul coordonează echipa proiectului; altfel rămâne `PENDING`.
        """
        if self._role() not in REQUESTER_ROLES:
            raise ForbiddenError("Doar studenții și cercetătorii pot solicita rezervări.")
        resource = self._repository.find_resource(request.resource_id, for_update=True)
        if resource is None:
            raise NotFoundError(f"Resursa {request.resource_id} nu există.")
        project = self._repository.find_project(request.project_id, for_update=True)
        if project is None:
            raise NotFoundError(f"Proiectul {request.project_id} nu există.")
        rules = _Rules.of(resource)
        now = datetime.now(UTC)
        self._check_resource_and_duration(resource, rules, request, now)
        self._check_horizon(request, now)
        self._check_availability(resource, rules, request)
        self._check_certification(resource, rules, request, now)
        coordinator_id = project.team.coordinator_id
        try:
            self._check_project(project, request, now)
        except BusinessRuleError as error:
            if error.code == "BUDGET_EXCEEDED":
                self._notify_budget_exceeded(coordinator_id, resource, project, request)
            raise
        confirmed = resource.approval_flow == ApprovalFlow.AUTO or (
            coordinator_id == self._current_user_id
        )
        reservation = Reservation(
            resource_id=resource.id,
            requester_id=self._current_user_id,
            project_id=project.id,
            start_at=request.start,
            end_at=request.end,
            purpose=request.purpose,
            status=ReservationStatus.CONFIRMED if confirmed else ReservationStatus.PENDING,
            approval_flow=resource.approval_flow,
            check_in_deadline=min(
                request.start + timedelta(minutes=rules.check_in_deadline_minutes), request.end
            ),
        )
        try:
            self._repository.add_and_flush(reservation)
        except OverlapError as error:
            raise self._slot_conflict(resource, request) from error
        if not confirmed and self._notifications is not None:
            self._notifications.notify(
                coordinator_id,
                NotificationType.APPROVAL_REQUIRED,
                f"Cerere nouă: {resource.name}",
                f"{self._requester_name()} a cerut {resource.name} pe "
                f"{_interval(request.start, request.end)}, pentru proiectul {project.title}.",
                reservation_id=reservation.id,
                email=True,
            )
        self._repository.commit_and_refresh(reservation)
        return self._to_out(reservation)

    def _notify_budget_exceeded(
        self,
        coordinator_id: int,
        resource: Resource,
        project: Project,
        request: ReservationCreateRequest,
    ) -> None:
        """Anunță coordonatorul că bugetul proiectului nu mai acoperă cererea respinsă (KAN-75).

        Cererea nu se salvează: tranzacția ei se anulează (eliberând resursa blocată), iar
        notificarea se salvează separat. Coordonatorul care cere el însuși vede deja eroarea.
        Un răspuns de eroare nu rulează sarcinile de fundal, așa că e-mailul îl trimite jobul
        de reîncercare, la următoarea rulare.
        """
        if self._notifications is None or coordinator_id == self._current_user_id:
            return
        title = f"Buget depășit: {project.title}"
        body = (
            f"{self._requester_name()} a cerut {resource.name} pe "
            f"{_interval(request.start, request.end)}, dar bugetul proiectului {project.title} "
            "nu mai acoperă cererea."
        )
        self._repository.rollback()
        self._notifications.notify(
            coordinator_id, NotificationType.BUDGET_EXCEEDED, title, body, email=True
        )
        self._repository.commit()

    def _requester_name(self) -> str:
        user = self._repository.find_user(self._current_user_id)
        return user.name if user is not None else f"Utilizatorul {self._current_user_id}"

    @staticmethod
    def _check_resource_and_duration(
        resource: Resource, rules: _Rules, request: ReservationCreateRequest, now: datetime
    ) -> None:
        if resource.status != "ACTIVE":
            raise BusinessRuleError(
                "RESOURCE_NOT_ACTIVE", "Resursa nu este activă și nu poate fi rezervată acum."
            )
        if request.start < now:
            raise BusinessRuleError(
                "INTERVAL_IN_PAST", "Intervalul a început deja; alege unul din viitor."
            )
        minutes = (request.end - request.start).total_seconds() / SECONDS_PER_MINUTE
        if not rules.min_duration_minutes <= minutes <= rules.max_duration_minutes:
            raise BusinessRuleError(
                "DURATION_OUT_OF_RANGE",
                f"Durata trebuie să fie între {format_minutes(rules.min_duration_minutes)} "
                f"și {format_minutes(rules.max_duration_minutes)}.",
            )

    def _check_horizon(self, request: ReservationCreateRequest, now: datetime) -> None:
        """Cererea începe în cel mult `reservations.maxAdvanceDays` zile de acum (KAN-244).

        Fără limită, o resursă și orele din bugetul proiectului ar putea fi ocupate pe ani
        întregi înainte.
        """
        days = self._repository.max_advance_days()
        if request.start > now + timedelta(days=days):
            last_day = (now + timedelta(days=days)).astimezone(LOCAL_TIMEZONE)
            raise BusinessRuleError(
                "INTERVAL_TOO_FAR",
                f"Rezervările se pot face cu cel mult {days} de zile înainte, adică până pe "
                f"{last_day:%d.%m.%Y}.",
            )

    def _check_availability(
        self, resource: Resource, rules: _Rules, request: ReservationCreateRequest
    ) -> None:
        if self._repository.overlaps_reservation(
            resource.id, request.start, request.end
        ) or self._repository.overlaps_maintenance(resource.id, request.start, request.end):
            raise self._slot_conflict(resource, request)
        pause = rules.break_between_minutes
        if pause > 0 and self._repository.overlaps_reservation(
            resource.id, request.start, request.end, margin_minutes=pause
        ):
            raise BusinessRuleError(
                "BREAK_NOT_RESPECTED",
                f"Între rezervări trebuie o pauză de cel puțin {format_minutes(pause)}.",
            )

    def _check_certification(
        self, resource: Resource, rules: _Rules, request: ReservationCreateRequest, now: datetime
    ) -> None:
        required = rules.required_certification_level
        if required is None:
            return
        valid_on = _last_day(request.end, now)
        level = self._repository.certification_level(self._current_user_id, resource.id, valid_on)
        if level is None or level < required:
            has = "nu ai o certificare validă" if level is None else f"ai nivelul {level}"
            raise BusinessRuleError(
                "CERTIFICATION_MISSING",
                f"Resursa cere certificarea de nivel {required}, iar tu {has}.",
            )

    def _check_project(
        self, project: Project, request: ReservationCreateRequest, now: datetime
    ) -> None:
        """Solicitantul e în echipa proiectului, iar bugetul acoperă cererea (KAN-242).

        Bugetul liber este cel rămas după rezervările confirmate, minus orele cererilor
        proiectului care așteaptă încă o decizie: altfel, oricâte cereri mici, fiecare sub
        bugetul rămas, ar putea ocupa resursa peste bugetul proiectului.
        """
        if not self._repository.is_team_member(project.team_id, self._current_user_id):
            raise BusinessRuleError(
                "NOT_PROJECT_MEMBER", "Nu faci parte din echipa acestui proiect."
            )
        # Ca în coloana calculată `hours`: orele cu două zecimale.
        seconds = int((request.end - request.start).total_seconds())
        hours = (Decimal(seconds) / SECONDS_PER_HOUR).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        remaining = self._repository.remaining_hours(project.id)
        pending = self._repository.pending_hours(project.id, now)
        if hours > remaining - pending:
            reserved = (
                f", din care {format_hours(pending)} h sunt cerute deja în cereri care așteaptă "
                "aprobarea"
                if pending > 0
                else ""
            )
            raise BusinessRuleError(
                "BUDGET_EXCEEDED",
                f"Proiectul mai are {format_hours(remaining)} h din buget{reserved}, "
                f"iar cererea are {format_hours(hours)} h.",
            )

    @staticmethod
    def _slot_taken(request: ReservationCreateRequest) -> str:
        start = request.start.astimezone(LOCAL_TIMEZONE)
        end = request.end.astimezone(LOCAL_TIMEZONE)
        return f"Intervalul {start:%d.%m.%Y, %H:%M}-{end:%H:%M} nu mai este liber."

    def _approvers_to_notify(self, reservation: Reservation) -> list[int]:
        """Aprobatorii care au decis deja și cel a cărui decizie se aștepta.

        Cel care anulează nu se notifică pe sine.
        """
        approver_ids = [approval.approver_id for approval in reservation.approvals]
        if reservation.status == ReservationStatus.PENDING:
            approver_ids.append(reservation.project.team.coordinator_id)
        elif reservation.status == ReservationStatus.PENDING_ADMIN:
            approver_ids.append(reservation.resource.administrator_id)
        return [
            approver_id
            for approver_id in dict.fromkeys(approver_ids)
            if approver_id != self._current_user_id
        ]

    @staticmethod
    def _cancellation_notice(
        reservation: Reservation, recipient_id: int, canceller_name: str | None
    ) -> Notification:
        start = reservation.start_at.astimezone(LOCAL_TIMEZONE)
        end = reservation.end_at.astimezone(LOCAL_TIMEZONE)
        body = (
            f"Rezervarea pentru {reservation.resource.name} din {start:%d.%m.%Y}, "
            f"{start:%H:%M}-{end:%H:%M} (solicitant: {reservation.requester.name}) "
            f"a fost anulată{f' de {canceller_name}' if canceller_name else ''}."
        )
        if reservation.cancel_reason:
            body += f" Motiv: {reservation.cancel_reason}"
        return Notification(
            recipient_id=recipient_id,
            channel=NotificationChannel.IN_APP,
            type=NotificationType.RESERVATION_CANCELLED,
            title=f"Rezervare anulată: {reservation.resource.name}",
            body=body,
            reservation_id=reservation.id,
        )

    def _get_or_raise(self, reservation_id: int, *, for_update: bool = False) -> Reservation:
        if for_update:
            reservation = self._repository.find_by_id_for_update(reservation_id)
        else:
            reservation = self._repository.find_by_id(reservation_id)
        if reservation is None:
            raise NotFoundError(f"Rezervarea {reservation_id} nu există.")
        return reservation

    def _can_view(self, reservation: Reservation) -> bool:
        return (
            self._is_requester(reservation)
            or self._is_coordinator(reservation)
            or reservation.resource.administrator_id == self._current_user_id
            or self._role() == Role.SYSTEM_ADMIN
        )

    def _is_requester(self, reservation: Reservation) -> bool:
        return reservation.requester_id == self._current_user_id

    def _is_coordinator(self, reservation: Reservation) -> bool:
        """Dacă utilizatorul curent coordonează echipa proiectului rezervării."""
        return reservation.project.team.coordinator_id == self._current_user_id

    def _role(self) -> Role | None:
        """Rolul utilizatorului curent, citit o singură dată pe cerere."""
        if self._current_role is None:
            user = self._repository.find_user(self._current_user_id)
            self._current_role = Role(user.role) if user is not None else None
        return self._current_role

    @staticmethod
    def _to_out(reservation: Reservation) -> ReservationOut:
        out = ReservationOut.model_validate(reservation)
        if reservation.cancelled_at is not None:
            cancelled_by = reservation.cancelled_by
            out.cancellation = Cancellation(
                cancelled_at=reservation.cancelled_at,
                cancelled_by=UserRef.model_validate(cancelled_by) if cancelled_by else None,
                reason=reservation.cancel_reason,
            )
        return out
