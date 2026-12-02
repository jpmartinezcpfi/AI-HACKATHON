/* Salary card reader: pick a file -> POST /loan-evaluator/extract -> fill the form. No build step.
   Everything the server sends is written with textContent, never innerHTML: payslip text is untrusted. */
(() => {
  "use strict";

  const app = document.getElementById("le-app");
  if (!app) return;

  const cfg = {
    extractUrl: app.dataset.extractUrl,
    previewUrl: app.dataset.previewUrl || "",
    maxMb: Number(app.dataset.maxMb || 10),
  };
  const ALLOWED = [".xlsx", ".xls", ".csv", ".pdf"];
  const FIELDS = [
    "employee_number", "employee_name", "job_grade", "position", "department",
    "pay_period_start", "pay_period_end", "pay_frequency",
    "basic_salary", "basic_salary_basis", "gross_pay", "total_deductions", "net_pay",
  ];
  const TOTAL_FIELDS = ["gross_pay", "total_deductions", "net_pay"];
  const CATEGORIES = [
    ["SSS_CONTRIBUTION", "SSS contribution"], ["SSS_SALARY_LOAN", "SSS salary loan"],
    ["SSS_CALAMITY_LOAN", "SSS calamity loan"], ["PHILHEALTH_CONTRIBUTION", "PhilHealth contribution"],
    ["PAGIBIG_CONTRIBUTION", "Pag-IBIG contribution"], ["PAGIBIG_MP2", "Pag-IBIG MP2 savings"],
    ["PAGIBIG_MPL", "Pag-IBIG multi-purpose loan"], ["PAGIBIG_CALAMITY_LOAN", "Pag-IBIG calamity loan"],
    ["PAGIBIG_HOUSING_LOAN", "Pag-IBIG housing loan"], ["WITHHOLDING_TAX", "Withholding tax"],
    ["COMPANY_LOAN", "Company loan"], ["CASH_ADVANCE", "Cash advance"], ["COOP_LOAN", "Coop loan"],
    ["OTHER_LOAN", "Other loan"], ["OTHER_DEDUCTION", "Other deduction"],
  ];

  const $ = (id) => document.getElementById(id);
  const els = {
    uploadForm: $("le-upload"), drop: $("le-drop"), file: $("le-file"), fileInfo: $("le-file-info"),
    extract: $("le-extract"), reset: $("le-reset"), status: $("le-status"),
    review: $("le-review"), countFilled: $("le-count-filled"), countReview: $("le-count-review"),
    countMissing: $("le-count-missing"), meta: $("le-meta"),
    alerts: $("le-alerts"), form: $("le-form"), totals: $("le-totals"),
    otherBody: $("le-other-body"), addOther: $("le-add-other"),
    debug: $("le-debug"), previewText: $("le-preview-text"),
  };

  let currentFile = null;
  let busy = false;
  let ticker = null;
  let previewFor = null;

  // ------------------------------------------------------------------ helpers

  const pct = (c) => `${Math.round(c * 100)}%`;
  const pesos = (n) =>
    "₱" + n.toLocaleString("en-PH", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const sizeLabel = (bytes) =>
    bytes < 1048576 ? `${Math.max(1, Math.round(bytes / 1024))} KB` : `${(bytes / 1048576).toFixed(1)} MB`;
  const fieldInput = (name) => els.form.querySelector(`[data-field="${name}"]`);

  function csrfHeaders() {
    const meta = document.querySelector('meta[name="csrf-token"]');
    return meta && meta.content ? { "X-CSRFToken": meta.content } : {};
  }

  function setTip(el, text) {
    if (!el) return;
    const B = window.bootstrap;
    if (B && B.Tooltip) {
      const existing = B.Tooltip.getInstance(el);
      if (existing) existing.dispose();
    }
    el.removeAttribute("title");
    if (!text) return;
    if (B && B.Tooltip) {
      // animation off: disposing a tooltip mid-fade throws inside Bootstrap 5.3
      new B.Tooltip(el, {
        title: text, customClass: "le-tooltip", placement: "top", trigger: "hover focus", html: false, animation: false,
      });
    } else {
      el.title = text; // host page without Bootstrap's JS: native tooltip
    }
  }

  function evidenceText(item) {
    const lines = [];
    const ev = item && item.evidence;
    if (ev && ev.label) lines.push(`Found as “${ev.label}”`);
    if (ev && ev.location) lines.push(`Where: ${ev.location}`);
    if (!ev) lines.push("The AI gave no location for this value.");
    if (item && item.confidence != null) lines.push(`Confidence: ${pct(item.confidence)}`);
    if (item && item.check && item.check.message) lines.push(item.check.message);
    return lines.join("\n");
  }

  function sourceLines(sources) {
    return sources.map((s) => {
      const parts = [`“${s.raw_label}” ${s.amount != null ? s.amount : "—"}`];
      if (s.balance) parts.push(`balance ${s.balance}`);
      if (s.evidence && s.evidence.location) parts.push(`at ${s.evidence.location}`);
      parts.push(pct(s.confidence));
      let line = parts.join(", ");
      if (s.check && s.check.status !== "verified" && s.check.message) line += `\n${s.check.message}`;
      return line;
    }).join("\n");
  }

  /** state: "ok" | "low" | "missing" */
  function markState(input, hint, state, tip, hintText) {
    input.classList.remove("le-low", "le-missing", "le-edited", "le-swipe");
    if (state === "low") input.classList.add("le-low");
    if (state === "missing") input.classList.add("le-missing");
    if (input.tagName === "INPUT") input.placeholder = "";
    input.dataset.tip = tip || "";
    input.dataset.aiValue = input.value;
    if (hint) {
      hint.textContent = hintText || "";
      hint.classList.toggle("is-review", state === "low");
    }
    setTip(input, tip);
  }

  function showAlert(kind, title, detail) {
    const box = document.createElement("div");
    box.className = `le-alert is-${kind}`;
    box.setAttribute("role", kind === "error" || kind === "reject" ? "alert" : "status");
    if (detail) {
      const strong = document.createElement("strong");
      strong.textContent = title;
      const span = document.createElement("span");
      span.textContent = detail;
      box.append(strong, span);
    } else {
      box.textContent = title;
    }
    els.alerts.append(box);
  }

  // ------------------------------------------------------------------ filling the form

  function fillField(name, item, stats) {
    const input = fieldInput(name);
    const hint = $(`h-${name}`);
    if (!input) return;
    if (!item || !item.found) {
      input.value = "";
      markState(input, hint, "missing", null, "Not found on this salary card");
      stats.missing += 1;
      return;
    }
    input.value = item.value;
    if (input.tagName === "SELECT" && input.value !== String(item.value)) input.value = "";
    stats.filled += 1;
    if (item.low_confidence) {
      stats.review += 1;
      markState(input, hint, "low", evidenceText(item), "Check this value");
    } else {
      markState(input, hint, "ok", evidenceText(item), "");
    }
  }

  function fillLoans(loans, stats) {
    for (const loan of loans) {
      const row = els.form.querySelector(`[data-loan="${loan.key}"]`);
      if (!row) continue;
      const has = row.querySelector('[data-role="has"]');
      const amount = row.querySelector('[data-role="amount"]');
      const balance = row.querySelector('[data-role="balance"]');
      const src = row.querySelector('[data-role="source"]');
      if (!loan.has_loan) {
        [has, amount, balance].forEach((el) => { el.value = ""; markState(el, null, "missing", null); });
        src.textContent = "Not found on this payslip";
        src.classList.remove("is-review");
        setTip(src, null);
        continue;
      }
      has.value = "yes";
      amount.value = loan.amount != null ? loan.amount : "";
      balance.value = loan.balance != null ? loan.balance : "";
      const tip = [sourceLines(loan.sources), loan.review_reason,
        loan.balance_partial ? "Only some of these lines show a balance." : null].filter(Boolean).join("\n");
      const state = loan.low_confidence ? "low" : "ok";
      [has, amount].forEach((el) => markState(el, null, state, tip));
      markState(balance, null, loan.balance != null ? state : "missing", tip);
      if (loan.balance == null) balance.placeholder = "Not shown";
      const labels = loan.sources.map((s) => `“${s.raw_label}”`).join(", ");
      src.textContent = loan.review_reason ? `On the payslip as ${labels}. Confirm the lender.` : `On the payslip as ${labels}`;
      src.classList.toggle("is-review", loan.low_confidence);
      setTip(src, tip);
      stats.filled += 1;
      if (loan.low_confidence) stats.review += 1;
    }
  }

  function fillContributions(rows, stats) {
    for (const row of rows) {
      const input = els.form.querySelector(`[data-contribution="${row.key}"]`);
      const hint = $(`hc-${row.key}`);
      if (!input) continue;
      if (row.amount == null) {
        input.value = "";
        markState(input, hint, "missing", null, "Not on this payslip");
        continue;
      }
      input.value = row.amount;
      stats.filled += 1;
      if (row.low_confidence) {
        stats.review += 1;
        markState(input, hint, "low", sourceLines(row.sources), "Check this value");
      } else {
        markState(input, hint, "ok", sourceLines(row.sources), "");
      }
    }
  }

  function showEmptyOther() {
    const tr = document.createElement("tr");
    tr.className = "le-empty-row";
    const td = document.createElement("td");
    td.colSpan = 4;
    td.textContent = "No other deductions.";
    tr.append(td);
    els.otherBody.append(tr);
  }

  function addOtherRow(line) {
    const empty = els.otherBody.querySelector(".le-empty-row");
    if (empty) empty.remove();
    const tr = document.createElement("tr");

    const label = document.createElement("input");
    label.type = "text";
    label.className = "form-control form-control-sm le-input";
    label.value = line ? line.raw_label : "";
    label.setAttribute("aria-label", "Deduction label");
    const tdLabel = document.createElement("td");
    tdLabel.append(label);
    if (line && line.note) {
      const note = document.createElement("div");
      note.className = "le-hint";
      note.textContent = line.note;
      tdLabel.append(note);
    }

    const select = document.createElement("select");
    select.className = "form-select form-select-sm le-input";
    select.setAttribute("aria-label", "Deduction category");
    for (const [value, text] of CATEGORIES) {
      const option = document.createElement("option");
      option.value = value;
      option.textContent = text;
      select.append(option);
    }
    select.value = line ? line.category : "OTHER_DEDUCTION";
    const tdCategory = document.createElement("td");
    tdCategory.append(select);

    const amount = document.createElement("input");
    amount.type = "number";
    amount.step = "0.01";
    amount.inputMode = "decimal";
    amount.className = "form-control form-control-sm le-input le-num";
    amount.value = line && line.amount != null ? line.amount : "";
    amount.setAttribute("aria-label", "Deduction amount");
    const tdAmount = document.createElement("td");
    tdAmount.append(amount);

    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "btn btn-sm le-remove";
    remove.textContent = "Remove";
    remove.setAttribute("aria-label", `Remove ${line ? line.raw_label : "this deduction"}`);
    remove.addEventListener("click", () => {
      [label, select, amount].forEach((el) => setTip(el, null));
      tr.remove();
      if (!els.otherBody.children.length) showEmptyOther();
    });
    const tdRemove = document.createElement("td");
    tdRemove.append(remove);

    tr.append(tdLabel, tdCategory, tdAmount, tdRemove);
    els.otherBody.append(tr);
    if (line) {
      const state = line.low_confidence ? "low" : "ok";
      markState(label, null, state, null);
      markState(select, null, state, null);
      markState(amount, null, state, sourceLines([line]));
    }
    return label;
  }

  function updateTotals() {
    const cents = (name) => {
      const el = fieldInput(name);
      if (!el || el.value === "") return null;
      const n = Number(el.value);
      return Number.isFinite(n) ? Math.round(n * 100) : null;
    };
    const [gross, deductions, net] = TOTAL_FIELDS.map(cents);
    const box = els.totals;
    if (gross === null || deductions === null || net === null) {
      box.className = "le-totals is-skipped";
      box.textContent = "The totals check runs when gross pay, total deductions and net pay are filled in.";
      return;
    }
    const expected = gross - deductions;
    const diff = net - expected;
    if (Math.abs(diff) > 100) { // more than ₱1.00
      box.className = "le-totals is-bad";
      box.textContent = `Gross pay minus total deductions is ${pesos(expected / 100)}, but net pay is ` +
        `${pesos(net / 100)} (off by ${pesos(Math.abs(diff) / 100)}). Check these amounts.`;
    } else {
      box.className = "le-totals is-ok";
      box.textContent = `Gross pay minus total deductions matches net pay (${pesos(net / 100)}).`;
    }
  }

  function clearForm() {
    els.alerts.replaceChildren();
    els.form.querySelectorAll(".le-input").forEach((el) => {
      setTip(el, null);
      el.value = "";
      el.classList.remove("le-low", "le-missing", "le-edited", "le-swipe");
      if (el.tagName === "INPUT") el.placeholder = "";
    });
    els.form.querySelectorAll(".le-hint").forEach((hint) => {
      hint.textContent = "";
      hint.classList.remove("is-review");
    });
    els.form.querySelectorAll('[data-role="source"]').forEach((td) => {
      setTip(td, null);
      td.textContent = "";
      td.classList.remove("is-review");
    });
    els.otherBody.replaceChildren();
    showEmptyOther();
    updateTotals();
  }

  function showReview(stats, meta) {
    els.countFilled.textContent = stats.filled;
    els.countReview.textContent = stats.review;
    els.countMissing.textContent = stats.missing;
    const parts = [];
    if (meta) {
      parts.push(`Read from ${String(meta.source_format || "file").toUpperCase()} in ${(meta.elapsed_ms / 1000).toFixed(1)} s`);
      if (meta.evidence_checked) parts.push("cell references checked");
      if (meta.attempts > 1) parts.push("needed a second try");
    }
    els.meta.textContent = parts.length ? `${parts.join(", ")}.` : "";
    els.review.hidden = false;
  }

  function swipe() {
    els.form.querySelectorAll(".le-input.le-low").forEach((el, i) => {
      el.style.animationDelay = `${Math.min(i, 12) * 60}ms`;
      el.classList.add("le-swipe");
      el.addEventListener("animationend", () => {
        el.classList.remove("le-swipe");
        el.style.animationDelay = "";
      }, { once: true });
    });
  }

  function render(data) {
    clearForm();
    if (data.status !== "ok") {
      els.review.hidden = true;
      els.status.textContent = "";
      showAlert("reject", data.message, data.detail);
      (data.notes || []).forEach((note) => showAlert("note", note));
      return;
    }
    const stats = { filled: 0, review: 0, missing: 0 };
    FIELDS.forEach((name) => fillField(name, data.fields[name], stats));
    fillLoans(data.loans || [], stats);
    fillContributions(data.contributions || [], stats);
    for (const line of data.other_deductions || []) {
      addOtherRow(line);
      stats.filled += 1;
      if (line.low_confidence) stats.review += 1;
    }
    updateTotals(); // the live check replaces the server's totals warning on screen
    const totalsMessage = data.totals && data.totals.message;
    (data.warnings || []).filter((w) => w !== totalsMessage).forEach((w) => showAlert("warning", w));
    (data.notes || []).forEach((note) => showAlert("note", note));
    showReview(stats, data.meta);
    els.status.textContent = stats.review
      ? "Done. Highlighted fields need a second look."
      : "Done. Check the details before you continue.";
    swipe();
  }

  // ------------------------------------------------------------------ upload

  function setBusy(on) {
    busy = on;
    els.extract.disabled = on || !currentFile;
    els.reset.disabled = on;
    els.drop.classList.toggle("is-busy", on);
    els.drop.setAttribute("aria-busy", String(on));
    clearInterval(ticker);
    if (on) {
      const started = Date.now();
      const spinner = document.createElement("span");
      spinner.className = "spinner-border spinner-border-sm me-2";
      spinner.setAttribute("aria-hidden", "true");
      const label = document.createElement("span");
      const tick = () => { label.textContent = `Reading… ${Math.floor((Date.now() - started) / 1000)} s`; };
      tick();
      els.extract.replaceChildren(spinner, label);
      ticker = setInterval(tick, 1000);
      els.status.textContent = "Reading the salary card. Scanned PDFs can take up to a minute.";
    } else {
      els.extract.textContent = "Extract";
    }
  }

  function rejectFile(message) {
    currentFile = null;
    els.file.value = "";
    els.fileInfo.hidden = true;
    els.extract.disabled = true;
    els.status.textContent = "";
    showAlert("error", "This file can't be used.", message);
  }

  function chooseFile(file) {
    els.alerts.replaceChildren();
    if (!file) return;
    const name = file.name || "";
    const ext = name.includes(".") ? name.slice(name.lastIndexOf(".")).toLowerCase() : "";
    if (!ALLOWED.includes(ext)) return rejectFile("Upload an Excel (.xlsx or .xls), CSV or PDF file.");
    if (file.size === 0) return rejectFile("The file is empty.");
    if (file.size > cfg.maxMb * 1048576) {
      return rejectFile(`This file is ${sizeLabel(file.size)}. The limit is ${cfg.maxMb} MB.`);
    }
    currentFile = file;
    const size = document.createElement("span");
    size.textContent = ` (${sizeLabel(file.size)})`;
    els.fileInfo.replaceChildren(document.createTextNode(name), size);
    els.fileInfo.hidden = false;
    els.extract.disabled = false;
    els.status.textContent = "Ready to extract.";
    previewFor = null;
    if (els.debug && els.debug.open) loadPreview();
  }

  async function extract(event) {
    event.preventDefault();
    if (!currentFile || busy) return;
    els.alerts.replaceChildren();
    setBusy(true);
    let response;
    let data = null;
    try {
      const body = new FormData();
      body.append("file", currentFile, currentFile.name);
      response = await fetch(cfg.extractUrl, {
        method: "POST", body, credentials: "same-origin",
        headers: { Accept: "application/json", ...csrfHeaders() },
      });
      data = await response.json().catch(() => null);
    } catch (err) {
      setBusy(false);
      els.status.textContent = "";
      showAlert("error", "Couldn't reach the server.", "Check that the app is still running, then try again.");
      return;
    }
    setBusy(false);
    if (!response.ok || !data || data.ok === false) {
      els.status.textContent = "";
      showAlert("error", "The salary card couldn't be read.",
        (data && data.error) || `The server answered with an error (${response.status}).`);
      return;
    }
    render(data);
  }

  async function loadPreview() {
    if (!cfg.previewUrl || !els.previewText || !currentFile || previewFor === currentFile) return;
    previewFor = currentFile;
    els.previewText.textContent = "Loading…";
    try {
      const body = new FormData();
      body.append("file", currentFile, currentFile.name);
      const response = await fetch(cfg.previewUrl, {
        method: "POST", body, credentials: "same-origin",
        headers: { Accept: "application/json", ...csrfHeaders() },
      });
      const data = await response.json();
      els.previewText.textContent = data.ok ? [data.text, ...(data.notes || [])].join("\n\n") : data.error;
    } catch (err) {
      previewFor = null;
      els.previewText.textContent = "Couldn't load the preview.";
    }
  }

  function resetAll() {
    if (busy) return;
    currentFile = null;
    previewFor = null;
    els.file.value = "";
    els.fileInfo.hidden = true;
    els.extract.disabled = true;
    els.status.textContent = "";
    els.review.hidden = true;
    if (els.previewText) els.previewText.textContent = "Choose a file to see its normalized text.";
    clearForm();
  }

  // ------------------------------------------------------------------ wiring

  els.file.addEventListener("change", () => chooseFile(els.file.files[0]));
  els.uploadForm.addEventListener("submit", extract);
  els.reset.addEventListener("click", resetAll);
  els.addOther.addEventListener("click", () => addOtherRow(null).focus());
  if (els.debug) els.debug.addEventListener("toggle", () => { if (els.debug.open) loadPreview(); });

  ["dragenter", "dragover"].forEach((type) => els.drop.addEventListener(type, (event) => {
    event.preventDefault();
    if (!busy) els.drop.classList.add("is-over");
  }));
  ["dragleave", "drop"].forEach((type) => els.drop.addEventListener(type, (event) => {
    event.preventDefault();
    els.drop.classList.remove("is-over");
  }));
  els.drop.addEventListener("drop", (event) => {
    const file = event.dataTransfer && event.dataTransfer.files[0];
    if (file && !busy) chooseFile(file);
  });
  // A file dropped beside the drop zone shouldn't make the browser navigate away from the form.
  ["dragover", "drop"].forEach((type) => window.addEventListener(type, (event) => {
    if (event.dataTransfer && Array.from(event.dataTransfer.types || []).includes("Files")) event.preventDefault();
  }));

  // After an edit, the evidence tooltip also says what the AI originally read.
  els.form.addEventListener("change", (event) => {
    const el = event.target;
    if (!el.classList || !el.classList.contains("le-input") || el.dataset.aiValue === undefined) return;
    const changed = el.value !== el.dataset.aiValue;
    const original = el.dataset.aiValue === "" ? "(blank)" : el.dataset.aiValue;
    setTip(el, [el.dataset.tip, changed ? `You changed this from ${original}.` : ""].filter(Boolean).join("\n"));
  });

  // HR edits clear the highlight; totals re-check live.
  els.form.addEventListener("input", (event) => {
    const el = event.target;
    if (!el.classList || !el.classList.contains("le-input")) return;
    el.classList.remove("le-low", "le-missing", "le-swipe");
    el.classList.add("le-edited");
    const hintId = el.getAttribute("aria-describedby");
    const hint = hintId && $(hintId);
    if (hint) {
      hint.textContent = "Edited";
      hint.classList.remove("is-review");
    }
    if (TOTAL_FIELDS.includes(el.dataset.field)) updateTotals();
  });

  updateTotals();
})();
