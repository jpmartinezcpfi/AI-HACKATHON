# Tuni Loan Policy Chatbot Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add "Tuni", a tuna-avatar chat widget that answers employees' questions about company loans, strictly from HR Manual section 3.17.

**Architecture:** A new self-contained Flask blueprint `policy_chat/` (next to `loan_evaluator/`) with one stateless JSON endpoint, `POST /policy-chat/ask`. Each call sends the whole policy text in the system prompt, plus the last 10 turns and the new question, to the configured provider (Gemini or Claude). A plain-JS pop-up widget, included from `base.html`, renders replies safely.

**Tech Stack:** Python 3.11+, Flask 3, `google-genai`, `anthropic`, pytest, Bootstrap 5.3 (already in the host), vanilla JS, inline SVG.

**Spec:** `docs/superpowers/specs/2026-12-02-tuni-loan-policy-chatbot-design.md` (read it first; its appendix is the policy text).

All paths below are relative to `loan-evaluator-mvp/` unless they start with `docs/`. Run every command from `loan-evaluator-mvp/` with the venv's Python: `.venv/Scripts/python` (Git Bash) or `.venv\Scripts\python` (PowerShell).

## Global Constraints

- The only knowledge source is the policy text: spec appendix → `policy_chat/policy/loans_3_17.md`, word for word.
- 3.17.2.3 = **Salary Loan** limits (₱15,000 / 30,000 / 50,000 / 75,000 / 100,000). 3.17.3.5 = **Emergency Loan** limits (₱25,000 / 35,000 / 50,000 / 75,000 / 100,000), despite its "Salary Loan Amount" header.
- Deduction cap is 70% of net pay, quoted as written. Never 40%.
- Tuni never says "you qualify" or "you're approved" and never computes an amount or installment for a person.
- Provider settings are reused from the app: `AI_PROVIDER` (`gemini` default | `claude`), `GEMINI_API_KEY`, `GEMINI_MODEL` (default `gemini-3.8-flash`), `ANTHROPIC_API_KEY`, `AI_MODEL` (default `claude-sonnet-5-5`). New setting: `CHAT_TIMEOUT_SECONDS`, default `30`.
- No Gemini fallback model, and no waiting out rate limits.
- Request limits: message 1–500 characters after trimming; history ≤ 10 most recent items, each text cut to 2,000 characters.
- Logs: timing, provider, model and token counts only. Never message or reply text.
- `policy_chat` must not import from `loan_evaluator`.
- Colors: blue `#1E5AA8`, dark blue `#154785`, ink `#0D2547`, light blue `#DCE8F7`, white. CSS classes are prefixed `tuni-`.
- Fixed copy:
  - Header: "**Tuni**" / "Loan policy helper · HR Manual 3.17"
  - Greeting: "Hi! I'm Tuni 🐟 Ask me anything about the company's **Salary Loan** and **Emergency Loan**."
  - Chips: "How much can I borrow?" · "Who can apply?" · "What documents do I need?"
  - Footer: "Based on the HR Manual (CPFI-HRM-OT-05). HR approves every loan. Please don't type personal details."
  - Rate limit: "Tuni is answering a lot of questions right now. Try again in a minute."
  - Launcher aria-label: "Ask Tuni about company loans"

## Review Focus

1. **A reply containing HTML or script** (`<img src=x onerror=alert(1)>`) must show as literal text, while `**bold**`, `- ` lists and `[3.17.x.x]` tags still format → Task 4, Step 6.
2. **A tampered or odd history** (assistant first, unknown roles, non-string text, 50 items, a non-list) must be cleaned, never cause a 500 → Task 3, `test_clean_history_*`.
3. **The server unreachable, or returning non-JSON** (dev server down, HTML error page) must give a friendly error bubble and re-enable sending, not a stuck "thinking" → Task 4, Step 6.
4. **Pressing Enter repeatedly or tapping a chip while waiting** must send only one request → Task 4, Step 6.
5. **No API key in `.env`:** the page and widget still load, and asking returns the "key is not set" message as a chat error (HTTP 500 JSON), not a crash on startup → Task 3, `test_ask_without_key_returns_config_error`.

---

### Task 0: Branch

- [ ] **Step 1: Create the feature branch and commit the spec**

```bash
cd /c/ai-hackathon-2026/AI-HACKATHON
git checkout -b feature/tuni-policy-chat
git add .gitignore docs/superpowers/specs/2026-12-02-tuni-loan-policy-chatbot-design.md docs/superpowers/plans/2026-12-02-tuni-loan-policy-chatbot.md
git commit -m "docs: Tuni loan policy chatbot design and plan"
```

---

### Task 1: Policy text and system prompt

**Files:**
- Create: `policy_chat/__init__.py`, `policy_chat/policy/loans_3_17.md`, `policy_chat/prompt.py`
- Create: `tests/__init__.py` (empty), `tests/test_policy_prompt.py`
- Modify: `requirements.txt` (add `pytest>=8,<9` under a `# tests` comment)

**Interfaces:**
- Produces: `policy_chat.prompt.POLICY_PATH: Path`, `policy_chat.prompt.load_policy() -> str`, `policy_chat.prompt.build_system_prompt() -> str` (cached with `functools.cache`). `policy_chat.policy_chat_bp` (a Blueprint named `"policy_chat"`, `url_prefix="/policy-chat"`, `template_folder="templates"`, `static_folder="static"`). In this task `__init__.py` defines the blueprint only; Task 3 adds the routes import.

- [ ] **Step 1: Install pytest**

Run: `.venv/Scripts/python -m pip install "pytest>=8,<9"`. Expected: "Successfully installed pytest…" or "already satisfied".

- [ ] **Step 2: Write the failing tests** in `tests/test_policy_prompt.py`

```python
from policy_chat.prompt import build_system_prompt, load_policy

def test_policy_has_every_clause():
    text = load_policy()
    for clause in ["3.17.1", "3.17.2.1", "3.17.2.2", "3.17.2.3", "3.17.3.1", "3.17.3.2",
                   "3.17.3.3", "3.17.3.4", "3.17.3.5", "3.17.3.6"]:
        assert clause in text

def test_policy_has_both_limit_tables():
    text = load_policy()
    for amount in ["15,000", "30,000", "25,000", "35,000", "100,000"]:
        assert amount in text
    assert "70% of their net pay" in text

def test_prompt_contains_policy_and_rules():
    prompt = build_system_prompt()
    assert load_policy() in prompt
    assert "Emergency Loan" in prompt and "3.17.3.5" in prompt   # rule 2
    assert "[3.17.2.1]" in prompt                                 # rule 3 citation format
    assert "HR" in prompt                                         # rules 1, 4, 9
    assert "SSS" in prompt                                        # rule 1: no outside knowledge
    assert "Taglish" in prompt                                    # rule 6
    assert "team leader" in prompt                                # rule 10
```

- [ ] **Step 3: Run and see it fail**

Run: `.venv/Scripts/python -m pytest tests/test_policy_prompt.py -v`. Expected: FAIL, `ModuleNotFoundError: No module named 'policy_chat'`.

- [ ] **Step 4: Write `policy_chat/policy/loans_3_17.md`.** Copy the spec appendix from "Transcribed from…" to the end. Keep the source line (manual, policy number, effectivity date) as the file's first line and keep the 3.17.3.5 italic note.

- [ ] **Step 5: Write `policy_chat/__init__.py` and `policy_chat/prompt.py`.** The prompt is the 10 rules from the spec section "The AI instructions (system prompt)", written as direct instructions to the model, followed by `"\n\n=== POLICY TEXT (the only source) ===\n\n"` and `load_policy()`. Rule 9 must spell out the three unclear cases as listed in the spec. Read the file with `encoding="utf-8"`.

- [ ] **Step 6: Run the tests.** Expected: 3 passed.

- [ ] **Step 7: Commit**

```bash
git add requirements.txt policy_chat tests
git commit -m "feat(policy_chat): policy text and system prompt for Tuni"
```

---

### Task 2: Chat providers and errors

**Files:**
- Create: `policy_chat/errors.py`, `policy_chat/chat_ai.py`, `tests/test_chat_ai.py`

**Interfaces:**
- Produces, in `errors.py`:
  - `class PolicyChatError(Exception)`: `__init__(self, message: str, *, code: str | None = None, http_status: int | None = None)`, attributes `.message`, `.code` (default `"error"`), `.http_status` (default 400). Same shape as `loan_evaluator/errors.py`.
  - `class ChatConfigError(PolicyChatError)`: 500, `"chat_not_configured"`
  - `class ChatServiceError(PolicyChatError)`: 503, `"chat_unavailable"`
- Produces, in `chat_ai.py`:
  - `@dataclass(frozen=True) class ChatTurn: role: Literal["user", "assistant"]; text: str`
  - `class ChatClient(ABC)`: attributes `provider: str`, `model: str`; `reply(self, system: str, history: list[ChatTurn], message: str) -> str`
  - `GeminiChatClient(*, api_key: str, model: str, timeout_seconds: float = 30.0, client=None)`
  - `ClaudeChatClient(*, api_key: str, model: str, timeout_seconds: float = 30.0, client=None)`
  - `build_chat_client(settings: Mapping[str, Any]) -> ChatClient` (reads the settings in Global Constraints and `CHAT_TIMEOUT_SECONDS`, falling back to `os.getenv` for keys, like `loan_evaluator/ai/factory.py`)
  - `CHAT_EXTENSION_KEY = "policy_chat.client"`, `chat_client_for_app(app: Flask) -> ChatClient` (build once, cache in `app.extensions`)

Provider details:
- **Gemini:** `genai.Client(api_key=..., http_options=types.HttpOptions(timeout=ms, retry_options=types.HttpRetryOptions(attempts=2, http_status_codes=[500, 502, 503, 504])))`. Call `client.models.generate_content(model=..., contents=[types.Content(role="user"|"model", parts=[types.Part(text=...)]) ...history..., the new user message], config=types.GenerateContentConfig(system_instruction=system, temperature=0.2, max_output_tokens=1024))`. The reply is `response.text`, stripped. An empty reply raises `ChatServiceError("Tuni couldn't come up with an answer. Try asking another way.", code="no_answer", http_status=502)`.
- **Claude:** `anthropic.Anthropic(api_key=..., timeout=timeout_seconds, max_retries=1)`. Call `client.messages.create(model=..., max_tokens=1024, temperature=0.2, system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}], messages=[{"role": ..., "content": text}, ..., {"role": "user", "content": message}])`. The reply is the joined text blocks, stripped. Empty → same `no_answer` error.
- **Error mapping** (both providers; employee-facing copy):

| Condition | Exception | code | message |
|---|---|---|---|
| key missing (constructor, `client is None`) | ChatConfigError | — | "GEMINI_API_KEY is not set. Add it to your .env file and restart the app." / same with ANTHROPIC_API_KEY |
| key rejected (Gemini 400/401 with "API key", Claude AuthenticationError) | ChatConfigError | — | "The AI key was rejected. Check the key in .env and restart the app." |
| model not found (404 / NotFoundError) | ChatConfigError | — | "Model '<model>' wasn't found. Check GEMINI_MODEL or AI_MODEL in .env." |
| rate or daily limit (429 / RateLimitError) | ChatServiceError | `rate_limited` | "Tuni is answering a lot of questions right now. Try again in a minute." |
| timeout (`httpx2.TimeoutException` for Gemini, as `loan_evaluator/ai/gemini_extractor.py` imports it / APITimeoutError) | ChatServiceError | `ai_timeout` | "Tuni took too long to answer. Try again." |
| no connection (`httpx2.TransportError` / APIConnectionError) | ChatServiceError | `ai_unreachable` | "Tuni can't reach the AI service. Check the internet connection and try again." |
| 5xx / InternalServerError, anything else | ChatServiceError | `ai_busy` | "Tuni is having trouble right now. Try again in a moment." |

Unknown `AI_PROVIDER` → `ChatConfigError("Unknown AI_PROVIDER '<x>' in .env. Use gemini or claude.")`.

- [ ] **Step 1: Write the failing tests** in `tests/test_chat_ai.py`. Use hand-made fake SDK clients (`SimpleNamespace` objects whose `models.generate_content` / `messages.create` record kwargs and return or raise). Build the SDK exceptions the way the SDKs construct them (`genai_errors.APIError(429, {"error": {"message": "quota"}})`, and `anthropic.RateLimitError(message="x", response=httpx.Response(429, request=httpx.Request("POST", "https://x")), body=None)`).

```python
def test_gemini_sends_system_history_and_message():
    # history [user "a", assistant "b"], message "c"
    # assert config.system_instruction == "SYS", config.temperature == 0.2
    # assert [c.role for c in contents] == ["user", "model", "user"]
    # assert contents[-1].parts[0].text == "c"; reply == "answer" (from " answer \n")

def test_claude_sends_system_history_and_message():
    # assert kwargs["system"][0]["text"] == "SYS"
    # assert [m["role"] for m in kwargs["messages"]] == ["user", "assistant", "user"]
    # assert kwargs["messages"][-1]["content"] == "c"; reply == "answer"

def test_gemini_rate_limit_maps_to_friendly_error():   # 429 → ChatServiceError code "rate_limited", exact message
def test_claude_rate_limit_maps_to_friendly_error():   # RateLimitError → same
def test_empty_reply_raises_no_answer():               # Gemini text "" → code "no_answer", http_status 502
def test_missing_key_raises_config_error():            # GeminiChatClient(api_key="", model="m") → ChatConfigError
def test_build_chat_client_picks_provider():           # {"AI_PROVIDER": "claude", "ANTHROPIC_API_KEY": "k"} → ClaudeChatClient; timeout from CHAT_TIMEOUT_SECONDS
def test_build_chat_client_rejects_unknown_provider(): # "openai" → ChatConfigError
```

- [ ] **Step 2: Run and see it fail**

Run: `.venv/Scripts/python -m pytest tests/test_chat_ai.py -v`. Expected: FAIL on import.

- [ ] **Step 3: Implement `errors.py` and `chat_ai.py`** per the Interfaces block and the tables above. Log one line per call at INFO: provider, model, elapsed ms, token counts if available. No text.

- [ ] **Step 4: Run the tests.** Expected: 8 passed.

- [ ] **Step 5: Commit**

```bash
git add policy_chat/errors.py policy_chat/chat_ai.py tests/test_chat_ai.py
git commit -m "feat(policy_chat): Gemini and Claude chat clients with friendly errors"
```

---

### Task 3: The `/policy-chat/ask` endpoint and app wiring

**Files:**
- Create: `policy_chat/routes.py`, `tests/conftest.py`, `tests/test_routes.py`
- Modify: `policy_chat/__init__.py` (add `from . import routes  # noqa: E402,F401` at the bottom)
- Modify: `hr_app/__init__.py` (register `policy_chat_bp` after `loan_evaluator_bp`)
- Modify: `hr_app/config.py` (add `CHAT_TIMEOUT_SECONDS = _env_float("CHAT_TIMEOUT_SECONDS", 30.0)` in a `# Tuni (policy chat)` block)
- Modify: `.env.example` (add `CHAT_TIMEOUT_SECONDS=30` under a `# Tuni chat` comment)

**Interfaces:**
- Consumes: `build_system_prompt()` (Task 1); `ChatTurn`, `ChatClient`, `chat_client_for_app`, `CHAT_EXTENSION_KEY`, `PolicyChatError` (Task 2).
- Produces:
  - `policy_chat.routes.clean_history(raw: object) -> list[ChatTurn]`: a non-list gives `[]`. Keep items that are dicts with `role` in {"user", "assistant"} and a `str` `text` that's non-empty after strip. Cut each text to 2,000 characters, keep the last 10, then drop leading assistant turns.
  - Endpoint `policy_chat.ask`: `POST /policy-chat/ask`, JSON in `{"message": str, "history": list}`. Out: 200 `{"ok": true, "reply": str}`, or an error `{"ok": false, "code": str, "error": str}`.
  - `tests/conftest.py` fixtures: `app` (`create_app()` with `TESTING=True`), `client`, `fake_chat`. `fake_chat` installs a `FakeChat(ChatClient)` into `app.extensions[CHAT_EXTENSION_KEY]` that records `(system, history, message)` and returns `"reply text"`, or raises a set exception.

Validation copy:
- Body not JSON or not an object → 400 `bad_request` "Send your question as JSON."
- Message missing, not a string, or blank → 400 `empty_message` "Type a question for Tuni."
- Over 500 characters → 400 `message_too_long` "Keep your question under 500 characters."
- `PolicyChatError` → its own status, code and message (blueprint `errorhandler`).
- Any other exception → log with `log.exception` (no text) and return 500 `internal_error` "Something went wrong. Try again."

- [ ] **Step 1: Write the failing tests** in `tests/test_routes.py`

```python
def test_ask_returns_reply(client, fake_chat):
    r = client.post("/policy-chat/ask", json={"message": " Who can apply? ", "history": []})
    assert r.status_code == 200 and r.get_json() == {"ok": True, "reply": "reply text"}
    system, history, message = fake_chat.calls[0]
    assert message == "Who can apply?" and "3.17.2.3" in system and history == []

def test_ask_passes_cleaned_history(client, fake_chat):  # user/assistant pair arrives as two ChatTurns
def test_ask_rejects_blank_message(client, fake_chat):   # "   " → 400, code "empty_message"
def test_ask_rejects_long_message(client, fake_chat):    # "x"*501 → 400 "message_too_long"; "x"*500 → 200
def test_ask_rejects_non_json(client, fake_chat):        # data="hi", content_type text/plain → 400 "bad_request"
def test_ask_maps_chat_errors(client, fake_chat):        # fake raises ChatServiceError(rate_limited) → 503, exact message
def test_ask_hides_unexpected_errors(client, fake_chat): # fake raises RuntimeError("secret") → 500 "internal_error", "secret" not in body
def test_ask_without_key_returns_config_error(monkeypatch):
    # create_app with a Config subclass: AI_PROVIDER="gemini", GEMINI_API_KEY=""; monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    # GET /loan-evaluator/ → 200; POST ask → 500, code "chat_not_configured"
def test_clean_history_drops_bad_items():   # unknown roles, int text, blank text, non-dict items removed
def test_clean_history_keeps_last_ten_and_trims_text():  # 50 items → 10; 3,000-char text → 2,000
def test_clean_history_drops_leading_assistant():  # [assistant, user, assistant] → [user, assistant]
def test_clean_history_non_list():  # "x", None, {} → []
```

- [ ] **Step 2: Run and see it fail**

Run: `.venv/Scripts/python -m pytest tests/test_routes.py -v`. Expected: FAIL (404s or import errors).

- [ ] **Step 3: Implement** `routes.py`, the `__init__.py` import, `hr_app` registration, the config setting and the `.env.example` line.

- [ ] **Step 4: Run the whole suite.** Run: `.venv/Scripts/python -m pytest -v`. Expected: all passed (3 + 8 + 12).

- [ ] **Step 5: Commit**

```bash
git add policy_chat hr_app .env.example tests
git commit -m "feat(policy_chat): /policy-chat/ask endpoint wired into the HR app"
```

---

### Task 4: The Tuni widget

**Files:**
- Create: `policy_chat/static/policy_chat/tuni.svg`, `policy_chat/static/policy_chat/policy_chat.css`, `policy_chat/static/policy_chat/policy_chat.js`, `policy_chat/templates/policy_chat/widget.html`, `tests/test_widget.py`
- Modify: `hr_app/templates/base.html`. Before `</head>`, add `<link rel="stylesheet" href="{{ url_for('policy_chat.static', filename='policy_chat/policy_chat.css') }}">`. Before `{% block scripts %}`, add `{% include "policy_chat/widget.html" %}` and `<script src="{{ url_for('policy_chat.static', filename='policy_chat/policy_chat.js') }}" defer></script>`.

**Interfaces:**
- Consumes: endpoint `policy_chat.ask` (Task 3).
- Produces: DOM ids `tuni-launcher` (button), `tuni-panel` (dialog, `role="dialog"`, `aria-label="Tuni chat"`, `hidden` until opened), `tuni-messages`, `tuni-form`, `tuni-input`, `tuni-send`. The panel carries `data-ask-url="{{ url_for('policy_chat.ask') }}"`. The global `window.tuniRenderReply(text: string) -> DocumentFragment` exists for the safety check.

- [ ] **Step 1: Write the failing test** in `tests/test_widget.py`

```python
def test_widget_on_page(client):
    html = client.get("/loan-evaluator/").get_data(as_text=True)
    for needle in ['id="tuni-launcher"', 'id="tuni-panel"', 'data-ask-url="/policy-chat/ask"',
                   "policy_chat/policy_chat.js", "policy_chat/policy_chat.css",
                   "Ask Tuni about company loans", "Please don&#39;t type personal details"]:
        assert needle in html

def test_avatar_served(client):
    r = client.get("/policy-chat/static/policy_chat/tuni.svg")
    assert r.status_code == 200 and b"LOAN HELP" in r.data
```

(If the template writes the apostrophe literally, assert `"Please don't type personal details"` instead. Match whatever Jinja outputs.)

- [ ] **Step 2: Run and see it fail.** Run: `.venv/Scripts/python -m pytest tests/test_widget.py -v`. Expected: FAIL.

- [ ] **Step 3: Create `tuni.svg`** from `<symbol id="tunaC">` in `../.superpowers/brainstorm/318-1796205605/content/chat-layout.html` (the repo root's `.superpowers` folder). Use it as a standalone `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200">`, with the same shapes and the "LOAN HELP" text.

- [ ] **Step 4: Create `widget.html` and `policy_chat.css`** to match mockup A in that same file:
  - The launcher is a 60 px circle, fixed `right: 16px; bottom: 16px`, with `z-index: 1080`.
  - The panel is 340 × min(480 px, 100vh − 110 px), 16 px corner radius, fixed above the launcher.
  - Under 576 px wide the panel spans the viewport width (8 px side margins).
  - Fixed copy comes from Global Constraints. The chips are `<button type="button" class="tuni-chip">`.
  - Respect `prefers-reduced-motion`: no open/close animation when it's set.

- [ ] **Step 5: Create `policy_chat.js`** (an IIFE, no dependencies):
  - **Open and close:** the launcher toggles the panel. Esc closes it and returns focus to the launcher. Opening focuses `#tuni-input`.
  - **Greeting:** on first open, render the greeting bubble (the static greeting in the template is fine), followed by the chips.
  - **Sending:** on submit or chip click, if `busy`, return. Otherwise:
    1. Trim the text and ignore it if empty.
    2. Add the employee bubble and set `busy = true`, which disables `#tuni-send` and the chips.
    3. Show a "Tuni is thinking…" bubble.
    4. `fetch(askUrl, {method: "POST", headers: {"Content-Type": "application/json", Accept: "application/json", ...csrfHeaders()}, body: JSON.stringify({message, history: history.slice(-10)})})`. `csrfHeaders()` works the same as in `loan_evaluator.js:56-58`.
    5. Parse JSON inside try/catch. On `ok`, render Tuni's reply and push `{role:"user", text: message}` and `{role:"assistant", text: reply}` to `history`. History only grows after a success.
    6. Otherwise, render an error bubble with `data.error`. If the response wasn't JSON or the network failed, use "Tuni can't be reached right now. Try again in a moment."
    7. In `finally`, remove the thinking bubble, set `busy = false` and re-enable sending.
    8. Scroll the message list to the bottom after each bubble.
  - **Input:** `maxlength="500"` on the input. Enter sends.
  - **`tuniRenderReply(text)` must not use `innerHTML` on model text:**
    1. Split the text into lines.
    2. Group consecutive lines starting with `- ` into a `<ul>`. Other non-empty lines each become a `<p>`.
    3. Within a line, tokenize with `/(\*\*[^*]+\*\*|\[3\.17(?:\.\d+)*\])/`. A `**x**` token becomes a `<strong>` with `textContent = x`. A `[3.17…]` token becomes a `<span class="tuni-cite">` with `textContent` set to the clause number. Everything else becomes `document.createTextNode`.

- [ ] **Step 6: Run the tests, then check by hand**
  1. Run `.venv/Scripts/python -m pytest -v`. Expected: all passed.
  2. Start the app: `.venv/Scripts/python -m flask --app wsgi run --debug`. Open `http://127.0.0.1:5000/loan-evaluator/`.
  3. The tuna button is in the bottom-right. Clicking it opens the pop-up with the header, greeting, 3 chips and footer, as in mockup A. Esc closes it.
  4. In DevTools, run `document.getElementById("tuni-messages").append(tuniRenderReply("<img src=x onerror=alert(1)> **Bold** [3.17.2.1]\n- one\n- two"))`. Expected: the `<img…>` shows as literal text and no alert fires. "Bold" is bold, `3.17.2.1` is a light-blue tag, and "one" and "two" form a list.
  5. Ask a question with a key in `.env` and get a real answer. Without a key, the error bubble shows the "not set" message.
  6. Press Enter three times quickly. The Network tab shows a single `ask` request.
  7. Stop the server, then send. The "can't be reached" bubble appears and sending is re-enabled.
  8. In DevTools device mode at 375 px wide, the panel spans the screen and the input stays visible after 10 messages.

- [ ] **Step 7: Commit**

```bash
git add policy_chat/static policy_chat/templates hr_app/templates/base.html tests/test_widget.py
git commit -m "feat(policy_chat): Tuni chat widget with tuna avatar"
```

---

### Task 5: Live answer check and README

**Files:**
- Create: `scripts/verify_chat.py`
- Modify: `README.md` (new section "Tuni, the loan policy chatbot", plus `CHAT_TIMEOUT_SECONDS` in the Configuration table and `policy_chat/` in Project layout)

**Interfaces:**
- Consumes: `build_chat_client(Config.__dict__-like mapping)`, `build_system_prompt()`, `ChatTurn` (Tasks 1–2). Load settings the way `scripts/verify_samples.py` does (read it first).

- [ ] **Step 1: Write `scripts/verify_chat.py`:**
  - **Cases:** one case per row of the spec's "Checking it" table (17 rows).
  - **Checks:** each case is `(question, must_all: list[regex], must_none: list[regex])`. Matching is case-insensitive, and amounts accept an optional comma (`15,?000`).
  - **Concrete checks:**
    - Rank and File Salary Loan limit: `15,?000`, with none of `25,?000`.
    - Supervisor, both loans: `30,?000`, `35,?000`, `salary`, `emergency`.
    - The four "unclear / defer" rows: `\bHR\b`.
    - "do I qualify": `\bHR\b`, with none of `you qualify|you are eligible|approved`.
    - SSS: none of `\d+(\.\d+)?\s?%` other than the policy's own `8%` and `70%` (simplest: must include `\bHR\b|not (cover|includ)`).
    - Poem: must include `loan`.
  - **Output:** print each reply followed by PASS/FAIL. Exit 1 if any case fails.
  - **Pacing:** `--delay SECONDS` (default 5) between calls, for Gemini's free tier. `--only TEXT` runs only the cases whose question contains TEXT.

- [ ] **Step 2: Run it against the real model** (needs a key in `.env`)

Run: `.venv/Scripts/python scripts/verify_chat.py`. Expected: all PASS, exit code 0. If a case fails, read the reply. Fix the prompt in `policy_chat/prompt.py` when Tuni is wrong, or loosen the regex when the reply is right but worded differently, then rerun with `--only`. If there's no key, report that this step wasn't run.

- [ ] **Step 3: Update `README.md`:**
  - **What Tuni is:** one paragraph.
  - **What it answers, and what it never does:** no verdicts, no amounts.
  - **Where it lives:** `policy_chat/`.
  - **How to plug it into another app:** register `policy_chat_bp` and include `widget.html`, the CSS and the JS in the base template.
  - **Updating the policy:** edit `policy_chat/policy/loans_3_17.md`, then rerun `verify_chat.py`.
  - **Privacy:** messages go to the AI provider and aren't stored. On Gemini's free tier, employees shouldn't type personal details.
  - **Commands:** how to run `verify_chat.py` and `pytest`.

- [ ] **Step 4: Final run.** Run: `.venv/Scripts/python -m pytest -v`. Expected: all passed.

- [ ] **Step 5: Commit**

```bash
git add scripts/verify_chat.py README.md
git commit -m "feat(policy_chat): live answer check script and README for Tuni"
```
