"""Servirea frontend-ului compilat din backend, pentru pachetul de instalare (KAN-233).

Se activează doar cu `RRM_FRONTEND_DIR`; fără ea, backend-ul servește numai API-ul.
Frontend-ul folosește rutarea din browser (`createBrowserRouter`), deci orice cale care nu e un
fișier din `dist` primește `index.html`, iar React Router alege pagina.
"""

from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from starlette.exceptions import HTTPException as StarletteHTTPException


class FrontendDirError(ValueError):
    """Folderul din `RRM_FRONTEND_DIR` nu conține un frontend compilat."""


def mount_frontend(app: FastAPI, frontend_dir: Path, api_prefix: str) -> None:
    """Adaugă ruta care servește fișierele din `frontend_dir`, după rutele API-ului.

    Args:
        app: Aplicația FastAPI, cu routerele API-ului deja adăugate.
        frontend_dir: Folderul `dist` al frontend-ului, cu `index.html`.
        api_prefix: Prefixul API-ului (de exemplu `/api`); căile de sub el nu primesc
            niciodată `index.html`, ca un endpoint greșit să rămână 404.

    Raises:
        FrontendDirError: Dacă folderul nu are `index.html`.
    """
    root = frontend_dir.resolve()
    index = root / "index.html"
    if not index.is_file():
        message = f"RRM_FRONTEND_DIR={frontend_dir} nu conține index.html (npm run build)."
        raise FrontendDirError(message)
    api_root = api_prefix.strip("/")

    @app.get("/{path:path}", include_in_schema=False)
    def serve_frontend(path: str) -> FileResponse:
        """Întoarce fișierul cerut din `dist` sau `index.html` pentru rutele aplicației."""
        if path == api_root or path.startswith(f"{api_root}/"):
            raise StarletteHTTPException(status_code=404)
        candidate = (root / path).resolve()
        if path and candidate.is_relative_to(root) and candidate.is_file():
            return FileResponse(candidate)
        # index.html se recitește la fiecare cerere, ca o versiune nouă să se vadă imediat;
        # fișierele din assets/ au hash în nume și pot rămâne în cache.
        return FileResponse(index, headers={"Cache-Control": "no-cache"})
