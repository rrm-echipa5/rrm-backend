"""Fișierele de exemplu ale datelor de test există și se copiază în stocare (KAN-254)."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.modules.resources.storage import FileStorage
from scripts.seed_files import SEED_FILES_DIR, copy_seed_files

MAGIC = {"application/pdf": b"%PDF-", "image/jpeg": b"\xff\xd8\xff"}


def test_every_seed_file_has_its_content(db_session: Session) -> None:
    rows = db_session.execute(
        text("SELECT storage_key, content_type, size_bytes FROM resource_files WHERE id <= 3")
    ).all()

    assert len(rows) == 3
    for key, content_type, size in rows:
        content = (SEED_FILES_DIR / key).read_bytes()
        assert len(content) == size, key
        assert content.startswith(MAGIC[content_type]), key


def test_copy_skips_files_already_in_the_storage(tmp_path: Path) -> None:
    storage = FileStorage(tmp_path)
    storage.save("resources/7/sem.jpg", b"poza incarcata din aplicatie")

    copied = copy_seed_files(SEED_FILES_DIR, storage)

    assert copied == ["resources/12/raman.pdf", "resources/7/manual-sem.pdf"]
    assert (tmp_path / "resources/7/sem.jpg").read_bytes() == b"poza incarcata din aplicatie"
    assert copy_seed_files(SEED_FILES_DIR, storage) == []


def test_seed_manual_downloads_after_the_copy(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "file_storage_dir", tmp_path)
    copy_seed_files(SEED_FILES_DIR, FileStorage(tmp_path))

    response = client.get("/api/resources/7/files/1")

    assert response.status_code == 200
    assert response.content == (SEED_FILES_DIR / "resources/7/manual-sem.pdf").read_bytes()
