"""Run the pitch deck's loan scenarios through the real loan rules and print each verdict.

    python scripts/assessment_scenarios.py                 # rules only, no AI, no internet
    python scripts/assessment_scenarios.py --language tl   # standard explanations in Taglish
    python scripts/assessment_scenarios.py --explain       # also ask the AI to explain each verdict

Uses the loan policy from .env (LOAN_POLICY_RULES / LOAN_POLICY_TEXT), or the SAMPLE policy when those
are empty. --explain uses the AI set by AI_PROVIDER, one request per scenario that has a verdict.
Exit code is 1 if a verdict differs from the pitch deck's; that is expected once the official policy
replaces the sample one.
"""
import argparse
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from hr_app.config import Config  # noqa: E402  (loads .env)
from loan_evaluator.ai.factory import build_explainer  # noqa: E402
from loan_evaluator.errors import LoanEvaluatorError  # noqa: E402
from loan_evaluator.policy import PolicyError, policy_from_config, policy_text_from_config  # noqa: E402
from loan_evaluator.services.affordability import AssessmentInput, assess, peso  # noqa: E402
from loan_evaluator.services.explanation import explain, template_explanation  # noqa: E402

D = Decimal
SCENARIOS = [  # name, monthly pay base, existing deductions, amount, term, the pitch's verdict
    ("Fits the limit", "25000", "5000", "54000", 12, "AFFORDABLE"),
    ("Too big: counter-offers", "25000", "5000", "96000", 12, "DECLINED"),
    ("No room for a new loan", "25000", "10000", "54000", 12, "DECLINED"),
    ("Exactly at the limit", "25000", "5000", "60000", 12, "AFFORDABLE"),
    ("Term longer than allowed", "25000", "5000", "96000", 36, "DECLINED"),
    ("No amount: the most they can borrow", "25000", "5000", None, None, "AFFORDABLE"),
]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--language", choices=["en", "tl"], default="en", help="explanation language")
    parser.add_argument("--explain", action="store_true", help="also ask the AI to explain each verdict")
    args = parser.parse_args()

    settings = vars(Config)
    try:
        policy = policy_from_config(settings)
        policy_text = policy_text_from_config(settings)
    except PolicyError as exc:
        print(f"Policy problem: {exc}")
        return 1
    print(f"{policy.name} ({policy.version}): up to {policy.limit_percent} of {policy.pay_base_label}, "
          f"terms {', '.join(map(str, policy.allowed_terms))} months\n")

    explainer = None
    if args.explain:
        try:
            explainer = build_explainer(settings)
        except LoanEvaluatorError as exc:
            print(f"AI setup problem: {exc.message}\n")
            return 1

    differences = 0
    for name, base, existing, amount, term, expected in SCENARIOS:
        inputs = AssessmentInput(pay_base=D(base), existing_deductions=D(existing),
                                 amount=D(amount) if amount else None, term_months=term, today=date.today())
        result = assess(inputs, policy)
        matches = result.verdict.value == expected
        differences += not matches
        request = f"{peso(D(amount))} over {term} months" if amount else "no amount entered"
        print(f"{name}: pay {peso(D(base))}, existing {peso(D(existing))}, {request}")
        print(f"  -> {result.verdict.value} ({result.reason.value})"
              + ("" if matches else f"   [the pitch deck says {expected}]"))
        words = template_explanation(result, policy, args.language)
        print(f"  {words['explanation']}")
        if words["counter_offer_sentence"]:
            print(f"  {words['counter_offer_sentence']}")
        if explainer is not None and result.verdict.value != "NEEDS_HR_CHECK":
            ai = explain(result, policy, policy_text, args.language, lambda: explainer)
            label = "AI" if ai["source"] == "ai" else "AI not used"
            print(f"  [{label}] {ai['explanation'] if ai['source'] == 'ai' else ai['note']}")
        print()

    if differences:
        print(f"{differences} verdict(s) differ from the pitch deck. That's expected once the official policy "
              "replaces the sample one.")
        return 1
    print("All verdicts match the pitch deck.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
