"""Words for the verdict, and answers about the policy.

AI reads and explains. Code decides. HR makes the final decision.

1. The verdict line ("The employee can borrow up to ₱120,000.00 and pay it over up to 24 months.") is
   written by code, never by the AI, so it shows the moment the rules decide. The standard explanation
   comes from templates (English and Taglish), so every verdict has words even when no AI is available.
   "Needs HR check" verdicts (a figure missing) only ever use the template. A provisional verdict (unsure
   figures) says which figures HR should check before deciding.
2. The AI explanation is written from the verdict facts (numbers already decided by the loan rules, never
   names) and is shown only if it passes these checks; otherwise the standard explanation stays:
   - every number it writes appears in the facts (₱4,500 and ₱4,500.00 count as the same number);
   - the headline has no numbers;
   - it never says the loan is approved or rejected (HR decides);
   - the explanation's wording matches the verdict (word lists below), and a counter-offer sentence
     appears only when the rules made counter-offers;
   - a provisional verdict's explanation tells HR to check the unsure figures.
   With loan types (CPFI 3.17: Salary Loan and Emergency Loan), the facts list each type with its largest
   loan or the reason there is none; when one type can be offered and another can't, the explanation may
   say both, so the verdict-wording check is skipped (the number checks still apply).
3. Policy questions are answered only from the policy text. An answer is shown only if it names a real
   section of the policy and every number in it appears in the policy text; when the AI can't answer,
   the closest policy section is shown instead.
"""
import json
import logging
import re
from decimal import Decimal, InvalidOperation
from typing import Any, Callable

from ..ai.base import AIExplainer
from ..errors import LoanEvaluatorError
from ..policy import LoanPolicy, find_heading, policy_sections
from ..schemas import AIExplanation
from .affordability import Assessment, CounterOffer, ProductResult, Reason, Verdict, peso, percent_str

log = logging.getLogger("loan_evaluator")

LANGUAGES = ("en", "tl")
NOT_COVERED = {
    "en": "The loan policy doesn't cover this. Please check with HR.",
    "tl": "Hindi ito sakop ng loan policy. Pakitanong po sa HR.",
}
_NUMBER = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?")
_LIMIT = r"(?:\d+(?:\.\d+)?% )?(?:deduction )?limit"

# ---------------------------------------------------------------- the checks' word lists

NEVER = re.compile(r"\bapprov|\breject|aprubado|inaprubahan|tinanggihan", re.IGNORECASE)
AGAINST = {  # wording that contradicts the verdict
    Verdict.AFFORDABLE: re.compile(
        r"\bdeclin|\bnot (?:fit|affordable|eligible|allowed|within)\b|\bexceeds?\b|\bno room\b"
        rf"|\babove the {_LIMIT}\b|\bover the {_LIMIT}\b"
        r"|\bhindi (?:pasok|kaya|puwede|pwede|maaari)\b|\blampas\b|\bsobra\b|\bwala nang puwang\b", re.IGNORECASE),
    Verdict.DECLINED: re.compile(
        r"(?<!not )\baffordable\b|\bfits (?:the|this) policy\b"
        rf"|(?<!not )(?<!n't )\bwithin the {_LIMIT}\b|(?<!hindi )\bpasok (?:ito|ang loan|sa)\b", re.IGNORECASE),
}
_FOR_EN = {
    Verdict.AFFORDABLE: r"\bwithin\b|\bfits?\b|\broom\b|\bcan\b|\bafford|\bup to\b|\bspare\b|\bleaves?\b",
    Verdict.DECLINED: (r"\bdeclin|\babove\b|\bover\b|\bexceed|\bno room\b|\btoo\b|\bnot\b|n't\b|\bcannot\b"
                       r"|\bmore than\b|\blonger than\b|\bless than\b|\bonly\b"),
}
_FOR_TL = {
    Verdict.AFFORDABLE: r"\bpasok\b|\bkaya\b|\bpuwang\b|\bpuwede\b|\bpwede\b|\bhanggang\b|\bkakayanin\b|\bmatitira",
    Verdict.DECLINED: r"\bhindi\b|\blampas\b|\bsobra\b|\bwala\b|\bkulang\b|\bmas mahaba\b|\bkakaunti\b|\blang\b",
}
CHECK_NOTE = re.compile(r"\bcheck|\bconfirm|\bverif|i-check|i-confirm|tingnan|suriin|siguraduhin", re.IGNORECASE)
FOR = {  # wording the explanation needs, at least one; Taglish may use English words too
    "en": {verdict: re.compile(pattern, re.IGNORECASE) for verdict, pattern in _FOR_EN.items()},
    "tl": {verdict: re.compile(f"{_FOR_EN[verdict]}|{_FOR_TL[verdict]}", re.IGNORECASE) for verdict in _FOR_EN},
}

# ---------------------------------------------------------------- standard explanations

_TEMPLATES: dict[str, dict[str, tuple[str, str]]] = {
    "en": {
        "WITHIN_LIMIT": (
            "This loan fits the policy",
            "A monthly installment of {inst}{inst_note} for {term} months brings total loan deductions to {total}, "
            "which is {pct} of the monthly {pay} of {base}. That is within the {limit} limit, with {room} a month "
            "to spare, and leaves {remaining} after loans."),
        "WITHIN_LIMIT:exact": (
            "This loan fits the policy",
            "A monthly installment of {inst}{inst_note} for {term} months brings total loan deductions to {total}, "
            "which is {pct} of the monthly {pay} of {base}. That is exactly at the {limit} limit, which the policy "
            "allows, and leaves {remaining} after loans."),
        "HAS_ROOM": (
            "There's room for a new loan",
            "Existing deductions of {existing} are {existing_pct} of the monthly {pay} of {base}, so up to "
            "{max_inst} a month can still go to a new loan under the {limit} limit. The largest loan that fits "
            "is {best} over {best_term} months ({best_inst} a month)."),
        "HAS_ROOM:remaining": (
            "There's room for a new loan",
            "Existing deductions of {existing} are {existing_pct} of the monthly {pay} of {base}. To leave at "
            "least {min_remaining} after loans, up to {max_inst} a month can go to a new loan. The largest loan "
            "that fits is {best} over {best_term} months ({best_inst} a month)."),
        "OVER_LIMIT": (
            "Above the deduction limit",
            "A monthly installment of {inst}{inst_note} for {term} months would bring total loan deductions to "
            "{total}, which is {pct} of the monthly {pay} of {base}. That is above the {limit} limit, which leaves "
            "room for at most {max_inst} a month for a new loan."),
        "LOW_REMAINING_PAY": (
            "Would leave too little pay",
            "A monthly installment of {inst}{inst_note} would leave {remaining} after loans, but the policy "
            "requires at least {min_remaining}. Only up to {max_inst} a month can go to a new loan."),
        "NO_ROOM:over": (
            "No room for a new loan right now",
            "Existing deductions of {existing} are already {existing_pct} of the monthly {pay} of {base}, above "
            "the {limit} limit. No new loan can be offered until they go down."),
        "NO_ROOM:full": (
            "No room for a new loan right now",
            "Existing deductions of {existing} already reach the {limit} limit on the monthly {pay} of {base}. "
            "No new loan can be offered until they go down."),
        "NO_ROOM:tiny": (
            "No room for a new loan right now",
            "Existing deductions of {existing} leave only {max_inst} a month under the {limit} limit, too little "
            "for the smallest loan the policy offers. No new loan can be offered until they go down."),
        "NO_ROOM:remaining": (
            "No room for a new loan right now",
            "With existing deductions of {existing}, a new installment would leave less than {min_remaining} "
            "after loans, which the policy doesn't allow. No new loan can be offered until they go down."),
        "TERM_TOO_LONG": (
            "The term is longer than the policy allows",
            "The policy allows terms of up to {max_term} months, so {term} months can't be offered."),
        "TERM_NOT_OFFERED": (
            "That term isn't offered",
            "The policy offers terms of {terms} months, so {term} months can't be offered."),
        "OVER_BASIC_MULTIPLE": (
            "Above the loan cap",
            "The policy caps loans at {multiple} times the monthly basic salary of {basic}, which is {cap}, so "
            "{amount} can't be offered."),
        "STATUS_NOT_ELIGIBLE": (
            "Employment status isn't eligible",
            "The policy offers salary loans only to {allowed} employees, and this employee is {status}."),
        "TENURE_TOO_SHORT": (
            "Not enough months of service yet",
            "The policy needs at least {min_tenure} months of service, and this employee has {tenure} so far."),
        "CHECK_FIGURES": (
            "HR needs to check some figures first",
            "The tool can't give a verdict until HR checks: {checks}. Confirm each figure or type the right "
            "amount, then press Assess again."),
    },
    "tl": {
        "WITHIN_LIMIT": (
            "Pasok ang loan sa policy",
            "Ang buwanang hulog na {inst}{inst_note} sa loob ng {term} buwan ay magdadala ng kabuuang loan "
            "deductions sa {total}, o {pct} ng buwanang {pay} na {base}. Pasok ito sa {limit} limit, may {room} "
            "pang puwang kada buwan, at may matitirang {remaining} pagkatapos ng loans."),
        "WITHIN_LIMIT:exact": (
            "Pasok ang loan sa policy",
            "Ang buwanang hulog na {inst}{inst_note} sa loob ng {term} buwan ay magdadala ng kabuuang loan "
            "deductions sa {total}, o {pct} ng buwanang {pay} na {base}. Eksaktong nasa {limit} limit ito, na "
            "pinapayagan ng policy, at may matitirang {remaining} pagkatapos ng loans."),
        "HAS_ROOM": (
            "May puwang pa para sa bagong loan",
            "Ang kasalukuyang deductions na {existing} ay {existing_pct} ng buwanang {pay} na {base}, kaya "
            "hanggang {max_inst} kada buwan pa ang puwedeng ilaan sa bagong loan sa ilalim ng {limit} limit. Ang "
            "pinakamalaking loan na kakayanin ay {best} sa loob ng {best_term} buwan ({best_inst} kada buwan)."),
        "HAS_ROOM:remaining": (
            "May puwang pa para sa bagong loan",
            "Ang kasalukuyang deductions na {existing} ay {existing_pct} ng buwanang {pay} na {base}. Para may "
            "matira pang {min_remaining} pagkatapos ng loans, hanggang {max_inst} kada buwan ang puwede sa bagong "
            "loan. Ang pinakamalaking loan na kakayanin ay {best} sa loob ng {best_term} buwan ({best_inst} kada "
            "buwan)."),
        "OVER_LIMIT": (
            "Lampas sa deduction limit",
            "Ang buwanang hulog na {inst}{inst_note} sa loob ng {term} buwan ay magdadala ng kabuuang loan "
            "deductions sa {total}, o {pct} ng buwanang {pay} na {base}. Lampas ito sa {limit} limit, na "
            "pumapayag lang ng hanggang {max_inst} kada buwan para sa bagong loan."),
        "LOW_REMAINING_PAY": (
            "Kakaunti na ang matitirang sahod",
            "Kapag {inst}{inst_note} ang buwanang hulog, {remaining} na lang ang matitira pagkatapos ng loans, "
            "pero kailangan ng policy na may matira na kahit {min_remaining}. Hanggang {max_inst} kada buwan "
            "lang ang puwede sa bagong loan."),
        "NO_ROOM:over": (
            "Wala nang puwang para sa bagong loan",
            "Ang kasalukuyang deductions na {existing} ay {existing_pct} na ng buwanang {pay} na {base}, lampas sa "
            "{limit} limit. Walang bagong loan na maio-offer hangga't hindi bumababa ang mga ito."),
        "NO_ROOM:full": (
            "Wala nang puwang para sa bagong loan",
            "Ang kasalukuyang deductions na {existing} ay umaabot na sa {limit} limit ng buwanang {pay} na "
            "{base}. Walang bagong loan na maio-offer hangga't hindi bumababa ang mga ito."),
        "NO_ROOM:tiny": (
            "Wala nang puwang para sa bagong loan",
            "Ang kasalukuyang deductions na {existing} ay nag-iiwan na lang ng {max_inst} kada buwan sa ilalim ng "
            "{limit} limit, kulang para sa pinakamaliit na loan. Walang bagong loan na maio-offer hangga't hindi "
            "bumababa ang mga ito."),
        "NO_ROOM:remaining": (
            "Wala nang puwang para sa bagong loan",
            "Sa kasalukuyang deductions na {existing}, kulang na sa {min_remaining} ang matitira kapag may bagong "
            "hulog, at hindi ito pinapayagan ng policy. Walang bagong loan na maio-offer hangga't hindi bumababa "
            "ang mga ito."),
        "TERM_TOO_LONG": (
            "Mas mahaba ang term kaysa sa pinapayagan",
            "Hanggang {max_term} buwan lang ang term na pinapayagan ng policy, kaya hindi maio-offer ang {term} "
            "buwan."),
        "TERM_NOT_OFFERED": (
            "Hindi available ang term na iyan",
            "Ang mga term na inaalok ng policy ay {terms} buwan, kaya hindi maio-offer ang {term} buwan."),
        "OVER_BASIC_MULTIPLE": (
            "Lampas sa loan cap",
            "Hanggang {multiple} beses lang ng buwanang basic salary na {basic}, o {cap}, ang puwedeng i-loan "
            "ayon sa policy, kaya hindi maio-offer ang {amount}."),
        "STATUS_NOT_ELIGIBLE": (
            "Hindi pa eligible ang employment status",
            "Para lang sa mga {allowed} na empleyado ang salary loan ayon sa policy, at {status} ang empleyadong "
            "ito."),
        "TENURE_TOO_SHORT": (
            "Kulang pa ang buwan ng serbisyo",
            "Kailangan ng policy ng hindi bababa sa {min_tenure} buwan ng serbisyo, at {tenure} buwan pa lang ang "
            "empleyadong ito."),
        "CHECK_FIGURES": (
            "Kailangan munang i-check ng HR ang ilang figures",
            "Hindi pa makapagbibigay ng verdict ang tool hangga't hindi naiche-check ng HR ang: {checks}. "
            "I-confirm ang bawat figure o i-type ang tamang halaga, saka pindutin ulit ang Assess."),
    },
}
_OFFER_ITEMS = {
    "en": {"lower_amount": "{amount} over {term} months ({inst} a month)",
           "change_term": "the full {amount} over {term} months ({inst} a month)"},
    "tl": {"lower_amount": "{amount} sa loob ng {term} buwan ({inst} kada buwan)",
           "change_term": "buong {amount} sa loob ng {term} buwan ({inst} kada buwan)"},
}


_VERDICT_LINES = {  # written by code, with the decided numbers; shown as the verdict's title
    "en": {
        "HAS_ROOM": "The employee can borrow up to {best} and pay it over up to {best_term} months.",
        "WITHIN_LIMIT": "The employee can borrow {amount} and pay it over {term} months ({inst} a month).",
        "TOO_MUCH": "{amount} over {term} months is too much. The employee can borrow up to {best} and pay it "
                    "over up to {best_term} months.",
        "TERM_TOO_LONG": "{term} months is longer than the policy allows. The employee can borrow up to {best} and "
                         "pay it over up to {best_term} months.",
        "TERM_NOT_OFFERED": "{term} months isn't offered. The employee can borrow up to {best} and pay it over up "
                            "to {best_term} months.",
        "OVER_BASIC_MULTIPLE": "{amount} is above the loan cap. The employee can borrow up to {best} and pay it "
                               "over up to {best_term} months.",
        "NO_ROOM": "The employee can't take a new loan right now.",
        "NOT_ELIGIBLE": "The employee can't take a salary loan yet.",
        "CHECK_FIGURES": "HR needs to fill in some figures before the tool can give a verdict.",
    },
    "tl": {
        "HAS_ROOM": "Puwedeng humiram ang empleyado ng hanggang {best} at bayaran ito nang hanggang {best_term} "
                    "buwan.",
        "WITHIN_LIMIT": "Puwedeng humiram ang empleyado ng {amount} at bayaran ito sa loob ng {term} buwan ({inst} "
                        "kada buwan).",
        "TOO_MUCH": "Masyadong malaki ang {amount} sa loob ng {term} buwan. Hanggang {best} ang puwedeng hiramin "
                    "ng empleyado, bayaran nang hanggang {best_term} buwan.",
        "TERM_TOO_LONG": "Mas mahaba ang {term} buwan sa pinapayagan ng policy. Hanggang {best} ang puwedeng "
                         "hiramin ng empleyado, bayaran nang hanggang {best_term} buwan.",
        "TERM_NOT_OFFERED": "Hindi inaalok ang {term} buwan. Hanggang {best} ang puwedeng hiramin ng empleyado, "
                            "bayaran nang hanggang {best_term} buwan.",
        "OVER_BASIC_MULTIPLE": "Lampas sa loan cap ang {amount}. Hanggang {best} ang puwedeng hiramin ng "
                               "empleyado, bayaran nang hanggang {best_term} buwan.",
        "NO_ROOM": "Hindi pa puwedeng kumuha ng bagong loan ang empleyado.",
        "NOT_ELIGIBLE": "Hindi pa puwedeng kumuha ng salary loan ang empleyado.",
        "CHECK_FIGURES": "Kailangan munang punan ng HR ang ilang figures bago magbigay ng verdict ang tool.",
    },
}
_VERDICT_LINE_KEYS = {
    Reason.HAS_ROOM: "HAS_ROOM", Reason.WITHIN_LIMIT: "WITHIN_LIMIT", Reason.OVER_LIMIT: "TOO_MUCH",
    Reason.LOW_REMAINING_PAY: "TOO_MUCH", Reason.TERM_TOO_LONG: "TERM_TOO_LONG",
    Reason.TERM_NOT_OFFERED: "TERM_NOT_OFFERED", Reason.OVER_BASIC_MULTIPLE: "OVER_BASIC_MULTIPLE",
    Reason.NO_ROOM: "NO_ROOM", Reason.STATUS_NOT_ELIGIBLE: "NOT_ELIGIBLE", Reason.TENURE_TOO_SHORT: "NOT_ELIGIBLE",
    Reason.NOT_AVAILABLE: "NO_ROOM", Reason.CHECK_FIGURES: "CHECK_FIGURES",
}
_PROVISIONAL = {
    "en": "Before deciding, HR should check: {checks}.",
    "tl": "Bago magdesisyon, i-check muna ng HR ang: {checks}.",
}


def _language(language: str | None) -> str:
    return language if language in LANGUAGES else "en"


def _template_key(a: Assessment) -> str:
    if a.reason is Reason.WITHIN_LIMIT and a.result is not None and a.result.room_after == 0:
        return "WITHIN_LIMIT:exact"
    if a.reason is Reason.HAS_ROOM and a.binding_rule == "min_remaining_pay":
        return "HAS_ROOM:remaining"
    if a.reason is Reason.NO_ROOM:
        if a.existing_deductions > a.limit_amount:
            return "NO_ROOM:over"
        if a.binding_rule == "min_remaining_pay":
            return "NO_ROOM:remaining"
        return "NO_ROOM:tiny" if a.max_installment > 0 else "NO_ROOM:full"
    return a.reason.value


def _terms_text(terms: list[int], language: str) -> str:
    words = [str(t) for t in terms]
    if len(words) == 1:
        return words[0]
    return ", ".join(words[:-1]) + (" o " if language == "tl" else " or ") + words[-1]


def _values(a: Assessment, policy: LoanPolicy, language: str) -> dict[str, str]:
    """Everything a template may say, already formatted. Missing values are blank, never 'None'."""
    def money(value: Decimal | None) -> str:
        return "" if value is None else peso(value)

    rules = policy.optional_rules
    interest = policy.interest.method != "none" and policy.interest.annual_rate > 0
    values = {
        "limit": policy.limit_percent,
        "pay": policy.pay_base_label,
        "base": money(a.pay_base),
        "existing": money(a.existing_deductions),
        "existing_pct": "" if a.existing_percent is None else percent_str(a.existing_percent),
        "max_inst": money(a.max_installment),
        "amount": money(a.request_amount),
        "term": "" if a.request_term is None else str(a.request_term),
        "max_term": str(policy.max_term_months),
        "terms": _terms_text(policy.allowed_terms, language),
        "min_remaining": money(rules.min_remaining_pay),
        "cap": money(a.cap_amount),
        "basic": money(a.basic_salary),
        "multiple": "" if rules.max_loan_multiple_of_basic is None else f"{rules.max_loan_multiple_of_basic.normalize():f}",
        "allowed": " / ".join(rules.eligible_employment_statuses or []),
        "status": a.employment_status or "",
        "min_tenure": "" if rules.min_tenure_months is None else str(rules.min_tenure_months),
        "tenure": "" if a.tenure_months is None else str(a.tenure_months),
        "checks": "; ".join(check.label for check in a.checks),
        "inst_note": (" (kasama ang interest)" if language == "tl" else " (including interest)") if interest else "",
        "inst": "", "total": "", "pct": "", "room": "", "remaining": "",
        "best": "", "best_term": "", "best_inst": "",
    }
    if a.result is not None:
        values.update(
            inst=peso(a.result.schedule.installment),
            total=peso(a.result.total_deductions),
            pct=percent_str(a.result.deduction_percent),
            room=peso(max(a.result.room_after, Decimal(0))),
            remaining=peso(a.result.remaining_pay),
        )
    best = a.best_offer
    if best is not None:
        values.update(best=peso(best.amount), best_term=str(best.term_months),
                      best_inst=peso(best.schedule.installment))
    return values


def offers_sentence(offers: list[CounterOffer], language: str) -> str | None:
    if not offers:
        return None
    items = [_OFFER_ITEMS[language][offer.kind].format(
        amount=peso(offer.option.amount), term=offer.option.term_months, inst=peso(offer.option.schedule.installment))
        for offer in offers]
    if language == "tl":
        joined = items[0] if len(items) == 1 else f"{', '.join(items[:-1])}, o ang {items[-1]}"
        return f"Puwedeng i-offer ng HR ang {joined}."
    joined = items[0] if len(items) == 1 else f"{', '.join(items[:-1])}, or {items[-1]}"
    return f"HR can offer {joined}."


def section_for(a: Assessment, policy: LoanPolicy) -> str:
    sections = policy.sections
    if a.reason is Reason.NOT_AVAILABLE and a.products:
        return a.products[0].section
    if a.reason in (Reason.TERM_TOO_LONG, Reason.TERM_NOT_OFFERED):
        return sections.terms
    if a.reason in (Reason.STATUS_NOT_ELIGIBLE, Reason.TENURE_TOO_SHORT):
        return sections.eligibility
    if a.reason is Reason.CHECK_FIGURES:
        return sections.decision
    return sections.limit


def template_explanation(a: Assessment, policy: LoanPolicy, language: str = "en") -> dict[str, Any]:
    language = _language(language)
    values = _values(a, policy, language)
    if a.products and a.reason in (Reason.HAS_ROOM, Reason.NOT_AVAILABLE):
        headline, explanation = _products_explanation(a, values, language)
    else:
        headline, text = _TEMPLATES[language][_template_key(a)]
        explanation = text.format(**values)
    if a.provisional:
        explanation += " " + _PROVISIONAL[language].format(checks=values["checks"])
    return {
        "verdict_line": verdict_line(a, policy, language),
        "headline": headline,
        "explanation": explanation,
        "counter_offer_sentence": offers_sentence(a.counter_offers, language),
        "policy_reference": section_for(a, policy),
        "policy_name": policy.name,
        "policy_is_sample": policy.is_sample,
        "language": language,
        "source": "template",
        "verdict": a.verdict.value,
        "reason": a.reason.value,
        "provisional": a.provisional,
        "note": None,
    }


def verdict_line(a: Assessment, policy: LoanPolicy, language: str = "en") -> str:
    """The verdict in one sentence, with the decided numbers: what the employee can borrow, for how long."""
    language = _language(language)
    if a.products and a.reason is Reason.HAS_ROOM:
        return _products_verdict_line(a, language)
    return _VERDICT_LINES[language][_VERDICT_LINE_KEYS[a.reason]].format(**_values(a, policy, language))


# ---------------------------------------------------------------- loan types (CPFI 3.17)

_PRODUCT_TEXT = {
    "en": {
        "headline": {"HAS_ROOM": "There's room for a new loan", "NOT_AVAILABLE": "No loan type can be offered right now"},
        "room": ("Existing deductions of {existing} are {existing_pct} of the monthly {pay} of {base}, so up to "
                 "{max_inst} a month can still go to new loans under the {limit} limit."),
        "policy_max": "{name}: up to the {level} maximum of {amount}, paid {each} for {term} months ({count} "
                      "installments, {interest}).",
        "deduction_limit": "{name}: up to {amount}, the most the {limit} limit allows, paid {each} for {term} "
                           "months ({count} installments, {interest}).",
        "existing_balance": "{name}: up to {amount}, what is left of the {level} maximum of {max} after the "
                            "{balance} still owed, paid {each} for {term} months ({count} installments, {interest}).",
        "existing_loan": "A new {name} has to wait until the current one is fully paid.",
        "max_used": "The {balance} still owed on the current {name} already uses the {level} maximum of {max}.",
        "no_room": "Even the smallest {name} doesn't fit under the limit.",
        "not_eligible": "A {name} needs at least {min_service} months of service, and the employee has {tenure}.",
        "apart": ("Both loans at once would take {together} a month, more than the {max_inst} room, so the "
                  "employee can take one of them at these amounts, or smaller amounts of both."),
        "assumed_level": ("The job level isn't set, so the {level} maximums are used; choose the employee's job "
                          "level if it is higher."),
        "assumed_balance": ("The payslip doesn't show the {name} balance, so the most it could be ({balance}) is "
                            "used; type the balance for an exact figure."),
        "each": {1: "{inst} a month", 2: "{inst} every payday"},
        "no_interest": "no interest",
        "interest": "{rate}% interest a year, {total} in all",
        "line": "up to {amount} as {article} {name}, paid over {term} months",
        "line_start": "The employee can borrow {items}.",
        "line_join": ", or ",
        "line_unavailable": {"existing_loan": "A new {name} has to wait until the current one is fully paid.",
                             "max_used": "The {name} maximum is already used.",
                             "not_eligible": "A {name} needs more months of service.",
                             "no_room": "No {name} fits under the limit."},
    },
    "tl": {
        "headline": {"HAS_ROOM": "May puwang pa para sa bagong loan",
                     "NOT_AVAILABLE": "Walang loan na maio-offer sa ngayon"},
        "room": ("Ang kasalukuyang deductions na {existing} ay {existing_pct} ng buwanang {pay} na {base}, kaya "
                 "hanggang {max_inst} kada buwan pa ang puwedeng ilaan sa bagong loan sa ilalim ng {limit} limit."),
        "policy_max": "{name}: hanggang sa {level} maximum na {amount}, hulog na {each} sa loob ng {term} buwan "
                      "({count} hulog, {interest}).",
        "deduction_limit": "{name}: hanggang {amount}, ang pinakamalaking kaya sa ilalim ng {limit} limit, hulog na "
                           "{each} sa loob ng {term} buwan ({count} hulog, {interest}).",
        "existing_balance": "{name}: hanggang {amount}, ang natitira sa {level} maximum na {max} matapos ibawas ang "
                            "{balance} na utang pa, hulog na {each} sa loob ng {term} buwan ({count} hulog, "
                            "{interest}).",
        "existing_loan": "Kailangan munang matapos bayaran ang kasalukuyang {name} bago kumuha ng bago.",
        "max_used": "Ang {balance} na utang pa sa kasalukuyang {name} ay umaabot na sa {level} maximum na {max}.",
        "no_room": "Hindi kasya kahit ang pinakamaliit na {name} sa ilalim ng limit.",
        "not_eligible": ("Kailangan ng {name} ng hindi bababa sa {min_service} buwan ng serbisyo, at {tenure} buwan "
                         "pa lang ang empleyado."),
        "apart": ("Kung sabay ang dalawang loan, {together} kada buwan ang ibabawas, lampas sa {max_inst} na puwang, "
                  "kaya isa lang ang puwede sa ganitong halaga, o mas maliit na halaga kung sabay."),
        "assumed_level": ("Hindi pa naka-set ang job level, kaya ang {level} maximum ang ginamit; piliin ang job "
                          "level ng empleyado kung mas mataas ito."),
        "assumed_balance": ("Hindi nakalagay sa payslip ang balance ng {name}, kaya ang pinakamalaking puwede "
                            "({balance}) ang ginamit; i-type ang balance para eksakto."),
        "each": {1: "{inst} kada buwan", 2: "{inst} kada sahod"},
        "no_interest": "walang interest",
        "interest": "{rate}% interest kada taon, {total} lahat-lahat",
        "line": "hanggang {amount} bilang {name}, babayaran sa loob ng {term} buwan",
        "line_start": "Puwedeng humiram ang empleyado ng {items}.",
        "line_join": ", o ",
        "line_unavailable": {"existing_loan": "Kailangan munang matapos bayaran ang kasalukuyang {name}.",
                             "max_used": "Nagamit na ang maximum ng {name}.",
                             "not_eligible": "Kulang pa ang buwan ng serbisyo para sa {name}.",
                             "no_room": "Walang {name} na kasya sa ilalim ng limit."},
    },
}


def _interest_words(product: ProductResult, words: dict[str, Any]) -> str:
    option = product.option
    if option is None or option.schedule.total_interest <= 0:
        return words["no_interest"]
    rate = product.interest.split("%")[0]
    return words["interest"].format(rate=rate, total=peso(option.schedule.total_repayment))


def _product_values(a: Assessment, product: ProductResult, values: dict[str, str], language: str) -> dict[str, str]:
    words = _PRODUCT_TEXT[language]
    option = product.option
    return {
        **values,
        "name": product.name,
        "level": a.job_level.label if a.job_level else "",
        "max": peso(product.max_amount),
        "amount": "" if option is None else peso(option.amount),
        "term": str(product.term_months),
        "count": str(product.installments),
        "each": "" if option is None else words["each"][product.installments_per_month].format(
            inst=peso(option.schedule.installment)),
        "interest": _interest_words(product, words),
        "balance": "" if product.existing_balance is None else peso(product.existing_balance),
        "min_service": "" if product.min_service_months is None else str(product.min_service_months),
        "tenure": "" if a.tenure_months is None else str(a.tenure_months),
        "article": "an" if product.name[:1].lower() in "aeiou" else "a",
    }


def _products_explanation(a: Assessment, values: dict[str, str], language: str) -> tuple[str, str]:
    words = _PRODUCT_TEXT[language]
    sentences = [words["room"].format(**values)]
    for product in a.products:
        key = product.limited_by if product.status == "available" else product.status
        sentences.append(words[key].format(**_product_values(a, product, values, language)))
    available = a.available_products
    if len(available) > 1 and a.all_fit_together is False:
        together = sum((product.option.schedule.monthly for product in available), Decimal(0))
        sentences.append(words["apart"].format(together=peso(together), max_inst=values["max_inst"]))
    for product in a.products:
        if product.balance_assumed:
            sentences.append(words["assumed_balance"].format(**_product_values(a, product, values, language)))
    if a.job_level_assumed and a.job_level is not None:
        sentences.append(words["assumed_level"].format(level=a.job_level.label))
    return words["headline"][a.reason.value], " ".join(sentences)


def _products_verdict_line(a: Assessment, language: str) -> str:
    words = _PRODUCT_TEXT[language]
    items = [words["line"].format(amount=peso(p.option.amount), name=p.name, term=p.term_months,
                                  article="an" if p.name[:1].lower() in "aeiou" else "a")
             for p in a.available_products]
    line = words["line_start"].format(items=words["line_join"].join(items))
    extra = [words["line_unavailable"][p.status].format(name=p.name) for p in a.products
             if p.status != "available" and p.status in words["line_unavailable"]]
    return " ".join([line, *extra])


# ---------------------------------------------------------------- facts for the AI (no names, ever)

_REASON_MEANING = {
    Reason.WITHIN_LIMIT: "The requested loan fits the deduction limit.",
    Reason.HAS_ROOM: "No amount was requested; this shows the room for a new loan and the largest loan that fits.",
    Reason.OVER_LIMIT: "The new installment would take total loan deductions above the deduction limit.",
    Reason.LOW_REMAINING_PAY: "The new installment would leave less pay after loans than the policy requires.",
    Reason.NO_ROOM: "Existing deductions leave no room for a new loan.",
    Reason.TERM_TOO_LONG: "The requested term is longer than the policy allows.",
    Reason.TERM_NOT_OFFERED: "The requested term is not one of the terms the policy offers.",
    Reason.OVER_BASIC_MULTIPLE: "The requested amount is above the policy's cap based on basic salary.",
    Reason.STATUS_NOT_ELIGIBLE: "The employment status is not eligible under the policy.",
    Reason.TENURE_TOO_SHORT: "The employee doesn't have enough months of service yet.",
    Reason.NOT_AVAILABLE: ("No loan type can be offered right now: one is still being paid, or the balance still "
                           "owed uses up its maximum."),
    Reason.CHECK_FIGURES: "HR has to check some figures before there is a verdict.",
}
_PRODUCTS_HAS_ROOM = "This shows the largest loan of each type the employee can take, and why a type can't be offered."
_OFFER_TYPES = {"lower_amount": "smaller loan, same term", "change_term": "same amount, different term"}


def build_facts(a: Assessment, policy: LoanPolicy) -> dict[str, Any]:
    def money(value: Decimal | None) -> str | None:
        return None if value is None else peso(value)

    interest = policy.interest
    facts: dict[str, Any] = {
        "verdict": a.verdict.value,
        "reason": _PRODUCTS_HAS_ROOM if a.products and a.reason is Reason.HAS_ROOM else _REASON_MEANING[a.reason],
        "policy": {
            "deduction_limit": f"{policy.limit_percent} of {policy.pay_base_long_label.lower()}",
            "terms_offered_months": policy.allowed_terms,
            "longest_term_months": policy.max_term_months,
            "interest": "none" if interest.method == "none" or interest.annual_rate == 0
            else f"{interest.method}, {(interest.annual_rate * 100).normalize():f}% a year",
            "section_for_this_verdict": section_for(a, policy),
        },
        "monthly_pay_base": money(a.pay_base),
        "existing_monthly_loan_deductions": money(a.existing_deductions),
        "existing_deductions_share_of_pay": None if a.existing_percent is None else percent_str(a.existing_percent),
        "deduction_limit_amount": money(a.limit_amount),
        "room_for_a_new_monthly_installment": money(a.max_installment),
    }
    if a.request_amount is not None:
        facts["request"] = {"amount": peso(a.request_amount), "term_months": a.request_term}
    if a.result is not None:
        result = a.result
        facts["request_result"] = {
            "monthly_installment": peso(result.schedule.installment),
            "total_monthly_loan_deductions": peso(result.total_deductions),
            "share_of_pay": percent_str(result.deduction_percent),
            "pay_left_after_loans": peso(result.remaining_pay),
            ("room_left_each_month" if result.room_after >= 0 else "over_the_room_by"): peso(abs(result.room_after)),
        }
        if result.schedule.last_installment != result.schedule.installment:
            facts["request_result"]["last_installment"] = peso(result.schedule.last_installment)
        if result.schedule.total_interest > 0:
            facts["request_result"]["total_repayment"] = peso(result.schedule.total_repayment)
            facts["request_result"]["total_interest"] = peso(result.schedule.total_interest)
    if a.counter_offers:
        facts["counter_offers"] = [{
            "type": _OFFER_TYPES[offer.kind],
            "amount": peso(offer.option.amount),
            "term_months": offer.option.term_months,
            "monthly_installment": peso(offer.option.schedule.installment),
            "share_of_pay": percent_str(offer.option.deduction_percent),
        } for offer in a.counter_offers]
    best = a.best_offer
    if a.reason is Reason.HAS_ROOM and best is not None:
        facts["largest_loan_that_fits"] = {"amount": peso(best.amount), "term_months": best.term_months,
                                           "monthly_installment": peso(best.schedule.installment)}
    if a.cap_amount is not None:
        facts["loan_cap_from_basic_salary"] = peso(a.cap_amount)
    if a.binding_rule == "min_remaining_pay" and policy.optional_rules.min_remaining_pay is not None:
        facts["minimum_pay_left_after_loans"] = peso(policy.optional_rules.min_remaining_pay)
    if a.reason is Reason.STATUS_NOT_ELIGIBLE:
        facts["employment_status"] = a.employment_status
        facts["eligible_statuses"] = policy.optional_rules.eligible_employment_statuses
    if a.reason is Reason.TENURE_TOO_SHORT:
        facts["months_of_service"] = a.tenure_months
        facts["months_of_service_needed"] = policy.optional_rules.min_tenure_months
    if a.products:
        _product_facts(a, policy, facts)
    if a.provisional:
        facts["figures_to_check"] = [f"{check.label}: {'; '.join(check.reasons)}" for check in a.checks]
    return {key: value for key, value in facts.items() if value is not None}


PRODUCT_STATUS = {
    "available": "can be offered",
    "existing_loan": "not available: one is still being paid and must be fully paid first",
    "max_used": "not available: the balance still owed already uses the maximum",
    "no_room": "not available: nothing fits under the deduction limit",
    "not_eligible": "not available: not enough months of service",
}
_LIMITED_BY = {
    "policy_max": "the maximum for the job level",
    "existing_balance": "what is left of the maximum after the balance still owed",
    "deduction_limit": "the deduction limit",
}


def _product_facts(a: Assessment, policy: LoanPolicy, facts: dict[str, Any]) -> None:
    """Loan types replace the per-term facts: each type's largest loan, or why there is none."""
    facts["policy"].pop("terms_offered_months", None)
    facts["policy"].pop("longest_term_months", None)
    facts["policy"].pop("interest", None)
    facts.pop("largest_loan_that_fits", None)
    facts["job_level"] = a.job_level.label if a.job_level else None
    if a.job_level_assumed:
        facts["job_level_note"] = "not set by HR, so the lowest maximums are used"
    types = []
    for product in a.products:
        fact: dict[str, Any] = {
            "name": product.name,
            "status": PRODUCT_STATUS[product.status],
            "maximum_for_job_level": peso(product.max_amount),
            "term_months": product.term_months,
            "installments": product.installments,
            "paid": "twice a month (every payday)" if product.installments_per_month == 2 else "monthly",
            "interest": product.interest,
            "section": product.section,
        }
        if product.existing_balance is not None:
            fact["balance_still_owed"] = peso(product.existing_balance)
            if product.balance_assumed:
                fact["balance_note"] = "not on the payslip, so the most it could be is used"
        if product.status == "not_eligible":
            fact["months_of_service_needed"] = product.min_service_months
            fact["months_of_service"] = a.tenure_months
        option = product.option
        if option is not None:
            fact.update({
                "largest_loan_that_fits": peso(option.amount),
                "limited_by": _LIMITED_BY[product.limited_by],
                "installment_each_payday" if product.installments_per_month == 2 else "monthly_installment":
                    peso(option.schedule.installment),
                "deducted_a_month": peso(option.schedule.monthly),
                "loan_deductions_share_of_pay_with_this_loan": percent_str(option.deduction_percent),
            })
            if option.schedule.total_interest > 0:
                fact["total_repayment"] = peso(option.schedule.total_repayment)
                fact["total_interest"] = peso(option.schedule.total_interest)
        fact["conditions_hr_confirms"] = product.conditions
        types.append(fact)
    facts["loan_types"] = types
    if len(a.available_products) > 1:
        facts["available_loan_types_fit_together"] = bool(a.all_fit_together)


def numbers_in(text: str | None) -> set[Decimal]:
    found: set[Decimal] = set()
    for match in _NUMBER.finditer(text or ""):
        try:
            found.add(Decimal(match.group(0).replace(",", "")))
        except InvalidOperation:
            continue
    return found


def check_explanation(ai: AIExplanation, facts: dict[str, Any], verdict: Verdict, language: str) -> list[str]:
    """Problem codes; empty means the AI's wording can be shown."""
    problems = []
    allowed = numbers_in(json.dumps(facts, ensure_ascii=False))
    texts = [ai.headline, ai.explanation, ai.counter_offer_sentence]
    if any(numbers_in(text) - allowed for text in texts):
        problems.append("number_not_in_facts")
    if ai.headline and re.search(r"\d", ai.headline):
        problems.append("number_in_headline")
    if any(text and NEVER.search(text) for text in texts):
        problems.append("approval_wording")
    statuses = [str(item.get("status", "")) for item in facts.get("loan_types") or []]
    mixed = any(s != PRODUCT_STATUS["available"] for s in statuses) and not all(
        s == PRODUCT_STATUS["no_room"] for s in statuses)  # one loan type can be offered and another can't
    if verdict in AGAINST:
        if not mixed and (AGAINST[verdict].search(ai.explanation)
                          or (ai.headline and AGAINST[verdict].search(ai.headline))):
            problems.append("contradicts_verdict")
        if not FOR[_language(language)][verdict].search(ai.explanation):
            problems.append("verdict_not_stated")
    if ai.counter_offer_sentence and "counter_offers" not in facts:
        problems.append("offer_without_counter_offers")
    if "figures_to_check" in facts and not CHECK_NOTE.search(ai.explanation):
        problems.append("check_note_missing")
    return problems


def explain(a: Assessment, policy: LoanPolicy, policy_text: str, language: str,
            get_explainer: Callable[[], AIExplainer]) -> dict[str, Any]:
    """The AI explanation if it passes the checks, else the standard one with a note saying why."""
    language = _language(language)
    template = template_explanation(a, policy, language)
    if a.verdict is Verdict.NEEDS_HR_CHECK:
        return template
    facts = build_facts(a, policy)
    try:
        result = get_explainer().explain(facts, policy_text, language)
    except LoanEvaluatorError as exc:
        log.info("AI explanation unavailable: %s", exc.code)
        return {**template, "note": f"AI explanation not available: {exc.message}"}
    except Exception:  # an explanation is optional; never fail the page over it
        log.exception("Unexpected error while writing an AI explanation")
        return {**template, "note": "AI explanation not available right now."}
    problems = check_explanation(result.explanation, facts, a.verdict, language)
    if problems:
        log.info("AI explanation failed checks: %s", ",".join(problems))  # codes only, never the text
        return {**template, "note": "The AI's wording didn't pass the number and verdict checks, so the standard "
                                    "explanation is shown."}
    ai = result.explanation
    offer = ai.counter_offer_sentence if a.counter_offers and ai.counter_offer_sentence else None
    return {
        **template,
        "headline": ai.headline or template["headline"],
        "explanation": ai.explanation,
        "counter_offer_sentence": offer or template["counter_offer_sentence"],
        "policy_reference": find_heading(ai.policy_reference, policy_text) or template["policy_reference"],
        "source": "ai",
        "provider": result.provider,
        "model": result.model,
        "note": result.note,
    }


# ---------------------------------------------------------------- policy questions

_STOP_WORDS = {
    "the", "and", "for", "are", "can", "does", "what", "when", "how", "many", "much", "who", "with", "our", "this",
    "that", "there", "have", "has", "will", "would", "should", "could", "about", "into", "from", "they", "their",
    "any", "all", "some", "get", "may", "not", "you", "your", "there", "here", "which", "than", "then", "also",
    "loan", "loans", "policy", "employee", "employees", "salary", "ang", "mga", "kung", "para", "pwede", "puwede",
    "ilang", "paano", "sino", "ano", "yung", "nang", "naman", "lang", "din", "rin",
}
_WORD = re.compile(r"[a-zñ0-9-]{3,}")


def closest_section(question: str, policy_text: str) -> str | None:
    """The policy section sharing the most words with the question (used when the AI can't answer).
    A word in a heading counts twice."""
    words = {w for w in _WORD.findall(question.casefold()) if w not in _STOP_WORDS}
    best, best_score = None, 0
    for heading, body in policy_sections(policy_text).items():
        in_heading = words & set(_WORD.findall(heading.casefold()))
        score = 2 * len(in_heading) + len((words - in_heading) & set(_WORD.findall(body.casefold())))
        if score > best_score:
            best, best_score = heading, score
    return best


def _from_policy_text(question: str, policy_text: str, language: str, note: str) -> dict[str, Any]:
    heading = closest_section(question, policy_text)
    if heading is None:
        return {"covered": False, "answer": NOT_COVERED[language], "section": None, "source": "fallback",
                "note": note}
    return {"covered": True, "answer": policy_sections(policy_text)[heading], "section": heading,
            "source": "policy_text", "note": note}


def answer_question(question: str, policy: LoanPolicy, policy_text: str, language: str,
                    get_explainer: Callable[[], AIExplainer]) -> dict[str, Any]:
    language = _language(language)
    base = {"policy_name": policy.name, "policy_is_sample": policy.is_sample, "language": language}
    try:
        result = get_explainer().answer_question(question, policy_text, language)
    except LoanEvaluatorError as exc:
        log.info("AI policy answer unavailable: %s", exc.code)
        return {**base, **_from_policy_text(
            question, policy_text, language,
            f"The AI couldn't answer right now ({exc.message}) This is the policy section that seems closest.")}
    except Exception:
        log.exception("Unexpected error while answering a policy question")
        return {**base, **_from_policy_text(question, policy_text, language,
                                            "The AI couldn't answer right now. This is the policy section that "
                                            "seems closest.")}
    answer = result.answer
    heading = find_heading(answer.section, policy_text) if answer.covered else None
    if heading is None:
        return {**base, "covered": False, "answer": NOT_COVERED[language], "section": None, "source": "ai",
                "note": None}
    if numbers_in(answer.answer) - numbers_in(policy_text):
        log.info("AI policy answer failed checks: number_not_in_policy")
        return {**base, "covered": True, "answer": policy_sections(policy_text)[heading], "section": heading,
                "source": "policy_text",
                "note": "The AI's answer used a number that isn't in the policy, so the policy section is shown."}
    return {**base, "covered": True, "answer": answer.answer, "section": heading, "source": "ai",
            "provider": result.provider, "model": result.model, "note": None}
