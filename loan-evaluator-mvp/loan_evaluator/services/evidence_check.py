"""For spreadsheets, confirm the cell the AI cited really holds the value it extracted.

The AI's confidence is self-reported, not calibrated. When the cited cell disagrees with the value,
the field's confidence is capped below the review threshold so the form highlights it. Matches found
elsewhere in the same row or column count as verified (the AI sometimes cites the label's cell).
PDFs have no cells to check, so their fields keep the confidence the AI reported.

For any file, the pay period can't be longer than the pay frequency allows (a month for monthly, about 15
days for semi-monthly, a week for weekly): amounts for a longer stretch, read as one pay period, would
overstate the monthly pay. When it is, the pay frequency is capped the same way. A shorter period is left
alone: salary cards often print the cutoffs' pay dates ("From 15 Oct to 31 Oct") over a whole month.
"""
import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from openpyxl.utils import column_index_from_string, get_column_letter

from ..schemas import DATE_FIELDS, MONEY_FIELDS, TEXT_FIELDS, Evidence, PayFrequency, PayslipExtraction, parse_money
from .normalizer import NormalizedDocument, UncomputedFormula

MISMATCH_CAP = 0.6
NO_LOCATION_CAP = 0.8
_CELL = re.compile(r"\$?([A-Za-z]{1,3})\$?(\d{1,7})")
PERIOD_DAYS = {PayFrequency.MONTHLY: 31, PayFrequency.SEMI_MONTHLY: 17, PayFrequency.WEEKLY: 8}  # the most days
FREQUENCY_WORDS = {PayFrequency.MONTHLY: "monthly", PayFrequency.SEMI_MONTHLY: "semi-monthly",
                   PayFrequency.WEEKLY: "weekly"}
_TOKEN = re.compile(r"[0-9a-zñ]+")


@dataclass(frozen=True)
class FieldCheck:
    status: str  # verified | mismatch | missing_cell | no_location | not_checked
    message: str
    cap: float | None = None

    def to_dict(self) -> dict[str, str]:
        return {"status": self.status, "message": self.message}


def verify_evidence(extraction: PayslipExtraction, doc: NormalizedDocument) -> dict[str, FieldCheck]:
    """Return checks keyed by field name, or 'deductions.<index>' for deduction lines."""
    if doc.kind != "spreadsheet" or not extraction.is_payslip:
        return {}
    checks: dict[str, FieldCheck] = {}
    for kind, names in (("text", TEXT_FIELDS), ("money", MONEY_FIELDS), ("date", DATE_FIELDS)):
        for name in names:
            item = getattr(extraction, name)
            check = _check(doc, kind, item.value, item.evidence)
            if check:
                checks[name] = check
    for index, line in enumerate(extraction.deductions):
        check = _check(doc, "money", line.amount, line.evidence)
        if check:
            checks[f"deductions.{index}"] = check
    return checks


def check_pay_period(extraction: PayslipExtraction) -> dict[str, FieldCheck]:
    """A pay period longer than the pay frequency allows (for example a year-to-date total read as one month)."""
    frequency = extraction.pay_frequency.value
    start, end = extraction.pay_period_start.value, extraction.pay_period_end.value
    if not extraction.is_payslip or frequency not in PERIOD_DAYS or start is None or end is None:
        return {}
    days = (end - start).days + 1
    if days <= PERIOD_DAYS[frequency]:
        return {}
    span = f"{start.strftime('%b')} {start.day}, {start.year} to {end.strftime('%b')} {end.day}, {end.year}"
    return {"pay_frequency": FieldCheck(
        "mismatch", f"The pay period runs {days} days ({span}), longer than {FREQUENCY_WORDS[frequency]} pay, so the "
                    "amounts may cover more than one pay period. Check the pay frequency and the amounts.",
        MISMATCH_CAP)}


def _check(doc: NormalizedDocument, kind: str, value: Any, evidence: Evidence | None) -> FieldCheck | None:
    if value is None:
        return None
    location = _parse_location(doc, evidence.location if evidence else None)
    if location is None:
        return FieldCheck("no_location", "No cell reference was given, so this couldn't be checked against the file.",
                          NO_LOCATION_CAP)
    sheet_key, row, col = location
    sheet_name = doc.grids[sheet_key].name
    cited = f"{sheet_name}!{get_column_letter(col)}{row}"
    cell = doc.cell(sheet_key, row, col)

    if kind == "date" and cell is not None and not isinstance(cell, (date, datetime)):
        return FieldCheck("not_checked", f"{cited} holds text, so the date wasn't checked automatically.")
    if _matches(kind, value, cell):
        return FieldCheck("verified", f"Matches cell {cited}.")

    for (r, c), other in doc.grids[sheet_key].cells.items():
        if (r == row or c == col) and (r, c) != (row, col) and _matches(kind, value, other):
            return FieldCheck("verified", f"Found in {sheet_name}!{get_column_letter(c)}{r}, in line with the cited cell.")

    if cell is None:
        return FieldCheck("missing_cell", f"The cited cell {cited} is empty.", MISMATCH_CAP)
    return FieldCheck("mismatch", f"The cited cell {cited} holds {_display(cell)}, not this value.", MISMATCH_CAP)


def _parse_location(doc: NormalizedDocument, location: str | None) -> tuple[str, int, int] | None:
    if not location:
        return None
    sheet_part, _, cell_part = location.strip().rpartition("!")
    match = _CELL.search(cell_part)
    if not match:
        return None
    sheet_key = sheet_part.strip().strip("'\"").lower()
    if sheet_key not in doc.grids:
        if len(doc.grids) != 1:
            return None
        sheet_key = next(iter(doc.grids))
    return sheet_key, int(match.group(2)), column_index_from_string(match.group(1).upper())


def _matches(kind: str, value: Any, cell: Any) -> bool:
    if cell is None or isinstance(cell, (UncomputedFormula, bool)):
        return False
    if kind == "money":
        amount = _as_money(cell)
        return amount is not None and abs(abs(amount) - abs(value)) <= Decimal("0.01")
    if kind == "date":
        cell_date = cell.date() if isinstance(cell, datetime) else cell
        return isinstance(cell_date, date) and cell_date == value
    wanted = set(_TOKEN.findall(str(value).casefold()))
    return bool(wanted) and wanted <= set(_TOKEN.findall(_as_text(cell).casefold()))


def _as_money(cell: Any) -> Decimal | None:
    if isinstance(cell, (int, float, Decimal)):
        return Decimal(repr(round(cell, 6))) if isinstance(cell, float) else Decimal(cell)
    if isinstance(cell, str):
        try:
            return parse_money(cell)
        except ValueError:
            return None
    return None


def _as_text(cell: Any) -> str:
    if isinstance(cell, float) and cell.is_integer():
        return str(int(cell))
    return str(cell)


def _display(cell: Any) -> str:
    amount = _as_money(cell) if isinstance(cell, (int, float, Decimal)) else None
    if amount is not None:
        return f"{amount:,.2f}"
    text = _as_text(cell)
    suffix = "..." if len(text) > 40 else ""
    return f'"{text[:40]}{suffix}"'
