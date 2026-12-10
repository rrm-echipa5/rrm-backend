from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.modules.resources.file_service import MAX_FILE_BYTES, clean_file_name
from app.modules.resources.storage import FileStorage, get_file_storage

SEM_ID = 7  # administrată de Mihai Ionescu; are un manual și o poză în datele de test
HPC_ID = 10  # administrată de Vlad
UNKNOWN_ID = 999_999
SYSTEM_ADMIN_ELENA = 1
STUDENT_ANA = 3

PDF = b"%PDF-1.7\n1 0 obj << /Type /Catalog >> endobj\n%%EOF\n"
JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + bytes(range(256))
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
WEBP = b"RIFF\x24\x00\x00\x00WEBPVP8 " + b"\x00" * 24


@pytest.fixture
def storage(tmp_path: Path, client: TestClient) -> Iterator[Path]:
    """Stocarea de fișiere într-un folder temporar, separat pentru fiecare test."""
    app.dependency_overrides[get_file_storage] = lambda: FileStorage(tmp_path)
    yield tmp_path
    app.dependency_overrides.pop(get_file_storage, None)


def upload(
    client: TestClient,
    content: bytes,
    file_type: str = "MANUAL",
    file_name: str = "manual-imprimanta.pdf",
    resource_id: int = SEM_ID,
    **data: str,
) -> Any:
    return client.post(
        f"/api/resources/{resource_id}/files",
        data={"type": file_type, **data},
        files={"file": (file_name, content, "application/octet-stream")},
    )


def stored_files(root: Path) -> list[Path]:
    return [path for path in root.rglob("*") if path.is_file()]


def test_upload_manual_returns_201_with_location_and_metadata(
    client: TestClient, storage: Path
) -> None:
    response = upload(client, PDF, title="  Manual de utilizare  ")

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["type"] == "MANUAL"
    assert body["title"] == "Manual de utilizare"
    assert body["fileName"] == "manual-imprimanta.pdf"
    assert body["contentType"] == "application/pdf"
    assert body["sizeBytes"] == len(PDF)
    assert body["url"] == f"/api/resources/{SEM_ID}/files/{body['id']}"
    assert response.headers["Location"].endswith(body["url"])
    assert [path.read_bytes() for path in stored_files(storage)] == [PDF]


def test_uploaded_file_downloads_identically_with_its_type(
    client: TestClient, storage: Path
) -> None:
    created = upload(client, JPEG, "PHOTO", "microscop.jpg").json()

    response = client.get(created["url"])

    assert response.status_code == 200
    assert response.content == JPEG
    assert response.headers["content-type"] == "image/jpeg"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert "microscop.jpg" in response.headers["content-disposition"]


def test_uploaded_files_appear_in_list_and_resource_detail(
    client: TestClient, storage: Path
) -> None:
    manual = upload(client, PDF).json()
    photo = upload(client, PNG, "PHOTO", "sem.png").json()

    listed = client.get(f"/api/resources/{SEM_ID}/files").json()
    detail = client.get(f"/api/resources/{SEM_ID}").json()

    # Primele două sunt cele din datele de test (manualul și poza SEM).
    assert [item["id"] for item in listed][-2:] == [manual["id"], photo["id"]]
    assert detail["files"] == listed
    assert listed[0]["title"] == "Manual de utilizare SEM"


@pytest.mark.parametrize(
    ("content", "file_type", "file_name"),
    [
        (PNG, "PHOTO", "poza.png"),
        (WEBP, "PHOTO", "poza.webp"),
        (JPEG, "PHOTO", "poza.jpeg"),
    ],
)
def test_upload_accepts_jpeg_png_and_webp_photos(
    client: TestClient, storage: Path, content: bytes, file_type: str, file_name: str
) -> None:
    response = upload(client, content, file_type, file_name)

    assert response.status_code == 201, response.text


def test_title_defaults_to_file_name(client: TestClient, storage: Path) -> None:
    body = upload(client, PDF, file_name="procedura.pdf").json()

    assert body["title"] == "procedura.pdf"


def test_file_name_keeps_only_the_name_without_path() -> None:
    assert clean_file_name("C:\\Users\\ana\\..\\manual.pdf", ".pdf") == "manual.pdf"
    assert clean_file_name("../../etc/passwd", ".pdf") == "passwd"
    assert clean_file_name("", ".pdf") == "fisier.pdf"
    assert len(clean_file_name("a" * 300 + ".pdf", ".pdf")) == 255


@pytest.mark.parametrize(
    ("content", "file_type", "file_name"),
    [
        # Un script HTML trimis cu numele și tipul unui PDF.
        (b"<script>alert(1)</script>", "MANUAL", "manual.pdf"),
        # O poză nu poate fi încărcată ca manual și nici invers.
        (JPEG, "MANUAL", "manual.pdf"),
        (PDF, "PHOTO", "poza.jpg"),
        (b"GIF89a" + b"\x00" * 10, "PHOTO", "animatie.gif"),
    ],
)
def test_upload_with_wrong_content_type_returns_400(
    client: TestClient, storage: Path, content: bytes, file_type: str, file_name: str
) -> None:
    response = upload(client, content, file_type, file_name)

    assert response.status_code == 400
    assert response.json()["code"] == "VALIDATION_FAILED"
    assert response.json()["errors"][0]["field"] == "file"
    assert stored_files(storage) == []


def test_upload_larger_than_20_mb_returns_400(client: TestClient, storage: Path) -> None:
    content = PDF + b"0" * (MAX_FILE_BYTES - len(PDF) + 1)

    response = upload(client, content)

    assert response.status_code == 400
    assert response.json()["errors"][0]["message"] == "Fișierul poate avea cel mult 20 MB."
    assert stored_files(storage) == []


def test_upload_of_exactly_20_mb_is_accepted(client: TestClient, storage: Path) -> None:
    content = PDF + b"0" * (MAX_FILE_BYTES - len(PDF))

    response = upload(client, content)

    assert response.status_code == 201, response.text
    assert response.json()["sizeBytes"] == MAX_FILE_BYTES


def test_upload_of_empty_file_returns_400(client: TestClient, storage: Path) -> None:
    response = upload(client, b"")

    assert response.status_code == 400
    assert response.json()["errors"][0]["message"] == "Fișierul este gol."


@pytest.mark.parametrize(
    ("data", "field"),
    [({"type": "VIDEO"}, "type"), ({}, "type")],
)
def test_upload_with_invalid_or_missing_type_returns_400(
    client: TestClient, storage: Path, data: dict[str, str], field: str
) -> None:
    response = client.post(
        f"/api/resources/{SEM_ID}/files",
        data=data,
        files={"file": ("manual.pdf", PDF, "application/pdf")},
    )

    assert response.status_code == 400
    assert response.json()["errors"][0]["field"] == field


def test_upload_without_file_returns_400(client: TestClient, storage: Path) -> None:
    response = client.post(f"/api/resources/{SEM_ID}/files", data={"type": "MANUAL"})

    assert response.status_code == 400
    assert response.json()["errors"][0]["field"] == "file"


def test_upload_by_administrator_of_another_resource_returns_403(
    client: TestClient, storage: Path
) -> None:
    response = upload(client, PDF, resource_id=HPC_ID)

    assert response.status_code == 403
    assert response.json()["code"] == "ACCESS_DENIED"
    assert stored_files(storage) == []


def test_student_cannot_upload_but_can_list_and_download(
    client: TestClient, storage: Path, as_user: Callable[[int], None]
) -> None:
    created = upload(client, PDF).json()
    as_user(STUDENT_ANA)

    assert upload(client, PDF).status_code == 403
    assert client.get(f"/api/resources/{SEM_ID}/files").status_code == 200
    assert client.get(created["url"]).content == PDF


def test_system_admin_can_upload_and_delete_any_resource_file(
    client: TestClient, storage: Path, as_user: Callable[[int], None]
) -> None:
    as_user(SYSTEM_ADMIN_ELENA)

    created = upload(client, PDF, resource_id=HPC_ID)
    deleted = client.delete(created.json()["url"])

    assert created.status_code == 201
    assert deleted.status_code == 204


def test_delete_removes_metadata_and_content(client: TestClient, storage: Path) -> None:
    created = upload(client, PDF).json()

    response = client.delete(created["url"])

    assert response.status_code == 204
    assert client.get(created["url"]).status_code == 404
    assert created["id"] not in [
        f["id"] for f in client.get(f"/api/resources/{SEM_ID}/files").json()
    ]
    assert stored_files(storage) == []


def test_student_cannot_delete_file(
    client: TestClient, storage: Path, as_user: Callable[[int], None]
) -> None:
    created = upload(client, PDF).json()
    as_user(STUDENT_ANA)

    response = client.delete(created["url"])

    assert response.status_code == 403
    assert len(stored_files(storage)) == 1


def test_file_of_another_resource_returns_404(
    client: TestClient, storage: Path, as_user: Callable[[int], None]
) -> None:
    created = upload(client, PDF).json()
    as_user(SYSTEM_ADMIN_ELENA)

    assert client.get(f"/api/resources/{HPC_ID}/files/{created['id']}").status_code == 404
    assert client.delete(f"/api/resources/{HPC_ID}/files/{created['id']}").status_code == 404
    assert len(stored_files(storage)) == 1


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", f"/api/resources/{UNKNOWN_ID}/files"),
        ("get", f"/api/resources/{SEM_ID}/files/{UNKNOWN_ID}"),
        ("delete", f"/api/resources/{SEM_ID}/files/{UNKNOWN_ID}"),
    ],
)
def test_unknown_resource_or_file_returns_404(
    client: TestClient, storage: Path, method: str, path: str
) -> None:
    response = client.request(method, path)

    assert response.status_code == 404
    assert response.json()["code"] == "NOT_FOUND"


def test_upload_to_unknown_resource_returns_404(client: TestClient, storage: Path) -> None:
    assert upload(client, PDF, resource_id=UNKNOWN_ID).status_code == 404


def test_download_of_file_missing_from_storage_returns_404(
    client: TestClient, storage: Path
) -> None:
    # Fișierele din datele de test au doar metadate, fără conținut în stocare.
    seeded = client.get(f"/api/resources/{SEM_ID}/files").json()[0]

    response = client.get(seeded["url"])

    assert response.status_code == 404
    assert "nu mai este stocat" in response.json()["detail"]


def test_files_require_authentication(real_auth: TestClient, storage: Path) -> None:
    assert real_auth.get(f"/api/resources/{SEM_ID}/files").status_code == 401
    assert upload(real_auth, PDF).status_code == 401


def test_storage_rejects_keys_outside_its_folder(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="iese din folderul"):
        FileStorage(tmp_path / "stocare").find("../alt-folder/secret.txt")
