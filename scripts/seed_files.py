"""Copiază în stocare fișierele de exemplu ale datelor de test (KAN-254).

`db/seed.sql` adaugă în `resource_files` manualul și poza Microscopului SEM și procedura
Raman; conținutul lor e în `db/seed-files/`, cu aceeași cale ca `storage_key`. Fișierele deja
prezente în stocare nu se suprascriu.

Utilizare:
    uv run python -m scripts.seed_files
"""

import sys
from pathlib import Path

from app.modules.resources.storage import FileStorage, get_file_storage

SEED_FILES_DIR = Path(__file__).resolve().parent.parent / "db" / "seed-files"


def copy_seed_files(source: Path, storage: FileStorage) -> list[str]:
    """Copiază fișierele din `source` care lipsesc din stocare; întoarce cheile copiate."""
    copied = []
    for path in sorted(source.rglob("*")):
        if not path.is_file():
            continue
        key = path.relative_to(source).as_posix()
        if storage.find(key) is None:
            storage.save(key, path.read_bytes())
            copied.append(key)
    return copied


def main() -> int:
    """Punctul de intrare din linia de comandă."""
    copied = copy_seed_files(SEED_FILES_DIR, get_file_storage())
    sys.stdout.write(f"Fișiere copiate în stocare: {len(copied)}\n")
    for key in copied:
        sys.stdout.write(f"  {key}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
