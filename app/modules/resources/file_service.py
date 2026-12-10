"""Manualele PDF și pozele resursei (KAN-89): încărcare, listare, descărcare și ștergere."""

import re
import uuid
from dataclasses import dataclass
from pathlib import Path

from app.core.config import get_settings
from app.core.errors import FieldError, ForbiddenError, NotFoundError, ValidationFailedError
from app.modules.resources.models import Resource, ResourceFile
from app.modules.resources.repository import ResourceRepository
from app.modules.resources.schemas import ResourceFileOut, ResourceFileType
from app.modules.resources.storage import FileStorage
from app.modules.users.models import Role

# Dimensiunea maximă a unui fișier, aceeași ca în constrângerea din `resource_files`.
MAX_FILE_BYTES = 20 * 1024 * 1024

# Tipurile acceptate pentru fiecare fel de fișier, cu extensia folosită în stocare.
ALLOWED_CONTENT_TYPES: dict[ResourceFileType, dict[str, str]] = {
    ResourceFileType.MANUAL: {"application/pdf": ".pdf"},
    ResourceFileType.PHOTO: {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"},
}

ALLOWED_DESCRIPTION = {
    ResourceFileType.MANUAL: "PDF",
    ResourceFileType.PHOTO: "JPEG, PNG sau WebP",
}

# Primii octeți ai formatelor acceptate (WebP are semnătura în două bucăți, tratată separat).
FILE_SIGNATURES = (
    (b"%PDF-", "application/pdf"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"\x89PNG\r\n\x1a\n", "image/png"),
)

MAX_FILE_NAME_LENGTH = 255
MAX_TITLE_LENGTH = 200

# Caracterele de control și separatorii nu au ce căuta în numele afișat al fișierului.
UNSAFE_NAME_CHARACTERS = re.compile(r"[\x00-\x1f\x7f]")


@dataclass(frozen=True)
class UploadedFile:
    """Fișierul primit în cererea multipart.

    Args:
        file_name: Numele fișierului trimis de browser.
        content: Conținutul citit, cel mult `MAX_FILE_BYTES + 1` octeți.
    """

    file_name: str
    content: bytes


def detect_content_type(content: bytes) -> str | None:
    """Recunoaște tipul fișierului după primii octeți, nu după ce declară browserul.

    Tipul declarat se poate falsifica ușor (un script trimis ca `application/pdf`), așa că
    se verifică semnătura formatului.
    """
    for signature, content_type in FILE_SIGNATURES:
        if content.startswith(signature):
            return content_type
    if content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return "image/webp"
    return None


def file_url(resource_id: int, file_id: int) -> str:
    """Calea de descărcare a fișierului (`GET /resources/{resourceId}/files/{fileId}`)."""
    return f"{get_settings().api_prefix}/resources/{resource_id}/files/{file_id}"


def to_file_out(file: ResourceFile) -> ResourceFileOut:
    """Transformă metadatele fișierului în schema `ResourceFile` din API."""
    return ResourceFileOut(
        id=file.id,
        type=ResourceFileType(file.type),
        title=file.title,
        file_name=file.file_name,
        content_type=file.content_type,
        size_bytes=file.size_bytes,
        url=file_url(file.resource_id, file.id),
        uploaded_at=file.uploaded_at,
    )


def clean_file_name(raw_name: str, extension: str) -> str:
    """Numele afișat al fișierului: fără cale, fără caractere de control, cel mult 255."""
    name = UNSAFE_NAME_CHARACTERS.sub("", raw_name.replace("\\", "/").rsplit("/", 1)[-1])
    name = name.strip() or f"fisier{extension}"
    if len(name) > MAX_FILE_NAME_LENGTH:
        stem, suffix = Path(name).stem, Path(name).suffix[:20]
        name = stem[: MAX_FILE_NAME_LENGTH - len(suffix)] + suffix
    return name


class ResourceFileService:
    """Regulile pentru fișierele resursei, după `rrm-api.yaml`.

    Lista și descărcarea sunt permise oricărui utilizator autentificat; încărcarea și
    ștergerea doar administratorului resursei și `SYSTEM_ADMIN` (altfel 403).

    Args:
        repository: Accesul la resurse și la metadatele fișierelor.
        storage: Stocarea conținutului fișierelor.
        current_user_id: Id-ul utilizatorului care face cererea.
    """

    def __init__(
        self, repository: ResourceRepository, storage: FileStorage, current_user_id: int
    ) -> None:
        self._repository = repository
        self._storage = storage
        self._current_user_id = current_user_id

    def list_files(self, resource_id: int) -> list[ResourceFileOut]:
        """Întoarce manualele și pozele resursei, în ordinea încărcării."""
        self._get_resource(resource_id)
        return [to_file_out(file) for file in self._repository.list_files(resource_id)]

    def upload_file(
        self,
        resource_id: int,
        file_type: ResourceFileType,
        upload: UploadedFile,
        title: str | None,
    ) -> ResourceFileOut:
        """Validează și salvează fișierul: conținutul în stocare, metadatele în baza de date."""
        resource = self._get_resource(resource_id)
        self._check_can_edit(resource)
        content_type = self._validate(file_type, upload.content)
        extension = ALLOWED_CONTENT_TYPES[file_type][content_type]
        file_name = clean_file_name(upload.file_name, extension)
        file = ResourceFile(
            resource_id=resource_id,
            type=file_type.value,
            title=(title or "").strip()[:MAX_TITLE_LENGTH] or file_name[:MAX_TITLE_LENGTH],
            file_name=file_name,
            content_type=content_type,
            size_bytes=len(upload.content),
            storage_key=f"resources/{resource_id}/{uuid.uuid4().hex}{extension}",
            uploaded_by=self._current_user_id,
        )
        self._storage.save(file.storage_key, upload.content)
        try:
            self._repository.add_file(file)
        except Exception:
            # Fără rândul din baza de date, fișierul din stocare nu ar mai fi găsit niciodată.
            self._storage.delete(file.storage_key)
            raise
        return to_file_out(file)

    def get_file_content(self, resource_id: int, file_id: int) -> tuple[ResourceFile, Path]:
        """Întoarce metadatele și calea conținutului, pentru descărcare."""
        file = self._get_file(resource_id, file_id)
        path = self._storage.find(file.storage_key)
        if path is None:
            raise NotFoundError(f"Conținutul fișierului „{file.file_name}” nu mai este stocat.")
        return file, path

    def delete_file(self, resource_id: int, file_id: int) -> None:
        """Șterge metadatele, apoi conținutul fișierului din stocare."""
        resource = self._get_resource(resource_id)
        self._check_can_edit(resource)
        file = self._get_file(resource_id, file_id)
        storage_key = file.storage_key
        self._repository.delete_file(file)
        self._storage.delete(storage_key)

    def _get_resource(self, resource_id: int) -> Resource:
        resource = self._repository.find_by_id(resource_id)
        if resource is None:
            raise NotFoundError(f"Resursa {resource_id} nu există.")
        return resource

    def _get_file(self, resource_id: int, file_id: int) -> ResourceFile:
        self._get_resource(resource_id)
        file = self._repository.find_file(resource_id, file_id)
        if file is None:
            raise NotFoundError(f"Fișierul {file_id} nu există pentru resursa {resource_id}.")
        return file

    def _check_can_edit(self, resource: Resource) -> None:
        if resource.administrator_id == self._current_user_id:
            return
        user = self._repository.find_user(self._current_user_id)
        if user is None or user.role != Role.SYSTEM_ADMIN:
            raise ForbiddenError("Doar administratorul resursei poate modifica fișierele ei.")

    @staticmethod
    def _validate(file_type: ResourceFileType, content: bytes) -> str:
        if not content:
            raise ValidationFailedError([FieldError(field="file", message="Fișierul este gol.")])
        if len(content) > MAX_FILE_BYTES:
            raise ValidationFailedError(
                [FieldError(field="file", message="Fișierul poate avea cel mult 20 MB.")]
            )
        content_type = detect_content_type(content)
        if content_type not in ALLOWED_CONTENT_TYPES[file_type]:
            raise ValidationFailedError(
                [
                    FieldError(
                        field="file",
                        message=f"Pentru {file_type.value} sunt acceptate doar fișiere "
                        f"{ALLOWED_DESCRIPTION[file_type]}.",
                    )
                ]
            )
        return content_type
