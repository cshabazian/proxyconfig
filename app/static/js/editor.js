// Lightweight HAProxy-aware code editor: textarea + syntax-highlight overlay.
(function () {
  "use strict";

  const cfg = JSON.parse(document.getElementById("editor-data").textContent);
  const csrf = document.querySelector('meta[name="csrf-token"]').content;
  const ta = document.getElementById("code");
  const hl = document.getElementById("highlight");
  const gutter = document.getElementById("gutter");
  const dirtyEl = document.getElementById("dirty");
  const cursorEl = document.getElementById("cursor");
  const outline = document.getElementById("outline");
  const results = document.getElementById("results");
  const btnSave = document.getElementById("btn-save");
  const btnValidate = document.getElementById("btn-validate");
  const btnForce = document.getElementById("btn-force");
  const forceBox = document.getElementById("force-box");

  let original = ta.value;
  let hash = cfg.hash;
  let marks = {}; // line -> "err" | "warn"
  let busy = false;

  const SECTIONS = ["global", "defaults", "frontend", "backend", "listen", "resolvers", "peers",
    "userlist", "program", "http-errors", "ring", "cache", "mailers", "crt-store", "traces",
    "log-forward", "fcgi-app", "dynamic-update", "acme"];
  const SECTION_RE = new RegExp("^(" + SECTIONS.map(function (s) { return s.replace("-", "\\-"); }).join("|") + ")(?=\\s|$)");
  const ACL_WORDS = /^(if|unless|or|\|\||!|\{|\})$/;

  function esc(s) {
    return s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  }

  // ------------------------------------------------------------ highlighting
  function tokenizeRest(s) {
    // strings, comments, numbers / addresses, acl operators
    let out = "";
    let i = 0;
    while (i < s.length) {
      const ch = s[i];
      if (ch === "#" ) { out += '<span class="tok-comment">' + esc(s.slice(i)) + "</span>"; break; }
      if (ch === '"' || ch === "'") {
        let j = i + 1;
        while (j < s.length && s[j] !== ch) { if (s[j] === "\\") j++; j++; }
        out += '<span class="tok-string">' + esc(s.slice(i, j + 1)) + "</span>";
        i = j + 1; continue;
      }
      if (/\s/.test(ch)) { out += ch; i++; continue; }
      let j = i;
      while (j < s.length && !/[\s"'#]/.test(s[j])) j++;
      const word = s.slice(i, j);
      if (ACL_WORDS.test(word)) out += '<span class="tok-acl">' + esc(word) + "</span>";
      else if (/^[\d.:*]*\d[\d.:]*(ms|s|m|h|d|k|K|M|G)?$/.test(word) || /^:\d+$/.test(word)) out += '<span class="tok-number">' + esc(word) + "</span>";
      else out += esc(word);
      i = j;
    }
    return out;
  }

  function highlightLine(line) {
    if (cfg.kind === "cert") {
      return /^-----(BEGIN|END) /.test(line) ? '<span class="tok-pem">' + esc(line) + "</span>" : esc(line);
    }
    if (cfg.kind !== "config") return esc(line);
    const m = line.match(/^(\s*)(\S+)(.*)$/);
    if (!m) return esc(line);
    const indent = m[1], first = m[2], rest = m[3];
    if (first[0] === "#") return indent + '<span class="tok-comment">' + esc(first + rest) + "</span>";
    if (!indent && SECTION_RE.test(first)) {
      const nm = rest.match(/^(\s+)(\S+)(.*)$/);
      if (nm) return '<span class="tok-section">' + esc(first) + "</span>" + nm[1] +
        '<span class="tok-section-name">' + esc(nm[2]) + "</span>" + tokenizeRest(nm[3]);
      return '<span class="tok-section">' + esc(first) + "</span>" + tokenizeRest(rest);
    }
    // keyword may be multi-part like "http-request set-header" or "timeout connect"
    return indent + '<span class="tok-keyword">' + esc(first) + "</span>" + tokenizeRest(rest);
  }

  function render() {
    const lines = ta.value.split("\n");
    hl.innerHTML = lines.map(highlightLine).join("\n") + "\n";
    let g = "";
    for (let i = 1; i <= lines.length; i++) {
      g += marks[i] ? '<span class="' + marks[i] + '">' + i + "</span>\n" : i + "\n";
    }
    gutter.innerHTML = g;
    syncScroll();
  }

  function syncScroll() {
    hl.scrollTop = ta.scrollTop;
    hl.scrollLeft = ta.scrollLeft;
    gutter.scrollTop = ta.scrollTop;
  }

  // ------------------------------------------------------------------ outline
  function parseSections(text) {
    const out = [];
    text.split("\n").forEach(function (raw, idx) {
      if (/^\s/.test(raw)) return;
      const code = raw.split("#")[0].trim();
      const m = code.match(SECTION_RE);
      if (m) out.push({ kind: m[1], name: (code.split(/\s+/)[1] || ""), line: idx + 1 });
    });
    return out;
  }

  function renderOutline() {
    if (!outline) return;
    const secs = parseSections(ta.value);
    outline.innerHTML = "";
    if (!secs.length) {
      outline.innerHTML = '<li class="muted small">No sections yet</li>';
      return;
    }
    secs.forEach(function (s) {
      const li = document.createElement("li");
      const b = document.createElement("button");
      b.type = "button";
      b.className = "outline-item kind-" + s.kind;
      b.dataset.line = s.line;
      b.innerHTML = '<span class="outline-kind"></span> <span class="outline-name"></span>';
      b.children[0].textContent = s.kind;
      b.children[1].textContent = s.name;
      li.appendChild(b);
      outline.appendChild(li);
    });
  }

  function gotoLine(n) {
    const lines = ta.value.split("\n");
    n = Math.max(1, Math.min(n, lines.length));
    let pos = 0;
    for (let i = 0; i < n - 1; i++) pos += lines[i].length + 1;
    ta.focus();
    ta.setSelectionRange(pos, pos + lines[n - 1].length);
    const lh = parseFloat(getComputedStyle(ta).lineHeight) || 20;
    ta.scrollTop = Math.max(0, (n - 1) * lh - ta.clientHeight / 3);
    syncScroll();
    updateCursor();
  }

  // ------------------------------------------------------------------- state
  function isDirty() { return ta.value !== original; }

  function updateDirty() {
    if (isDirty()) { dirtyEl.textContent = "Unsaved changes"; dirtyEl.className = "status dirty"; }
    else { dirtyEl.textContent = "No changes"; dirtyEl.className = "status muted"; }
  }

  function updateCursor() {
    const before = ta.value.slice(0, ta.selectionStart);
    const ln = before.split("\n").length;
    const col = ta.selectionStart - before.lastIndexOf("\n");
    cursorEl.textContent = "Ln " + ln + ", Col " + col;
  }

  function insertText(text) {
    ta.focus();
    // execCommand keeps the browser's undo history intact where supported
    if (!document.execCommand || !document.execCommand("insertText", false, text)) {
      ta.setRangeText(text, ta.selectionStart, ta.selectionEnd, "end");
      ta.dispatchEvent(new Event("input"));
    }
  }

  let outlineTimer = null;
  ta.addEventListener("input", function () {
    marks = {};
    render();
    updateDirty();
    updateCursor();
    clearTimeout(outlineTimer);
    outlineTimer = setTimeout(renderOutline, 250);
  });
  ta.addEventListener("scroll", syncScroll);
  ["keyup", "click", "select"].forEach(function (e) { ta.addEventListener(e, updateCursor); });

  ta.addEventListener("keydown", function (ev) {
    if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "s") {
      ev.preventDefault();
      save(false);
      return;
    }
    if (ta.readOnly) return;
    if (ev.key === "Tab" && !ev.ctrlKey && !ev.altKey) {
      ev.preventDefault();
      if (ev.shiftKey) {
        const start = ta.value.lastIndexOf("\n", ta.selectionStart - 1) + 1;
        const m = ta.value.slice(start).match(/^ {1,4}|^\t/);
        if (m) {
          ta.setSelectionRange(start, start + m[0].length);
          insertText("");
        }
      } else {
        insertText("    ");
      }
    } else if (ev.key === "Enter" && !ev.shiftKey && !ev.ctrlKey) {
      // keep indentation; indent after a section header
      const start = ta.value.lastIndexOf("\n", ta.selectionStart - 1) + 1;
      const cur = ta.value.slice(start, ta.selectionStart);
      let indent = (cur.match(/^\s*/) || [""])[0];
      if (cfg.kind === "config" && !indent && SECTION_RE.test(cur)) indent = "    ";
      if (cfg.kind === "config") { ev.preventDefault(); insertText("\n" + indent); }
    }
  });

  if (outline) {
    outline.addEventListener("click", function (ev) {
      const b = ev.target.closest("[data-line]");
      if (b) gotoLine(parseInt(b.dataset.line, 10));
    });
  }

  const snippetSel = document.getElementById("snippet");
  if (snippetSel) {
    snippetSel.addEventListener("change", function () {
      if (snippetSel.value === "__manage__") {
        snippetSel.value = "";
        window.location.href = cfg.templatesUrl;
        return;
      }
      const sn = cfg.snippets.find(function (s) { return s.id === snippetSel.value; });
      snippetSel.value = "";
      if (!sn || ta.readOnly) return;
      // remember where to insert: the dialog takes focus away from the textarea
      const caret = ta.selectionStart;
      askFields(sn, function (text) {
        ta.setSelectionRange(caret, caret);
        insertSnippet(text);
      });
    });
  }

  // ------------------------------------------------------- template fields
  // <name> asks for a value; <name_default_VALUE> asks with VALUE filled in.
  // \< keeps a literal "<". Values live only in the dialog for this insertion.
  const FIELD_RE = /\\<|<([A-Za-z][A-Za-z0-9_.-]*?)(?:_default_([^<>\n]*))?>/g;

  function parseFields(text) {
    const parts = []; // strings and {name, def} objects, in order
    let last = 0, m;
    FIELD_RE.lastIndex = 0;
    while ((m = FIELD_RE.exec(text))) {
      parts.push(text.slice(last, m.index));
      parts.push(m[1] ? { name: m[1], def: m[2] } : "<");
      last = FIELD_RE.lastIndex;
    }
    parts.push(text.slice(last));
    return parts;
  }

  function fillFields(parts, values) {
    let i = 0;
    return parts.map(function (p) { return typeof p === "string" ? p : values[i++]; }).join("");
  }

  function askFields(sn, done) {
    const parts = parseFields(sn.text);
    const fields = parts.filter(function (p) { return typeof p !== "string"; });
    if (!fields.length) { done(fillFields(parts, [])); return; }

    // initial values: own default, else the first occurrence's default, else blank
    const firstDefault = {};
    fields.forEach(function (f) {
      if (!(f.name in firstDefault)) firstDefault[f.name] = f.def === undefined ? "" : f.def;
    });

    const dialog = document.getElementById("fields-dialog");
    if (!dialog || typeof dialog.showModal !== "function") {
      const vals = [], seen = {};
      for (const f of fields) {
        const init = f.def !== undefined ? f.def : (f.name in seen ? seen[f.name] : firstDefault[f.name]);
        const v = window.prompt("Value for " + f.name + ":", init);
        if (v === null) return;
        if (!(f.name in seen)) seen[f.name] = v;
        vals.push(v);
      }
      done(fillFields(parts, vals));
      return;
    }

    const form = dialog.querySelector("form");
    const list = document.getElementById("fields-list");
    const preview = document.getElementById("fields-preview");
    document.getElementById("fields-title").textContent = "Insert “" + sn.label + "”";
    list.innerHTML = "";
    const inputs = [];
    const firstInput = {}; // name -> input of its first occurrence
    const count = {};
    fields.forEach(function (f, i) {
      count[f.name] = (count[f.name] || 0) + 1;
      const id = "field-" + i;
      const lab = document.createElement("label");
      lab.htmlFor = id;
      lab.textContent = f.name;
      if (count[f.name] > 1) {
        const hint = document.createElement("span");
        hint.className = "muted small field-hint";
        hint.textContent = " (occurrence " + count[f.name] + ", copied from the first)";
        lab.appendChild(hint);
      }
      const inp = document.createElement("input");
      inp.id = id;
      inp.autocomplete = "off";
      inp.spellcheck = false;
      inp.value = f.def !== undefined ? f.def : firstDefault[f.name];
      inp.dataset.name = f.name;
      if (!(f.name in firstInput)) {
        firstInput[f.name] = inp;
      } else {
        inp.dataset.follow = "1"; // follows the first field until edited here
      }
      list.appendChild(lab);
      list.appendChild(inp);
      inputs.push(inp);
    });

    function update() {
      preview.textContent = fillFields(parts, inputs.map(function (x) { return x.value; }));
    }
    list.oninput = function (ev) {
      const inp = ev.target;
      if (inp.dataset.follow) {
        delete inp.dataset.follow; // edited by hand: stop copying into it
      } else if (firstInput[inp.dataset.name] === inp) {
        inputs.forEach(function (x) {
          if (x.dataset.follow && x.dataset.name === inp.dataset.name) x.value = inp.value;
        });
      }
      update();
    };
    update();

    form.onsubmit = function (ev) {
      if (ev.submitter && ev.submitter.value === "cancel") return;
      ev.preventDefault();
      dialog.close();
      done(fillFields(parts, inputs.map(function (x) { return x.value; })));
    };
    dialog.showModal();
    inputs[0].focus();
    inputs[0].select();
  }

  function insertSnippet(text) {
    // insert after the current line
    const pos = ta.value.indexOf("\n", ta.selectionStart);
    const at = pos === -1 ? ta.value.length : pos;
    ta.setSelectionRange(at, at);
    const body = text.replace(/^\n+|\s+$/g, "");
    const lineStart = ta.value.lastIndexOf("\n", at - 1) + 1;
    const curBlank = ta.value.slice(lineStart, at).trim() === "";
    if (curBlank && at > 0) {
      // current line is empty: write into it, keeping a blank line before a new section
      const prevStart = ta.value.lastIndexOf("\n", lineStart - 2) + 1;
      const prevBlank = ta.value.slice(prevStart, Math.max(lineStart - 1, prevStart)).trim() === "";
      const pre = /^\S/.test(body) && !prevBlank ? "\n" : "";
      insertText(pre + body + (at === ta.value.length ? "\n" : ""));
    } else {
      const blank = /^\S/.test(body) ? "\n" : ""; // blank line before a new section
      insertText((ta.value ? "\n" + blank : "") + body);
    }
  }

  const btnSaveTemplate = document.getElementById("btn-save-template");
  if (btnSaveTemplate) {
    btnSaveTemplate.addEventListener("click", async function () {
      let start = ta.selectionStart, end = ta.selectionEnd;
      if (start === end) {
        showMessages([{ level: "info", text: "Select the lines you want to reuse, then choose “Save as template”.", line: null }], "Save as template");
        return;
      }
      // widen the selection to whole lines so indentation is kept
      start = ta.value.lastIndexOf("\n", start - 1) + 1;
      if (end > start && ta.value[end - 1] === "\n") end--;
      const nl = ta.value.indexOf("\n", end);
      end = nl === -1 ? ta.value.length : nl;
      const text = ta.value.slice(start, end);
      const first = text.trim().split("\n")[0].trim();
      const label = window.prompt("Name for the new template:", first.slice(0, 80));
      if (label === null) return;
      btnSaveTemplate.disabled = true;
      try {
        const r = await post(cfg.templateCreateUrl, { label: label, text: text });
        if (r.ok) {
          cfg.snippets.push(r.template);
          const opt = document.createElement("option");
          opt.value = r.template.id;
          opt.textContent = r.template.label;
          document.getElementById("snippet-group").appendChild(opt);
          showMessages([{ level: "info", text: "Saved template “" + r.template.label + "”. It is now in the Insert menu.", line: null }], "Template saved");
        } else {
          showMessages([{ level: "error", text: r.error || "Could not save the template.", line: null }], "Template not saved");
        }
      } catch (e) { /* shown */ }
      finally { btnSaveTemplate.disabled = false; }
    });
  }

  const upload = document.getElementById("upload");
  if (upload) {
    upload.addEventListener("change", function () {
      const file = upload.files[0];
      if (!file) return;
      const reader = new FileReader();
      reader.onload = function () {
        ta.focus();
        ta.select();
        insertText(String(reader.result).replace(/\r\n/g, "\n"));
        upload.value = "";
        showMessages([{ level: "info", text: "Loaded " + file.name + " into the editor. Review, then Validate and Save.", line: null }]);
      };
      reader.readAsText(file);
    });
  }

  window.addEventListener("beforeunload", function (ev) {
    if (isDirty()) { ev.preventDefault(); ev.returnValue = ""; }
  });

  // ------------------------------------------------------------ results panel
  document.querySelectorAll(".tab").forEach(function (t) {
    t.addEventListener("click", function () { selectTab(t.dataset.tab); });
  });

  function selectTab(name) {
    document.querySelectorAll(".tab").forEach(function (t) {
      const on = t.dataset.tab === name;
      t.classList.toggle("active", on);
      t.setAttribute("aria-selected", on ? "true" : "false");
    });
    document.querySelectorAll(".tab-panel").forEach(function (p) { p.hidden = p.dataset.panel !== name; });
  }

  function showMessages(msgs, title) {
    results.hidden = false;
    document.getElementById("results-title").textContent = title || "Validation";
    const ul = document.getElementById("messages");
    ul.innerHTML = "";
    msgs.forEach(function (m) {
      const li = document.createElement("li");
      const lvl = document.createElement("span");
      lvl.className = "lvl lvl-" + m.level;
      lvl.textContent = m.level;
      li.appendChild(lvl);
      if (m.line) {
        const b = document.createElement("button");
        b.className = "goto";
        b.type = "button";
        b.textContent = "line " + m.line;
        b.addEventListener("click", function () { gotoLine(m.line); });
        li.appendChild(b);
      }
      const txt = document.createElement("span");
      txt.textContent = m.text;
      li.appendChild(txt);
      ul.appendChild(li);
    });
    selectTab("messages");
  }

  function showResult(r, title) {
    const msgs = (r.messages || []).slice();
    if (r.error) msgs.unshift({ level: "error", text: r.error, line: null });
    if (r.haproxy_ran) {
      msgs.unshift(r.ok || r.saved
        ? { level: "info", text: "haproxy -c: configuration is valid.", line: null }
        : { level: "error", text: "haproxy -c reported errors (see the haproxy -c tab).", line: null });
    }
    if (!msgs.length) msgs.push({ level: "info", text: r.ok ? "No problems found." : "Failed.", line: null });
    showMessages(msgs, title);
    document.getElementById("haproxy-output").textContent =
      r.haproxy_ran ? (r.haproxy_output || "(no output)") : "haproxy binary not available in the container - built-in checks only.";
    if (typeof r.diff === "string") renderDiff(r.diff);

    marks = {};
    (r.messages || []).forEach(function (m) {
      if (m.line && (m.level === "error" || m.level === "warning") && marks[m.line] !== "err") {
        marks[m.line] = m.level === "error" ? "err" : "warn";
      }
    });
    // haproxy reports "[ALERT] ... parsing [file:LINE]"
    const name = (r.haproxy_output || "");
    const re = /\[[^\]:]+:(\d+)\]/g;
    let mm;
    if (!r.ok) while ((mm = re.exec(name))) marks[parseInt(mm[1], 10)] = "err";
    render();
  }

  function renderDiff(diff) {
    const pre = document.getElementById("diff");
    pre.innerHTML = "";
    if (!diff) { pre.textContent = "No changes compared to the file on disk."; return; }
    diff.split("\n").forEach(function (l) {
      const span = document.createElement("span");
      if (/^@@/.test(l)) span.className = "hunk";
      else if (/^\+(?!\+\+)/.test(l)) span.className = "add";
      else if (/^-(?!--)/.test(l)) span.className = "del";
      span.textContent = l + "\n";
      pre.appendChild(span);
    });
  }

  async function post(url, body) {
    const resp = await fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", "Accept": "application/json", "X-CSRF-Token": csrf },
      body: JSON.stringify(body),
    });
    if (resp.status === 401) {
      showMessages([{ level: "error", text: "Your session expired. Copy your changes, then log in again in a new tab.", line: null }]);
      throw new Error("unauthorized");
    }
    let data;
    try { data = await resp.json(); } catch (e) { data = { ok: false, error: "Unexpected server response (" + resp.status + ")." }; }
    data.status = resp.status;
    return data;
  }

  function setBusy(on, label) {
    busy = on;
    [btnSave, btnValidate, btnForce].forEach(function (b) { if (b) b.disabled = on; });
    if (on && label) { dirtyEl.textContent = label; dirtyEl.className = "status"; }
    else if (!on) updateDirty();
  }

  async function validate() {
    if (busy) return;
    setBusy(true, "Validating…");
    try {
      const r = await post(cfg.validateUrl, { content: ta.value });
      showResult(r, r.ok ? "Validation passed" : "Validation failed");
      forceBox.hidden = true;
    } catch (e) { /* message already shown */ }
    finally { setBusy(false); }
  }

  async function save(force) {
    if (busy || !cfg.writable) return;
    setBusy(true, "Saving…");
    try {
      const r = await post(cfg.saveUrl, { content: ta.value, hash: hash, force: !!force });
      if (r.saved) {
        hash = r.hash;
        original = ta.value;
        forceBox.hidden = true;
        r.messages = r.messages || [];
        r.messages.unshift({ level: "info", text: "Saved. Use “Reload HAProxy” on the overview page to apply.", line: null });
        showResult(r, "Saved");
      } else {
        showResult(r, r.conflict ? "Conflict - not saved" : "Not saved");
        forceBox.hidden = r.status !== 422;
      }
    } catch (e) { /* shown */ }
    finally { setBusy(false); }
  }

  if (btnValidate) btnValidate.addEventListener("click", validate);
  if (btnSave) btnSave.addEventListener("click", function () { save(false); });
  if (btnForce) btnForce.addEventListener("click", function () {
    if (window.confirm("Save even though validation failed? HAProxy will refuse to reload an invalid configuration.")) save(true);
  });

  render();
  updateCursor();
})();
