from collections.abc import Callable
from io import BytesIO
from zipfile import ZipFile

from fastapi.testclient import TestClient

from app.modules.reports.exporters import PDF_MEDIA_TYPE, XLSX_MEDIA_TYPE

NOV_FROM = "2026-11-01T00:00:00+02:00"
NOV_TO = "2026-12-01T00:00:00+02:00"


def test_resource_usage_xlsx_export_has_headers_numeric_cells_and_filename(
    client: TestClient, as_user: Callable[[int], None]
) -> None:
    as_user(1)
    response = client.get(
        "/api/reports/resource-usage",
        params={"from": NOV_FROM, "to": NOV_TO, "format": "xlsx"},
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith(XLSX_MEDIA_TYPE)
    assert response.headers["content-disposition"] == (
        'attachment; filename="rrm-utilizare-2026-11.xlsx"'
    )

    with ZipFile(BytesIO(response.content)) as archive:
        names = set(archive.namelist())
        assert {
            "[Content_Types].xml",
            "xl/workbook.xml",
            "xl/styles.xml",
            "xl/worksheets/sheet1.xml",
        } <= names
        styles = archive.read("xl/styles.xml").decode("utf-8")
        assert 'formatCode="0.0"' in styles
        sheet = archive.read("xl/worksheets/sheet1.xml").decode("utf-8")
        assert "Microscop electronic SEM" in sheet
        assert "<v>16.0</v>" in sheet
        assert "<v>677.0</v>" in sheet


def test_project_hours_xlsx_and_pdf_export(
    client: TestClient, as_user: Callable[[int], None]
) -> None:
    as_user(1)
    xlsx_resp = client.get(
        "/api/reports/project-hours",
        params={"from": NOV_FROM, "to": NOV_TO, "format": "xlsx"},
    )
    assert xlsx_resp.status_code == 200
    assert xlsx_resp.headers["content-disposition"] == (
        'attachment; filename="rrm-ore-proiecte-2026-11.xlsx"'
    )
    with ZipFile(BytesIO(xlsx_resp.content)) as archive:
        sheet = archive.read("xl/worksheets/sheet1.xml").decode("utf-8")
        assert "Nanostructuri pentru senzori de gaz" in sheet
        assert "<v>4.0</v>" in sheet

    pdf_resp = client.get(
        "/api/reports/project-hours",
        params={"from": NOV_FROM, "to": NOV_TO, "format": "pdf"},
    )
    assert pdf_resp.status_code == 200
    assert pdf_resp.headers["content-type"].startswith(PDF_MEDIA_TYPE)
    assert pdf_resp.headers["content-disposition"] == (
        'attachment; filename="rrm-ore-proiecte-2026-11.pdf"'
    )
    assert pdf_resp.content.startswith(b"%PDF-1.4")
    assert b"%%EOF" in pdf_resp.content
    assert b"/Scommaaccent" in pdf_resp.content
    assert b"<0219>" in pdf_resp.content


def test_unknown_export_format_returns_400(
    client: TestClient, as_user: Callable[[int], None]
) -> None:
    as_user(1)
    response = client.get(
        "/api/reports/resource-usage",
        params={"from": NOV_FROM, "to": NOV_TO, "format": "csv"},
    )
    assert response.status_code == 400
    assert response.json()["code"] == "VALIDATION_FAILED"
