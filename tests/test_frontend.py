from pathlib import Path

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from app.core.errors import register_exception_handlers
from app.core.frontend import FrontendDirError, mount_frontend
from app.main import app as default_app


@pytest.fixture
def dist(tmp_path: Path) -> Path:
    """Un frontend compilat minimal, ca cel produs de `npm run build`."""
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<div id=root></div>", encoding="utf-8")
    (tmp_path / "assets" / "index-abc123.js").write_text("console.log(1)", encoding="utf-8")
    (tmp_path.parent / "secret.txt").write_text("nu se servește", encoding="utf-8")
    return tmp_path


@pytest.fixture
def client(dist: Path) -> TestClient:
    app = FastAPI()
    register_exception_handlers(app)
    api = APIRouter(prefix="/api")

    @api.get("/ping")
    def ping() -> dict[str, str]:
        return {"pong": "ok"}

    app.include_router(api)
    mount_frontend(app, dist, "/api")
    return TestClient(app)


def test_frontend_is_not_served_by_default() -> None:
    response = TestClient(default_app).get("/")

    assert response.status_code == 404


def test_root_and_app_routes_return_index(client: TestClient) -> None:
    for path in ("/", "/resources/3", "/admin/users"):
        response = client.get(path)

        assert response.status_code == 200
        assert response.text == "<div id=root></div>"
        assert response.headers["cache-control"] == "no-cache"


def test_static_files_are_served(client: TestClient) -> None:
    response = client.get("/assets/index-abc123.js")

    assert response.status_code == 200
    assert response.text == "console.log(1)"


def test_api_routes_win_and_unknown_api_paths_stay_404(client: TestClient) -> None:
    assert client.get("/api/ping").json() == {"pong": "ok"}
    assert client.get("/api/nu-exista").status_code == 404
    assert client.get("/api").status_code == 404


def test_files_outside_dist_are_not_served(client: TestClient) -> None:
    response = client.get("/..%2Fsecret.txt")

    assert "nu se servește" not in response.text


def test_missing_index_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(FrontendDirError):
        mount_frontend(FastAPI(), tmp_path, "/api")
