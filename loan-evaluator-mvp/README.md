# Employee Loan Evaluator: salary card reader (MVP)

HR uploads one employee's salary card (payslip) in any layout: Excel (.xlsx, .xls), CSV, or PDF,
including scanned PDFs. An AI model reads it (Google Gemini on its free tier by default, or Claude),
and the employee's details fill an editable form. Fields the AI is unsure about are highlighted,
hovering shows where each value was found, and missing fields stay blank with a "Not found" hint.

Scope: upload → AI extraction → auto-filled form. No database, login or loan evaluation yet. The
extraction lives in its own service so loan eligibility can be added on top of it.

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

3. Create the virtual environment:

   ```powershell
   py -m venv .venv
   ```

4. Install the dependencies. This takes a few minutes:

   ```powershell
   .venv\Scripts\python -m pip install -r requirements.txt
   ```

5. Create your `.env`:

   ```powershell
   copy .env.example .env
   ```

   Get a free Gemini API key: open <https://aistudio.google.com/apikey>, sign in with a Google
   account, click **Create API key**, and copy the key. Don't set up billing for it, so it stays on
   the free tier. Then open `.env`, paste the key right after `GEMINI_API_KEY=` with nothing else on
   that line (no spaces or quotes), and save:

   ```powershell
   notepad .env
   ```

   On the free tier, Google may use what you upload to improve its products, so upload only the
   fake sample cards. To use Claude instead (paid, prepaid credits), set `AI_PROVIDER=claude` and
   fill in `ANTHROPIC_API_KEY` from the Claude Console's API keys page,
   <https://platform.claude.com/settings/keys>.

   The app reads `.env` only when it starts, so after changing it later, stop the app with
   **Ctrl+C** and start it again (step 6).

6. Start the app:

   ```powershell
   .venv\Scripts\python -m flask run --debug
   ```

   Then open <http://127.0.0.1:5000/loan-evaluator/>. To run it from VS Code instead, pick the
   environment once (**Ctrl+Shift+P → Python: Select Interpreter → .venv**) and press **F5**. The
   included `.vscode/launch.json` runs the same command with breakpoints.

7. Check the acceptance criteria against the real model. It makes one AI call per card, prints
   PASS or FAIL for each, and exits with code 1 if anything fails. On Gemini's free tier it may
   pause up to 45 seconds when it hits the per-minute limit:

   ```powershell
   .venv\Scripts\python scripts\verify_samples.py
   ```

   To check one card, add `--only` and part of its file name:

   ```powershell
   .venv\Scripts\python scripts\verify_samples.py --only 03
   ```

8. The fake sample salary cards are already in `sample_payslips`. To regenerate them:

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

1. Drop a file on the upload panel (or click it), then choose **Extract**.
2. The form fills in. Yellow-highlighted fields have confidence below 0.85, or their cited spreadsheet
   cell didn't hold the value. Hover any filled field to see the label and cell or page it came from.
3. Edit anything. Edited fields lose the highlight, and their tooltip remembers what the AI read.
4. The line under **Net pay** re-checks gross pay − total deductions = net pay (±₱1.00) as you edit.
5. With `LOAN_EVALUATOR_DEBUG_PREVIEW=1`, **What the AI sees** shows the normalized spreadsheet text.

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

## Project layout

```
wsgi.py                        entry point (flask run finds it)
hr_app/                        thin demo host standing in for your HR app
loan_evaluator/                the blueprint: copy this folder into the real app
  routes.py                    GET /  ·  POST /extract  ·  POST /preview (debug only)
  schemas.py                   Pydantic models; the AI's answer schema is generated from these
  errors.py                    errors whose messages are shown to HR
  services/normalizer.py       file type sniffing; spreadsheets -> position-tagged text; PDF checks
  services/extraction.py       run_extraction(): the single entry point
  services/evidence_check.py   confirms the cited spreadsheet cell holds the value
  services/payslip_summary.py  loan/contribution rows, other deductions, totals check
  ai/base.py                   AIExtractor interface (swap providers here)
  ai/gemini_extractor.py       Google Gen AI SDK, JSON-schema output, free-tier limit handling
  ai/claude_extractor.py       Anthropic SDK, forced record_payslip tool, one retry
  ai/prompts.py                system prompt and PH label glossary, shared by both providers
  ai/factory.py                picks the provider from AI_PROVIDER (gemini or claude)
  templates/, static/          the page, its CSS and JS
policy_chat/                   Tuni, the loan policy chatbot (its own blueprint; see below)
  policy/loans_3_17.md         the policy text: Tuni's only source
  prompt.py                    Tuni's rules + the policy text
  chat_ai.py                   Gemini and Claude chat clients, picked from AI_PROVIDER
  routes.py                    POST /policy-chat/ask
  templates/, static/          the chat widget, its CSS and JS, and the tuna avatar
scripts/                       sample generator, card acceptance check, Tuni answer check
tests/                         pytest unit tests
```

## How it works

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
Gemini is asked for JSON that follows a JSON Schema generated from it; if the API refuses the
schema, the call is repeated in plain JSON mode. Claude is forced to call a `record_payslip` tool
with the same schema. Either way the answer is validated with Pydantic, and if validation fails the
errors go back to the model once. On Gemini's free tier, hitting the per-minute limit makes the app
wait once (up to 45 seconds) and retry; hitting the daily limit shows a message instead.

**Evidence check (spreadsheets).** The AI's confidence is self-reported. For Excel and CSV the app
looks up the cited cell; if it doesn't hold the value (also checking the same row and column),
confidence drops to 0.6 so the field is highlighted. A missing cell reference caps it at 0.8.

**Form mapping.** Deduction lines are grouped into the form's rows:

| Form row | Categories |
| --- | --- |
| SSS Loan | `SSS_SALARY_LOAN`, `SSS_CALAMITY_LOAN` |
| Pag-IBIG Loan | `PAGIBIG_MPL`, `PAGIBIG_CALAMITY_LOAN`, `PAGIBIG_HOUSING_LOAN` |
| Company Loan / Cash Advance | `COMPANY_LOAN`, `CASH_ADVANCE`, `COOP_LOAN` |
| Other loan (unclassified) | `OTHER_LOAN` (always flagged: confirm the lender) |
| Withholding tax, SSS, PhilHealth, Pag-IBIG | the matching contribution categories |
| Other deductions table | `OTHER_DEDUCTION`, `PAGIBIG_MP2` (labeled as savings) |

A loan that isn't on the card stays unset ("Not found on this payslip") rather than "No": many
semi-monthly payrolls deduct SSS and Pag-IBIG items on only one cutoff. The server also warns when
the deduction lines don't add up to the printed total deductions, which catches employer-share
amounts counted by mistake and lines the AI missed.

To improve accuracy on a new layout, add its labels to the glossary in `ai/prompts.py`.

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
   JavaScript sends it as `X-CSRFToken`:

   ```html
   <meta name="csrf-token" content="{{ csrf_token() }}">
   ```

6. Set `MAX_CONTENT_LENGTH` to at least 10.25 MB (see `hr_app/config.py`) so Flask accepts a full
   10 MB upload plus form overhead.

## Configuration

| Setting | Default | Meaning |
| --- | --- | --- |
| `AI_PROVIDER` | `gemini` | `gemini` (free tier) or `claude` (paid) |
| `GEMINI_API_KEY` | (none) | Required for Gemini |
| `GEMINI_MODEL` | `gemini-3.8-flash` | Gemini model |
| `ANTHROPIC_API_KEY` | (none) | Required for Claude |
| `AI_MODEL` | `claude-sonnet-5-5` | Claude model |
| `AI_TIMEOUT_SECONDS` | `120` | Per request, both providers; scanned PDFs are the slowest |
| `AI_MAX_TOKENS` | `8000` | Claude's answer budget; doubled once if a reply is cut off |
| `LOW_CONFIDENCE_THRESHOLD` | `0.85` | Below this, fields are highlighted |
| `MAX_UPLOAD_MB` | `10` | Upload limit (checked in the browser and on the server) |
| `LOAN_EVALUATOR_DEBUG_PREVIEW` | off | Shows "What the AI sees"; on automatically with `--debug` |
| `CHAT_TIMEOUT_SECONDS` | `30` | How long Tuni waits for one answer |

## API

`POST /loan-evaluator/extract` with a multipart `file` field returns JSON (amounts are strings so
nothing passes through floating point):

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
             "balance": "28440.00", "sources": []}],
  "contributions": [],
  "other_deductions": [],
  "totals": {"status": "ok", "message": "Gross pay minus total deductions matches net pay (₱36,411.67)."},
  "warnings": [],
  "notes": [],
  "meta": {"source_format": "xlsx", "provider": "gemini", "model": "gemini-3.8-flash", "attempts": 1,
           "elapsed_ms": 6120}
}
```

`status` is `ok`, `not_payslip` or `multiple_employees` (a payroll register). Errors come back as
`{"ok": false, "code": "...", "error": "message for HR"}` with an HTTP error status.

## Tuni, the loan policy chatbot

The **Employee Portal** (<http://127.0.0.1:5000/employee-portal/>, also linked from the HR Portal
header) has a tuna button in the bottom-right corner. It opens **Tuni**, a chat assistant that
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

Tuni is for employees, so it appears only on the Employee Portal (`hr_app/templates/employee_base.html`),
not on HR pages.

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

## Adding loan eligibility later

Call `run_extraction()` from `loan_evaluator/services/extraction.py` (or reuse the JSON the page
already has) and build a new `services/eligibility.py` on its `fields`, `loans` and
`contributions`. Keep the rules out of the extraction code so each part can change on its own.

## Privacy

Files are processed in memory and never saved. Logs record only file type, size, timing and token
counts: never the file name (it often holds the employee's name), contents or extracted values.
The schema deliberately doesn't capture TIN, SSS, PhilHealth or Pag-IBIG numbers. Real payslips
contain personal and sensitive personal information under the Data Privacy Act, so demo with the
fake samples and check with your DPO before real payslips go to any AI service. On Gemini's free
tier, Google may use what you send to improve its products, which rules out real payslips there.

## Troubleshooting

| Message or symptom | Fix |
| --- | --- |
| "'pip' is not recognized" | Install with setup step 4. It starts pip through the environment's own Python, so it needs neither PATH nor activation. |
| "'py' is not recognized" | Python isn't installed, or was installed without the `py` launcher. Install it from python.org and reopen VS Code. If `python --version` already shows 3.11 or newer, use `python` wherever the steps say `py`. |
| "Activate.ps1 cannot be loaded because running scripts is disabled on this system" | The setup steps don't need activation. To allow it anyway, see "Optional: activate the environment". |
| "Set-ExecutionPolicy : Cannot bind parameter" | Extra text was pasted after `RemoteSigned`. Copy the command from its own box and run it alone. |
| "Could not open requirements file" or "Could not locate a Flask application" | The terminal is one folder too high. Go into the folder that contains `requirements.txt` (setup step 1). |
| "No module named 'flask'" or "No module named 'google'" | The command ran on a Python outside the environment, or the packages are out of date. Start it with `.venv\Scripts\python`, and after updating the project run setup step 4 again. |
| "GEMINI_API_KEY is not set" | Put the key in `.env` (setup step 5), check that `AI_PROVIDER=gemini`, and restart the app. |
| "The Gemini API key was rejected" | The `GEMINI_API_KEY` line in `.env` must hold the whole key and nothing else; restart the app after fixing it. Still rejected: create a new key in Google AI Studio. |
| "The free Gemini limit is reached for now" | The free tier allows only a few requests per minute. Wait a minute, then try again. |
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
