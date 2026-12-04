"""Withholding tax and SSS, PhilHealth and Pag-IBIG contributions, worked out from the salary.

When the salary card doesn't show one of these, the tool fills it in from the government tables
(policy/government_rates.json), so the pay base isn't overstated. Employee shares only, per pay period:
- SSS: 5% of the monthly salary credit, the gross pay rounded to the nearest ₱500 step from ₱5,000 to ₱35,000.
- PhilHealth: half of 5% of the monthly basic salary, counted from ₱10,000 up to ₱100,000.
- Pag-IBIG: 2% of the monthly basic salary up to ₱10,000 (1% at ₱1,500 or less).
- Withholding tax: the BIR table for the pay period, on gross pay minus the three contributions. All gross
  pay is treated as taxable, so the tax may come out a little high, which keeps the pay base on the safe side.
Contributions are worked out on the monthly amount and split evenly across the pay periods of the month.
Pure Decimal math, no AI.
"""
import json
from dataclasses import dataclass
from decimal import ROUND_FLOOR, ROUND_HALF_UP, Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError

from ..policy import POLICY_DIR, PolicyError
from ..schemas import PayFrequency

CENT = Decimal("0.01")
DEFAULT_RATES = POLICY_DIR / "government_rates.json"
KEYS = ("withholding_tax", "sss", "philhealth", "pagibig")
LABELS = {"withholding_tax": "Withholding tax", "sss": "SSS contribution", "philhealth": "PhilHealth contribution",
          "pagibig": "Pag-IBIG contribution"}
PERIODS_PER_MONTH = {PayFrequency.MONTHLY: Decimal(1), PayFrequency.SEMI_MONTHLY: Decimal(2),
                     PayFrequency.WEEKLY: Decimal(52) / Decimal(12)}
_TABLE_FOR = {PayFrequency.SEMI_MONTHLY: "semi_monthly", PayFrequency.WEEKLY: "weekly"}


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Bracket(_Strict):
    over: Decimal  # the tax is base + rate x (taxable pay - over), for pay above this amount
    base: Decimal
    rate: Decimal


class WithholdingTax(_Strict):
    source: str
    assumption: str
    tables: dict[str, list[Bracket]]


class SSSRates(_Strict):
    source: str
    employee_rate: Decimal
    min_salary_credit: Decimal
    max_salary_credit: Decimal
    salary_credit_step: Decimal


class PhilHealthRates(_Strict):
    source: str
    premium_rate: Decimal
    employee_share: Decimal
    floor: Decimal
    ceiling: Decimal


class PagIbigRates(_Strict):
    source: str
    employee_rate: Decimal
    low_rate: Decimal
    low_rate_up_to: Decimal
    max_compensation: Decimal


class GovernmentRates(_Strict):
    name: str
    as_of: str
    note: str | None = None
    withholding_tax: WithholdingTax
    sss: SSSRates
    philhealth: PhilHealthRates
    pagibig: PagIbigRates


@lru_cache(maxsize=4)
def load_government_rates(path: str | None = None) -> GovernmentRates:
    file = Path(path) if path else DEFAULT_RATES
    try:
        rates = GovernmentRates.model_validate(json.loads(file.read_text(encoding="utf-8")))
    except (OSError, json.JSONDecodeError) as exc:
        raise PolicyError(f"Couldn't read the government rates at {file}: {exc}") from exc
    except ValidationError as exc:
        raise PolicyError(f"The government rates in {file.name} are invalid:\n{exc}") from exc
    for name in ("monthly", "semi_monthly", "weekly"):
        brackets = rates.withholding_tax.tables.get(name)
        if not brackets or [b.over for b in brackets] != sorted(b.over for b in brackets):
            raise PolicyError(f"The {name} withholding tax table in {file.name} is missing or out of order.")
    return rates


# ---------------------------------------------------------------- one item at a time, on monthly amounts

def cents(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def sss_salary_credit(monthly_compensation: Decimal, rates: GovernmentRates) -> Decimal:
    """₱5,250 to ₱5,749.99 is a ₱5,500 credit, and so on; below ₱5,250 is ₱5,000; ₱34,750 and up is ₱35,000."""
    sss = rates.sss
    half = sss.salary_credit_step / 2
    steps = ((monthly_compensation - (sss.min_salary_credit - half)) / sss.salary_credit_step).to_integral_value(
        rounding=ROUND_FLOOR)
    credit = sss.min_salary_credit + sss.salary_credit_step * steps
    return min(max(credit, sss.min_salary_credit), sss.max_salary_credit)


def sss_employee(monthly_compensation: Decimal, rates: GovernmentRates) -> Decimal:
    return cents(sss_salary_credit(monthly_compensation, rates) * rates.sss.employee_rate)


def philhealth_employee(monthly_basic: Decimal, rates: GovernmentRates) -> Decimal:
    ph = rates.philhealth
    counted = min(max(monthly_basic, ph.floor), ph.ceiling)
    return cents(counted * ph.premium_rate * ph.employee_share)


def pagibig_employee(monthly_compensation: Decimal, rates: GovernmentRates) -> Decimal:
    hdmf = rates.pagibig
    rate = hdmf.low_rate if monthly_compensation <= hdmf.low_rate_up_to else hdmf.employee_rate
    return cents(min(max(monthly_compensation, Decimal(0)), hdmf.max_compensation) * rate)


def withholding_tax(taxable: Decimal, frequency: PayFrequency | None, rates: GovernmentRates) -> Decimal:
    """Tax for one pay period, from the BIR table for that pay period (the monthly table when unknown)."""
    table = rates.withholding_tax.tables[_TABLE_FOR.get(frequency, "monthly")]
    bracket = table[0]
    for row in table:
        if taxable > row.over:
            bracket = row
    if taxable <= bracket.over:
        return Decimal("0.00")
    return cents(bracket.base + bracket.rate * (taxable - bracket.over))


# ---------------------------------------------------------------- the four items for one payslip

@dataclass(frozen=True)
class GovernmentItem:
    key: str
    label: str
    amount: Decimal  # per pay period
    monthly: Decimal
    basis: str  # how it was worked out, in one line
    source: str
    used: bool = False  # True when the salary card doesn't show this item, so the tool uses this amount

    def to_json(self) -> dict[str, Any]:
        return {"key": self.key, "label": self.label, "amount": f"{self.amount:.2f}", "monthly": f"{self.monthly:.2f}",
                "basis": self.basis, "source": self.source, "used": self.used}


def periods_per_month(frequency: PayFrequency | None) -> Decimal:
    return PERIODS_PER_MONTH.get(frequency, Decimal(1))


def government_items(gross_per_period: Decimal | None, monthly_basic: Decimal | None,
                     frequency: PayFrequency | None, shown: dict[str, Decimal | None],
                     rates: GovernmentRates) -> dict[str, GovernmentItem]:
    """What the government tables give for this salary, per pay period.

    shown: the amounts the salary card (or HR) gives per pay period; an item missing there is marked used.
    The tax is worked out on gross pay minus the contributions actually deducted (shown, else the table's).
    Returns only the items the salary allows (no gross pay and no basic salary: nothing).
    """
    per_month = periods_per_month(frequency)
    monthly_gross = None if gross_per_period is None else gross_per_period * per_month
    has_basic = monthly_basic is not None and monthly_basic > 0
    basic = monthly_basic if has_basic else monthly_gross
    compensation = monthly_gross if monthly_gross is not None else basic
    if compensation is None or compensation <= 0:
        return {}
    basic_note = "monthly basic salary" if has_basic else "monthly gross pay (basic salary not found)"

    def item(key: str, monthly: Decimal, basis: str, source: str) -> GovernmentItem:
        per_period = cents(monthly / per_month)
        return GovernmentItem(key, LABELS[key], per_period, cents(monthly), basis, source, shown.get(key) is None)

    credit = sss_salary_credit(compensation, rates)
    items = {
        "sss": item("sss", sss_employee(compensation, rates),
                    f"{_pct(rates.sss.employee_rate)} of the ₱{credit:,.0f} monthly salary credit",
                    rates.sss.source),
        "philhealth": item("philhealth", philhealth_employee(basic, rates),
                           f"{_pct(rates.philhealth.premium_rate * rates.philhealth.employee_share)} of the "
                           f"{basic_note}, counted from ₱{rates.philhealth.floor:,.0f} to "
                           f"₱{rates.philhealth.ceiling:,.0f}", rates.philhealth.source),
        "pagibig": item("pagibig", pagibig_employee(basic, rates),
                        f"{_pct(rates.pagibig.employee_rate)} of the {basic_note}, up to "
                        f"₱{rates.pagibig.max_compensation:,.0f}", rates.pagibig.source),
    }
    if gross_per_period is not None:
        deducted = sum(((shown.get(key) if shown.get(key) is not None else items[key].amount)
                        for key in ("sss", "philhealth", "pagibig")), Decimal(0))
        taxable = max(gross_per_period - deducted, Decimal(0))
        period = {PayFrequency.SEMI_MONTHLY: "semi-monthly", PayFrequency.WEEKLY: "weekly"}.get(frequency, "monthly")
        tax = withholding_tax(taxable, frequency, rates)
        items["withholding_tax"] = GovernmentItem(
            "withholding_tax", LABELS["withholding_tax"], tax, cents(tax * per_month),
            f"BIR {period} table on ₱{cents(taxable):,.2f} taxable pay (gross pay minus contributions)",
            rates.withholding_tax.source, shown.get("withholding_tax") is None)
    return {key: items[key] for key in KEYS if key in items}


def _pct(rate: Decimal) -> str:
    return f"{(rate * 100).normalize():f}%"
