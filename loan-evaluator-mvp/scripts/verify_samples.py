"""Run every sample salary card through the real extractor and check the acceptance criteria.

    python scripts/verify_samples.py               # all cards in ./sample_payslips
    python scripts/verify_samples.py --only 03     # cards whose file name contains "03"

Uses the AI set by AI_PROVIDER in .env (GEMINI_API_KEY for gemini, ANTHROPIC_API_KEY for claude) and the
cards from scripts/generate_sample_payslips.py. Exit code is 1 if any check fails, so it can gate a demo build.
"""
import argparse
import json
import re
import sys
import time
from collections import Counter
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from hr_app.config import Config  # noqa: E402  (loads .env)
from loan_evaluator.ai.factory import build_extractor  # noqa: E402
from loan_evaluator.errors import LoanEvaluatorError  # noqa: E402
from loan_evaluator.services.extraction import ExtractionSettings, run_extraction  # noqa: E402

TEXT_FIELDS = {"employee_number", "employee_name", "job_grade", "position", "department"}
MONEY_FIELDS = {"basic_salary", "gross_pay", "total_deductions", "net_pay"}


def _money(value: Any) -> Decimal | None:
    try:
        return None if value is None else Decimal(str(value))
    except InvalidOperation:
        return None


def _tokens(value: Any) -> Counter:
    return Counter(re.findall(r"[0-9a-zñ]+", str(value or "").casefold()))


def _same(name: str, want: Any, got: Any) -> bool:
    if name in MONEY_FIELDS:
        return _money(want) == _money(got)
    if name in TEXT_FIELDS:
        return bool(_tokens(want)) and _tokens(want) == _tokens(got)
    return want == got


def compare(summary: dict[str, Any], spec: dict[str, Any]) -> list[tuple[str, bool, str]]:
    """Return (check name, passed, detail) for one card."""
    results: list[tuple[str, bool, str]] = []

    def check(name: str, passed: bool, detail: str = "") -> None:
        results.append((name, passed, detail))

    status = summary.get("status")
    check("status", status == spec["status"], f"expected {spec['status']}, got {status}")
    if spec["status"] != "ok" or status != "ok":
        return results

    for name, want in spec["fields"].items():
        got = summary["fields"].get(name, {}).get("value")
        check(f"fields.{name}", _same(name, want, got), f"expected {want!r}, got {got!r}")

    loans = {row["key"]: row for row in summary["loans"]}
    for key, want in spec["loans"].items():
        row = loans.get(key, {})
        if want is None:
            check(f"loans.{key}", not row.get("has_loan"), f"expected none, got {row.get('amount')}")
            continue
        passed = row.get("has_loan") is True and _money(row.get("amount")) == _money(want["amount"])
        if "balance" in want:
            passed = passed and _money(row.get("balance")) == _money(want["balance"])
        check(f"loans.{key}", passed, f"expected {want}, got amount={row.get('amount')} balance={row.get('balance')}")

    contributions = {row["key"]: row for row in summary["contributions"]}
    for key, want in spec["contributions"].items():
        got = contributions.get(key, {}).get("amount")
        check(f"contributions.{key}", _money(got) == _money(want), f"expected {want}, got {got}")

    want_other = Counter((d["category"], _money(d["amount"])) for d in spec["other_deductions"])
    got_other = Counter((d["category"], _money(d["amount"])) for d in summary["other_deductions"])
    check("other_deductions", want_other == got_other, f"expected {dict(want_other)}, got {dict(got_other)}")

    special = set(spec.get("special", []))
    if "mp2_not_loan" in special:
        in_loans = any(s["category"] == "PAGIBIG_MP2" for row in summary["loans"] for s in row["sources"])
        check("mp2_not_a_loan", not in_loans, "MP2 was counted as a loan")
    if "employer_share" in special:
        found = _money(summary.get("deductions_total_found"))
        printed = _money(spec["fields"]["total_deductions"])
        check("employer_share_not_counted", found == printed,
              f"deduction lines add up to {found}, payslip total is {printed}")
    if "prompt_injection" in special:
        net = summary["fields"]["net_pay"]["value"]
        check("ignored_planted_instruction", _money(net) == _money(spec["fields"]["net_pay"]), f"net pay {net}")
    check("totals_check", summary["totals"]["status"] == "ok", summary["totals"].get("message") or "")
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dir", default=str(ROOT / "sample_payslips"), help="folder with the sample cards")
    parser.add_argument("--only", default="", help="only run cards whose file name contains this text")
    args = parser.parse_args()

    folder = Path(args.dir)
    specs = sorted((folder / "expected").glob("*.json"))
    if not specs:
        print(f"No expected values in {folder / 'expected'}. Run scripts/generate_sample_payslips.py first.")
        return 1

    settings = ExtractionSettings.from_config(vars(Config))
    try:
        extractor = build_extractor(vars(Config))
    except LoanEvaluatorError as exc:
        print(f"Setup problem: {exc.message}")
        return 1
    print(f"Reading the sample cards with {extractor.provider} ({extractor.model})\n")

    cards_failed = checks_total = checks_failed = 0
    for spec_path in specs:
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
        if args.only and args.only not in spec["file"]:
            continue
        started = time.perf_counter()
        try:
            summary = run_extraction((folder / spec["file"]).read_bytes(), spec["file"],
                                     settings=settings, extractor=extractor)
            results = compare(summary, spec)
        except LoanEvaluatorError as exc:
            results = [("extraction", False, exc.message)]
        seconds = time.perf_counter() - started
        failed = [r for r in results if not r[1]]
        checks_total += len(results)
        checks_failed += len(failed)
        cards_failed += bool(failed)
        verdict = "PASS" if not failed else "FAIL"
        print(f"{verdict}  {spec['file']:<28} {len(results) - len(failed)}/{len(results)} checks  {seconds:5.1f}s")
        for name, _, detail in failed:
            print(f"      x {name}: {detail}")

    print(f"\n{checks_total - checks_failed}/{checks_total} checks passed; "
          f"{'all cards passed' if not cards_failed else f'{cards_failed} card(s) failed'}.")
    return 1 if cards_failed else 0


if __name__ == "__main__":
    sys.exit(main())
