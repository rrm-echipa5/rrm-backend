"""Endpoint-urile pentru manualele PDF și pozele resursei (KAN-89, tag-ul Resurse)."""

from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, Path, Request, Response, UploadFile, status
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.db.session import get_session
from app.modules.auth.dependencies import CurrentUser
from app.modules.resources.file_service import (
    MAX_FILE_BYTES,
    ResourceFileService,
    UploadedFile,
)
from app.modules.resources.repository import ResourceRepository
from app.modules.resources.router import PROBLEM_RESPONSES, ResourceId
from app.modules.resources.schemas import ResourceFileOut, ResourceFileType
from app.modules.resources.storage import FileStorage, get_file_storage

router = APIRouter(tags=["Resurse"])

FileId = Annotated[int, Path(ge=1, description="Identificatorul fișierului.")]


def get_resource_file_service(
    session: Annotated[Session, Depends(get_session)],
    storage: Annotated[FileStorage, Depends(get_file_storage)],
    user: CurrentUser,
) -> ResourceFileService:
    """Serviciul de fișiere pentru utilizatorul autentificat (fără token valid: 401)."""
    return ResourceFileService(ResourceRepository(session), storage, user.id)


Service = Annotated[ResourceFileService, Depends(get_resource_file_service)]


@router.get("/resources/{resource_id}/files", responses=PROBLEM_RESPONSES)
def list_resource_files(resource_id: ResourceId, service: Service) -> list[ResourceFileOut]:
    """Manualele PDF și pozele resursei, afișate în fișa resursei."""
    return service.list_files(resource_id)


@router.post(
    "/resources/{resource_id}/files",
    status_code=status.HTTP_201_CREATED,
    responses=PROBLEM_RESPONSES,
)
def upload_resource_file(  # noqa: PLR0913 - câmpurile formularului multipart din rrm-api.yaml
    resource_id: ResourceId,
    file: Annotated[UploadFile, File(description="PDF pentru manual; JPEG, PNG sau WebP.")],
    file_type: Annotated[ResourceFileType, Form(alias="type")],
    service: Service,
    request: Request,
    response: Response,
    title: Annotated[str | None, Form(max_length=200)] = None,
) -> ResourceFileOut:
    """Încarcă un manual (PDF) sau o poză (JPEG / PNG / WebP) de cel mult 20 MB.

    Tipul se verifică după conținut, nu după numele sau tipul declarat al fișierului.
    Roluri: administratorul resursei, `SYSTEM_ADMIN`.
    """
    # Se citește cu un octet peste limită, ca un fișier prea mare să fie recunoscut fără să
    # fie ținut întreg în memorie.
    upload = UploadedFile(
        file_name=file.filename or "", content=file.file.read(MAX_FILE_BYTES + 1)
    )
    created = service.upload_file(resource_id, file_type, upload, title)
    response.headers["Location"] = str(
        request.url_for("download_resource_file", resource_id=resource_id, file_id=created.id)
    )
    return created


@router.get(
    "/resources/{resource_id}/files/{file_id}",
    response_class=FileResponse,
    responses={
        **PROBLEM_RESPONSES,
        200: {"content": {"application/octet-stream": {}}, "description": "Conținutul."},
    },
)
def download_resource_file(resource_id: ResourceId, file_id: FileId, service: Service) -> Response:
    """Conținutul fișierului, cu tipul lui (`application/pdf`, `image/jpeg` etc.)."""
    file, path = service.get_file_content(resource_id, file_id)
    return FileResponse(
        path,
        media_type=file.content_type,
        filename=file.file_name,
        content_disposition_type="inline",
        # Browserul nu are voie să ghicească alt tip decât cel validat la încărcare.
        headers={"X-Content-Type-Options": "nosniff"},
    )


@router.delete(
    "/resources/{resource_id}/files/{file_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=PROBLEM_RESPONSES,
)
def delete_resource_file(resource_id: ResourceId, file_id: FileId, service: Service) -> None:
    """Șterge un manual sau o poză. Roluri: administratorul resursei, `SYSTEM_ADMIN`."""
    service.delete_file(resource_id, file_id)
