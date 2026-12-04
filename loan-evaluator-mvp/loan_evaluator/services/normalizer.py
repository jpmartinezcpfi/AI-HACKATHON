"""Turn an uploaded file into something the AI can read, whatever the template.

Spreadsheets (.xlsx, .xls, .csv) become position-tagged text, one line per row:
    Payslip R7: B7="SSS Loan" | E7=1250
PDFs pass through untouched; the AI reads both their text layer and page images, so scans work.
Everything happens in memory. Nothing is written to disk.
"""
import csv
import io
import json
import re
import warnings
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import PurePath
from typing import Any

import openpyxl
import xlrd
from openpyxl.utils import get_column_letter

from ..errors import FileReadError, UnsupportedFileError

ALLOWED_EXTENSIONS = (".xlsx", ".xls", ".csv", ".pdf")
MAX_CELL_CHARS = 300

_ZIP_MAGIC = b"PK\x03\x04"
_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_ENCRYPTED_OOXML = "EncryptedPackage".encode("utf-16-le")
_PDF_ENCRYPT = re.compile(rb"/Encrypt\s*(?:\d+\s+\d+\s+R|<<)")
_PDF_PAGE = re.compile(rb"/Type\s*/Page(?![A-Za-z])")
_NUMBER = re.compile(r"-?\d+(?:\.\d+)?")


@dataclass(frozen=True)
class NormalizeLimits:
    max_sheets: int = 10
    max_rows: int = 300
    max_cols: int = 50
    max_chars: int = 120_000
    max_pdf_pages: int = 20


@dataclass(frozen=True)
class UncomputedFormula:
    """A formula cell with no saved result (file written by a script and never opened in Excel)."""

    formula: str


@dataclass
class SheetGrid:
    name: str
    hidden: bool
    cells: dict[tuple[int, int], Any]  # (row, col), 1-based; every cell of a merged range holds its value
    read_rows: int
    read_cols: int
    total_rows: int
    total_cols: int
    spans: dict[tuple[int, int], tuple[int, int]] = field(default_factory=dict)  # merged cell -> (first, last) col
    # (row, first col) -> last col of a merged block with nothing in it. Written into rows that hold data, so a
    # row like "A8:E8=(merged, empty)" shows the AI it continues the employee in the row above (salary cards
    # laid out as a table, one row per pay period). Not cells: the evidence check never matches them.
    blank_spans: dict[tuple[int, int], int] = field(default_factory=dict)


BLANK_MERGED = "(merged, empty)"


@dataclass
class NormalizedDocument:
    kind: str  # "spreadsheet" or "pdf"
    source_format: str  # xlsx, xls, csv, text-xls, pdf
    text: str | None = None
    pdf_bytes: bytes | None = None
    pdf_pages: int | None = None
    grids: dict[str, SheetGrid] = field(default_factory=dict)  # keyed by lower-case sheet name
    notes: list[str] = field(default_factory=list)  # shown to HR
    size_bytes: int = 0

    def cell(self, sheet_key: str, row: int, col: int) -> Any:
        grid = self.grids.get(sheet_key)
        return None if grid is None else grid.cells.get((row, col))


# ---------------------------------------------------------------- entry point

def normalize_upload(data: bytes, filename: str, limits: NormalizeLimits | None = None) -> NormalizedDocument:
    limits = limits or NormalizeLimits()
    ext = PurePath(filename or "").suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise UnsupportedFileError("Upload an Excel (.xlsx or .xls), CSV or PDF file.")
    if not data:
        raise FileReadError("The file is empty.", code="empty_file")

    kind = sniff_format(data, ext)
    if kind == "pdf":
        doc = _normalize_pdf(data, limits)
    elif kind == "xlsx":
        doc = _spreadsheet_document("xlsx", *_read_xlsx(data, limits), limits)
    elif kind == "xls":
        doc = _spreadsheet_document("xls", *_read_xls(data, limits), limits)
    elif kind == "csv":
        doc = _spreadsheet_document("csv", _read_delimited(data, limits), 0, limits)
    else:  # text saved with an Excel extension
        doc = _spreadsheet_document("text-xls", _read_delimited(data, limits), 0, limits)
        doc.notes.insert(0, "This Excel file is actually a text export, so it was read as delimited text.")
    doc.size_bytes = len(data)
    return doc


def sniff_format(data: bytes, ext: str) -> str:
    """Decide the real format from the file's first bytes, not its extension."""
    if b"%PDF-" in data[:1024]:
        return "pdf"
    if data.startswith(_ZIP_MAGIC):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                names = set(archive.namelist())
        except zipfile.BadZipFile as exc:
            raise FileReadError(
                "This Excel file looks damaged. Open it in Excel, save it again, and upload the new copy."
            ) from exc
        if "xl/workbook.xml" in names:
            return "xlsx"
        raise UnsupportedFileError("This is a ZIP-based document but not an Excel workbook.")
    if data.startswith(_OLE_MAGIC):
        if _ENCRYPTED_OOXML in data:
            raise FileReadError(
                "This Excel file is password-protected. Open it in Excel, remove the password "
                "(File > Info > Protect Workbook), save, and upload it again.",
                code="password_protected",
            )
        return "xls"

    sample = data[:65536]
    head = sample.lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    if head.startswith(b"<") and (b"<table" in sample.lower() or b"<html" in head[:512]):
        raise UnsupportedFileError(
            "This file is a web page (HTML) saved with an Excel extension, which some payroll systems export. "
            "Open it in Excel, choose File > Save As > Excel Workbook (.xlsx), and upload that.",
            code="html_spreadsheet",
        )
    if _looks_like_text(sample):
        if ext == ".csv":
            return "csv"
        if ext in (".xls", ".xlsx"):
            return "text-xls"
    if ext == ".pdf":
        raise FileReadError("This file has a .pdf name but isn't a readable PDF.")
    raise UnsupportedFileError("This file isn't a readable Excel, CSV or PDF file.")


# ---------------------------------------------------------------- PDF

def _normalize_pdf(data: bytes, limits: NormalizeLimits) -> NormalizedDocument:
    if _PDF_ENCRYPT.search(data):
        raise FileReadError(
            "This PDF is password-protected or encrypted, so the AI can't open it. Open it with its password, "
            "choose Print > Save as PDF (or Microsoft Print to PDF), and upload the new copy.",
            code="password_protected",
        )
    pages = len(_PDF_PAGE.findall(data)) or None  # rough count; None when page objects are compressed
    if pages and pages > limits.max_pdf_pages:
        raise FileReadError(
            f"This PDF has about {pages} pages. Upload one employee's salary card "
            f"(up to {limits.max_pdf_pages} pages).",
            code="too_many_pages",
        )
    return NormalizedDocument(kind="pdf", source_format="pdf", pdf_bytes=data, pdf_pages=pages)


# ---------------------------------------------------------------- readers

def _read_xlsx(data: bytes, limits: NormalizeLimits) -> tuple[list[SheetGrid], int]:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            workbook = openpyxl.load_workbook(io.BytesIO(data), data_only=True)
    except Exception as exc:  # openpyxl raises many types for damaged files
        raise FileReadError(
            "Couldn't open this Excel file. Open it in Excel, save it again, and upload the new copy."
        ) from exc

    grids: list[SheetGrid] = []
    for ws in workbook.worksheets[: limits.max_sheets]:
        total_rows, total_cols = ws.max_row or 0, ws.max_column or 0
        read_rows, read_cols = min(total_rows, limits.max_rows), min(total_cols, limits.max_cols)
        cells: dict[tuple[int, int], Any] = {}
        spans: dict[tuple[int, int], tuple[int, int]] = {}
        if read_rows and read_cols:
            rows = ws.iter_rows(min_row=1, max_row=read_rows, max_col=read_cols, values_only=True)
            for r, row in enumerate(rows, start=1):
                for c, value in enumerate(row, start=1):
                    if not _is_blank(value):
                        cells[(r, c)] = value
        blank_spans: dict[tuple[int, int], int] = {}
        for merged in ws.merged_cells.ranges:
            anchor = cells.get((merged.min_row, merged.min_col))
            if anchor is None:
                anchor = ws.cell(merged.min_row, merged.min_col).value
            last_col = min(merged.max_col, read_cols)
            if _is_blank(anchor):
                for r in range(merged.min_row, min(merged.max_row, read_rows) + 1):
                    if merged.min_col <= read_cols and last_col > merged.min_col:
                        blank_spans[(r, merged.min_col)] = last_col
                continue
            for r in range(merged.min_row, min(merged.max_row, read_rows) + 1):
                for c in range(merged.min_col, last_col + 1):
                    cells[(r, c)] = anchor
                    spans[(r, c)] = (merged.min_col, last_col)
        grids.append(SheetGrid(ws.title, ws.sheet_state != "visible", cells,
                               read_rows, read_cols, total_rows, total_cols, spans, blank_spans))

    _mark_uncomputed_formulas(data, grids)
    return grids, max(0, len(workbook.worksheets) - limits.max_sheets)


def _mark_uncomputed_formulas(data: bytes, grids: list[SheetGrid]) -> None:
    """data_only=True gives None for formulas without a saved result; flag those so the AI won't guess."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            formulas = openpyxl.load_workbook(io.BytesIO(data), data_only=False, read_only=True)
        try:
            for grid in grids:
                if not (grid.read_rows and grid.read_cols):
                    continue
                ws = formulas[grid.name]
                rows = ws.iter_rows(min_row=1, max_row=grid.read_rows, max_col=grid.read_cols, values_only=True)
                for r, row in enumerate(rows, start=1):
                    for c, value in enumerate(row, start=1):
                        text = getattr(value, "text", value)  # ArrayFormula keeps its text in .text
                        if (r, c) not in grid.cells and isinstance(text, str) and text.startswith("="):
                            grid.cells[(r, c)] = UncomputedFormula(text[:120])
        finally:
            formulas.close()
    except Exception:
        return  # formula hints are a nicety; never fail an upload over them


def _read_xls(data: bytes, limits: NormalizeLimits) -> tuple[list[SheetGrid], int]:
    try:
        book = xlrd.open_workbook(file_contents=data, formatting_info=True)
    except Exception:
        try:
            book = xlrd.open_workbook(file_contents=data)  # some files only open without formatting info
        except Exception as exc:
            raise FileReadError(
                "Couldn't open this .xls file. Open it in Excel, choose Save As > Excel Workbook (.xlsx), "
                "and upload that."
            ) from exc

    grids: list[SheetGrid] = []
    sheets = book.sheets()
    for sheet in sheets[: limits.max_sheets]:
        read_rows, read_cols = min(sheet.nrows, limits.max_rows), min(sheet.ncols, limits.max_cols)
        cells: dict[tuple[int, int], Any] = {}
        spans: dict[tuple[int, int], tuple[int, int]] = {}
        for r in range(read_rows):
            for c in range(min(sheet.row_len(r), read_cols)):
                value = _xls_value(book, sheet, r, c)
                if not _is_blank(value):
                    cells[(r + 1, c + 1)] = value
        blank_spans: dict[tuple[int, int], int] = {}
        for rlo, rhi, clo, chi in getattr(sheet, "merged_cells", []) or []:
            anchor = cells.get((rlo + 1, clo + 1))
            if anchor is None and rlo < sheet.nrows and clo < sheet.row_len(rlo):
                anchor = _xls_value(book, sheet, rlo, clo)
            last_col = min(chi, read_cols)  # xlrd ranges are 0-based and end-exclusive
            if _is_blank(anchor):
                for r in range(rlo, min(rhi, read_rows)):
                    if clo < read_cols and last_col > clo + 1:
                        blank_spans[(r + 1, clo + 1)] = last_col
                continue
            for r in range(rlo, min(rhi, read_rows)):
                for c in range(clo, last_col):
                    cells[(r + 1, c + 1)] = anchor
                    spans[(r + 1, c + 1)] = (clo + 1, last_col)
        hidden = getattr(sheet, "visibility", 0) != 0
        grids.append(SheetGrid(sheet.name, hidden, cells, read_rows, read_cols, sheet.nrows, sheet.ncols, spans,
                               blank_spans))
    return grids, max(0, len(sheets) - limits.max_sheets)


def _xls_value(book: Any, sheet: Any, r: int, c: int) -> Any:
    ctype, value = sheet.cell_type(r, c), sheet.cell_value(r, c)
    if ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
        return None
    if ctype == xlrd.XL_CELL_DATE:
        try:
            return xlrd.xldate_as_datetime(value, book.datemode)
        except Exception:
            return value
    if ctype == xlrd.XL_CELL_BOOLEAN:
        return bool(value)
    if ctype == xlrd.XL_CELL_ERROR:
        return xlrd.error_text_from_code.get(value, "#ERROR")
    return value


def _read_delimited(data: bytes, limits: NormalizeLimits) -> list[SheetGrid]:
    text = _decode_text(data)
    sample = text[:20000]
    try:
        dialect: Any = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel_tab if sample.count("\t") > sample.count(",") else csv.excel

    cells: dict[tuple[int, int], Any] = {}
    total_rows = total_cols = 0
    for r, row in enumerate(csv.reader(io.StringIO(text, newline=""), dialect), start=1):
        total_rows = r
        total_cols = max(total_cols, len(row))
        if r > limits.max_rows:
            continue  # keep counting rows so truncation can be reported
        for c, raw in enumerate(row[: limits.max_cols], start=1):
            value = raw.strip()
            if value:
                cells[(r, c)] = _number_or_text(value)
    grid = SheetGrid("CSV", False, cells, min(total_rows, limits.max_rows),
                     min(total_cols, limits.max_cols), total_rows, total_cols)
    return [grid]


# ---------------------------------------------------------------- grid -> text

def _spreadsheet_document(
    source_format: str, grids: list[SheetGrid], skipped_sheets: int, limits: NormalizeLimits
) -> NormalizedDocument:
    doc = NormalizedDocument(kind="spreadsheet", source_format=source_format)
    if not any(grid.cells for grid in grids):
        raise FileReadError("This spreadsheet has no data in it.", code="empty_file")

    first = next(grid for grid in grids if grid.cells)
    first_ref = next(iter(sorted(first.cells)))
    example = f"{first.name}!{get_column_letter(first_ref[1])}{first_ref[0]}"
    lines = [
        f"Spreadsheet converted to text ({source_format}, {len(grids)} sheet(s)). "
        'Each line is one row: "<sheet> R<row>: <cell>=<value> | ...". Text is in double quotes; numbers and '
        "dates are unquoted (dates as YYYY-MM-DD). Empty cells are left out, and merged cells repeat their value "
        "in every cell they cover, written once as a range (J4:L4=\"SSS\" means J4, K4 and L4 all hold \"SSS\"). "
        f"A merged block with nothing in it is written {BLANK_MERGED} (A8:E8={BLANK_MERGED}). "
        f"Cite evidence locations as <sheet>!<cell>, for example {example}."
    ]
    used = len(lines[0])
    truncated = False

    for grid in grids:
        doc.grids[grid.name.lower()] = grid
        if truncated or not grid.cells:
            continue
        state = ", hidden" if grid.hidden else ""
        header = f'=== Sheet "{grid.name}"{state}: {grid.read_rows} rows x {grid.read_cols} columns read ==='
        lines.append(header)
        used += len(header) + 1
        by_row: dict[int, list[tuple[int, Any]]] = {}
        for (r, c), value in grid.cells.items():
            by_row.setdefault(r, []).append((c, value))
        for (r, c), _last in grid.blank_spans.items():
            if r in by_row and not any(col == c for col, _ in by_row[r]):  # only in rows that hold data
                by_row[r].append((c, _BlankMerged()))
        for r in sorted(by_row):
            line = f"{grid.name} R{r}: " + " | ".join(_row_parts(grid, r, sorted(by_row[r])))
            if used + len(line) > limits.max_chars:
                truncated = True
                break
            lines.append(line)
            used += len(line) + 1
        _note_cut_off_sheet(doc, grid)

    if truncated:
        lines.append("[Text limit reached: the remaining rows were not included.]")
        doc.notes.append("The spreadsheet is very large, so only its first part was read.")
    if skipped_sheets:
        lines.append(f"[{skipped_sheets} more sheet(s) were not read.]")
        doc.notes.append(f"Only the first {limits.max_sheets} sheets were read; {skipped_sheets} more were skipped.")
    doc.text = "\n".join(lines)
    return doc


class _BlankMerged:
    """Placeholder for a merged block with nothing in it, only while writing the row."""


def _row_parts(grid: SheetGrid, r: int, row: list[tuple[int, Any]]) -> list[str]:
    parts: list[str] = []
    covered_until = 0
    for c, value in row:
        if c <= covered_until:
            continue
        if isinstance(value, _BlankMerged):
            last = grid.blank_spans[(r, c)]
            parts.append(f"{get_column_letter(c)}{r}:{get_column_letter(last)}{r}={BLANK_MERGED}")
            covered_until = last
            continue
        first, last = grid.spans.get((r, c), (c, c))
        if last > c:
            parts.append(f"{get_column_letter(c)}{r}:{get_column_letter(last)}{r}={_format_value(value)}")
            covered_until = last
        else:
            parts.append(f"{get_column_letter(c)}{r}={_format_value(value)}")
    return parts


def _note_cut_off_sheet(doc: NormalizedDocument, grid: SheetGrid) -> None:
    """Report a cap only when data actually reaches the edge of what was read."""
    rows_cut = grid.total_rows > grid.read_rows and any(r == grid.read_rows for r, _ in grid.cells)
    cols_cut = grid.total_cols > grid.read_cols and any(c == grid.read_cols for _, c in grid.cells)
    if rows_cut or cols_cut:
        doc.notes.append(
            f'Sheet "{grid.name}" is larger than {grid.read_rows} rows x {grid.read_cols} columns; '
            "only that part was read."
        )


def _format_value(value: Any) -> str:
    if isinstance(value, UncomputedFormula):
        return f"<formula {value.formula} with no saved result>"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, datetime):
        if value.time() == time(0):
            return value.date().isoformat()
        return value.isoformat(sep=" ", timespec="minutes")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, time):
        return value.isoformat(timespec="minutes")
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        value = round(value, 6)  # hide float noise like 16312.499999999998
        return str(int(value)) if value.is_integer() and abs(value) < 1e15 else repr(value)
    if isinstance(value, Decimal):
        return format(value, "f")
    text = " ".join(str(value).split())
    if len(text) > MAX_CELL_CHARS:
        text = text[:MAX_CELL_CHARS] + "..."
    return json.dumps(text, ensure_ascii=False)


# ---------------------------------------------------------------- small helpers

def _is_blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _number_or_text(value: str) -> Any:
    if _NUMBER.fullmatch(value) and not (len(value) > 1 and value.startswith("0") and value[1] != "."):
        return float(value) if "." in value else int(value)
    return value  # keeps leading zeros ("00871") and formatted amounts ("4,273.13") as text


def _decode_text(data: bytes) -> str:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1")


def _looks_like_text(sample: bytes) -> bool:
    if sample.startswith((b"\xff\xfe", b"\xfe\xff")):
        return True
    if b"\x00" in sample:
        return False
    text = _decode_text(sample)
    printable = sum(ch.isprintable() or ch in "\r\n\t" for ch in text)
    return bool(text) and printable / len(text) > 0.95
