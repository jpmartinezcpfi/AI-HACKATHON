"""The loan assessment, end to end: the form as HR left it -> monthly figures -> verdict -> words.

Routes call these functions; so can scripts (scripts/assessment_scenarios.py) and the future HR workflow.
Nothing here trusts the browser's arithmetic: the browser sends the salary-card values with the AI's
confidence and HR's checks, and the server works out every figure and the verdict again. The loan rules
count existing and other deductions together. With loan types (CPFI 3.17), the job level and any company
Salary Loan or Emergency Loan still being paid come from the form too.
"""
import logging
from dataclasses import dataclass
from datetime import date
from typing import Any, Callable, Mapping

from ..ai.base import AIExplainer
from ..errors import LoanEvaluatorError
from ..policy import LoanPolicy, policy_from_config, policy_text_from_config
from ..schemas import AssessRequest
from .affordability import Assessment, AssessmentInput, ExistingLoan, FigureCheck, assess
from .explanation import explain, template_explanation
from .monthly_figures import (
    MonthlyFigure, apply_overrides, compute_monthly, frequency_factor, government_json, monthly_json, reconcile,
)

log = logging.getLogger("loan_evaluator")
MISSING_REASON = "Missing; type the monthly amount in"


@dataclass(frozen=True)
class AssessmentSettings:
    policy: LoanPolicy
    policy_text: str
    threshold: float = 0.85

    @classmethod
    def from_config(cls, config: Mapping[str, Any]) -> "AssessmentSettings":
        return cls(policy=policy_from_config(config), policy_text=policy_text_from_config(config),
                   threshold=float(config.get("LOW_CONFIDENCE_THRESHOLD", 0.85)))


@dataclass
class AssessmentRun:
    figures: dict[str, MonthlyFigure]
    assessment: Assessment
    government: dict[str, Any] | None = None  # the government-table amounts for this salary, per pay period
    reconciliation: dict[str, Any] | None = None  # from gross pay to the payslip's net pay, a month


def monthly_figures_for(request: AssessRequest, settings: AssessmentSettings) -> dict[str, MonthlyFigure]:
    figures = compute_monthly(request.payslip, settings.policy, settings.threshold)
    return apply_overrides(figures, request.monthly)


def existing_loans_for(request: AssessRequest, policy: LoanPolicy) -> dict[str, ExistingLoan]:
    """Company loans of a policy loan type already on the payslip (Existing loans rows), a month and owed."""
    factor, _ = frequency_factor(request.payslip.pay_frequency.value)
    loans = {}
    for row in {product.existing_loan_row for product in policy.products if product.existing_loan_row}:
        item = request.payslip.loans.get(row)
        if item is not None:
            loans[row] = ExistingLoan(monthly=None if item.value is None else item.value * factor, balance=item.balance)
    return loans


def run_assessment(request: AssessRequest, settings: AssessmentSettings, *, today: date | None = None) -> AssessmentRun:
    figures = monthly_figures_for(request, settings)
    checks = tuple(FigureCheck(f.key, f.label, tuple(f.check_reasons) or (MISSING_REASON,))
                   for f in figures.values() if f.needs_check)
    existing, other = figures["existing_deductions"].value, figures["other_deductions"].value
    inputs = AssessmentInput(
        pay_base=figures["pay_base"].value,
        existing_deductions=None if existing is None or other is None else existing + other,
        basic_salary=figures["basic_salary"].value,
        figures_to_check=checks,
        employment_status=request.employee.status,
        date_hired=request.employee.date_hired,
        amount=request.request.amount,
        term_months=request.request.term_months,
        today=today or date.today(),
        job_level=request.employee.job_level,
        existing_loans=existing_loans_for(request, settings.policy),
    )
    try:
        assessment = assess(inputs, settings.policy)
    except ValueError as exc:  # a request the page should have stopped (amount without a term, zero amount)
        raise LoanEvaluatorError(str(exc), code="invalid_request") from exc
    # Metadata only: never amounts or names.
    log.info("assessed verdict=%s reason=%s mode=%s checks=%d counter_offers=%d", assessment.verdict.value,
             assessment.reason.value, assessment.mode, len(assessment.checks), len(assessment.counter_offers))
    return AssessmentRun(figures=figures, assessment=assessment,
                         government=government_json(request.payslip, settings.policy),
                         reconciliation=reconcile(request.payslip, settings.policy, settings.threshold))


def assessment_response(run: AssessmentRun, settings: AssessmentSettings, language: str) -> dict[str, Any]:
    """What /assess returns: the verdict right away, with the standard explanation."""
    return {
        "ok": True,
        "monthly": monthly_json(run.figures),
        "government": run.government,
        "reconciliation": run.reconciliation,
        "assessment": run.assessment.to_json(),
        "explanation": template_explanation(run.assessment, settings.policy, language),
        "policy": settings.policy.public(),
    }


def explanation_response(run: AssessmentRun, settings: AssessmentSettings, language: str,
                         get_explainer: Callable[[], AIExplainer]) -> dict[str, Any]:
    """What /assess/explanation returns: the AI's words if they pass the checks, else the standard ones."""
    return {
        "ok": True,
        "verdict": run.assessment.verdict.value,
        "reason": run.assessment.reason.value,
        "explanation": explain(run.assessment, settings.policy, settings.policy_text, language, get_explainer),
    }
