"""CPFI's "Employee Salary Card" export: one employee, a row per semi-monthly cutoff, a TOTAL row, the tax
outside total deductions, and a block of employer-side columns. Built here with made-up names: a supervisor's
card, and a rank-and-file card whose cutoff rows include a deduction no column shows."""
import io
from decimal import Decimal

import openpyxl
import pytest

from loan_evaluator.ai.factory import EXTENSION_KEY
from loan_evaluator.ai.prompts import JSON_SYSTEM_PROMPT, SYSTEM_PROMPT
from loan_evaluator.schemas import PayslipExtraction
from loan_evaluator.services.evidence_check import check_pay_period
from loan_evaluator.services.normalizer import normalize_upload
from loan_evaluator.services.payslip_summary import build_summary

from .test_routes import FakeExtractor

HEADERS = ["No.", "Employee No.", "Employee Name", "Position", "Department", "Period", "Basic Salary",
           "Total Income", "Tax Allowance", "Tax Borne by Gov", "Deduction", None, None, None, "Total Deduction",
           "Total Tax", "Net Salary", "Neutral"]
SUB = {11: "Pagibig Employee Contribution", 12: "Phil Health Employee Contribution",
       13: "SSS Employee Contribution", 14: "MPF Employee Contribution", 18: "Daily Rate",
       19: "Pagibig Employer Contribution", 20: "13th Month Accrual"}
ROWS = [  # period, basic, income, Pag-IBIG, PhilHealth, SSS, MPF, total deduction, tax, net, daily rate, ER, 13th
    ("SUP_SM_A_SEMI01 (15 Oct 2026)", 17500, 17500, 100, 437.5, 875, 0, 1412.5, 850.58, 15236.92, 1341.85, 100, 1458.33),
    ("SUP_SM_A_SEMI02 (31 Oct 2026)", 17500, 17500, 100, 437.5, 125, 750, 1412.5, 850.58, 15236.92, 1341.85, 100, 1458.33),
]


def salary_card() -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    ws["A1"], ws["A2"] = "Employee Salary Card", "From 15 Oct 2026 to 31 Oct 2026"
    ws.merge_cells("A1:T1")
    ws.merge_cells("A2:T2")
    for col, text in enumerate(HEADERS, start=1):
        if text:
            ws.cell(5, col, text)
    for col, text in SUB.items():
        ws.cell(6, col, text)
    for col in (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 15, 16, 17):
        ws.merge_cells(start_row=5, start_column=col, end_row=6, end_column=col)
    ws.merge_cells("K5:N5")
    ws.merge_cells("R5:T5")
    ws["A7"], ws["B7"], ws["C7"], ws["D7"], ws["E7"] = "1", 209900001, "DELA CRUZ, MARIA", "Accounting Supervisor", "Finance"
    for row, values in zip((7, 8), ROWS):
        period, basic, income, hdmf, ph, sss, mpf, total, tax, net, daily, er, accrual = values
        for col, value in zip((6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20),
                              (period, basic, income, 0, 0, hdmf, ph, sss, mpf, total, tax, net, daily, er, accrual)):
            ws.cell(row, col, value)
    ws.merge_cells("A8:E8")  # the second cutoff belongs to the same employee
    ws["A10"] = "TOTAL:"
    ws.merge_cells("A10:F10")
    for col, value in zip(range(7, 21), (35000, 35000, 0, 0, 200, 875, 1000, 750, 2825, 1701.16, 30473.84, 2683.70,
                                         200, 2916.66)):
        ws.cell(10, col, value)
    ws["A12"], ws["A13"] = "Printed on: 3 Dec 2026 09:59 AM", "Printed by: SANTOS, ANA"
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def cell(value, label, ref, confidence=0.95):
    return {"value": value, "confidence": confidence, "evidence": {"label": label, "location": f"Sheet1!{ref}"}}


def line(label, category, amount, ref):
    return {"raw_label": label, "category": category, "amount": amount, "outstanding_balance": None,
            "confidence": 0.95, "evidence": {"label": label, "location": f"Sheet1!{ref}"}}


EMPTY = {"value": None, "confidence": 0, "evidence": None}
MONTH = {  # what the reader is now told to do with this card: the TOTAL row, as a monthly payslip
    "is_payslip": True, "reason": "Employee salary card for October 2026 (two semi-monthly cutoffs).",
    "employee_count": 1,
    "employee_number": cell("209900001", "Employee No.", "B7"), "employee_name": cell("DELA CRUZ, MARIA", "Employee Name", "C7"),
    "job_grade": EMPTY, "position": cell("Accounting Supervisor", "Position", "D7"), "department": cell("Finance", "Department", "E7"),
    "pay_period_start": {"value": "2026-10-01", "confidence": 0.9, "evidence": None},
    "pay_period_end": {"value": "2026-10-31", "confidence": 0.9, "evidence": None},
    "pay_frequency": cell("monthly", "TOTAL:", "A10", 0.9),
    "basic_salary": cell(35000, "Basic Salary", "G10"), "basic_salary_basis": cell("monthly", "Basic Salary", "G10"),
    "gross_pay": cell(35000, "Total Income", "H10"), "total_deductions": cell(2825, "Total Deduction", "O10"),
    "net_pay": cell(30473.84, "Net Salary", "Q10"),
    "deductions": [line("Pagibig Employee Contribution", "PAGIBIG_CONTRIBUTION", 200, "K10"),
                   line("Phil Health Employee Contribution", "PHILHEALTH_CONTRIBUTION", 875, "L10"),
                   line("SSS Employee Contribution", "SSS_CONTRIBUTION", 1000, "M10"),
                   line("MPF Employee Contribution", "SSS_CONTRIBUTION", 750, "N10"),
                   line("Total Tax", "WITHHOLDING_TAX", 1701.16, "P10")],
    "notes": ["Used the TOTAL row for October 2026 (cutoffs SEMI01 and SEMI02)."],
}


def test_the_text_shows_the_second_cutoff_continues_the_same_employee():
    text = normalize_upload(salary_card(), "card.xlsx").text
    assert 'R8: A8:E8=(merged, empty) | F8="SUP_SM_A_SEMI02 (31 Oct 2026)"' in text
    assert "R10: A10:F10=\"TOTAL:\"" in text
    assert "A8:E8=(merged, empty)" in text.splitlines()[0]  # explained in the intro
    assert "R3:" not in text and "R9:" not in text  # rows with nothing in them stay out


def test_the_reader_is_told_how_to_read_this_layout():
    for prompt in (SYSTEM_PROMPT, JSON_SYSTEM_PROMPT):
        assert "count different employee names or numbers, not rows" in prompt
        assert '"Printed by"' in prompt and 'block headed "Neutral"' in prompt
        assert "use the TOTAL row as that month's pay: pay_frequency monthly" in prompt
        assert "Never take a rate (daily or hourly rate) from a TOTAL row" in prompt
        assert '"Total Tax"' in prompt and '"Net Salary"' in prompt and '"Total Income"' in prompt


def test_tax_outside_total_deductions_is_not_a_mismatch():
    summary = build_summary(PayslipExtraction.model_validate(MONTH), checks={}, threshold=0.85)
    assert summary["status"] == "ok" and summary["warnings"] == []
    assert summary["totals"]["status"] == "ok" and summary["totals"]["tax_separate"] is True
    assert "shown separately on this salary card" in summary["totals"]["message"]
    assert {row["key"]: row["amount"] for row in summary["contributions"]} == {
        "withholding_tax": "1701.16", "sss": "1750.00", "philhealth": "875.00", "pagibig": "200.00"}


@pytest.mark.parametrize("start, end, frequency, flagged", [
    ("2026-10-01", "2026-10-31", "monthly", False),
    ("2026-10-15", "2026-10-31", "monthly", False),  # the cutoffs' pay dates over a month: fine
    ("2026-10-16", "2026-10-31", "semi_monthly", False),
    ("2026-01-01", "2026-10-31", "monthly", True),  # a year-to-date total read as one month
    ("2026-10-01", "2026-10-31", "semi_monthly", True),  # a month read as one cutoff would be doubled
    ("2026-10-01", "2026-10-31", "weekly", True),
    (None, "2026-10-31", "monthly", False),
])
def test_the_pay_period_has_to_fit_the_pay_frequency(start, end, frequency, flagged):
    reading = {**MONTH, "pay_period_start": {**MONTH["pay_period_start"], "value": start},
               "pay_period_end": {**MONTH["pay_period_end"], "value": end},
               "pay_frequency": {**MONTH["pay_frequency"], "value": frequency}}
    extraction = PayslipExtraction.model_validate(reading)
    checks = check_pay_period(extraction)
    assert ("pay_frequency" in checks) is flagged
    summary = build_summary(extraction, checks=checks, threshold=0.85)
    assert summary["fields"]["pay_frequency"]["low_confidence"] is flagged
    assert any("longer than" in warning for warning in summary["warnings"]) is flagged


def test_the_card_through_the_app(cpfi_app, cpfi_client):
    cpfi_app.extensions[EXTENSION_KEY] = FakeExtractor(MONTH)
    data = cpfi_client.post("/loan-evaluator/extract",
                            data={"file": (io.BytesIO(salary_card()), "Sample_EmpSalCard_SUP_Oct_2026.xlsx")}).get_json()
    assert data["status"] == "ok" and data["warnings"] == []
    low = sorted(name for name, field in data["fields"].items() if field["low_confidence"])
    assert low == ["pay_period_end", "pay_period_start"]  # worked out from the month, not printed; not on the form
    assert data["job_level"]["key"] == "supervisor"
    assert data["monthly_prefill"]["pay_base"]["value"] == "30473.84"  # the month's net pay, nothing converted
    assert data["monthly_prefill"]["pay_base"]["check_reasons"] == []

    from loan_evaluator.services.monthly_figures import payslip_from_summary
    body = {"payslip": payslip_from_summary(data).model_dump(mode="json"), "monthly": {},
            "employee": {"job_level": "supervisor"}, "request": {}}
    result = cpfi_client.post("/loan-evaluator/assess", json=body).get_json()
    assessment = result["assessment"]
    assert assessment["verdict"] == "AFFORDABLE" and assessment["provisional"] is False
    assert [p["option"]["amount"] for p in assessment["products"]] == ["30000.00"]  # the Salary Loan only
    assert result["monthly"]["basic_salary"]["value"] == "35000.00"


def test_a_daily_rate_uses_cpfis_313_days(cpfi):
    assert cpfi.days_per_year == 313
    assert (Decimal("1341.85") * cpfi.days_per_year / 12).quantize(Decimal("1")) == Decimal("35000")


# ---------------------------------------------------------------- the rank-and-file card

RNF_HEADERS = {1: "No.", 2: "Employee No.", 3: "Employee Name", 4: "Position", 5: "Department", 6: "Period",
               7: "Basic Salary", 8: "Allowance", 9: "Total Income", 10: "Deduction", 19: "Total Deduction",
               20: "Total Tax", 21: "Net Salary"}
RNF_SUB = {8: "OT Regular", 10: "Pagibig Employee Contribution", 11: "Phil Health Employee Contribution",
           12: "SSS Employee Contribution", 13: "Absences", 14: "Tardiness", 15: "SSS Salary Loan",
           16: "HDMF Salary Loan", 17: "Emergency Loan", 18: "MPF Employee Contribution"}
RNF_ROWS = {  # each cutoff's Total Deduction has ₱675.00 that no column shows; the TOTAL row leaves it out
    7: ("RNF_MONTHLY_A_SEMI01 (15 Oct 2026)", 9747, 4253.17, 14000.17, 100, 250, 650, 747.37, 256.91, 403.77, 457.44,
        218.75, 0, 3759.24, 236.83, 10004.10),
    8: ("RNF_MONTHLY_A_SEMI02 (31 Oct 2026)", 9747, 4444.07, 14191.07, 100, 237.35, 350, 0, 70.07, 403.77, 457.44,
        218.75, 350, 2862.38, 400, 10928.69),
    10: ("TOTAL", 19494, 8697.24, 28191.24, 200, 487.35, 1000, 747.37, 326.98, 807.54, 914.88, 437.5, 350, 5271.62,
         636.83, 20932.79),
}


def rnf_card() -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    ws["A1"], ws["A2"] = "Employee Salary Card", "From 15 Oct 2026 to 31 Oct 2026"
    for col, text in RNF_HEADERS.items():
        ws.cell(5, col, text)
    for col, text in RNF_SUB.items():
        ws.cell(6, col, text)
    ws.merge_cells("J5:R5")
    ws["A7"], ws["B7"], ws["C7"], ws["D7"], ws["E7"] = "1", 209900002, "REYES, ANA", "Logistics Encoder", "Outbound"
    for row, values in RNF_ROWS.items():
        for col, value in enumerate(values, start=6):
            ws.cell(row, col, value)
    ws.merge_cells("A8:E8")
    ws["A10"] = "TOTAL:"
    ws.merge_cells("A10:F10")
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


RNF_MONTH = {
    **MONTH,
    "employee_number": cell("209900002", "Employee No.", "B7"), "employee_name": cell("REYES, ANA", "Employee Name", "C7"),
    "job_grade": cell("RNF", "Period", "F7", 0.8), "position": cell("Logistics Encoder", "Position", "D7"),
    "department": cell("Outbound", "Department", "E7"),
    "pay_period_start": {"value": "2026-10-15", "confidence": 0.8, "evidence": None},  # the header's pay dates
    "pay_period_end": {"value": "2026-10-31", "confidence": 0.8, "evidence": None},
    "basic_salary": cell(19494, "Basic Salary", "G10"), "basic_salary_basis": cell("monthly", "Basic Salary", "G10"),
    "gross_pay": cell(28191.24, "Total Income", "I10"), "total_deductions": cell(5271.62, "Total Deduction", "S10"),
    "net_pay": cell(20932.79, "Net Salary", "U10"),
    "deductions": [line("Pagibig Employee Contribution", "PAGIBIG_CONTRIBUTION", 200, "J10"),
                   line("Phil Health Employee Contribution", "PHILHEALTH_CONTRIBUTION", 487.35, "K10"),
                   line("SSS Employee Contribution", "SSS_CONTRIBUTION", 1000, "L10"),
                   line("Absences", "OTHER_DEDUCTION", 747.37, "M10"),
                   line("Tardiness", "OTHER_DEDUCTION", 326.98, "N10"),
                   line("SSS Salary Loan", "SSS_SALARY_LOAN", 807.54, "O10"),
                   line("HDMF Salary Loan", "PAGIBIG_MPL", 914.88, "P10"),
                   line("Emergency Loan", "OTHER_LOAN", 437.5, "Q10"),  # no lender named: the company's
                   line("MPF Employee Contribution", "SSS_CONTRIBUTION", 350, "R10"),
                   line("Total Tax", "WITHHOLDING_TAX", 636.83, "T10")],
}


def test_the_rank_and_file_card_counts_the_deduction_no_column_shows(cpfi_app, cpfi_client):
    cpfi_app.extensions[EXTENSION_KEY] = FakeExtractor(RNF_MONTH)
    data = cpfi_client.post("/loan-evaluator/extract",
                            data={"file": (io.BytesIO(rnf_card()), "Sample_EmpSalCard_RNF_Oct_2026.xlsx")}).get_json()
    assert data["status"] == "ok"
    assert data["warnings"] == [  # no pay-period or line-total false alarms, just the real gap
        "Gross pay minus total deductions and the withholding tax shown separately is ₱22,282.79, but net pay is "
        "₱20,932.79 (off by ₱1,350.00). The payslip may leave a deduction out of its columns."]
    assert data["job_level"] == {"key": "rank_and_file", "label": "Rank and File", "source": "salary card",
                                 "matched": "rnf"}
    rows = {row["key"]: row for row in data["loans"] if row["has_loan"]}
    assert set(rows) == {"sss", "pagibig", "emergency_loan"} and rows["emergency_loan"]["amount"] == "437.50"

    from loan_evaluator.services.monthly_figures import payslip_from_summary
    body = {"payslip": payslip_from_summary(data).model_dump(mode="json"), "monthly": {},
            "employee": {"job_level": "rank_and_file"}, "request": {}}
    result = cpfi_client.post("/loan-evaluator/assess", json=body).get_json()
    monthly = result["monthly"]
    assert monthly["pay_base"]["value"] == "25517.06" and monthly["pay_base"]["check_reasons"] == []
    assert monthly["existing_deductions"]["value"] == "2159.92"  # SSS 807.54 + Pag-IBIG 914.88 + emergency 437.50
    assert monthly["other_deductions"]["value"] == "2424.35"  # absences, tardiness and the ₱1,350.00 not itemized
    assert ("Not itemized on the payslip", "1350.00") in [(b["label"], b["amount"]) for b in
                                                          monthly["other_deductions"]["breakdown"]]
    assert monthly["other_deductions"]["needs_check"]
    rec = result["reconciliation"]
    assert rec["matches"] and rec["unlisted"] == "1350.00" and rec["printed_net"] == "20932.79"
    assert [(row["label"], row["amount"]) for row in rec["rows"]] == [
        ("Gross pay", "28191.24"), ("Withholding tax", "-636.83"), ("SSS, PhilHealth and Pag-IBIG", "-2037.35"),
        ("Net pay before loans", "25517.06"), ("Existing deductions", "-2159.92"), ("Other deductions", "-2424.35"),
        ("Net pay after all deductions", "20932.79")]
    assessment = result["assessment"]
    assert assessment["verdict"] == "AFFORDABLE" and assessment["provisional"]
    (salary,) = assessment["products"]  # the Salary Loan only; the Emergency Loan still being paid counts above
    assert (salary["name"], salary["option"]["amount"]) == ("Salary Loan", "15000.00")


def test_no_gap_is_counted_when_the_tax_is_only_estimated(cpfi):
    from loan_evaluator.schemas import PayslipForm
    from loan_evaluator.services.monthly_figures import compute_monthly, reconcile
    payslip = PayslipForm.model_validate({
        "pay_frequency": {"value": "monthly", "confidence": 0.95}, "gross_pay": {"value": "30000", "confidence": 0.95},
        "net_pay": {"value": "25000", "confidence": 0.95}, "basic_salary": {"value": "30000", "confidence": 0.95},
        "basic_salary_basis": {"value": "monthly", "confidence": 0.95}})
    figures = compute_monthly(payslip, cpfi, 0.85)
    assert figures["other_deductions"].value == 0  # the tax isn't on the payslip, so the gap can't be trusted
    rec = reconcile(payslip, cpfi, 0.85)
    assert rec["unlisted"] is None and rec["rows"][1]["note"] == "government table"
