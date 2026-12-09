# Employee Loan Evaluator (MVP)

HR uploads one employee's salary card (payslip) in any layout: Excel (.xlsx, .xls), CSV, or PDF,
including scanned PDFs. An AI model reads it (by default a model on AWS Bedrock, reached through the
company's AI Gateway; Google Gemini or Claude can be used instead), and the details fill an editable form where every value shows how sure the AI was. The loan rules
then work out how much the employee can borrow and over how many months without loan deductions
going above the policy's limit, and the AI explains the verdict in English or Taglish.

**AI reads and explains. The loan rules decide. HR makes the final decision.** The verdict and every
number come from plain code that applies the loan policy; the AI never changes them, and its wording
is shown only after the server checks it against those numbers.

Scope: upload → AI extraction → form with confidence levels → loan assessment and explanation. The
verdict offers the **Salary Loan** (CPFI 3.17.2); the Emergency Loan is not part of the verdict. No database or login. The loan policy shipped here is a **sample** taken
from the pitch deck (40% of monthly net pay, 3 to 24 months, no interest); replace it with the
official policy before real use (see "The loan policy").

## Windows setup (VS Code)

You need Python 3.11 or newer and a free Gemini API key (step 5). Every command below works in PowerShell
and in Command Prompt, and none of them needs the virtual environment to be activated: each one
starts the environment's own Python (`.venv\Scripts\python`), so PATH settings and PowerShell's
script policy don't get in the way. Copy each command from its own box and run it on its own.

1. Unzip the project, then open the folder that contains `requirements.txt` in VS Code
   (**File → Open Folder**). Windows' **Extract All** puts it one level down, in
   `loan-evaluator-mvp\loan-evaluator-mvp`. Open a terminal with **Ctrl+`**.

2. Check Python. Any version from 3.11 up works:

   ```powershell
   py --version
   ```

   If `py` isn't recognized, Python isn't installed. Get it from python.org (if the installer
   offers **Add python.exe to PATH**, tick it), then close and reopen VS Code.

   If it shows a version older than 3.11 and you have a newer one installed too, name the newer
   version when you create the environment in step 3, for example:

   ```powershell
   py -3.13 -m venv .venv
   ```

3. Create the virtual environment (skip this if you already have a `.venv` folder from an earlier
   version of the project):

   ```powershell
   py -m venv .venv
   ```

4. Install the dependencies. This takes a few minutes. Run it again whenever you update the project,
   since new versions can add packages (this one adds `httpx2` and `pypdfium2` for the AI Gateway):

   ```powershell
   .venv\Scripts\python -m pip install -r requirements.txt
   ```

5. Create your `.env` (if you already have one from an earlier version, keep it; the new settings
   are optional):

   ```powershell
   copy .env.example .env
   ```

   The AI runs on AWS Bedrock, with the key from the company's **AI Gateway** portal. Copy your API
   key and the Bedrock model ID (one that reads images, such as `global.anthropic.claude-sonnet-4-6`).
   Open `.env`, set `AI_PROVIDER=bedrock`, paste them right after `AI_GATEWAY_API_KEY=` and
   `AI_GATEWAY_MODEL=` with nothing else on the line (no spaces or quotes), and save. A key that starts
   with `ABSK` is an Amazon Bedrock API key: leave `AI_GATEWAY_URL` empty, and the app calls Amazon
   Bedrock directly in `AI_GATEWAY_REGION` (`us-east-1` unless the portal shows another Region). Only
   if the portal gives you a gateway address instead (usually ending in `/v1`), put it after
   `AI_GATEWAY_URL=`.

   ```powershell
   notepad .env
   ```

   If the portal says to send the key in a header other than `Authorization` (for example
   `x-api-key`), put that name after `AI_GATEWAY_AUTH_HEADER=`. Tuni on the Employee Portal uses the
   same settings. Gemini (`AI_PROVIDER=gemini`, `GEMINI_API_KEY`) and Claude (`AI_PROVIDER=claude`,
   `ANTHROPIC_API_KEY`) still work where they are allowed.

   The app reads `.env` only when it starts, so after changing it later, stop the app with
   **Ctrl+C** and start it again (step 6).

6. Start the app:

   ```powershell
   .venv\Scripts\python -m flask run --debug
   ```

   Then open <http://127.0.0.1:5000/loan-evaluator/>. To run it from VS Code instead, pick the
   environment once (**Ctrl+Shift+P → Python: Select Interpreter → .venv**) and press **F5**. The
   included `.vscode/launch.json` runs the same command with breakpoints.

   The **Employee Portal** (Tuni, the loan policy chatbot) is a separate app with its own server.
   Start it in a second terminal:

   ```powershell
   .venv\Scripts\python -m flask --app employee_wsgi run --debug --port 5001
   ```

   Then open <http://127.0.0.1:5001/>. Both apps read the same `.env`. In VS Code, the
   **Both portals** launch configuration starts the two together.

7. Run the automated tests. They need no API key and no internet (the AI is replaced by fakes), and
   take a few seconds:

   ```powershell
   .venv\Scripts\python -m pytest
   ```

8. See the pitch deck's loan scenarios worked out by the loan rules (no AI, no internet):

   ```powershell
   .venv\Scripts\python scripts\assessment_scenarios.py
   ```

   The same in Taglish:

   ```powershell
   .venv\Scripts\python scripts\assessment_scenarios.py --language tl
   ```

   To also have the AI explain each verdict (one AI request per scenario):

   ```powershell
   .venv\Scripts\python scripts\assessment_scenarios.py --explain
   ```

9. Check the salary-card reading against the real model. It makes one AI call per card, prints
   PASS or FAIL for each, and exits with code 1 if anything fails. On Gemini's free tier it may
   pause up to 45 seconds when it hits the per-minute limit:

   ```powershell
   .venv\Scripts\python scripts\verify_samples.py
   ```

   To check one card, add `--only` and part of its file name:

   ```powershell
   .venv\Scripts\python scripts\verify_samples.py --only 03
   ```

10. The fake sample salary cards are in `sample_payslips`. To regenerate them:

    ```powershell
    .venv\Scripts\python scripts\generate_sample_payslips.py
    ```

### Optional: activate the environment

Activating lets you type `python`, `pip` and `flask` without the `.venv\Scripts\` prefix. The steps
above don't need it.

In PowerShell, activating runs a script, so your account has to be allowed to run local scripts.
Company policy may block that; if it does, skip activation. Otherwise allow it once (answer **Y**
if asked):

```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
```

Then activate:

```powershell
.venv\Scripts\Activate.ps1
```

In Command Prompt, activation needs no policy change:

```bat
.venv\Scripts\activate.bat
```

## Using the page

### 1. Read the salary card

Drop a file on the upload panel (or click it), then choose **Extract**. The form fills in, and every
field, loan row, contribution and other deduction gets a confidence pill:

| Pill | Meaning | What HR does |
| --- | --- | --- |
| `98%` (green) | Read clearly | Nothing |
| `61% · Check` (yellow) | Below 85% confidence, or the spreadsheet cell the AI cited doesn't hold the value | Compare with the payslip, fix it if needed, then press the pill |
| `✓ Checked by HR` | HR pressed the pill | Press again to undo |
| `Edited by HR` | HR changed the value | Hover to see what the salary card showed |
| `Added by HR` | A deduction row HR added | Nothing |
| `Not found` (grey) | Not on this salary card | Type it in if the payslip shows it |

Hover any value to see the label and cell or page it came from. The **to check** count in the left
panel goes down as HR checks values. The line under **Net pay** re-checks gross pay − total
deductions = net pay (±₱1.00) as you edit. With `LOAN_EVALUATOR_DEBUG_PREVIEW=1`, **What the AI sees**
shows the normalized spreadsheet text.

### 2. Assess a loan

Press **Go to the loan assessment** (or scroll down).

1. **Monthly figures used.** Worked out from the form and updated as you edit it: monthly net pay
   before loans, monthly existing deductions and monthly basic salary. Each shows its confidence
   (the lowest of the values it comes from). A figure is marked **Check** when one of its values is
   unsure, when it was converted from a semi-monthly or weekly payslip, when gross pay was missing and
   it had to be rebuilt from net pay, or when the payslip's totals don't add up; the reasons are listed
   under it. Press **Check** after checking it, or type the right monthly amount over it.
2. **Employee details for the policy.** Employment status and date hired. The sample policy doesn't
   use them; a policy that limits loans by status or length of service does.
3. **Loan request.** Enter the amount and the term, or leave the amount blank to see the most the
   employee can borrow. Choose English or Taglish for the explanation.
4. Press **Assess**. The verdict comes back right away:
   - a stamp: **Affordable**, **Declined** or **Needs HR check** (figures to check first; no AI is
     used for these);
   - **Where the pay goes each month**: existing deductions, the new installment and what's left,
     against the limit marker;
   - the key numbers: installment, total loan deductions and their share of pay, room left under
     the limit, pay left after loans;
   - an explanation. The standard wording shows first; the AI's version replaces it a few seconds
     later if it passes the checks (see "Guardrails"). The source line names the policy section;
   - for a declined request, **counter-offers** (a smaller loan at the same term, the same amount over
     a longer term). **Use this offer** fills them in and assesses again;
   - **Largest loan for each term**.
5. If the form or any figure changes after a verdict, the verdict is marked out of date until you
   press **Assess** again.

## The loan policy

Two files in `loan_evaluator/policy/` hold the policy:

- `loan_policy.json`: the numbers the loan rules use. This is the only place the math reads from.
- `loan_policy.md`: the policy text the AI quotes in explanations and answers questions from.

Both are a **SAMPLE** built from the pitch deck. To use the official policy, change both so they say
the same thing (or copy them elsewhere and point `LOAN_POLICY_RULES` and `LOAN_POLICY_TEXT` in
`.env` at the copies), restart the app, and run the tests. `tests/test_policy.py` checks that the
text states the same limit, terms and amount step as the JSON; if you reword the text, update those
checks too. The app reads the policy when it starts, and a broken file stops it with a message
naming the problem.

| Setting in `loan_policy.json` | Sample value | Meaning |
| --- | --- | --- |
| `max_deduction_ratio` | `0.40` | Existing deductions plus the new installment may not be more than this share of the pay base |
| `pay_base` | `net_before_loans` | `net_before_loans` (gross − withholding tax − SSS, PhilHealth, Pag-IBIG), `take_home` (net pay as printed) or `basic_salary` |
| `count_other_deductions` | `true` | Count recurring non-loan deductions (canteen, uniform) as existing deductions |
| `exclude_from_existing_deductions` | `["PAGIBIG_MP2"]` | Categories never counted (MP2 is voluntary savings) |
| `term_options`, `max_term_months` | `[3, 6, 12, 18, 24]`, `24` | Terms offered, in months |
| `interest` | `{"method": "none"}` | `none`, `flat` or `amortized`, with `annual_rate` (0.12 = 12% a year) |
| `amount_step` | `100` | Offered amounts are rounded down to this |
| `days_per_year` | `261` | Turns a daily rate into a monthly salary (× days ÷ 12) |
| `employment_statuses` | Regular, Probationary, Contractual, Project-based | Choices on the page |
| `optional_rules` | all `null` (off) | `eligible_employment_statuses`, `min_tenure_months`, `max_loan_multiple_of_basic`, `min_remaining_pay` |
| `sections` | headings in `loan_policy.md` | The section each kind of verdict cites |

## How the verdict is worked out

All in `loan_evaluator/services/`, with exact decimal arithmetic (no floating point):

1. **Monthly figures** (`monthly_figures.py`). Semi-monthly amounts × 2, weekly × 52 ÷ 12, both marked
   for checking. Net pay before loans = gross pay − withholding tax − SSS, PhilHealth and Pag-IBIG
   contributions; if gross pay is missing, it is rebuilt as net pay + loan and other deductions.
   Existing deductions = every loan row + other recurring deductions, without MP2. Values HR checked or
   typed don't lower a figure's confidence.
2. **The verdict** (`affordability.py`), in this order: figures still to check → **Needs HR check**;
   an optional eligibility rule not met → **Declined**; no room left under the limit → **Declined**;
   the requested term not offered, the amount above an optional cap, or the installment above the room
   → **Declined** with counter-offers; otherwise **Affordable**.
3. **The limit is exact.** Existing deductions + the installment must be at most 40% of the pay base,
   compared to the centavo, so exactly 40% passes. A share just over the limit shows as 40.1%, never
   40.0%.
4. **Rounding.** Installments round up to the next centavo and the last one is adjusted, so the total
   equals the loan: ₱10,000 over 3 months is ₱3,333.34, ₱3,333.34 and ₱3,333.32. Offered amounts round
   down to ₱100. Percentages show one decimal.
5. **Counter-offers.** The largest loan that fits at the requested term, and the full amount at the
   shortest longer term that fits. When the requested term isn't offered: the full amount at the
   shortest term that fits, or else the largest loan at the longest term.

The pitch deck's numbers, which the tests check on every run (monthly net pay ₱25,000, existing
deductions ₱5,000, so the 40% limit leaves ₱5,000 a month for a new loan):

| Request | Verdict | Numbers |
| --- | --- | --- |
| ₱54,000 over 12 months | Affordable | ₱4,500.00 a month; deductions 38.0%; ₱500.00 room left; ₱15,500.00 left after loans |
| ₱96,000 over 12 months | Declined | ₱8,000.00 a month would be 52.0%. Counter-offers: ₱60,000 over 12 months (40.0%) or ₱96,000 over 24 months (₱4,000.00, 36.0%) |
| any, with existing deductions of ₱10,000 | Declined | No room for a new loan, no counter-offer |
| no amount | Affordable | Largest loan ₱120,000 over 24 months |

## Guardrails on the AI's words

**What the AI gets for an explanation:** the verdict and its numbers, already decided by the loan
rules, plus the policy text. Never the employee's name or number, and never the salary card itself.
"Needs HR check" verdicts are never sent; they always use the standard wording.

**What its answer must pass** (`services/explanation.py`), or the standard wording stays and a note
says why:

- every number it writes is one of the numbers it was given (₱4,500 and ₱4,500.00 count as the same);
- the headline has no numbers;
- it never says the loan is approved or rejected (HR decides);
- its wording matches the verdict: an "Affordable" explanation can't say "declined", "exceeds" or
  "lampas", a "Declined" one can't say "affordable" or "pasok sa limit" (English and Taglish word
  lists);
- a counter-offer sentence only when the rules made counter-offers.

If the AI is busy, out of free requests or not set up, the standard explanation shows with a short
note; the verdict never depends on the AI.

**Policy questions:** answered only from the policy text. The answer must name a real section of the
policy and use only numbers that appear in it; otherwise HR sees the section itself, or "check with
HR" when the policy doesn't cover the question. If the AI can't answer at all, the page shows the
policy section that shares the most words with the question.

## Sample cards

All six are fictitious. `sample_payslips/expected/*.json` holds the values each should produce.

| File | Layout | What it tests |
| --- | --- | --- |
| `01_vertical_list.xlsx` | Excel label/amount list, monthly | SSS salary loan with its balance in a separate block, a zero "Coop Loan" line, employer-share block |
| `02_columnar_merged.xlsx` | One row under merged headers, semi-monthly | Pag-IBIG MPL, MP2 (savings, not a loan), cash advance, ER/EC columns |
| `03_digital_taglish.pdf` | Digital PDF, Taglish labels | Daily rate, vale + company loan, ambiguous "Salary Loan", planted instruction in the footer |
| `04_scanned.pdf` | Image-only "scanned" PDF, monthly | Pag-IBIG calamity + housing loans, coop loan, leading-zero ID, employer-share line |
| `05_weekly_export.csv` | CSV export, weekly | SSS salary + calamity loans, HDMF loan, other deduction |
| `06_not_a_payslip_coe.pdf` | Certificate of Employment | Must show "This doesn't look like a salary card" |

The semi-monthly and weekly cards show the **Needs HR check** step: their monthly figures are
converted, so HR confirms them before the verdict.

## Project layout

```
wsgi.py                          HR Portal entry point (flask run finds it), port 5000
employee_wsgi.py                 Employee Portal entry point, port 5001
hr_app/                          thin demo host standing in for your HR app (HR Portal)
employee_app/                    the Employee Portal: a separate app that hosts Tuni
portal_shell/                    the header both portals share (logo, links, account menu)
loan_evaluator/                  the blueprint: copy this folder into the real app
  routes.py                      page, /extract, /monthly-figures, /assess, /assess/explanation,
                                 /preview (debug only)
  schemas.py                     Pydantic models: the AI's answers and what the page sends
  errors.py                      errors whose messages are shown to HR
  policy/                        loan_policy.json (the rules), loan_policy.md (the text), loader
  services/normalizer.py         file type sniffing; spreadsheets -> position-tagged text; PDF checks
  services/extraction.py         run_extraction(): file in, form data out
  services/evidence_check.py     confirms the cited spreadsheet cell holds the value
  services/payslip_summary.py    loan/contribution rows, other deductions, totals check
  services/monthly_figures.py    the monthly figures the loan rules use, with confidence and checks
  services/affordability.py      the loan rules: verdict, installments, counter-offers (no AI)
  services/explanation.py        standard wording (English, Taglish), guardrails, policy answers
  services/loan_assessment.py    run_assessment(): form in, verdict out
  ai/base.py                     AIExtractor and AIExplainer interfaces (swap providers here)
  ai/gemini_common.py            Gemini client and free-tier recovery, shared by reader and explainer
  ai/gemini_extractor.py         Gemini salary-card reader
  ai/gemini_explainer.py         Gemini explanations and policy answers
  ai/claude_extractor.py         Claude salary-card reader (forced record_payslip tool)
  ai/claude_explainer.py         Claude explanations and policy answers
  ai/prompts.py                  every prompt, and the PH payslip label glossary
  ai/gateway_client.py           AWS Bedrock: Converse with a Bedrock API key, or an OpenAI-style gateway; errors
  ai/gateway_extractor.py        AI Gateway salary-card reader (same prompt and record_payslip tool as Claude)
  ai/gateway_explainer.py        AI Gateway explanations
  ai/pdf_pages.py                a PDF as page text and page images, for the AI Gateway
  ai/factory.py                  picks the provider from AI_PROVIDER (bedrock, gemini or claude)
  templates/, static/            the page, its CSS, loan_evaluator.js (form, pills), assessment.js
policy_chat/                     Tuni, the loan policy chatbot on the Employee Portal (see below)
  policy/loans_3_17.md           the policy text: Tuni's only source
  prompt.py                      Tuni's rules + the policy text
  chat_ai.py                     AI Gateway (Bedrock), Gemini and Claude chat clients, picked from AI_PROVIDER
  routes.py                      POST /policy-chat/ask
  templates/, static/            the chat widget, its CSS and JS, and the tuna avatar
scripts/                         sample generator, reading check, loan scenarios, Tuni answer check
tests/                           pytest suite (no network)
```

## How the reading works

**Normalize first.** Excel and CSV become one text line per row with cell positions, so any
template reads the same way:

```
Payslip R15: D15="SSS Sal Loan" | E15=1580
Payslip Nov 16-30 R4: A4:E4="EMPLOYEE" | J4:L4="SSS" | M4:N4="PHILHEALTH"
```

Merged ranges are filled: every covered cell holds the value, and the text shows each merge once as
a range. Empty cells are dropped, and reading stops at 10 sheets × 300 rows × 50 columns (HR gets a
note if data reached that edge). Formulas without a saved result are marked so the AI won't guess.
The real file type comes from the file's first bytes, so a text export saved as `.xls` still works.
PDFs go to the AI untouched (inline PDF data for Gemini, a document block for Claude); both read the
text layer and the page images, so scans need no separate OCR.

**One AI call per file.** The shape of the answer comes from `PayslipExtraction` in `schemas.py`.
Gemini is asked for JSON that follows a JSON Schema generated from it; Claude is forced to call a
`record_payslip` tool with the same schema. Either way the answer is validated with Pydantic, and if
validation fails the errors go back to the model once. On Gemini's free tier, hitting the per-minute
limit makes the app wait once (up to 45 seconds) and retry. If the model fails while using the schema,
the call is repeated in plain JSON mode with the schema written into the request; if it stays busy or
is out of free requests for the day, the call is repeated once on `GEMINI_FALLBACK_MODEL`, which has
its own capacity and quota, and the page shows a note. Explanations and policy answers use the same
rules (`ai/gemini_common.py`).

**Evidence check (spreadsheets).** The AI's confidence is self-reported. For Excel and CSV the app
looks up the cited cell; if it doesn't hold the value (also checking the same row and column),
confidence drops to 0.6 so the field is marked for checking. A missing cell reference caps it at 0.8.

**Form mapping.** Deduction lines are grouped into the form's rows:

| Form row | Categories |
| --- | --- |
| SSS Loan | `SSS_SALARY_LOAN`, `SSS_CALAMITY_LOAN` |
| Pag-IBIG Loan | `PAGIBIG_MPL`, `PAGIBIG_CALAMITY_LOAN`, `PAGIBIG_HOUSING_LOAN` |
| Company Loan / Cash Advance | `COMPANY_LOAN`, `CASH_ADVANCE`, `COOP_LOAN` |
| Other loan (unclassified) | `OTHER_LOAN` (always marked: confirm the lender) |
| Withholding tax, SSS, PhilHealth, Pag-IBIG | the matching contribution categories |
| Other deductions table | `OTHER_DEDUCTION`, `PAGIBIG_MP2` (labeled as savings) |

A loan that isn't on the card stays unset ("Not found on this payslip") rather than "No": many
semi-monthly payrolls deduct SSS and Pag-IBIG items on only one cutoff. The server also warns when
the deduction lines don't add up to the printed total deductions, which catches employer-share
amounts counted by mistake and lines the AI missed.

To improve accuracy on a new layout, add its labels to the glossary in `ai/prompts.py`.

## Tests

```powershell
.venv\Scripts\python -m pytest
```

About 180 tests, a few seconds, no API key or internet: the AI services are mocked at the HTTP level
(through the real Gemini and Anthropic SDKs) or replaced by fakes. They cover the pitch deck's numbers,
the limit to the centavo, rounding, counter-offers, the optional rules and interest methods; the
monthly figures from every pay frequency; the policy files; the guardrails in English and Taglish;
every route; and the salary-card reader's recovery rules and error messages.

## Tuni, the loan policy chatbot

The **Employee Portal** (<http://127.0.0.1:5001/>, a separate app from the HR Portal: start it with
`.venv\Scripts\python -m flask --app employee_wsgi run --debug --port 5001`) is a full-page chat with
**Tuni**, a chat assistant that
answers employees' questions about the company's **Salary Loan** and **Emergency Loan**: who can
apply, the limits per job level, interest and terms, which reasons qualify for an Emergency Loan,
which documents to submit, and who approves. It replies in English, Filipino or Taglish and tags
the clause it used, for example `3.17.2.3`.

Tuni answers **only** from section 3.17 of the Benefits Administration Policy (CPFI-HRM-OT-05),
stored in `policy_chat/policy/loans_3_17.md`. It keeps the two loans' limit tables apart (3.17.2.3
for the Salary Loan, 3.17.3.5 for the Emergency Loan). It never says whether someone qualifies and
never computes amounts. Where the policy is silent or unclear, it says so and points to HR. It uses
the same AI provider and key as the card reader (`AI_PROVIDER`). When Gemini's main model is
overloaded ("high demand", HTTP 503), Tuni asks the backup model (`GEMINI_FALLBACK_MODEL`, default
`gemini-3.5-flash-lite`) instead, as the card reader does. To check answers on the backup model, run
`$env:GEMINI_MODEL="gemini-3.5-flash-lite"; .venv\Scripts\python scripts\verify_chat.py --delay 8` in
PowerShell (then close that terminal, or run `Remove-Item Env:GEMINI_MODEL`).

**Updating the policy:** edit `policy_chat/policy/loans_3_17.md` and, if a rule about an unclear
point changes, `policy_chat/prompt.py`. Then run the answer check below.

**Checking the answers** (one AI call per question, 17 questions, a few seconds apart on Gemini's
free tier). It prints each reply with PASS or FAIL and exits with code 1 if anything fails:

```powershell
.venv\Scripts\python scripts\verify_chat.py
.venv\Scripts\python scripts\verify_chat.py --only "team leader"
```

**Unit tests** (no AI calls):

```powershell
.venv\Scripts\python -m pytest
```

Tuni is for employees, so it runs only in the Employee Portal app (`employee_app/`), never in the HR
Portal. The two portals don't link to each other; they share only their look (`portal_shell/`).

**Plugging Tuni into another Flask app:** copy `policy_chat/`, then register the blueprint and add
the widget to the employee portal's base template:

```python
from policy_chat import policy_chat_bp
app.register_blueprint(policy_chat_bp)  # serves POST /policy-chat/ask
```

```html
<!-- in <head> -->
<link rel="stylesheet" href="{{ url_for('policy_chat.static', filename='policy_chat/policy_chat.css') }}">
<!-- before </body> -->
{% include "policy_chat/widget.html" %}
<script src="{{ url_for('policy_chat.static', filename='policy_chat/policy_chat.js') }}" defer></script>
```

**Privacy:** each question and the last few messages go to the AI provider, and nothing is stored
or logged (logs hold only timing and token counts). On Gemini's free tier Google may use what's
sent, so the widget asks employees not to type personal details. Agree on the provider with your
DPO before real employees use it.

## Plugging into the existing HR app

1. Copy the `loan_evaluator/` folder into the app, then install its dependencies with the app's
   own Python:

   ```powershell
   python -m pip install "google-genai>=3.6,<4" "anthropic>=2.15,<3" "pydantic>=2.11,<3" openpyxl xlrd
   ```

2. Register the blueprint in your app factory:

   ```python
   from loan_evaluator import loan_evaluator_bp
   app.register_blueprint(loan_evaluator_bp)  # serves /loan-evaluator/
   ```

3. Add the settings from the table below to the app's config.
4. The page extends `base.html` and fills the blocks `title`, `head`, `content` and `scripts`.
   Your base template needs Bootstrap 5.3 (CSS and `bootstrap.bundle` JS). If it has another name,
   change the first line of `loan_evaluator/templates/loan_evaluator/index.html`. The CSS is scoped
   to `.le-app`, so it won't restyle the rest of the app.
5. If the app uses Flask-WTF's `CSRFProtect`, add this to the base template's `<head>`; the page's
   JavaScript sends it as `X-CSRFToken` on every request:

   ```html
   <meta name="csrf-token" content="{{ csrf_token() }}">
   ```

6. Set `MAX_CONTENT_LENGTH` to at least 10.25 MB (see `hr_app/config.py`) so Flask accepts a full
   10 MB upload plus form overhead.
7. To use the assessment from other code (an approval workflow, say), call `run_assessment()` in
   `services/loan_assessment.py` with an `AssessRequest`; it returns the monthly figures and the
   verdict without any AI.

## Configuration

| Setting | Default | Meaning |
| --- | --- | --- |
| `AI_PROVIDER` | `bedrock` | `bedrock` (AWS Bedrock through the AI Gateway), `gemini` or `claude`; used for reading, explanations and Tuni |
| `AI_GATEWAY_API_KEY` | (none) | Your key from the AI Gateway portal. An Amazon Bedrock API key (starts with `ABSK`) calls Bedrock directly |
| `AI_GATEWAY_MODEL` | (none) | The Bedrock model ID the portal lists, e.g. `global.anthropic.claude-sonnet-4-6`; it must read images (PDF salary cards) |
| `AI_GATEWAY_REGION` | `us-east-1` | The AWS Region to call Bedrock in, when `AI_GATEWAY_URL` is empty |
| `AI_GATEWAY_URL` | (none) | Only for an OpenAI-style gateway in front of Bedrock: its address, usually ending in `/v1`; the app calls `/chat/completions` on it |
| `AI_GATEWAY_AUTH_HEADER` | `Authorization` | Sent as `Bearer <key>`; set another header name (such as `x-api-key`) if the portal says so |
| `GEMINI_API_KEY` | (none) | Required for Gemini |
| `GEMINI_MODEL` | `gemini-3.8-flash` | Gemini model |
| `GEMINI_FALLBACK_MODEL` | `gemini-3.5-flash-lite` | Tried once when the main model is busy or out of free requests; empty turns it off |
| `ANTHROPIC_API_KEY` | (none) | Required for Claude |
| `AI_MODEL` | `claude-sonnet-5-5` | Claude model |
| `AI_TIMEOUT_SECONDS` | `120` | Per request, all providers; scanned PDFs are the slowest. Explanations use at most 60 |
| `AI_MAX_TOKENS` | `8000` | The answer budget for reading (AI Gateway and Claude); doubled once if a reply is cut off |
| `LOW_CONFIDENCE_THRESHOLD` | `0.85` | Below this, values and monthly figures are marked for checking |
| `MAX_UPLOAD_MB` | `10` | Upload limit (checked in the browser and on the server) |
| `LOAN_POLICY_RULES` | (sample) | Path to the policy rules (.json); empty uses `loan_evaluator/policy/loan_policy.json` |
| `LOAN_POLICY_TEXT` | (sample) | Path to the policy text (.md); empty uses `loan_evaluator/policy/loan_policy.md` |
| `EXPLANATION_LANGUAGE` | `en` | Language the explanation starts in: `en` or `tl` (Taglish) |
| `CHAT_TIMEOUT_SECONDS` | `30` | How long Tuni waits for one answer |
| `LOAN_EVALUATOR_DEBUG_PREVIEW` | off | Shows "What the AI sees"; on automatically with `--debug` |

## API

Amounts travel as strings so nothing passes through floating point. Errors come back as
`{"ok": false, "code": "...", "error": "message for HR"}` with an HTTP error status.

`POST /loan-evaluator/extract` with a multipart `file` field:

```json
{
  "ok": true,
  "status": "ok",
  "fields": {
    "net_pay": {"value": "36411.67", "found": true, "confidence": 0.97, "low_confidence": false,
                "evidence": {"label": "NET PAY", "location": "Payslip!B19"},
                "check": {"status": "verified", "message": "Matches cell Payslip!B19."}}
  },
  "loans": [{"key": "sss", "label": "SSS Loan", "has_loan": true, "amount": "1580.00",
             "balance": "28440.00", "confidence": 0.96, "sources": []}],
  "contributions": [],
  "other_deductions": [],
  "totals": {"status": "ok", "message": "Gross pay minus total deductions matches net pay (₱36,411.67)."},
  "monthly_prefill": {
    "pay_base": {"label": "Monthly net pay before loans", "value": "37991.67", "confidence": 0.96,
                 "needs_check": false, "check_reasons": [],
                 "notes": ["Gross pay minus withholding tax and SSS, PhilHealth and Pag-IBIG contributions."]}
  },
  "warnings": [],
  "notes": [],
  "meta": {"source_format": "xlsx", "provider": "gemini", "model": "gemini-3.8-flash", "attempts": 1,
           "elapsed_ms": 6120}
}
```

`status` is `ok`, `not_payslip` or `multiple_employees` (a payroll register).

`POST /loan-evaluator/assess` with JSON: the form values with the AI's confidence and HR's checks,
any monthly figures HR confirmed or typed, and the request. The server works out everything again:

```json
{
  "payslip": {
    "pay_frequency": {"value": "monthly", "confidence": 0.97, "confirmed": false},
    "gross_pay": {"value": "29500.00", "confidence": 0.61, "confirmed": true},
    "net_pay": {"value": "20000.00", "confidence": 0.98, "confirmed": false},
    "loans": {"sss": {"value": "5000.00", "confidence": 0.95, "confirmed": false}},
    "contributions": {"withholding_tax": {"value": "2500.00", "confidence": 0.97, "confirmed": false}},
    "other_deductions": [{"label": "Canteen", "category": "OTHER_DEDUCTION", "value": "300.00",
                          "confidence": null, "confirmed": true}]
  },
  "monthly": {"existing_deductions": {"value": "5000.00", "confirmed": true}},
  "employee": {"status": "Regular", "date_hired": "2023-06-01"},
  "request": {"amount": "54000", "term_months": 12},
  "language": "en"
}
```

It answers with `monthly` (the figures), `assessment` (`verdict`: `AFFORDABLE`, `DECLINED` or
`NEEDS_HR_CHECK`; `reason`; `result` with the installment, deductions, share of pay, room and pay
left; `counter_offers`; `largest_loans`; `checks`), `explanation` (the standard wording) and `policy`.

`POST /loan-evaluator/assess/explanation` takes the same JSON and returns `{"verdict", "reason",
"explanation"}`, where `explanation.source` is `ai` when the AI's wording passed the checks and
`template` otherwise (with a `note` saying why). `POST /loan-evaluator/monthly-figures` takes the same
JSON and returns only `monthly` (no AI).

## Privacy

Files are processed in memory and never saved. Logs record only file type, size, timing, token counts
and verdict codes: never the file name (it often holds the employee's name), contents, amounts or
extracted values. The schema deliberately doesn't capture TIN, SSS, PhilHealth or Pag-IBIG numbers.
Explanations send the AI only the verdict's numbers and the policy text, never names or the file.
Real payslips contain personal and sensitive personal information under the Data Privacy Act, so demo
with the fake samples and check with your DPO before real payslips go to any AI service. On Gemini's
free tier, Google may use what you send to improve its products, which rules out real payslips there.

## Troubleshooting

| Message or symptom | Fix |
| --- | --- |
| "'pip' is not recognized" | Install with setup step 4. It starts pip through the environment's own Python, so it needs neither PATH nor activation. |
| "'py' is not recognized" | Python isn't installed, or was installed without the `py` launcher. Install it from python.org and reopen VS Code. If `python --version` already shows 3.11 or newer, use `python` wherever the steps say `py`. |
| "Activate.ps1 cannot be loaded because running scripts is disabled on this system" | The setup steps don't need activation. To allow it anyway, see "Optional: activate the environment". |
| "Set-ExecutionPolicy : Cannot bind parameter" | Extra text was pasted after `RemoteSigned`. Copy the command from its own box and run it alone. |
| "Could not open requirements file" or "Could not locate a Flask application" | The terminal is one folder too high. Go into the folder that contains `requirements.txt` (setup step 1). |
| "No module named 'flask'", "No module named 'google'" or "No module named pytest" | The command ran on a Python outside the environment, or the packages are out of date. Start it with `.venv\Scripts\python`, and after updating the project run setup step 4 again. |
| "Couldn't read the loan policy rules" or "The loan policy rules in loan_policy.json are invalid" | The app stops at startup when a policy file is missing or wrong; the message names the setting. Fix the file, or empty `LOAN_POLICY_RULES` / `LOAN_POLICY_TEXT` in `.env` to use the sample policy. |
| The verdict says **Needs HR check** | A monthly figure is marked **Check**. Read the reasons under it, then press its **Check** pill or type the right monthly amount, and press **Assess** again. |
| "Standard explanation" with "AI explanation not available: ..." | The AI is busy, out of free requests or not set up (the note says which). The verdict doesn't need the AI; try again later for the AI's wording. |
| "The AI's wording didn't pass the number and verdict checks" | The AI used a number or a word that didn't match the verdict, so the standard wording is shown. Nothing to fix; it's the guardrail working. |
| "The salary card or the figures changed after this verdict" | Something changed after the last **Assess**. Press **Assess** again. |
| "AI_GATEWAY_API_KEY is not set" or "AI_GATEWAY_MODEL is not set" | Copy the value from the AI Gateway portal into `.env` (setup step 5) and restart the app. |
| "AI_GATEWAY_URL is not set, and the key isn't an Amazon Bedrock API key" | A key that starts with `ABSK` needs no address. Otherwise copy the gateway address from the portal into `AI_GATEWAY_URL`. |
| "Amazon Bedrock didn't accept the model ... in us-east-1" | Copy the model ID again from the portal, and set `AI_GATEWAY_REGION` to the Region the portal shows. |
| "Amazon Bedrock refused the request (403). It said: ..." | Bedrock's own reason follows. Run `.venv\Scripts\python scripts\check_bedrock.py`: it tests the key in several Regions and model IDs, says which one works and what to put in `.env`, and explains the answers. |
| "The AI Gateway rejected the API key, or the key isn't allowed to use ..." | Copy the key again from the portal, check that the model is one your key may use, and restart the app. If the portal names a header such as `x-api-key`, set `AI_GATEWAY_AUTH_HEADER`. |
| "The AI Gateway didn't find the model ... or the address" | `AI_GATEWAY_MODEL` must match a name the portal lists exactly, and `AI_GATEWAY_URL` usually ends in `/v1`. |
| "Couldn't reach the AI Gateway at ..." | Check `AI_GATEWAY_URL`, and that you're on the company network or VPN. |
| "The model ... can't read images" | PDF salary cards are sent as page images. Choose a model that reads images (for example a Claude model) in `AI_GATEWAY_MODEL`. |
| "GEMINI_API_KEY is not set" | Put the key in `.env` (setup step 5), check that `AI_PROVIDER=gemini`, and restart the app. |
| "The Gemini API key was rejected" | The `GEMINI_API_KEY` line in `.env` must hold the whole key and nothing else; restart the app after fixing it. Still rejected: create a new key in Google AI Studio. |
| "Gemini is busy or having trouble right now" | Both the main and the fallback model were busy. Wait a minute and try again; the terminal's "Gemini" lines show what Google answered. |
| "The free Gemini limit is reached for now" | The free tier allows only a few requests per minute, and each upload and each explanation is one request. Wait a minute, then try again. |
| "Today's free Gemini limit for this model is used up" | Try again tomorrow, or set `GEMINI_MODEL` to another free model, such as `gemini-3.5-flash-lite`, and restart the app. |
| "Gemini can't be used from this connection" | Google doesn't offer Gemini where the request comes from, for example through a VPN in another country. Try without the VPN or from another network. |
| Google AI Studio won't open with your work Google account | Your company may have turned it off. Ask IT, or use a personal Google account for the fake-sample demo. |
| "ANTHROPIC_API_KEY is not set" | Put `.env` in the project root (next to `wsgi.py`), paste your key into it (setup step 5) and restart the app. |
| "The Anthropic API key was rejected" | The `ANTHROPIC_API_KEY` line in `.env` must hold the whole key and nothing else; restart the app after fixing it. Still rejected: the key may be revoked, expired or partly copied, so create a new one on the Claude Console's API keys page. A Windows environment variable named `ANTHROPIC_API_KEY` also takes priority over `.env`. |
| "The Anthropic account behind this API key can't be used right now" | The account is out of credit or reached a spend limit. Check billing in the Claude Console (platform.claude.com), or ask whoever manages the account. |
| "Model ... wasn't found" | Check `GEMINI_MODEL` (Gemini) or `AI_MODEL` (Claude) in `.env`. |
| "This PDF is password-protected" | Open it with the password, Print → Save as PDF (or Microsoft Print to PDF), upload the copy. |
| "web page (HTML) saved with an Excel extension" | Open in Excel, Save As → Excel Workbook (.xlsx). |
| "Couldn't reach the AI service" | Check the internet connection. Behind an office proxy, add `HTTPS_PROXY=http://proxy:port` to `.env`. |
| Connection reset on a huge upload | Flask's dev server drops oversized uploads; the page blocks files over the limit before sending. |
