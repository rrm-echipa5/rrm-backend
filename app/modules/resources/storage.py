"""Stocarea de fișiere din diagrama de componente 5.3, pentru manualele și pozele resurselor.

În MVP, fișierele stau într-un folder local configurat prin `RRM_FILE_STORAGE_DIR`; cheia
fiecărui fișier (`storage_key` din `resource_files`) este calea lui relativă la acel folder.
"""

from pathlib import Path

from app.core.config import get_settings


class FileStorage:
    """Salvează, găsește și șterge fișiere într-un folder local.

    Args:
        root: Folderul stocării; se creează la prima salvare.
    """

    def __init__(self, root: Path) -> None:
        self._root = root.resolve()

    def save(self, key: str, content: bytes) -> None:
        """Scrie conținutul sub cheia dată, înlocuind un fișier existent."""
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)

    def find(self, key: str) -> Path | None:
        """Întoarce calea fișierului cu cheia dată sau `None` dacă nu mai există."""
        path = self._path(key)
        return path if path.is_file() else None

    def delete(self, key: str) -> None:
        """Șterge fișierul cu cheia dată; un fișier deja lipsă nu e o eroare."""
        self._path(key).unlink(missing_ok=True)

    def _path(self, key: str) -> Path:
        # Cheile le generează serviciul, dar verificarea împiedică o cheie de tipul
        # `../../etc/passwd` să iasă din folderul stocării.
        path = (self._root / key).resolve()
        if not path.is_relative_to(self._root):
            raise ValueError(f"Cheia {key!r} iese din folderul stocării.")
        return path


def get_file_storage() -> FileStorage:
    """Stocarea configurată prin `RRM_FILE_STORAGE_DIR` (dependență FastAPI)."""
    return FileStorage(get_settings().file_storage_dir)
