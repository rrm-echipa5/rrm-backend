"""Exportul rapoartelor în Excel (.xlsx) și PDF (.pdf) pentru audit (KAN-222).

Generează fișiere OOXML `.xlsx` și `.pdf` 1.4 valide fără pachete terțe noi, cu celule numerice
cu o zecimală pentru ore și mapare completă a diacriticelor românești (`ăâîșțĂÂÎȘȚ`) în PDF.
"""

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from io import BytesIO
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, ZipFile

from app.modules.reports.schemas import ProjectHoursReport, ResourceUsageReport
from app.modules.reservations.service import LOCAL_TIMEZONE

XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
PDF_MEDIA_TYPE = "application/pdf"
PDF_ROWS_PER_PAGE = 30
# Caractere de control nepermise în XML 1.0 (sub 0x20, în afară de tab, LF și CR).
_INVALID_XML_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")

# Stiluri OOXML (`xl/styles.xml`): 0 normal, 1 bold, 2 număr întreg, 3 ore `0.0`, 4 procent `0.0%`.
_STYLE_TEXT = 0
_STYLE_BOLD = 1
_STYLE_INT = 2
_STYLE_HOURS = 3
_STYLE_PERCENT = 4

# Mapare diacritice românești în codare PDF 1-byte (WinAnsi + diferențe pentru ă/Ă/ș/Ș/ț/Ț).
_PDF_EXTRA_BYTES: dict[str, int] = {
    "Ă": 0xC3,
    "ă": 0xE3,
    "Ș": 0xAA,
    "ș": 0xBA,
    "Ş": 0xAA,
    "ş": 0xBA,
    "Ț": 0xDE,
    "ț": 0xFE,
    "Ţ": 0xDE,
    "ţ": 0xFE,
    "\u2013": 0x96,
    "\u2014": 0x97,
    "„": 0x84,
    "”": 0x94,
}


class ReportFormat(StrEnum):
    """Formatele suportate de endpoint-urile de rapoarte."""

    JSON = "json"
    XLSX = "xlsx"
    PDF = "pdf"


@dataclass(frozen=True)
class Cell:
    """O celulă dintr-o foaie Excel: text sau valoare numerică cu formatul ei."""

    value: str | int | float
    style: int = _STYLE_TEXT


@dataclass(frozen=True)
class ReportTable:
    """Reprezentarea tabulară comună pentru exportul Excel și PDF."""

    title: str
    sheet_name: str
    filename_prefix: str
    period_label: str
    period_slug: str
    filters_label: str
    generated_label: str
    headers: tuple[str, ...]
    rows: list[list[Cell]]
    totals: list[Cell]


def _format_local(moment: datetime) -> str:
    return moment.astimezone(LOCAL_TIMEZONE).strftime("%d.%m.%Y %H:%M")


def _period_slug(moment: datetime) -> str:
    return moment.astimezone(LOCAL_TIMEZONE).strftime("%Y-%m")


def _filters_text(filters: dict[str, str | int | None]) -> str:
    active = [f"{key}={val}" for key, val in filters.items() if val is not None]
    return ", ".join(active) if active else "Fără filtre suplimentare"


def resource_usage_table(
    report: ResourceUsageReport, filters: dict[str, str | int | None]
) -> ReportTable:
    """Construiește tabelul de export pentru raportul de utilizare a resurselor."""
    rows = [
        [
            Cell(item.resource_name),
            Cell(item.category_name),
            Cell(item.booked_hours, _STYLE_HOURS),
            Cell(item.maintenance_hours, _STYLE_HOURS),
            Cell(item.available_hours, _STYLE_HOURS),
            Cell(item.utilization_rate, _STYLE_PERCENT),
            Cell(item.confirmed_count, _STYLE_INT),
            Cell(item.no_show_count, _STYLE_INT),
            Cell(item.no_show_rate, _STYLE_PERCENT),
        ]
        for item in report.resources
    ]
    totals = [
        Cell("Total", _STYLE_BOLD),
        Cell(""),
        Cell(report.total_booked_hours, _STYLE_HOURS),
        Cell(round(sum(item.maintenance_hours for item in report.resources), 2), _STYLE_HOURS),
        Cell(report.total_available_hours, _STYLE_HOURS),
        Cell(report.average_utilization_rate, _STYLE_PERCENT),
        Cell(report.total_confirmed_count, _STYLE_INT),
        Cell(report.total_no_show_count, _STYLE_INT),
        Cell(report.overall_no_show_rate, _STYLE_PERCENT),
    ]
    return ReportTable(
        title="Raport utilizare resurse",
        sheet_name="Utilizare resurse",
        filename_prefix="rrm-utilizare",
        period_label=f"{_format_local(report.period_from)} - {_format_local(report.period_to)}",
        period_slug=_period_slug(report.period_from),
        filters_label=_filters_text(filters),
        generated_label=_format_local(datetime.now(UTC)),
        headers=(
            "Resursă",
            "Categorie",
            "Ore rezervate",
            "Ore mentenanță",
            "Ore disponibile",
            "Utilizare",
            "Confirmate",
            "No-show",
            "Rată no-show",
        ),
        rows=rows,
        totals=totals,
    )


def project_hours_table(
    report: ProjectHoursReport, filters: dict[str, str | int | None]
) -> ReportTable:
    """Construiește tabelul de export pentru raportul de ore pe proiecte și echipe."""
    rows: list[list[Cell]] = []
    for team in report.teams:
        for project in team.projects:
            rows.append(
                [
                    Cell(team.team_name),
                    Cell(project.project_title),
                    Cell(project.budget_hours, _STYLE_HOURS),
                    Cell(project.period_hours, _STYLE_HOURS),
                    Cell(project.used_hours, _STYLE_HOURS),
                    Cell(project.remaining_hours, _STYLE_HOURS),
                    Cell(project.reservations_count, _STYLE_INT),
                ]
            )
    total_count = sum(
        project.reservations_count for team in report.teams for project in team.projects
    )
    totals = [
        Cell("Total", _STYLE_BOLD),
        Cell(""),
        Cell(report.total_budget_hours, _STYLE_HOURS),
        Cell(report.total_period_hours, _STYLE_HOURS),
        Cell(report.total_used_hours, _STYLE_HOURS),
        Cell(report.total_remaining_hours, _STYLE_HOURS),
        Cell(total_count, _STYLE_INT),
    ]
    return ReportTable(
        title="Raport ore pe proiecte și echipe",
        sheet_name="Ore proiecte",
        filename_prefix="rrm-ore-proiecte",
        period_label=f"{_format_local(report.period_from)} - {_format_local(report.period_to)}",
        period_slug=_period_slug(report.period_from),
        filters_label=_filters_text(filters),
        generated_label=_format_local(datetime.now(UTC)),
        headers=(
            "Echipă",
            "Proiect",
            "Buget (h)",
            "Ore în perioadă",
            "Ore consumate",
            "Ore rămase",
            "Rezervări",
        ),
        rows=rows,
        totals=totals,
    )


def _col_letter(index: int) -> str:
    letters = ""
    current = index + 1
    while current > 0:
        current, rem = divmod(current - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


def _sanitize_xml_text(value: str) -> str:
    return _INVALID_XML_CHARS.sub("", value)


def _cell_xml(row_num: int, col_idx: int, cell: Cell) -> str:
    ref = f"{_col_letter(col_idx)}{row_num}"
    if isinstance(cell.value, (int, float)) and not isinstance(cell.value, bool):
        return f'<c r="{ref}" s="{cell.style}"><v>{cell.value}</v></c>'
    text_val = escape(_sanitize_xml_text(str(cell.value)))
    return f'<c r="{ref}" t="inlineStr" s="{cell.style}"><is><t>{text_val}</t></is></c>'


def _sheet_xml(table: ReportTable) -> str:
    meta_rows: list[list[Cell]] = [
        [Cell(table.title, _STYLE_BOLD)],
        [Cell(f"Perioadă: {table.period_label}")],
        [Cell(f"Filtre: {table.filters_label}")],
        [Cell(f"Generat la: {table.generated_label}")],
        [],
        [Cell(header, _STYLE_BOLD) for header in table.headers],
        *table.rows,
        table.totals,
    ]
    xml_rows: list[str] = []
    for row_index, row in enumerate(meta_rows, start=1):
        cells = "".join(_cell_xml(row_index, col_i, cell) for col_i, cell in enumerate(row))
        xml_rows.append(f'<row r="{row_index}">{cells}</row>')
    body = "".join(xml_rows)
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f"<sheetData>{body}</sheetData>"
        "</worksheet>"
    )


def build_xlsx(table: ReportTable) -> bytes:
    """Generează un fișier `.xlsx` valid, cu numere ca valori numerice și ore la 1 zecimală."""
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" '
        'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '<Override PartName="/xl/styles.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
        "</Types>"
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/'
        'relationships/officeDocument" '
        'Target="xl/workbook.xml"/>'
        "</Relationships>"
    )
    workbook = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<sheets><sheet name="{escape(table.sheet_name)}" sheetId="1" r:id="rId1"/></sheets>'
        "</workbook>"
    )
    workbook_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
        'Target="worksheets/sheet1.xml"/>'
        '<Relationship Id="rId2" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" '
        'Target="styles.xml"/>'
        "</Relationships>"
    )
    styles = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<numFmts count="2">'
        '<numFmt numFmtId="164" formatCode="0.0"/>'
        '<numFmt numFmtId="165" formatCode="0.0%"/>'
        "</numFmts>"
        '<fonts count="2">'
        '<font><sz val="11"/><name val="Calibri"/></font>'
        '<font><b/><sz val="11"/><name val="Calibri"/></font>'
        "</fonts>"
        '<fills count="1"><fill><patternFill patternType="none"/></fill></fills>'
        '<borders count="1"><border/></borders>'
        '<cellStyleXfs count="1">'
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="0"/>'
        "</cellStyleXfs>"
        '<cellXfs count="5">'
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
        '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>'
        '<xf numFmtId="1" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
        '<xf numFmtId="164" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
        '<xf numFmtId="165" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
        "</cellXfs>"
        "</styleSheet>"
    )
    buf = BytesIO()
    with ZipFile(buf, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", content_types)
        archive.writestr("_rels/.rels", root_rels)
        archive.writestr("xl/workbook.xml", workbook)
        archive.writestr("xl/_rels/workbook.xml.rels", workbook_rels)
        archive.writestr("xl/styles.xml", styles)
        archive.writestr("xl/worksheets/sheet1.xml", _sheet_xml(table))
    return buf.getvalue()


def _pdf_encode(text: str) -> str:
    encoded = bytearray()
    for char in text:
        if char in _PDF_EXTRA_BYTES:
            encoded.append(_PDF_EXTRA_BYTES[char])
        else:
            try:
                encoded.extend(char.encode("cp1252"))
            except UnicodeEncodeError:
                encoded.append(ord("?"))
    return f"<{encoded.hex().upper()}>"


def _format_cell_text(cell: Cell) -> str:
    if isinstance(cell.value, float) and cell.style == _STYLE_HOURS:
        return f"{cell.value:.1f}"
    if isinstance(cell.value, float) and cell.style == _STYLE_PERCENT:
        return f"{cell.value * 100:.1f}%"
    return str(cell.value)


def _pdf_page_stream(
    table: ReportTable,
    chunk: list[list[Cell]],
    page_num: int,
    total_pages: int,
) -> bytes:
    header_line = " | ".join(table.headers)
    sep = "-" * min(120, len(header_line))
    if page_num == 1:
        lines: list[str] = [
            "BT",
            "/F1 14 Tf",
            f"40 555 Td {_pdf_encode(table.title)} Tj",
            "/F1 9 Tf",
            f"0 -18 Td {_pdf_encode(f'Perioadă: {table.period_label}')} Tj",
            f"0 -13 Td {_pdf_encode(f'Filtre: {table.filters_label}')} Tj",
            f"0 -13 Td {_pdf_encode(f'Generat la: {table.generated_label}')} Tj",
            "0 -20 Td",
        ]
    else:
        lines = [
            "BT",
            "/F1 12 Tf",
            f"40 555 Td {_pdf_encode(f'{table.title} (continuare)')} Tj",
            "/F1 9 Tf",
            "0 -20 Td",
        ]
    lines.append(f"{_pdf_encode(header_line)} Tj")
    lines.append(f"0 -12 Td {_pdf_encode(sep)} Tj")
    for row in chunk:
        row_text = " | ".join(_format_cell_text(cell) for cell in row)
        lines.append(f"0 -14 Td {_pdf_encode(row_text)} Tj")
    lines.append("ET")
    lines.append(f"BT /F1 8 Tf 40 24 Td {_pdf_encode(f'Pagina {page_num} / {total_pages}')} Tj ET")
    return "\n".join(lines).encode("ascii")


def _pdf_chunks(all_rows: list[list[Cell]]) -> list[list[list[Cell]]]:
    if not all_rows:
        return [[]]
    return [
        all_rows[i : i + PDF_ROWS_PER_PAGE] for i in range(0, len(all_rows), PDF_ROWS_PER_PAGE)
    ]


def build_pdf(table: ReportTable) -> bytes:
    """Generează un PDF 1.4 landscape (A4) paginat, cu antet repetat și diacritice românești."""
    chunks = _pdf_chunks([*table.rows, table.totals])
    total_pages = len(chunks)
    tounicode = (
        b"/CIDInit /ProcSet findresource begin\n"
        b"12 dict begin\n"
        b"begincmap\n"
        b"/CIDSystemInfo << /Registry (RRM) /Ordering (RO) /Supplement 0 >> def\n"
        b"/CMapName /RRM-Romanian def\n"
        b"/CMapType 2 def\n"
        b"1 begincodespacerange <00> <FF> endcodespacerange\n"
        b"6 beginbfchar\n"
        b"<AA> <0218>\n"
        b"<BA> <0219>\n"
        b"<C3> <0102>\n"
        b"<DE> <021A>\n"
        b"<E3> <0103>\n"
        b"<FE> <021B>\n"
        b"endbfchar\n"
        b"endcmap\n"
        b"CMapName currentdict /CMap defineresource pop\n"
        b"end\n"
        b"end"
    )
    # Obiecte fixe: 1 Catalog, 2 Pages, 3 Font, 4 Encoding, 5 ToUnicode; paginile încep la 6.
    page_obj_ids = [6 + 2 * idx for idx in range(total_pages)]
    kids_ref = " ".join(f"{pid} 0 R" for pid in page_obj_ids).encode("ascii")
    objects: list[bytes] = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids ["
        + kids_ref
        + b"] /Count "
        + str(total_pages).encode("ascii")
        + b" >>",
        (
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica "
            b"/Encoding 4 0 R /ToUnicode 5 0 R >>"
        ),
        (
            b"<< /Type /Encoding /BaseEncoding /WinAnsiEncoding "
            b"/Differences [170 /Scommaaccent 186 /scommaaccent "
            b"195 /Abreve 222 /Tcommaaccent 227 /abreve 254 /tcommaaccent] >>"
        ),
        b"<< /Length "
        + str(len(tounicode)).encode()
        + b" >>\nstream\n"
        + tounicode
        + b"\nendstream",
    ]
    for idx, chunk in enumerate(chunks):
        content_id = 7 + 2 * idx
        stream = _pdf_page_stream(table, chunk, idx + 1, total_pages)
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 842 595] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {content_id} 0 R >>".encode("ascii")
        )
        objects.append(
            b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream"
        )
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: list[int] = [0]
    for idx, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out.extend(f"{idx} 0 obj\n".encode("ascii"))
        out.extend(body)
        out.extend(b"\nendobj\n")
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for offset in offsets[1:]:
        out.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    out.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )
    return bytes(out)


def filename_for(table: ReportTable, fmt: ReportFormat) -> str:
    """Numele fișierului de audit, de forma `rrm-utilizare-2026-11.xlsx`."""
    return f"{table.filename_prefix}-{table.period_slug}.{fmt.value}"
