/* Tuni chat widget. No dependencies. Model text is never inserted as HTML. */
(function () {
  "use strict";

  var CITE_OR_BOLD = /(\*\*[^*]+\*\*|\[3\.17(?:\.\d+)*\])/;
  var UNREACHABLE = "Tuni can't be reached right now. Try again in a moment.";
  var MAX_HISTORY = 10;

  /* Turn a reply into DOM nodes: **bold**, "- " lists and [3.17.x] clause tags. Everything else is text. */
  function renderInline(parent, line) {
    line.split(CITE_OR_BOLD).forEach(function (part) {
      if (!part) return;
      var node;
      if (/^\*\*[^*]+\*\*$/.test(part)) {
        node = document.createElement("strong");
        node.textContent = part.slice(2, -2);
      } else if (/^\[3\.17(?:\.\d+)*\]$/.test(part)) {
        node = document.createElement("span");
        node.className = "tuni-cite";
        node.textContent = part.slice(1, -1);
      } else {
        node = document.createTextNode(part);
      }
      parent.appendChild(node);
    });
  }

  function renderReply(text) {
    var fragment = document.createDocumentFragment();
    var list = null;
    String(text).split(/\r?\n/).forEach(function (raw) {
      var line = raw.trim();
      if (!line) { list = null; return; }
      if (/^[-*•]\s+/.test(line)) {
        if (!list) { list = document.createElement("ul"); fragment.appendChild(list); }
        var item = document.createElement("li");
        renderInline(item, line.replace(/^[-*•]\s+/, ""));
        list.appendChild(item);
        return;
      }
      list = null;
      var paragraph = document.createElement("p");
      renderInline(paragraph, line);
      fragment.appendChild(paragraph);
    });
    return fragment;
  }
  window.tuniRenderReply = renderReply;

  function csrfHeaders() {
    var meta = document.querySelector('meta[name="csrf-token"]');
    return meta && meta.content ? { "X-CSRFToken": meta.content } : {};
  }

  function init() {
    var panel = document.getElementById("tuni-panel");
    var launcher = document.getElementById("tuni-launcher");
    if (!panel) return;
    // "page": the chat is the whole page (Employee Portal). "floating": a corner button opens it.
    var pageMode = panel.getAttribute("data-mode") === "page";
    if (!pageMode && !launcher) return;
    var messages = document.getElementById("tuni-messages");
    var form = document.getElementById("tuni-form");
    var input = document.getElementById("tuni-input");
    var send = document.getElementById("tuni-send");
    var closeButton = panel.querySelector(".tuni-close");
    var chips = Array.prototype.slice.call(panel.querySelectorAll(".tuni-chip"));
    var askUrl = panel.getAttribute("data-ask-url");
    var avatarUrl = panel.getAttribute("data-avatar");
    var history = [];
    var busy = false;

    function scrollDown() { messages.scrollTop = messages.scrollHeight; }

    function open() {
      panel.hidden = false;
      launcher.setAttribute("aria-expanded", "true");
      input.focus();
      scrollDown();
    }

    function close() {
      panel.hidden = true;
      launcher.setAttribute("aria-expanded", "false");
      launcher.focus();
    }

    function addEmployeeBubble(text) {
      var bubble = document.createElement("div");
      bubble.className = "tuni-bubble tuni-bubble-me";
      bubble.textContent = text;
      messages.appendChild(bubble);
      scrollDown();
    }

    function addTuniBubble(content, extraClass) {
      var row = document.createElement("div");
      row.className = "tuni-row tuni-row-bot";
      var avatar = document.createElement("img");
      avatar.className = "tuni-row-avatar";
      avatar.src = avatarUrl;
      avatar.alt = "";
      var bubble = document.createElement("div");
      bubble.className = "tuni-bubble " + (extraClass || "tuni-bubble-bot");
      bubble.appendChild(content);
      row.appendChild(avatar);
      row.appendChild(bubble);
      messages.appendChild(row);
      scrollDown();
      return row;
    }

    function textNode(text) {
      var paragraph = document.createElement("p");
      paragraph.textContent = text;
      return paragraph;
    }

    function setBusy(value) {
      busy = value;
      send.disabled = value;
      chips.forEach(function (chip) { chip.disabled = value; });
    }

    async function ask(question) {
      var message = (question || "").trim();
      if (busy || !message) return;
      setBusy(true);
      panel.classList.add("is-started"); // page mode: the suggested questions make way for the conversation
      addEmployeeBubble(message);
      input.value = "";
      var thinking = addTuniBubble(textNode("Tuni is thinking…"), "tuni-bubble-bot tuni-thinking");
      try {
        var data = null;
        try {
          var response = await fetch(askUrl, {
            method: "POST",
            headers: Object.assign({ "Content-Type": "application/json", Accept: "application/json" }, csrfHeaders()),
            body: JSON.stringify({ message: message, history: history.slice(-MAX_HISTORY) }),
          });
          data = await response.json();
        } catch (error) {
          data = null;
        }
        thinking.remove();
        if (data && data.ok && typeof data.reply === "string") {
          addTuniBubble(renderReply(data.reply));
          history.push({ role: "user", text: message }, { role: "assistant", text: data.reply });
          history = history.slice(-MAX_HISTORY);
        } else {
          var error = data && typeof data.error === "string" ? data.error : UNREACHABLE;
          addTuniBubble(textNode(error), "tuni-bubble-error");
        }
      } finally {
        if (thinking.isConnected) thinking.remove();
        setBusy(false);
        input.focus();
      }
    }

    if (!pageMode) {
      launcher.addEventListener("click", function () { if (panel.hidden) { open(); } else { close(); } });
      closeButton.addEventListener("click", close);
      var expandButton = panel.querySelector(".tuni-expand");
      if (expandButton) {
        expandButton.addEventListener("click", function () {
          var big = !panel.classList.contains("is-big");
          panel.classList.toggle("is-big", big);
          expandButton.setAttribute("aria-pressed", String(big));
        });
      }
      panel.addEventListener("keydown", function (event) { if (event.key === "Escape") close(); });
    }
    form.addEventListener("submit", function (event) { event.preventDefault(); ask(input.value); });
    chips.forEach(function (chip) { chip.addEventListener("click", function () { ask(chip.textContent); }); });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
