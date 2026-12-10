from collections.abc import Callable
from io import BytesIO
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from fastapi.testclient import TestClient

from app.modules.reports.exporters import (
    PDF_MEDIA_TYPE,
    XLSX_MEDIA_TYPE,
    Cell,
    ReportTable,
    build_pdf,
    build_xlsx,
)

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


def test_pdf_export_paginates_50_rows_across_multiple_pages() -> None:
    table = ReportTable(
        title="Raport utilizare resurse",
        sheet_name="Utilizare",
        filename_prefix="rrm-utilizare",
        period_label="01.11.2026 00:00 - 01.12.2026 00:00",
        period_slug="2026-11",
        filters_label="Fără filtre suplimentare",
        generated_label="10.12.2026 23:00",
        headers=("Resursă", "Ore"),
        rows=[[Cell(f"Resursa {i}"), Cell(float(i))] for i in range(1, 51)],
        totals=[Cell("Total"), Cell(1275.0)],
    )
    pdf = build_pdf(table)
    assert pdf.startswith(b"%PDF-1.4")
    assert b"/Count 2" in pdf
    assert b"/Kids [6 0 R 8 0 R]" in pdf
    assert pdf.count(b"/Type /Page ") == 2
    assert b"52657375727361203530" in pdf  # "Resursa 50" prezent pe pagina 2


def test_xlsx_export_strips_invalid_xml_control_characters() -> None:
    table = ReportTable(
        title="Raport\x01Test",
        sheet_name="Utilizare",
        filename_prefix="rrm-utilizare",
        period_label="01.11.2026 - 01.12.2026",
        period_slug="2026-11",
        filters_label="None",
        generated_label="10.12.2026",
        headers=("Resursă", "Ore"),
        rows=[[Cell("Microscop\x01\x07SEM"), Cell(2.5)]],
        totals=[Cell("Total"), Cell(2.5)],
    )
    xlsx = build_xlsx(table)
    with ZipFile(BytesIO(xlsx)) as archive:
        xml_bytes = archive.read("xl/worksheets/sheet1.xml")
    root = ET.fromstring(xml_bytes)  # noqa: S314 - XML generat intern în test
    all_text = "".join(root.itertext())
    assert "MicroscopSEM" in all_text
    assert "\x01" not in all_text
