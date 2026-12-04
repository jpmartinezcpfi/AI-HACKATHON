/* Confidence bar graph and loan verdict, under the salary-card form.

   After a salary card is read, and again whenever HR changes something, the page asks the server for the
   verdict (POST /assess: the loan rules, no AI, instant): the bar graph shows how sure the AI is about net
   pay, existing deductions and other deductions, and the verdict says how much the employee can borrow
   and for how long. Then it asks for the AI's words (POST /assess/explanation), which the server checks
   against the numbers; the standard words stay if they fail. The server works out every number again;
   this file only shows them. Server text is written with textContent, never innerHTML.
   With loan types (CPFI 3.17), the verdict shows a card for each type: the largest Salary Loan and Emergency
   Loan that fit, or why one can't be offered, with what HR confirms before approving.
   Needs loan_evaluator.js (window.LoanEvaluator) loaded first. */
(() => {
  "use strict";

  const section = document.getElementById("le-assess");
  const LE = window.LoanEvaluator;
  if (!section || !LE) return;

  const cfg = {
    assessUrl: section.dataset.assessUrl,
    explainUrl: section.dataset.explainUrl,
    questionUrl: section.dataset.questionUrl,
    limitPercent: section.dataset.limitPercent || "40%",
    payLabel: section.dataset.payLabel || "net pay",
  };
  const KEYS = ["pay_base", "existing_deductions", "other_deductions", "basic_salary"];
  const BARS = ["pay_base", "existing_deductions", "other_deductions"];
  const STAMPS = {
    AFFORDABLE: ["Affordable", "is-ok"],
    DECLINED: ["Declined", "is-declined"],
    NEEDS_HR_CHECK: ["Needs HR check", "is-check"],
  };
  const AUTO_DELAY = 700; // ms after the last change before the verdict is worked out again

  const $ = (id) => document.getElementById(id);
  const els = {
    empty: $("le-assess-empty"), conf: $("le-conf"), alerts: $("le-assess-alerts"), status: $("le-assess-status"),
    verdict: $("le-verdict"), stamp: $("le-stamp"), provisional: $("le-provisional"), title: $("le-verdict-title"),
    levelLine: $("le-level-line"), products: $("le-products"), jobLevel: $("f-job_level"),
    barBlock: $("le-bar-block"), bar: $("le-bar"), barLimit: $("le-bar-limit"), barLegend: $("le-bar-legend"),
    numbers: $("le-numbers"),
    gauge: $("le-gauge"), gaugeLimit: $("le-gauge-limit"), gaugePct: $("le-gauge-pct"),
    terms: $("le-terms"), termPills: $("le-term-pills"), termPick: $("le-term-pick"),
    explainTag: $("le-explain-tag"), explainText: $("le-explain-text"), explainOffer: $("le-explain-offer"),
    explainSource: $("le-explain-source"), explainNote: $("le-explain-note"),
    checks: $("le-checks"), checksTitle: $("le-checks-title"), checkList: $("le-check-list"),
    largest: $("le-largest"), largestBody: $("le-largest-body"),
    recon: $("le-recon"), reconBody: $("le-recon-body"), reconNote: $("le-recon-note"), reconPrinted: $("le-recon-printed"),
    askForm: $("le-ask-form"), question: $("le-question"), askButton: $("le-ask-btn"),
    answer: $("le-answer"), answerText: $("le-answer-text"), answerSource: $("le-answer-source"),
    answerNote: $("le-answer-note"),
  };
  // key -> { figure, computed, override, confirmedValue }: what HR typed or checked for each monthly figure
  const monthly = {};
  KEYS.forEach((key) => {
    monthly[key] = { figure: null, computed: null, override: null, confirmedValue: null };
  });

  let assessSeq = 0;
  let autoTimer = null;
  const explanations = new Map(); // assessment facts -> Promise of the explanation response (one AI call each)

  // ------------------------------------------------------------------ helpers

  const money = (value) => (value == null || value === "" ? "—" : LE.pesos(Number(value)));
  const percent = (value) => `${value}%`;
  const input = (key) => section.querySelector(`[data-month-input="${key}"]`);
  const row = (key) => section.querySelector(`[data-conf-row="${key}"]`);
  const reduceMotion = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  function csrfHeaders() {
    const meta = document.querySelector('meta[name="csrf-token"]');
    return meta && meta.content ? { "X-CSRFToken": meta.content } : {};
  }

  async function postJson(url, body) {
    let response;
    try {
      response = await fetch(url, {
        method: "POST", credentials: "same-origin", body: JSON.stringify(body),
        headers: { "Content-Type": "application/json", Accept: "application/json", ...csrfHeaders() },
      });
    } catch (err) {
      return { ok: false, data: { error: "Couldn't reach the server. Check that the app is still running." } };
    }
    const data = await response.json().catch(() => null);
    if (!response.ok || !data || data.ok === false) {
      return { ok: false, data: data || { error: `The server answered with an error (${response.status}).` } };
    }
    return { ok: true, data };
  }

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text != null) node.textContent = text;
    return node;
  }

  function showAlert(kind, text) {
    els.alerts.replaceChildren(el("div", `le-alert is-${kind}`, text));
  }

  // ------------------------------------------------------------------ the confidence bar graph

  function isConfirmed(state) {
    return state.confirmedValue !== null && state.confirmedValue === state.computed;
  }

  function flagged(key) {
    const state = monthly[key];
    return Boolean(state.figure && state.figure.needs_check && state.override === null && !isConfirmed(state));
  }

  function renderBar(key, shownAbove = new Set()) {
    const box = row(key);
    if (!box) return;
    const state = monthly[key];
    const figure = state.figure;
    const value = state.override !== null ? state.override : figure ? figure.value : null;
    const isFlagged = flagged(key);
    const confidence = figure && figure.confidence != null ? Math.round(figure.confidence * 100) : null;

    const amount = box.querySelector("[data-conf-amount]");
    amount.textContent = value == null ? "Missing" : money(value);
    if (key === "other_deductions" && isFlagged) amount.append(el("span", "le-conf-unclear", "unclear"));

    const sub = box.querySelector("[data-conf-sub]");
    const lines = figure && state.override === null ? figure.breakdown || [] : [];
    if (state.override !== null) sub.textContent = "typed in by HR";
    else if (lines.length) sub.textContent = lines.map((line) => line.label).join(", ");
    else if (key !== "pay_base" && value != null && Number(value) === 0) sub.textContent = "none on this payslip";
    else sub.textContent = box.dataset.hint || "";

    let kind = "ok";
    let width = confidence;
    let status;
    if (state.override !== null) {
      kind = "entered";
      width = 100;
      status = el("span", "le-conf-tag is-entered", "Entered by HR");
    } else if (value == null) {
      kind = "missing";
      width = 0;
      status = el("span", "le-conf-tag is-missing", "Missing");
    } else if (isConfirmed(state)) {
      kind = "checked";
      width = confidence == null ? 100 : confidence;
      status = el("button", "le-conf-tag is-checked", "✓ Checked by HR");
      status.setAttribute("aria-label", `${box.querySelector(".le-conf-label").textContent}: checked by HR. Press to undo.`);
      status.addEventListener("click", () => setChecked(key, false));
    } else if (isFlagged) {
      kind = "low";
      width = confidence == null ? 100 : confidence;
      status = el("button", "le-conf-tag is-low", confidence == null ? "Check" : `${confidence}% · Check`);
      status.setAttribute("aria-label",
        `${box.querySelector(".le-conf-label").textContent}: ${confidence == null ? "" : `${confidence}% confidence, `}needs checking. Press after checking it against the payslip.`);
      status.addEventListener("click", () => setChecked(key, true));
    } else if (confidence == null) {
      kind = Number(value) === 0 ? "none" : "entered";
      width = Number(value) === 0 ? 0 : 100;
      status = el("span", "le-conf-tag is-none", Number(value) === 0 ? "—" : "From HR's values");
    } else {
      status = el("span", "le-conf-tag is-ok", `${confidence}%`);
    }
    if (status.tagName === "BUTTON") status.type = "button";
    box.dataset.kind = kind;
    box.querySelector("[data-conf-fill]").style.width = `${width || 0}%`;
    const slot = box.querySelector("[data-conf-status]");
    const hadFocus = slot.contains(document.activeElement);
    slot.replaceChildren(status);
    if (hadFocus && status.tagName === "BUTTON") status.focus();

    // Pay-frequency notes apply to every bar; list them once, on the first bar that has them.
    const reasons = box.querySelector("[data-conf-reasons]");
    reasons.replaceChildren();
    if (!isFlagged) return;
    let repeated = false;
    figure.check_reasons.forEach((text) => {
      if (shownAbove.has(text)) {
        repeated = true;
      } else {
        shownAbove.add(text);
        reasons.append(el("li", "is-check", text));
      }
    });
    if (repeated) reasons.append(el("li", "is-same", "Same pay frequency notes as above."));
  }

  function renderBars() {
    const shownAbove = new Set();
    BARS.forEach((key) => renderBar(key, shownAbove));
  }

  function renderMonthly(figures) {
    KEYS.forEach((key) => {
      const figure = figures && figures[key];
      const state = monthly[key];
      state.figure = figure || null;
      state.computed = figure && figure.overridden && figure.computed_value != null
        ? figure.computed_value // the server already applied HR's value
        : figure ? figure.value : null;
      if (state.override !== null && state.override === state.computed) state.override = null;
      const field = input(key);
      if (field && state.override === null && document.activeElement !== field) {
        field.value = state.computed != null ? state.computed : "";
      }
    });
    renderBars();
    els.conf.hidden = !figures;
  }

  function setChecked(key, on) {
    const state = monthly[key];
    state.confirmedValue = on ? state.computed : null;
    LE.markGroup(key, on); // the unsure values behind this bar lose (or get back) their highlight
    renderBars();
    scheduleAssess(150);
  }

  function collectMonthly() {
    const out = {};
    KEYS.forEach((key) => {
      const state = monthly[key];
      if (state.override !== null) out[key] = { value: state.override, confirmed: true };
      else if (isConfirmed(state)) out[key] = { confirmed: true };
    });
    return out;
  }

  // ------------------------------------------------------------------ what the server needs

  /** No amount or term: the verdict is always the most the employee can borrow, and for how long.
      The explanation language comes from the settings (EXPLANATION_LANGUAGE). */
  function payload() {
    return {
      payslip: LE.collectPayslip(),
      monthly: collectMonthly(),
      employee: { job_level: LE.jobLevel ? LE.jobLevel() : null },
      request: {},
    };
  }

  function hasSomethingToAssess() {
    if (LE.hasExtraction()) return true;
    const payslip = LE.collectPayslip();
    return payslip.gross_pay.value !== null || payslip.net_pay.value !== null;
  }

  function scheduleAssess(delay = AUTO_DELAY) {
    clearTimeout(autoTimer);
    autoTimer = setTimeout(runAssess, delay);
  }

  /** Runs after a salary card is read and after every change on the page. */
  async function runAssess() {
    clearTimeout(autoTimer);
    if (!hasSomethingToAssess()) return;
    els.alerts.replaceChildren();
    const seq = ++assessSeq;
    const body = payload();
    els.status.textContent = "Working out the verdict…";
    const result = await postJson(cfg.assessUrl, body);
    if (seq !== assessSeq) return; // a newer change is on its way
    if (!result.ok) {
      els.status.textContent = "";
      showAlert("error", result.data.error || "The verdict couldn't be worked out.");
      return;
    }
    const data = result.data;
    if (LE.updateGovernment) LE.updateGovernment(data.government);
    renderMonthly(data.monthly);
    renderReconciliation(data.reconciliation);
    renderVerdict(data);
    if (data.assessment.verdict === "NEEDS_HR_CHECK") {
      els.status.textContent = "";
      return;
    }
    await explain(seq, data, body);
  }

  async function explain(seq, data, body) {
    const key = JSON.stringify(data.assessment);
    if (!explanations.has(key)) {
      if (explanations.size > 30) explanations.clear();
      els.status.textContent = "Writing the AI explanation…";
      explanations.set(key, postJson(cfg.explainUrl, body));
    }
    const explained = await explanations.get(key);
    if (seq !== assessSeq) return; // something changed while the AI was writing
    els.status.textContent = "";
    if (!explained.ok) {
      explanations.delete(key); // try again on the next change
      renderExplanation({ ...data.explanation, note: explained.data.error || "AI explanation not available." });
      return;
    }
    if (explained.data.verdict !== data.assessment.verdict || explained.data.reason !== data.assessment.reason) return;
    renderExplanation(explained.data.explanation);
  }

  // ------------------------------------------------------------------ the verdict

  function renderVerdict(data) {
    const a = data.assessment;
    const firstTime = els.verdict.hidden;
    const [stampText, stampClass] = STAMPS[a.verdict] || [a.verdict, "is-check"];
    els.stamp.textContent = stampText;
    els.stamp.className = `le-stamp ${stampClass}`;
    const toCheck = (a.checks || []).length;
    els.provisional.hidden = !a.provisional;
    els.provisional.textContent = a.provisional ? `Provisional · check ${toCheck} figure${toCheck === 1 ? "" : "s"} first` : "";
    els.title.textContent = data.explanation.verdict_line || data.explanation.headline;
    els.verdict.hidden = false;
    els.empty.hidden = true;
    renderPayBar(a);
    renderNumbers(a, data.monthly);
    renderExplanation(data.explanation, a.verdict !== "NEEDS_HR_CHECK");
    renderLevelLine(a);
    renderProducts(a);
    renderChecks(a);
    renderLargest(a);
    if (firstTime) els.verdict.scrollIntoView({ block: "nearest", behavior: reduceMotion() ? "auto" : "smooth" });
  }

  function renderPayBar(a) {
    const base = Number(a.pay_base);
    if (a.verdict === "NEEDS_HR_CHECK" || !(base > 0)) {
      els.barBlock.hidden = true;
      return;
    }
    els.barBlock.hidden = false;
    const existing = Number(a.existing_deductions);
    // The new installment is drawn only when the limit decided the verdict; otherwise the room is shown.
    const capacity = !a.result || !["WITHIN_LIMIT", "OVER_LIMIT", "LOW_REMAINING_PAY"].includes(a.reason);
    const newAmount = capacity ? 0 : Number(a.result.installment);
    const roomAmount = capacity ? Number(a.max_installment) : 0;
    const share = (n) => Math.max(0, (n / base) * 100);
    const existingPct = Math.min(share(existing), 100);
    const newPct = Math.min(share(newAmount), 100 - existingPct);
    const roomPct = Math.min(share(roomAmount), 100 - existingPct - newPct);
    const seg = (name) => els.bar.querySelector(`[data-seg="${name}"]`);
    seg("existing").style.width = `${existingPct}%`;
    seg("new").style.width = `${newPct}%`;
    seg("new").classList.toggle("is-over", !capacity && !a.result.within_limit);
    seg("room").style.width = `${roomPct}%`;
    els.barLimit.style.left = `${Math.min(parseFloat(cfg.limitPercent), 100)}%`;
    renderGauge(existingPct, newPct, roomPct, !capacity && !a.result.within_limit);

    const over = !capacity && !a.result.within_limit;
    const left = base - existing - newAmount;
    const legend = [
      ["existing", `${money(a.existing_deductions)} existing and other deductions`],
      capacity ? ["room", `up to ${money(a.max_installment)} a month for a new loan`]
        : ["new", `${money(a.result.installment)} new installment${over ? " (over the limit)" : ""}`],
      ["rest", `${money(Math.max(left, 0))} left after loans`],
    ];
    els.barLegend.replaceChildren(...legend.map(([kind, text]) => {
      const item = el("li", `is-${kind}${kind === "new" && over ? " is-over" : ""}`);
      item.append(el("span", "le-swatch"), document.createTextNode(text));
      return item;
    }));
    els.bar.setAttribute("aria-label", capacity
      ? `Deductions take ${existingPct.toFixed(1)}% of monthly ${cfg.payLabel}; up to ${money(a.max_installment)} a month is left for a new loan under the ${cfg.limitPercent} limit.`
      : `Deductions take ${existingPct.toFixed(1)}% and the new installment ${share(newAmount).toFixed(1)}% of monthly ${cfg.payLabel}; the limit is ${cfg.limitPercent}.`);
  }

  /** The ring beside the pay bar: the same three parts, going round from the top, with a tick at the limit. */
  function renderGauge(existingPct, newPct, roomPct, over) {
    if (!els.gauge) return;
    const C = 2 * Math.PI * 54;
    const len = (pct) => (Math.max(pct, 0) / 100) * C;
    let start = 0;
    [["existing", existingPct], ["new", newPct], ["room", roomPct]].forEach(([name, pct]) => {
      const arc = els.gauge.querySelector(`[data-arc="${name}"]`);
      arc.setAttribute("stroke-dasharray", `${len(pct)} ${C}`);
      arc.setAttribute("stroke-dashoffset", `${-start}`);
      if (name === "new") arc.classList.toggle("is-over", over);
      start += len(pct);
    });
    const limit = Math.min(parseFloat(cfg.limitPercent) || 0, 100);
    els.gaugeLimit.setAttribute("stroke-dasharray", `1.5 ${C}`);
    els.gaugeLimit.setAttribute("stroke-dashoffset", `${-len(limit)}`);
    const used = existingPct + newPct;
    els.gaugePct.textContent = `${Math.round(used)}%`;
    els.gauge.setAttribute("aria-label",
      `${Math.round(used)}% of monthly ${cfg.payLabel} goes to deductions; the limit is ${cfg.limitPercent}.`);
  }

  function addNumber(label, value, sub) {
    const wrap = el("div", "le-number");
    wrap.append(el("dt", null, label));
    const dd = el("dd", null, value);
    if (sub) dd.append(el("span", "le-number-sub", sub));
    wrap.append(dd);
    els.numbers.append(wrap);
  }

  function renderNumbers(a, figures) {
    els.numbers.replaceChildren();
    if (a.verdict === "NEEDS_HR_CHECK") {
      els.numbers.hidden = true;
      return;
    }
    els.numbers.hidden = false;
    const other = figures && figures.other_deductions ? Number(figures.other_deductions.value) : 0;
    if ((a.products || []).length) { // loan types: the cards say what each can be; these are the month's figures
      addNumber(other > 0 ? "Existing and other deductions" : "Existing deductions", money(a.existing_deductions),
        a.existing_percent != null ? `${percent(a.existing_percent)} of ${cfg.payLabel}` : "");
      addNumber(`${cfg.limitPercent} limit`, money(a.limit_amount), `of ${money(a.pay_base)} ${cfg.payLabel}`);
      addNumber("Room for new loans", money(a.max_installment), "a month");
      if (a.job_level) addNumber("Job level", a.job_level.label, a.job_level.assumed ? "not set: lowest maximums" : "sets the maximums");
      return;
    }
    const best = a.best_offer;
    if (best) addNumber("Most the employee can borrow", money(best.amount), `pay over up to ${best.term_months} months`);
    const r = a.result;
    if (r && ["WITHIN_LIMIT", "OVER_LIMIT", "LOW_REMAINING_PAY"].includes(a.reason)) {
      addNumber("This loan, each month", money(r.installment),
        r.last_installment !== r.installment ? `last one ${money(r.last_installment)}` : `for ${r.term_months} months`);
      addNumber("All loan deductions", money(r.total_deductions), `${percent(r.deduction_percent)} of ${cfg.payLabel}`);
      if (Number(r.room_after) >= 0) addNumber(`Room left under the ${cfg.limitPercent} limit`, money(r.room_after), "a month");
      else if (a.binding_rule === "limit") addNumber(`Over the ${cfg.limitPercent} limit by`, money(Math.abs(Number(r.room_after))), "a month");
      else addNumber("Over what the policy allows by", money(Math.abs(Number(r.room_after))), "a month");
      addNumber("Pay left after loans", money(r.remaining_pay), "a month");
      if (Number(r.total_interest) > 0) addNumber("Total repayment", money(r.total_repayment), `interest ${money(r.total_interest)}`);
      return;
    }
    if (best) addNumber("Monthly installment", money(best.installment), `over ${best.term_months} months`);
    addNumber(other > 0 ? "Existing and other deductions" : "Existing deductions", money(a.existing_deductions),
      a.existing_percent != null ? `${percent(a.existing_percent)} of ${cfg.payLabel}` : "");
    addNumber(`${cfg.limitPercent} limit`, money(a.limit_amount), "a month");
    (a.rules || []).forEach((rule) => addNumber(rule.label, rule.passed === false ? "Not met" : "Met", rule.detail));
    if (a.cap_amount != null) addNumber("Loan cap (basic salary)", money(a.cap_amount));
  }

  function renderExplanation(expl, pending) {
    if (!expl) return;
    const ai = expl.source === "ai";
    els.explainTag.textContent = ai ? "AI explanation · numbers checked against the rules"
      : pending ? "Standard explanation · the AI's version is on its way" : "Standard explanation";
    els.explainTag.classList.toggle("is-ai", ai);
    els.explainText.textContent = expl.explanation || "";
    els.explainOffer.textContent = expl.counter_offer_sentence || "";
    els.explainOffer.hidden = !expl.counter_offer_sentence;
    const sample = expl.policy_is_sample ? " (sample)" : "";
    els.explainSource.textContent = expl.policy_reference
      ? `Policy: ${expl.policy_reference} · ${expl.policy_name || "Loan policy"}${sample}` : "";
    els.explainNote.textContent = expl.note || "";
    els.explainNote.hidden = !expl.note;
  }

  function renderChecks(a) {
    els.checkList.replaceChildren();
    const checks = a.checks || [];
    els.checks.hidden = checks.length === 0;
    els.checksTitle.textContent = a.verdict === "NEEDS_HR_CHECK" ? "Fill these in first" : "Check before deciding";
    if (a.provisional) { // the reasons are already listed beside each orange bar
      const names = checks.map((check) => (BARS.includes(check.key)
        ? row(check.key).querySelector(".le-conf-label").textContent : check.label));
      const item = el("li", null, `Check ${names.join(", ")} against the payslip, then press Check on `
        + `${names.length === 1 ? "its bar" : "their bars"} in the graph above.`);
      const go = el("button", "btn btn-link btn-sm le-go", "Go there");
      go.type = "button";
      go.addEventListener("click", () => {
        els.conf.scrollIntoView({ block: "start", behavior: reduceMotion() ? "auto" : "smooth" });
        const first = els.conf.querySelector("button.le-conf-tag");
        if (first) first.focus({ preventScroll: true });
      });
      item.append(go);
      els.checkList.append(item);
      return;
    }
    checks.forEach((check) => {
      const item = el("li");
      item.append(el("strong", null, check.label));
      item.append(document.createTextNode(`: ${check.reasons.join("; ")}`));
      const target = BARS.includes(check.key) ? row(check.key) : input(check.key);
      if (target) {
        const go = el("button", "btn btn-link btn-sm le-go", "Go there");
        go.type = "button";
        go.addEventListener("click", () => {
          target.scrollIntoView({ block: "center", behavior: reduceMotion() ? "auto" : "smooth" });
          const focusable = target.matches("input, select, button") ? target : target.querySelector("button, input");
          if (focusable) focusable.focus({ preventScroll: true });
        });
        item.append(go);
      }
      els.checkList.append(item);
    });
  }

  let pickedTerm = null; // the term HR last picked in the pills; kept while the verdict updates

  /** One pill per term; the picked one shows its largest loan, installment and pay left. */
  function renderTermPills(rows, best) {
    if (!els.terms) return;
    els.termPills.replaceChildren();
    els.terms.hidden = rows.length === 0;
    if (!rows.length) return;
    const terms = rows.map((option) => option.term_months);
    if (!terms.includes(pickedTerm)) pickedTerm = best ? best.term_months : terms[terms.length - 1];
    const show = () => {
      const option = rows.find((o) => o.term_months === pickedTerm);
      els.termPills.querySelectorAll("button").forEach((b) => {
        b.setAttribute("aria-pressed", String(Number(b.dataset.term) === pickedTerm));
      });
      els.termPick.replaceChildren(
        el("span", "le-term-amount", money(option.amount)),
        el("span", "le-term-detail", `${money(option.installment)} a month for ${option.term_months} months · `
          + `${percent(option.deduction_percent)} of ${cfg.payLabel} in loans · ${money(option.remaining_pay)} left`));
    };
    rows.forEach((option) => {
      const pill = el("button", "le-term-pill", `${option.term_months} months`);
      pill.type = "button";
      pill.dataset.term = option.term_months;
      pill.addEventListener("click", () => { pickedTerm = option.term_months; show(); });
      els.termPills.append(pill);
    });
    show();
  }

  function renderLargest(a) {
    els.largestBody.replaceChildren();
    const rows = a.largest_loans || [];
    els.largest.hidden = rows.length === 0;
    renderTermPills(rows, a.best_offer);
    rows.forEach((option) => {
      const tr = el("tr");
      const th = el("th", null, `${option.term_months} months`);
      th.scope = "row";
      tr.append(th, el("td", "le-num", money(option.amount)), el("td", "le-num", money(option.installment)),
        el("td", "le-num", percent(option.deduction_percent)), el("td", "le-num", money(option.remaining_pay)));
      els.largestBody.append(tr);
    });
  }

  // ------------------------------------------------------------------ loan types (CPFI 3.17)

  const PRODUCT_STATUS = {
    available: "Can be offered", existing_loan: "Not available", max_used: "Not available",
    no_room: "Not available", not_eligible: "Not available",
  };

  function productReason(p, a) {
    if (p.status === "existing_loan") return `The current ${p.name} must be fully paid first.`;
    if (p.status === "max_used") return `The ${money(p.existing_balance)} still owed uses up the ${money(p.max_amount)} maximum.`;
    if (p.status === "not_eligible") return `Needs at least ${p.min_service_months} months of service.`;
    return `Nothing fits under the ${cfg.limitPercent} limit: up to ${money(a.max_installment)} a month is left.`;
  }

  function limitedText(p, a) {
    if (p.limited_by === "policy_max") return `The ${a.job_level ? a.job_level.label : ""} maximum`;
    if (p.limited_by === "existing_balance") {
      return `What's left of the ${money(p.max_amount)} maximum after ${money(p.existing_balance)} still owed`
        + (p.balance_assumed ? " (balance not shown: the most it could be)" : "");
    }
    return `The most the ${cfg.limitPercent} limit allows (maximum ${money(p.max_amount)})`;
  }

  function renderProducts(a) {
    const products = a.products || [];
    els.products.replaceChildren();
    els.products.hidden = products.length === 0 || a.verdict === "NEEDS_HR_CHECK";
    if (els.products.hidden) return;
    products.forEach((p) => {
      const ok = p.status === "available";
      const card = el("section", `le-product ${ok ? "is-available" : "is-unavailable"}`);
      card.setAttribute("aria-label", p.name);
      const head = el("div", "le-product-head");
      head.append(el("h4", "le-product-name", p.name), el("span", "le-product-tag", PRODUCT_STATUS[p.status] || p.status));
      card.append(head);
      if (ok) {
        const o = p.option;
        card.append(el("p", "le-product-amount", `Up to ${money(o.amount)}`));
        const each = o.installments_per_month === 2 ? "every payday" : "a month";
        card.append(el("p", "le-product-sub", `${money(o.installment)} ${each} · ${o.installments} installments over ${o.term_months} months`));
        card.append(el("p", "le-product-sub", Number(o.total_interest) > 0
          ? `${p.interest} · ${money(o.total_repayment)} in all` : "No interest"));
        card.append(el("p", "le-product-sub", `Loan deductions with it: ${money(o.total_deductions)} a month (${percent(o.deduction_percent)} of ${cfg.payLabel})`));
        card.append(el("p", "le-product-limit", limitedText(p, a)));
      } else {
        card.append(el("p", "le-product-amount is-none", "No new loan"));
        card.append(el("p", "le-product-sub", productReason(p, a)));
        card.append(el("p", "le-product-limit", `Maximum for the job level: ${money(p.max_amount)}`));
      }
      if ((p.conditions || []).length) {
        const details = el("details", "le-product-conditions");
        details.append(el("summary", null, "What HR confirms before approving"));
        const list = el("ul");
        p.conditions.forEach((text) => list.append(el("li", null, text)));
        details.append(list);
        card.append(details);
      }
      card.append(el("p", "le-explain-source", `Policy: ${p.section}`));
      els.products.append(card);
    });
    if (a.all_fit_together === false) {
      els.products.append(el("p", "le-products-note",
        `Both at once would go over the ${cfg.limitPercent} limit: the employee can take one of them at these amounts, or smaller amounts of both.`));
    }
  }

  function renderLevelLine(a) {
    const line = els.levelLine;
    line.replaceChildren();
    const show = Boolean(a.job_level && a.job_level.assumed && (a.products || []).length && a.verdict !== "NEEDS_HR_CHECK");
    line.hidden = !show;
    if (!show) return;
    line.append(document.createTextNode(`The job level isn't on the salary card, so the ${a.job_level.label} maximums are used.`));
    if (els.jobLevel) {
      const go = el("button", "btn btn-link btn-sm le-go", "Choose the job level");
      go.type = "button";
      go.addEventListener("click", () => {
        els.jobLevel.scrollIntoView({ block: "center", behavior: reduceMotion() ? "auto" : "smooth" });
        els.jobLevel.focus({ preventScroll: true });
      });
      line.append(go);
    }
  }

  // ------------------------------------------------------------------ how the figures match the payslip

  const signed = (value) => (Number(value) < 0 ? `− ${money(Math.abs(Number(value)))}` : money(value));

  /** From gross pay to the net pay before loans (the limit's base), then to the payslip's own net pay. */
  function renderReconciliation(rec) {
    if (!els.recon) return;
    els.recon.hidden = !rec;
    if (!rec) return;
    els.reconBody.replaceChildren();
    rec.rows.forEach((item) => {
      const tr = el("tr", item.total ? "is-total" : null);
      const th = el("th", null, item.label);
      th.scope = "row";
      if (item.note) th.append(el("span", "le-recon-sub", ` · ${item.note}`));
      tr.append(th, el("td", null, signed(item.amount)));
      els.reconBody.append(tr);
    });
    els.reconNote.hidden = !rec.per_month_note;
    els.reconNote.textContent = rec.per_month_note
      ? `${rec.per_month_note.charAt(0).toUpperCase()}${rec.per_month_note.slice(1)}.` : "";
    const parts = [];
    if (rec.printed_net != null) {
      const after = Number(rec.rows[rec.rows.length - 1].amount);
      const off = after - Number(rec.printed_net);
      parts.push(`The payslip's net pay is ${money(rec.printed_net)}${Math.abs(off) <= 1 ? ", the same"
        : `, ${money(Math.abs(off))} ${off > 0 ? "less" : "more"} than this`}`);
    }
    if (rec.printed_total_deductions != null) parts.push(`its total deductions are ${money(rec.printed_total_deductions)}`);
    let text = parts.length ? `${parts.join("; ")}.` : "";
    if (rec.unlisted) {
      text += ` ${money(rec.unlisted)} of what comes off the pay has no column or line on the payslip, so it's counted under other deductions.`;
    }
    els.reconPrinted.textContent = text.trim();
  }

  function resetVerdict() {
    assessSeq += 1;
    clearTimeout(autoTimer);
    els.verdict.hidden = true;
    els.alerts.replaceChildren();
    els.status.textContent = "";
  }

  // ------------------------------------------------------------------ policy questions

  async function ask(event) {
    event.preventDefault();
    const question = els.question.value.trim();
    if (question.length < 3) {
      els.question.focus();
      return;
    }
    els.askButton.disabled = true;
    els.askButton.textContent = "Asking…";
    const result = await postJson(cfg.questionUrl, { question });
    els.askButton.disabled = false;
    els.askButton.textContent = "Ask";
    els.answer.hidden = false;
    if (!result.ok) {
      els.answerText.textContent = result.data.error || "The question couldn't be answered.";
      els.answerSource.textContent = "";
      els.answerNote.hidden = true;
      return;
    }
    const data = result.data;
    els.answerText.textContent = data.answer;
    const origin = data.source === "ai" ? "AI answer from the policy text" : "Policy text";
    const sample = data.policy_is_sample ? " (sample)" : "";
    els.answerSource.textContent = data.section ? `${origin} · ${data.section} · ${data.policy_name}${sample}` : "";
    els.answerNote.textContent = data.note || "";
    els.answerNote.hidden = !data.note;
  }

  // ------------------------------------------------------------------ wiring

  KEYS.forEach((key) => {
    const field = input(key);
    if (!field) return;
    field.disabled = false;
    field.addEventListener("input", () => {
      const state = monthly[key];
      const value = field.value.trim();
      state.override = value === "" || value === state.computed ? null : value;
      renderBars();
      scheduleAssess();
    });
    field.addEventListener("blur", () => {
      if (field.value.trim() === "" && monthly[key].computed != null) field.value = monthly[key].computed;
    });
  });
  els.askForm.addEventListener("submit", ask);

  LE.root.addEventListener("le:extracted", (event) => {
    resetVerdict();
    KEYS.forEach((key) => Object.assign(monthly[key], { override: null, confirmedValue: null }));
    renderMonthly(event.detail.monthly_prefill || null);
    renderReconciliation(event.detail.reconciliation || null);
    runAssess(); // the verdict right away: the most the employee can borrow, and for how long
  });
  LE.root.addEventListener("le:cleared", () => {
    resetVerdict();
    KEYS.forEach((key) => {
      Object.assign(monthly[key], { figure: null, computed: null, override: null, confirmedValue: null });
      const field = input(key);
      if (field) field.value = "";
    });
    renderMonthly(null);
    renderReconciliation(null);
    els.empty.hidden = false;
  });
  LE.root.addEventListener("le:form-edited", (event) => {
    scheduleAssess(event.detail && event.detail.item === "job_level" ? 150 : AUTO_DELAY);
  });
})();
