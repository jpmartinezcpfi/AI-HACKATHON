"""Turn a validated extraction into what the form needs: field states, loan rows, contributions,
other deductions, and a totals check. Kept separate so the loan-eligibility step can reuse it.

Company loans are split by their label: a "Salary Loan" or an "Emergency Loan" from the company gets its
own row, because the loan policy treats a loan of the same type still being paid differently."""
import re
from datetime import date
from decimal import Decimal
from enum import Enum
from typing import Any

from ..schemas import SCALAR_FIELDS, DeductionCategory as C, DeductionLine, Evidence, PayslipExtraction
from .evidence_check import FieldCheck

TOLERANCE = Decimal("1.00")

_GOVERNMENT = re.compile(r"\b(?:sss|pag-?ibig|hdmf|gsis|philhealth)\b", re.IGNORECASE)
SALARY_LOAN_LABEL = re.compile(r"\bsal(?:ary|\.)?\s*(?:loan|ln)\b", re.IGNORECASE)
EMERGENCY_LOAN_LABEL = re.compile(r"\bemerg(?:ency|\.)?\s*(?:loan|ln)?\b", re.IGNORECASE)
# (key, label, categories, label pattern): a line goes to the first row that takes its category and label.
LOAN_ROWS = (
    ("sss", "SSS Loan", (C.SSS_SALARY_LOAN, C.SSS_CALAMITY_LOAN), None),
    ("pagibig", "Pag-IBIG Loan", (C.PAGIBIG_MPL, C.PAGIBIG_CALAMITY_LOAN, C.PAGIBIG_HOUSING_LOAN), None),
    # A "Salary Loan" or "Emergency Loan" that names no lender (SSS, Pag-IBIG/HDMF, GSIS) is the company's.
    ("salary_loan", "Company Salary Loan", (C.COMPANY_LOAN, C.OTHER_LOAN), SALARY_LOAN_LABEL),
    ("emergency_loan", "Company Emergency Loan", (C.COMPANY_LOAN, C.CASH_ADVANCE, C.OTHER_LOAN),
     EMERGENCY_LOAN_LABEL),
    ("company", "Other Company Loan / Cash Advance", (C.COMPANY_LOAN, C.CASH_ADVANCE, C.COOP_LOAN), None),
    ("other", "Other loan (unclassified)", (C.OTHER_LOAN,), None),
)
CONTRIBUTION_ROWS = (
    ("withholding_tax", "Withholding Tax", (C.WITHHOLDING_TAX,)),
    ("sss", "SSS", (C.SSS_CONTRIBUTION,)),
    ("philhealth", "PhilHealth", (C.PHILHEALTH_CONTRIBUTION,)),
    ("pagibig", "Pag-IBIG", (C.PAGIBIG_CONTRIBUTION,)),
)
CATEGORY_LABELS = {
    C.SSS_CONTRIBUTION: "SSS contribution",
    C.SSS_SALARY_LOAN: "SSS salary loan",
    C.SSS_CALAMITY_LOAN: "SSS calamity loan",
    C.PHILHEALTH_CONTRIBUTION: "PhilHealth contribution",
    C.PAGIBIG_CONTRIBUTION: "Pag-IBIG contribution",
    C.PAGIBIG_MP2: "Pag-IBIG MP2 savings",
    C.PAGIBIG_MPL: "Pag-IBIG multi-purpose loan",
    C.PAGIBIG_CALAMITY_LOAN: "Pag-IBIG calamity loan",
    C.PAGIBIG_HOUSING_LOAN: "Pag-IBIG housing loan",
    C.WITHHOLDING_TAX: "Withholding tax",
    C.COMPANY_LOAN: "Company loan",
    C.CASH_ADVANCE: "Cash advance",
    C.COOP_LOAN: "Coop loan",
    C.OTHER_LOAN: "Other loan",
    C.OTHER_DEDUCTION: "Other deduction",
}
OTHER_LOAN_REVIEW = "The payslip doesn't say whose loan this is. Confirm the lender before evaluating."
MP2_NOTE = "Voluntary savings, not a loan."


def build_summary(extraction: PayslipExtraction, *, checks: dict[str, FieldCheck], threshold: float,
                  extra_notes: list[str] | None = None) -> dict[str, Any]:
    notes = _unique([*(extra_notes or []), *extraction.notes])
    if not extraction.is_payslip:
        detail = extraction.reason or "It doesn't show an employee's pay for a specific pay period."
        return _empty("not_payslip", "This doesn't look like a salary card.", detail, threshold, notes)
    if extraction.employee_count > 1:
        return _empty(
            "multiple_employees",
            f"This file seems to hold pay details for {extraction.employee_count} employees.",
            "Upload one employee's salary card instead of a payroll register.",
            threshold, notes,
        )

    fields = {name: _field(getattr(extraction, name), checks.get(name), threshold) for name in SCALAR_FIELDS}
    lines = _deduction_lines(extraction.deductions, checks, threshold)
    grouped = {cat for _, _, cats, *_ in (*LOAN_ROWS, *CONTRIBUTION_ROWS) for cat in cats}

    warnings: list[str] = []
    period = checks.get("pay_frequency")
    if period is not None and period.status == "mismatch" and extraction.pay_frequency.value is not None:
        warnings.append(period.message)
    totals = _totals_check(extraction)
    if totals["status"] == "mismatch":
        warnings.append(totals["message"])
    line_total = sum((line["_amount"] for line in lines if line["_amount"] is not None), Decimal(0))
    printed_total = extraction.total_deductions.value
    tax = _withholding_tax(extraction)
    tax_outside = printed_total is not None and tax > 0 and abs(line_total - tax - printed_total) <= TOLERANCE
    if lines and printed_total is not None and abs(line_total - printed_total) > TOLERANCE and not tax_outside:
        warnings.append(
            f"The deduction lines found add up to {_peso(line_total)}, but the payslip's total deductions is "
            f"{_peso(printed_total)}. A line may be missing, misread or counted twice."
        )

    return {
        "ok": True,
        "status": "ok",
        "message": None,
        "detail": None,
        "threshold": threshold,
        "fields": fields,
        "loans": [_loan_row(key, label, [line for line in lines if loan_row_for(line) == key], threshold)
                  for key, label, _, _ in LOAN_ROWS],
        "contributions": [_contribution_row(key, label, cats, lines, threshold)
                          for key, label, cats in CONTRIBUTION_ROWS],
        "other_deductions": [_public(line) for line in lines if line["category"] not in grouped],
        "deductions_total_found": _money(line_total) if lines else None,
        "totals": totals,
        "warnings": warnings,
        "notes": notes,
    }


# ---------------------------------------------------------------- pieces

def _field(item: Any, check: FieldCheck | None, threshold: float) -> dict[str, Any]:
    found = item.value is not None
    confidence = _effective_confidence(item.confidence, check) if found else None
    return {
        "value": _json(item.value),
        "found": found,
        "confidence": confidence,
        "low_confidence": bool(found and confidence < threshold),
        "evidence": _evidence(item.evidence),
        "check": check.to_dict() if check and found else None,
    }


def _deduction_lines(deductions: list[DeductionLine], checks: dict[str, FieldCheck],
                     threshold: float) -> list[dict[str, Any]]:
    lines = []
    for index, line in enumerate(deductions):
        has_amount = line.amount is not None and line.amount != 0
        has_balance = line.outstanding_balance is not None and line.outstanding_balance > 0
        if not (has_amount or has_balance):
            continue  # a printed 0.00 line is not a deduction
        check = checks.get(f"deductions.{index}")
        confidence = _effective_confidence(line.confidence, check)
        lines.append({
            "raw_label": line.raw_label,
            "category": line.category.value,
            "category_label": CATEGORY_LABELS[line.category],
            "amount": _money(line.amount),
            "balance": _money(line.outstanding_balance),
            "confidence": confidence,
            "low_confidence": confidence < threshold,
            "evidence": _evidence(line.evidence),
            "check": check.to_dict() if check else None,
            "note": MP2_NOTE if line.category is C.PAGIBIG_MP2 else None,
            "_amount": line.amount,
            "_balance": line.outstanding_balance,
        })
    return lines


def loan_row_for(line: dict[str, Any]) -> str | None:
    """The Existing loans row a deduction line belongs to, or None when it isn't a loan."""
    label = line.get("raw_label") or ""
    for key, _, categories, pattern in LOAN_ROWS:
        if line["category"] not in {c.value for c in categories}:
            continue
        if pattern is None or (pattern.search(label) and not _GOVERNMENT.search(label)):
            return key
    return None


def _loan_row(key: str, label: str, sources: list[dict], threshold: float) -> dict[str, Any]:
    row: dict[str, Any] = {"key": key, "label": label, "has_loan": None, "amount": None, "balance": None,
                           "balance_partial": False, "confidence": None, "low_confidence": False,
                           "review_reason": None, "sources": []}
    if not sources:
        return row
    amounts = [s["_amount"] for s in sources if s["_amount"] is not None]
    balances = [s["_balance"] for s in sources if s["_balance"] is not None]
    confidence = min(s["confidence"] for s in sources)
    row.update(
        has_loan=True,
        amount=_money(sum(amounts, Decimal(0))) if amounts else None,
        balance=_money(sum(balances, Decimal(0))) if balances else None,
        balance_partial=bool(balances) and len(balances) < len(sources),
        confidence=confidence,
        low_confidence=key == "other" or confidence < threshold,
        review_reason=OTHER_LOAN_REVIEW if key == "other" else None,
        sources=[_public(s) for s in sources],
    )
    return row


def _contribution_row(key: str, label: str, categories: tuple, lines: list[dict],
                      threshold: float) -> dict[str, Any]:
    sources = [line for line in lines if line["category"] in {c.value for c in categories}]
    amounts = [s["_amount"] for s in sources if s["_amount"] is not None]
    confidence = min((s["confidence"] for s in sources), default=None)
    return {
        "key": key, "label": label,
        "amount": _money(sum(amounts, Decimal(0))) if amounts else None,
        "confidence": confidence,
        "low_confidence": confidence is not None and confidence < threshold,
        "sources": [_public(s) for s in sources],
    }


def _totals_check(extraction: PayslipExtraction) -> dict[str, Any]:
    gross = extraction.gross_pay.value
    deductions = extraction.total_deductions.value
    net = extraction.net_pay.value
    missing = [name for name, value in (("gross pay", gross), ("total deductions", deductions), ("net pay", net))
               if value is None]
    if missing:
        return {"status": "skipped", "difference": None,
                "message": f"Totals not checked: {', '.join(missing)} not found."}
    difference = net - (gross - deductions)
    tax = _withholding_tax(extraction)
    if abs(difference) > TOLERANCE and tax > 0 and abs(difference + tax) <= TOLERANCE:
        return {"status": "ok", "difference": _money(difference + tax), "tax_separate": True,
                "message": (f"Gross pay minus total deductions and the withholding tax ({_peso(tax)}, shown "
                            f"separately on this salary card) matches net pay ({_peso(net)}).")}
    if abs(difference) > TOLERANCE and tax > 0 and _tax_outside_total(extraction):
        return {
            "status": "mismatch", "difference": _money(difference + tax),
            "message": (f"Gross pay minus total deductions and the withholding tax shown separately is "
                        f"{_peso(gross - deductions - tax)}, but net pay is {_peso(net)} (off by "
                        f"{_peso(abs(difference + tax))}). The payslip may leave a deduction out of its columns."),
        }
    if abs(difference) > TOLERANCE:
        return {
            "status": "mismatch", "difference": _money(difference),
            "message": (f"Gross pay minus total deductions is {_peso(gross - deductions)}, but net pay is "
                        f"{_peso(net)} (off by {_peso(abs(difference))}). Check these amounts; some payslips "
                        "add allowances after deductions."),
        }
    return {"status": "ok", "difference": _money(difference),
            "message": f"Gross pay minus total deductions matches net pay ({_peso(net)})."}


def _tax_outside_total(extraction: PayslipExtraction) -> bool:
    """The deduction lines other than the tax add up to the printed total deductions."""
    total = extraction.total_deductions.value
    lines = sum((line.amount for line in extraction.deductions
                 if line.amount is not None and line.category is not C.WITHHOLDING_TAX), Decimal(0))
    return total is not None and abs(lines - total) <= TOLERANCE


def _withholding_tax(extraction: PayslipExtraction) -> Decimal:
    return sum((line.amount for line in extraction.deductions
                if line.category is C.WITHHOLDING_TAX and line.amount is not None), Decimal(0))


def _empty(status: str, message: str, detail: str, threshold: float, notes: list[str]) -> dict[str, Any]:
    return {"ok": True, "status": status, "message": message, "detail": detail, "threshold": threshold,
            "fields": {}, "loans": [], "contributions": [], "other_deductions": [],
            "deductions_total_found": None, "totals": {"status": "skipped", "difference": None, "message": None},
            "warnings": [], "notes": notes}


# ---------------------------------------------------------------- helpers

def _effective_confidence(confidence: float, check: FieldCheck | None) -> float:
    if check and check.cap is not None:
        confidence = min(confidence, check.cap)
    return round(confidence, 2)


def _evidence(evidence: Evidence | None) -> dict[str, str | None] | None:
    if evidence is None or not (evidence.label or evidence.location):
        return None
    return {"label": evidence.label, "location": evidence.location}


def _public(line: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in line.items() if not key.startswith("_")}


def _json(value: Any) -> Any:
    if isinstance(value, Decimal):
        return _money(value)
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Enum):
        return value.value
    return value


def _money(value: Decimal | None) -> str | None:
    return None if value is None else f"{value:.2f}"


def _peso(value: Decimal) -> str:
    return f"₱{value:,.2f}"


def _unique(items: list[str]) -> list[str]:
    seen: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.append(item)
    return seen
