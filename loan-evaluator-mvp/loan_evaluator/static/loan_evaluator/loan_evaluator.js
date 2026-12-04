/* Salary card reader: pick a file -> POST /loan-evaluator/extract -> fill the form. No build step.
   Everything the server sends is written with textContent, never innerHTML: payslip text is untrusted.

   Each field, loan row, contribution and other deduction is tracked with the AI's confidence and HR's
   actions (read clearly, unsure, not found, checked by HR, edited by HR, added by HR). Unsure values get
   the yellow highlight; the confidence levels themselves show in one bar graph under the form
   (assessment.js), which reads the form through window.LoanEvaluator.collectPayslip(), marks a whole
   group as checked with markGroup(), and listens for le:extracted, le:cleared and le:form-edited on #le-app.

   Pay frequency and the basic-salary basis are read from the salary card into hidden fields (the server needs
   them to work out monthly amounts). Withholding tax and contributions the card doesn't show are filled in
   from the government tables the server sends (state "computed"); HR can still type over them. The job level
   follows the position on the card and sets the loan maximums. */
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
    "employee_number", "employee_name", "position", "department",
    "basic_salary", "gross_pay", "total_deductions", "net_pay",
  ];
  const HIDDEN_FIELDS = ["pay_frequency", "basic_salary_basis"]; // read from the card, not shown
  const HIDDEN_GROUPS = { pay_frequency: "pay_base", basic_salary_basis: "basic_salary" };
  const BASIS_LABELS = { monthly: "Monthly rate", per_cutoff: "Per cutoff", daily_rate: "Daily rate" };
  const TOTAL_FIELDS = ["gross_pay", "total_deductions", "net_pay"];
  // Which bar under the form each value feeds (matches services/monthly_figures.py).
  const FIELD_GROUPS = {
    gross_pay: "pay_base", net_pay: "pay_base", total_deductions: "pay_base", pay_frequency: "pay_base",
    basic_salary: "basic_salary", basic_salary_basis: "basic_salary",
  };
  const KNOWN_LOAN_CATEGORIES = ["SSS_SALARY_LOAN", "SSS_CALAMITY_LOAN", "PAGIBIG_MPL", "PAGIBIG_CALAMITY_LOAN",
    "PAGIBIG_HOUSING_LOAN", "COMPANY_LOAN", "CASH_ADVANCE", "COOP_LOAN"];
  const STATUTORY_CATEGORIES = ["WITHHOLDING_TAX", "SSS_CONTRIBUTION", "PHILHEALTH_CONTRIBUTION", "PAGIBIG_CONTRIBUTION"];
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
    countMissing: $("le-count-missing"), meta: $("le-meta"), jump: $("le-jump-assess"),
    alerts: $("le-alerts"), form: $("le-form"), totals: $("le-totals"),
    otherBody: $("le-other-body"), addOther: $("le-add-other"),
    debug: $("le-debug"), previewText: $("le-preview-text"),
    jobLevel: $("f-job_level"), jobLevelHint: $("h-job_level"),
  };
  const defaultJobLevel = els.jobLevel ? els.jobLevel.value : null;

  let currentFile = null;
  let busy = false;
  let ticker = null;
  let previewFor = null;
  let lastData = null;
  let otherSeq = 0;
  let hadReview = false;
  /** Everything HR can check: id -> item (see makeItem). */
  const items = new Map();
  /** Hidden fields: name -> { confidence, confirmed } (the AI's reading; HR confirms it with the bar's Check). */
  const hidden = {};
  let government = {}; // key -> the government-table amount per pay period, from the server

  // ------------------------------------------------------------------ helpers

  const pct = (c) => `${Math.round(c * 100)}%`;
  const pesos = (n) =>
    "₱" + Number(n).toLocaleString("en-PH", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const sizeLabel = (bytes) =>
    bytes < 1048576 ? `${Math.max(1, Math.round(bytes / 1024))} KB` : `${(bytes / 1048576).toFixed(1)} MB`;
  const fieldInput = (name) => els.form.querySelector(`[data-field="${name}"]`);
  const emit = (type, detail) => app.dispatchEvent(new CustomEvent(type, { detail }));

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

  // ------------------------------------------------------------------ what HR has checked

  /**
   * One thing HR can check: a field, a loan row, a contribution or an other-deduction row.
   * state: "ok" | "low" | "missing" | "checked" | "edited" | "added" | "computed" (from the government tables)
   * inputs: the inputs whose values belong to it. No per-field confidence is shown; unsure values are
   * highlighted, and the bar graph under the form shows the confidence of each figure.
   */
  function makeItem(id, { inputs, found, confidence, low, tip, label, hint, added, computed }) {
    const item = {
      id, inputs, label, hint: hint || null,
      aiValues: inputs.map((el) => el.value),
      found: Boolean(found),
      confidence: found && confidence != null ? Number(confidence) : null,
      low: Boolean(found && low),
      tip: tip || "",
      computed: Boolean(computed),
      note: "",
      state: added ? "added" : computed ? "computed" : !found ? "missing" : low ? "low" : "ok",
      byGroup: false,
    };
    items.set(id, item);
    inputs.forEach((el) => { el.dataset.item = id; });
    renderItem(item);
    return item;
  }

  function changedText(item) {
    const before = item.aiValues.filter((v) => v !== "").join(" / ");
    return before ? `You changed this. The salary card showed: ${before}` : "You typed this in.";
  }

  function renderItem(item) {
    for (const el of item.inputs) {
      el.classList.toggle("le-low", item.state === "low");
      el.classList.toggle("le-missing", item.state === "missing");
      el.classList.toggle("le-edited", item.state === "edited" || item.state === "added");
      el.classList.toggle("le-computed", item.state === "computed");
      if (item.state !== "low") el.classList.remove("le-swipe");
    }
    let tip = item.tip;
    if (item.state === "edited") {
      tip = item.computed ? [item.tip, "You changed the government-table amount."].filter(Boolean).join("\n")
        : [item.tip, changedText(item)].filter(Boolean).join("\n");
    }
    if (item.state === "checked") tip = [item.tip, "Checked by HR."].filter(Boolean).join("\n");
    item.inputs.forEach((el) => setTip(el, item.state === "missing" || item.state === "added" ? null : tip));
    if (item.hint) {
      item.hint.textContent = item.state === "low" ? "Check this value" : item.state === "checked" ? "Checked by HR"
        : item.state === "computed" ? "From the government table" : item.note || "";
      item.hint.classList.toggle("is-review", item.state === "low");
      item.hint.classList.toggle("is-computed", item.state === "computed");
    }
  }

  function itemEdited(item) {
    if (item.state === "added") return;
    const same = item.inputs.every((el, i) => el.value === item.aiValues[i]);
    if (!same) item.state = "edited";
    else if (item.computed) item.state = "computed";
    else if (!item.found) item.state = "missing";
    else item.state = item.low ? "checked" : "ok";
    renderItem(item);
  }

  /** The bar each value feeds: pay_base, existing_deductions, other_deductions, basic_salary, or null. */
  function groupOf(item) {
    const [kind, key] = item.id.split(":");
    if (kind === "field") return FIELD_GROUPS[key] || null;
    if (kind === "contribution") return "pay_base";
    if (kind === "loan") return key === "other" ? "other_deductions" : "existing_deductions";
    if (kind === "other") {
      const category = item.inputs[1].value;
      if (KNOWN_LOAN_CATEGORIES.includes(category)) return "existing_deductions";
      if (STATUTORY_CATEGORIES.includes(category)) return "pay_base";
      return "other_deductions";
    }
    return null;
  }

  /** HR pressed Check (or undid it) on a bar: mark that group's unsure values as checked, or unsure again. */
  function markGroup(group, checked) {
    let changed = 0;
    Object.entries(HIDDEN_GROUPS).forEach(([name, owner]) => {
      if (owner === group && hidden[name]) hidden[name].confirmed = checked;
    });
    items.forEach((item) => {
      if (groupOf(item) !== group) return;
      if (checked && item.state === "low") {
        item.state = "checked";
        item.byGroup = true;
      } else if (!checked && item.byGroup && item.state === "checked") {
        item.state = "low";
        item.byGroup = false;
      } else {
        return;
      }
      changed += 1;
      renderItem(item);
    });
    if (changed) updateCounts();
    return changed;
  }

  function dropItem(id) {
    const item = items.get(id);
    if (!item) return;
    item.inputs.forEach((el) => setTip(el, null));
    items.delete(id);
  }

  function clearItems() {
    Array.from(items.keys()).forEach(dropItem);
  }

  /** What /assess needs: each value with the AI's confidence, and whether HR checked or typed it. */
  function meta(item) {
    if (!item) return { confidence: null, confirmed: true }; // no AI reading: HR typed it
    const typed = item.state === "edited" || item.state === "added";
    return { confidence: typed ? null : item.confidence, confirmed: typed || item.state === "checked" };
  }

  function collectPayslip() {
    const text = (el) => (el && el.value.trim() !== "" ? el.value.trim() : null);
    const field = (name) => {
      const value = text(fieldInput(name));
      if (HIDDEN_FIELDS.includes(name)) {
        const read = hidden[name] || { confidence: null, confirmed: true };
        return { value, confidence: read.confidence, confirmed: read.confirmed };
      }
      return { value, ...meta(items.get(`field:${name}`)) };
    };
    const payslip = {
      pay_frequency: field("pay_frequency"),
      gross_pay: field("gross_pay"),
      net_pay: field("net_pay"),
      total_deductions: field("total_deductions"),
      basic_salary: field("basic_salary"),
      basic_salary_basis: field("basic_salary_basis"),
      loans: {},
      contributions: {},
      other_deductions: [],
    };
    els.form.querySelectorAll("[data-loan]").forEach((row) => {
      const has = row.querySelector('[data-role="has"]').value;
      const amount = text(row.querySelector('[data-role="amount"]'));
      const balance = text(row.querySelector('[data-role="balance"]'));
      if (has === "no" || (has === "" && amount === null && balance === null)) return;
      payslip.loans[row.dataset.loan] = { value: amount, balance, ...meta(items.get(`loan:${row.dataset.loan}`)) };
    });
    els.form.querySelectorAll("[data-contribution]").forEach((input) => {
      const value = text(input);
      const item = items.get(`contribution:${input.dataset.contribution}`);
      if (item && item.state === "computed") return; // the server works the government-table amount out itself
      if (value !== null) {
        payslip.contributions[input.dataset.contribution] = {
          value, ...meta(items.get(`contribution:${input.dataset.contribution}`)),
        };
      }
    });
    els.otherBody.querySelectorAll("tr[data-other]").forEach((tr) => {
      const [label, category, amount] = ["label", "category", "amount"].map(
        (role) => tr.querySelector(`[data-role="${role}"]`));
      if (text(amount) === null && text(label) === null) return;
      payslip.other_deductions.push({
        label: text(label), category: category.value, value: text(amount), ...meta(items.get(tr.dataset.other)),
      });
    });
    return payslip;
  }

  function updateCounts() {
    let filled = 0;
    let review = 0;
    let missing = 0;
    items.forEach((item, id) => {
      if (item.state === "missing") {
        if (id.startsWith("field:")) missing += 1; // a loan or contribution not on the payslip isn't missing
      } else {
        filled += 1;
      }
      if (item.state === "low") review += 1;
    });
    els.countFilled.textContent = filled;
    els.countReview.textContent = review;
    els.countMissing.textContent = missing;
    els.countReview.parentElement.classList.toggle("is-done", hadReview && review === 0);
    if (hadReview && review === 0 && lastData) els.status.textContent = "Everything highlighted has been checked.";
  }

  // ------------------------------------------------------------------ filling the form

  function labelFor(input, fallback) {
    const label = input && input.id ? els.form.querySelector(`label[for="${input.id}"]`) : null;
    return label ? label.textContent.trim() : fallback;
  }

  function fillHidden(name, item) {
    const input = fieldInput(name);
    if (!input) return;
    const found = Boolean(item && item.found);
    input.value = found ? item.value : "";
    hidden[name] = { confidence: found ? item.confidence : null, confirmed: !found };
    const basic = items.get("field:basic_salary");
    if (name === "basic_salary_basis" && basic && found) { // what the amount is, since the basis isn't shown
      basic.note = BASIS_LABELS[item.value] || "";
      renderItem(basic);
    }
  }

  function fillJobLevel(found) {
    if (!els.jobLevel) return;
    const key = found && found.key;
    els.jobLevel.value = key || defaultJobLevel;
    els.jobLevel.classList.toggle("le-low", !key);
    els.jobLevelHint.classList.toggle("is-review", !key);
    els.jobLevelHint.textContent = key
      ? `From the ${found.source === "position" ? "position" : "salary card"} (“${found.matched}”)`
      : "Not on the salary card: the lowest maximums apply until you choose";
  }

  /** The job level for /assess: null while it is neither on the salary card nor chosen by HR (the server then
      uses the policy's lowest maximums and says so). */
  function jobLevel() {
    if (!els.jobLevel || els.jobLevel.classList.contains("le-low")) return null;
    return els.jobLevel.value || null;
  }

  function fillField(name, item) {
    const input = fieldInput(name);
    if (!input) return;
    const found = Boolean(item && item.found);
    input.value = found ? item.value : "";
    if (found && input.tagName === "SELECT" && input.value !== String(item.value)) input.value = "";
    if (input.tagName === "INPUT") input.placeholder = "";
    makeItem(`field:${name}`, {
      inputs: [input], hint: $(`h-${name}`), label: labelFor(input, name),
      found, confidence: found ? item.confidence : null, low: found && item.low_confidence,
      tip: found ? evidenceText(item) : "",
    });
  }

  function fillLoans(loans) {
    for (const loan of loans) {
      const row = els.form.querySelector(`[data-loan="${loan.key}"]`);
      if (!row) continue;
      const has = row.querySelector('[data-role="has"]');
      const amount = row.querySelector('[data-role="amount"]');
      const balance = row.querySelector('[data-role="balance"]');
      const src = row.querySelector('[data-role="source"]');
      let tip = "";
      if (loan.has_loan) {
        has.value = "yes";
        amount.value = loan.amount != null ? loan.amount : "";
        balance.value = loan.balance != null ? loan.balance : "";
        balance.placeholder = loan.balance == null ? "Not shown" : "";
        tip = [sourceLines(loan.sources), loan.review_reason,
          loan.balance_partial ? "Only some of these lines show a balance." : null].filter(Boolean).join("\n");
        const labels = loan.sources.map((s) => `“${s.raw_label}”`).join(", ");
        src.textContent = loan.review_reason ? `On the payslip as ${labels}. Confirm the lender.`
          : `On the payslip as ${labels}`;
        src.classList.toggle("is-review", loan.low_confidence);
      } else {
        [has, amount, balance].forEach((el) => { el.value = ""; el.placeholder = ""; });
        src.textContent = "Not found on this payslip";
        src.classList.remove("is-review");
      }
      makeItem(`loan:${loan.key}`, {
        inputs: [has, amount, balance], label: row.dataset.label,
        found: loan.has_loan, confidence: loan.confidence, low: loan.low_confidence, tip,
      });
    }
  }

  function governmentTip(entry) {
    return `From the government table: ${entry.basis}.\nSource: ${entry.source}`;
  }

  function fillContributions(rows) {
    for (const row of rows) {
      const input = els.form.querySelector(`[data-contribution="${row.key}"]`);
      if (!input) continue;
      const found = row.amount != null;
      const table = government[row.key];
      const computed = !found && Boolean(table);
      input.value = found ? row.amount : computed ? table.amount : "";
      const item = makeItem(`contribution:${row.key}`, {
        inputs: [input], hint: $(`hc-${row.key}`), computed,
        label: labelFor(input, row.label), found, confidence: row.confidence, low: row.low_confidence,
        tip: found ? sourceLines(row.sources) : computed ? governmentTip(table) : "",
      });
      noteTable(item, row.key);
    }
  }

  /** A value the card shows that differs from the government table gets a quiet note (no flag). */
  function noteTable(item, key) {
    const table = government[key];
    const value = item.inputs[0].value;
    item.note = table && !item.computed && value !== "" && Math.abs(Number(value) - Number(table.amount)) > 1
      ? `Government table: ${pesos(table.amount)}` : "";
    renderItem(item);
  }

  /** New government-table amounts after HR changed the salary: refresh what the tool filled in. */
  function updateGovernment(data) {
    government = (data && data.items) || {};
    els.form.querySelectorAll("[data-contribution]").forEach((input) => {
      const key = input.dataset.contribution;
      const item = items.get(`contribution:${key}`);
      if (!item) return;
      const table = government[key];
      if (item.state === "computed" || (item.state === "missing" && table)) {
        input.value = table ? table.amount : "";
        item.aiValues = [input.value];
        item.computed = Boolean(table);
        item.tip = table ? governmentTip(table) : "";
        item.state = table ? "computed" : "missing";
      }
      noteTable(item, key);
    });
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
    const id = `other:${++otherSeq}`;
    const tr = document.createElement("tr");
    tr.dataset.other = id;

    const label = document.createElement("input");
    label.type = "text";
    label.className = "form-control form-control-sm le-input";
    label.dataset.role = "label";
    label.value = line ? line.raw_label : "";
    label.setAttribute("aria-label", "Deduction label");
    const tdLabel = document.createElement("td");
    tdLabel.dataset.label = "Label on the payslip";
    tdLabel.append(label);
    if (line && line.note) {
      const note = document.createElement("div");
      note.className = "le-hint";
      note.textContent = line.note;
      tdLabel.append(note);
    }

    const select = document.createElement("select");
    select.className = "form-select form-select-sm le-input";
    select.dataset.role = "category";
    select.setAttribute("aria-label", "Deduction category");
    for (const [value, text] of CATEGORIES) {
      const option = document.createElement("option");
      option.value = value;
      option.textContent = text;
      select.append(option);
    }
    select.value = line ? line.category : "OTHER_DEDUCTION";
    const tdCategory = document.createElement("td");
    tdCategory.dataset.label = "Category";
    tdCategory.append(select);

    const amount = document.createElement("input");
    amount.type = "number";
    amount.step = "0.01";
    amount.inputMode = "decimal";
    amount.className = "form-control form-control-sm le-input le-num";
    amount.dataset.role = "amount";
    amount.value = line && line.amount != null ? line.amount : "";
    amount.setAttribute("aria-label", "Deduction amount");
    const tdAmount = document.createElement("td");
    tdAmount.dataset.label = "Amount";
    tdAmount.append(amount);

    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "btn btn-sm le-remove";
    remove.textContent = "Remove";
    remove.setAttribute("aria-label", `Remove ${line ? line.raw_label : "this deduction"}`);
    remove.addEventListener("click", () => {
      dropItem(id);
      tr.remove();
      if (!els.otherBody.children.length) showEmptyOther();
      updateCounts();
      emit("le:form-edited", { item: id, reason: "removed" });
    });
    const tdRemove = document.createElement("td");
    tdRemove.append(remove);

    tr.append(tdLabel, tdCategory, tdAmount, tdRemove);
    els.otherBody.append(tr);
    makeItem(id, {
      inputs: [label, select, amount], label: line ? `Deduction “${line.raw_label}”` : "New deduction",
      found: Boolean(line), confidence: line ? line.confidence : null, low: line ? line.low_confidence : false,
      tip: line ? sourceLines([line]) : "", added: !line,
    });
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
    const taxInput = els.form.querySelector('[data-contribution="withholding_tax"]');
    const taxItem = items.get("contribution:withholding_tax");
    const tax = taxInput && taxInput.value !== "" && !(taxItem && taxItem.state === "computed")
      ? Math.round(Number(taxInput.value) * 100) : 0;
    // CPFI's salary card prints the tax outside total deductions: the other lines add up to the total.
    const taxOutside = tax > 0 && Math.abs(linesWithoutTax() - deductions) <= 100;
    if (Math.abs(diff) > 100 && taxOutside && Math.abs(diff + tax) <= 100) {
      box.className = "le-totals is-ok";
      box.textContent = `Gross pay minus total deductions and the withholding tax (${pesos(tax / 100)}, shown ` +
        `separately on this salary card) matches net pay (${pesos(net / 100)}).`;
    } else if (Math.abs(diff) > 100 && taxOutside) {
      box.className = "le-totals is-bad";
      box.textContent = `Gross pay minus total deductions and the withholding tax shown separately is ` +
        `${pesos((expected - tax) / 100)}, but net pay is ${pesos(net / 100)} (off by ` +
        `${pesos(Math.abs(diff + tax) / 100)}). The payslip may leave a deduction out of its columns; the ` +
        "difference is counted under other deductions.";
    } else if (Math.abs(diff) > 100) { // more than ₱1.00
      box.className = "le-totals is-bad";
      box.textContent = `Gross pay minus total deductions is ${pesos(expected / 100)}, but net pay is ` +
        `${pesos(net / 100)} (off by ${pesos(Math.abs(diff) / 100)}). Check these amounts.`;
    } else {
      box.className = "le-totals is-ok";
      box.textContent = `Gross pay minus total deductions matches net pay (${pesos(net / 100)}).`;
    }
  }

  /** Centavos: every deduction on the form except the withholding tax (and amounts the tool filled in). */
  function linesWithoutTax() {
    let sum = 0;
    const add = (el) => {
      const n = el && el.value !== "" ? Number(el.value) : NaN;
      if (Number.isFinite(n)) sum += Math.round(n * 100);
    };
    els.form.querySelectorAll("[data-contribution]").forEach((input) => {
      const item = items.get(`contribution:${input.dataset.contribution}`);
      if (input.dataset.contribution !== "withholding_tax" && !(item && item.state === "computed")) add(input);
    });
    els.form.querySelectorAll("[data-loan]").forEach((row) => {
      if (row.querySelector('[data-role="has"]').value !== "no") add(row.querySelector('[data-role="amount"]'));
    });
    els.otherBody.querySelectorAll('tr[data-other] [data-role="amount"]').forEach(add);
    return sum;
  }

  function clearForm() {
    els.alerts.replaceChildren();
    clearItems();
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
      td.textContent = "";
      td.classList.remove("is-review");
    });
    els.otherBody.replaceChildren();
    showEmptyOther();
    HIDDEN_FIELDS.forEach((name) => {
      const input = fieldInput(name);
      if (input) input.value = "";
      delete hidden[name];
    });
    government = {};
    if (els.jobLevel) {
      els.jobLevel.value = defaultJobLevel;
      els.jobLevel.classList.remove("le-low");
      els.jobLevelHint.textContent = "";
      els.jobLevelHint.classList.remove("is-review");
    }
    updateTotals();
  }

  function showReview(meta) {
    const parts = [];
    if (meta) {
      parts.push(`Read from ${String(meta.source_format || "file").toUpperCase()} in ${(meta.elapsed_ms / 1000).toFixed(1)} s`);
      if (meta.evidence_checked) parts.push("cell references checked");
      if (meta.attempts > 1) parts.push("needed a second try");
      if (meta.note) parts.push(meta.note);
    }
    els.meta.textContent = parts.length ? `${parts.join(", ")}.` : "";
    els.review.hidden = false;
    updateCounts();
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
      lastData = null;
      els.review.hidden = true;
      els.status.textContent = "";
      showAlert("reject", data.message, data.detail);
      (data.notes || []).forEach((note) => showAlert("note", note));
      emit("le:cleared", { reason: data.status });
      return;
    }
    lastData = data;
    government = (data.government && data.government.items) || {};
    FIELDS.forEach((name) => fillField(name, data.fields[name]));
    HIDDEN_FIELDS.forEach((name) => fillHidden(name, data.fields[name]));
    fillJobLevel(data.job_level);
    fillLoans(data.loans || []);
    fillContributions(data.contributions || []);
    (data.other_deductions || []).forEach((line) => addOtherRow(line));
    updateTotals(); // the live check replaces the server's totals warning on screen
    const totalsMessage = data.totals && data.totals.message;
    (data.warnings || []).filter((w) => w !== totalsMessage).forEach((w) => showAlert("warning", w));
    (data.notes || []).forEach((note) => showAlert("note", note));
    const review = Array.from(items.values()).filter((item) => item.state === "low").length;
    hadReview = review > 0;
    showReview(data.meta);
    els.status.textContent = review
      ? "Done. Highlighted values need a second look; the confidence and the verdict are below the form."
      : "Done. The confidence and the verdict are below the form.";
    swipe();
    emit("le:extracted", data);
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
    lastData = null;
    hadReview = false;
    els.file.value = "";
    els.fileInfo.hidden = true;
    els.extract.disabled = true;
    els.status.textContent = "";
    els.review.hidden = true;
    if (els.previewText) els.previewText.textContent = "Choose a file to see its normalized text.";
    clearForm();
    emit("le:cleared", { reason: "reset" });
  }

  // ------------------------------------------------------------------ wiring

  els.file.addEventListener("change", () => chooseFile(els.file.files[0]));
  els.uploadForm.addEventListener("submit", extract);
  els.reset.addEventListener("click", resetAll);
  els.addOther.addEventListener("click", () => {
    addOtherRow(null).focus();
    updateCounts();
    emit("le:form-edited", { reason: "added" });
  });
  if (els.debug) els.debug.addEventListener("toggle", () => { if (els.debug.open) loadPreview(); });
  if (els.jump) {
    els.jump.addEventListener("click", () => {
      const target = $("le-assess");
      if (target) {
        target.scrollIntoView({ behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
        const focusable = target.querySelector("input, select, button");
        if (focusable) focusable.focus({ preventScroll: true });
      }
    });
  }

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

  // Any HR edit marks that value as edited by HR (and clears its highlight); totals re-check live.
  const onEdit = (event) => {
    const el = event.target;
    if (!el.classList || !el.classList.contains("le-input")) return;
    const item = el.dataset.item ? items.get(el.dataset.item) : null;
    if (item) {
      itemEdited(item);
      updateCounts();
    } else {
      el.classList.remove("le-low", "le-missing", "le-swipe");
      el.classList.add("le-edited");
    }
    updateTotals(); // every amount can matter: the tax may sit outside total deductions
    emit("le:form-edited", { item: el.dataset.item || null, reason: "edited" });
  };
  els.form.addEventListener("input", onEdit);
  if (els.jobLevel) {
    els.jobLevel.addEventListener("change", () => {
      els.jobLevel.classList.remove("le-low");
      els.jobLevelHint.classList.remove("is-review");
      els.jobLevelHint.textContent = "Chosen by HR";
      emit("le:form-edited", { item: "job_level", reason: "edited" });
    });
  }

  updateTotals();

  window.LoanEvaluator = Object.assign(window.LoanEvaluator || {}, {
    collectPayslip,
    markGroup,
    jobLevel,
    updateGovernment,
    getExtraction: () => lastData,
    hasExtraction: () => lastData !== null,
    pesos,
    setTip,
    root: app,
  });
})();
