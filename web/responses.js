// Response & Quotation with approval (RFQ page), and Setup & Configuration → Response templates.
// Uses the helpers of pioneer.html: $, esc, api, post, fmtDate, head, cfgTabs, ME.
"use strict";

const whoAsk = () => { const u = (prompt("Your name or role (recorded in the audit log):", ME.username || localStorage.pioneerUser || "") || "").trim(); if (u) localStorage.pioneerUser = u; return u; };
const RS_PILL = {"draft": "a", "awaiting approval": "a", "approved": "g", "returned": "r", "sent": "g", "superseded": ""};
const rsPill = s => `<span class="rag ${RS_PILL[s] || ""}" style="${RS_PILL[s] ? "" : "color:var(--muted);background:var(--soft)"}">${esc(s)}</span>`;
const send = (method, p, body) => fetch(p, {method, headers: {"Content-Type": "application/json"}, body: JSON.stringify(body || {})})
  .then(async r => { const j = await r.json().catch(() => ({})); if (!r.ok) throw new Error(j.detail || r.status); return j; });

// ------------------------------------------------------------------ a large dialog (preview, email)
function bigDialog(html) {
  let d = document.getElementById("bigDlg");
  if (!d) { d = document.createElement("dialog"); d.id = "bigDlg"; d.className = "big"; document.body.appendChild(d);
    d.addEventListener("click", e => { if (e.target === d) d.close(); }); }
  d.innerHTML = `<button class="x" aria-label="Close" onclick="this.closest('dialog').close()">×</button>${html}`;
  if (!d.open) d.showModal();
  return d;
}

function previewDialog({title, srcFor, htmlFor, downloads}) {
  // srcFor(doc) -> URL of the HTML (saved responses); htmlFor(doc) -> Promise<html> (unsaved template edits)
  const d = bigDialog(`<div class="row" style="justify-content:space-between;margin-right:30px"><h2 style="margin:0">${esc(title)}</h2>
      <div class="seg"><button class="on" data-doc="response">Response</button><button data-doc="quotation">Quotation</button></div>
      <div class="row">${(downloads || []).map(([l, u]) => `<a class="btnlink" href="${u}">${esc(l)}</a>`).join("")}</div></div>
    <iframe id="pvFrame" title="Preview" sandbox="allow-same-origin"></iframe>`);
  const show = async doc => {
    d.querySelectorAll("[data-doc]").forEach(b => b.classList.toggle("on", b.dataset.doc === doc));
    const f = d.querySelector("#pvFrame");
    if (srcFor) f.src = srcFor(doc); else f.srcdoc = await htmlFor(doc);
  };
  d.querySelectorAll("[data-doc]").forEach(b => b.onclick = () => show(b.dataset.doc));
  show("response");
}

// ------------------------------------------------------------------ the RFQ page panel
async function renderResponses(oppId, el, refresh) {
  const enc = encodeURIComponent(oppId);
  let o;
  try { o = await api(`/api/opportunities/${enc}/responses`); } catch (e) { el.innerHTML = ""; return; }
  const live = o.responses.filter(r => r.status !== "superseded"), cur = live[0], older = o.responses.filter(r => r !== cur);
  const msg = (t, bad) => { el.querySelector(".rsMsg").innerHTML = `<div class="banner ${bad ? "wait" : "ok"}">${bad ? "✗ " : "✓ "}${esc(t)}</div>`; };
  const act = async (fn, done) => { try { await fn(); if (refresh) await refresh(); else await renderResponses(oppId, el); const m = document.querySelector("#respPanel .rsMsg"); if (m && done) m.innerHTML = `<div class="banner ok">✓ ${esc(done)}</div>`; document.getElementById("respPanel").scrollIntoView({block: "start"}); }
                                    catch (e) { msg(e.message, true); } };
  const steps = r => { const done = {"draft": 1, "returned": 1, "awaiting approval": 1, "approved": 3, "sent": 4}[r.status] || 0;
    return `<div class="rsteps">${[["Generated", r.created_by], [r.status === "returned" ? "Returned" : "Sent for approval", r.submitted_by], ["Approved", r.approved_by], ["Sent", r.sent_by]].map(([l, by], i) =>
      `<span class="${i < done ? "done" : i === done ? "cur" : ""}">${i < done ? "✓ " : ""}${l}${by && (i < done || i === 1) ? `<small>${esc(by)}</small>` : ""}</span>`).join("")}</div>`; };
  const tplSel = `<select id="rsTpl">${o.templates.map(t => `<option value="${esc(t.template_id)}" ${t.is_default ? "selected" : ""}>${esc(t.name)}${t.is_default ? " (default)" : ""}</option>`).join("")}</select>`;
  const dl = r => [["Response PDF", `/api/responses/${encodeURIComponent(r.response_id)}/download?doc=response`],
                   ["Quotation PDF", `/api/responses/${encodeURIComponent(r.response_id)}/download?doc=quotation`],
                   ["HTML", `/api/responses/${encodeURIComponent(r.response_id)}/download?doc=response&format=html`]];
  let body;
  if (!o.ready && !o.responses.length) {
    body = `<p class="empty" style="padding:6px 0">${esc(o.why_not)}. The response and quotation are generated from a template once the bid is set to BID and priced.</p>`;
  } else {
    const r = cur;
    const actions = !r ? "" : {
      "draft": `<button data-rs="submit">Send for approval</button>`,
      "returned": `<button data-rs="submit">Send for approval again</button>`,
      "awaiting approval": `<button data-rs="approve">Approve</button><button class="plain" data-rs="return">Return…</button>`,
      "approved": `<button data-rs="email">Email to the buyer…</button><button class="plain" data-rs="record">Record a submission…</button><button class="plain" data-rs="return">Return…</button>`,
      "sent": `<button class="plain" data-rs="email">Email again…</button><button class="plain" data-rs="record">Record another submission…</button>`}[r.status] || "";
    body = (r ? `<div class="rscard"><div class="row" style="justify-content:space-between"><div><b style="font-size:16px">${esc(r.response_id)}</b> ${rsPill(r.status)}
          <span class="tag" style="margin-left:6px">${esc(r.classification)}</span><span class="sub">Revision ${r.revision} · ${esc(r.template_name)} · quotation ${esc(r.quotation_number)} · total ${num(r.total_price, 2)} USD · valid until ${fmtDate(r.valid_until)}</span></div>
          <div class="row"><button class="plain" data-rs="preview">👁 Preview</button><div class="dd"><button class="plain" data-rs="dl">⬇ Download ▾</button><div class="ddm">${dl(r).map(([l, u]) => `<a href="${u}">${esc(l)}</a>`).join("")}</div></div></div></div>
        ${steps(r)}
        ${r.status === "returned" ? `<p class="mono" style="color:var(--r)">Returned: ${esc((r.approvals || []).slice(-1)[0]?.comment || "")}. Change the bid if needed and generate a new revision, or send it for approval again.</p>` : ""}
        ${r.status === "awaiting approval" ? `<p class="mono">Waiting for ${esc(o.approver_group || "an approver (not the person who prepared it)")}.</p>` : ""}
        ${(r.sends || []).length ? `<ul class="hist">${r.sends.map(s => `<li>${s.status === "sent" ? "✓" : "✗"} <b>${esc(s.channel)}</b> ${s.to ? "to " + esc(s.to) : ""}${s.receipt_reference ? " · receipt " + esc(s.receipt_reference) : ""} · ${esc(s.submitted_by)} <small>${fmtDate(s.submitted_at)}${s.error ? " · " + esc(s.error) : ""}</small></li>`).join("")}</ul>` : ""}
        <div class="row" style="margin-top:12px">${actions}</div></div>` : "") +
      (o.ready ? `<div class="row" style="margin-top:14px"><span class="mono">Template</span>${tplSel}<button class="${r ? "plain" : ""}" id="rsGen">${r ? "Generate a new revision" : "Generate response & quotation"}</button>
        <a class="mono" href="#config/templates">Edit templates</a></div>` : `<p class="mono">${esc(o.why_not)}</p>`) +
      (older.length ? `<details class="more"><summary>Earlier revisions (${older.length})</summary><table><tr><th>Response</th><th>Status</th><th>Prepared</th><th></th></tr>
        ${older.map(x => `<tr><td>${esc(x.response_id)}</td><td>${rsPill(x.status)}</td><td>${esc(x.created_by)} · ${fmtDate(x.created_at)}</td><td><a href="/api/responses/${encodeURIComponent(x.response_id)}/download">PDF</a></td></tr>`).join("")}</table></details>` : "");
  }
  el.innerHTML = `<div class="panel" id="respPanel"><h2>Response &amp; Quotation · with approval</h2><div class="rsMsg"></div>${body}</div>`;
  const on = (sel, fn) => el.querySelectorAll(sel).forEach(b => b.onclick = fn);
  const rid = cur && encodeURIComponent(cur.response_id);
  on("#rsGen", () => { const u = whoAsk(); if (u) act(() => post(`/api/opportunities/${enc}/responses`, {user: u, template_id: el.querySelector("#rsTpl").value}), "Response and quotation generated: preview them, then send for approval"); });
  on("[data-rs=preview]", () => previewDialog({title: `${cur.response_id} · ${cur.status}`, srcFor: doc => `/api/responses/${rid}/preview?doc=${doc}`, downloads: dl(cur)}));
  on("[data-rs=dl]", e => e.currentTarget.parentElement.classList.toggle("open"));
  on("[data-rs=submit]", () => { const u = whoAsk(); if (u) act(() => post(`/api/responses/${rid}/submit`, {user: u}), "Sent for approval"); });
  on("[data-rs=approve]", () => { const u = whoAsk(); if (!u) return; const c = prompt("Comment for the record (optional)") || ""; act(() => post(`/api/responses/${rid}/approve`, {user: u, comment: c}), "Approved: it can now be emailed or submitted"); });
  on("[data-rs=return]", () => { const why = prompt("What needs to change?"); if (!why) return; const u = whoAsk(); if (u) act(() => post(`/api/responses/${rid}/return`, {user: u, reason: why}), "Returned to the preparer"); });
  on("[data-rs=record]", () => recordDialog(cur, () => act(async () => {}, "Submission recorded")));
  on("[data-rs=email]", () => emailDialog(cur, () => act(async () => {}, "Sent to the buyer")));
}

async function emailDialog(r, done) {
  const rid = encodeURIComponent(r.response_id);
  const e = await api(`/api/responses/${rid}/email`);
  const off = e.blocked || !e.email_configured;
  const d = bigDialog(`<h2>Email the response</h2>
    ${e.blocked ? `<div class="banner wait">${esc(e.blocked)}</div>` : !e.email_configured ? `<div class="banner wait">Email isn't set up on this server (SMTP settings). Download the PDFs and send them yourself, then record the submission.</div>` : ""}
    <div class="form2"><label>To</label><input id="emTo" value="${esc(e.to).replace(/^—$/, "")}" placeholder="buyer@customer.com" ${off ? "disabled" : ""}>
      <label>Cc</label><input id="emCc" value="${esc(e.cc).replace(/^—$/, "")}" ${off ? "disabled" : ""}>
      <label>Subject</label><input id="emSub" value="${esc(e.subject)}" ${off ? "disabled" : ""}>
      <label>Message</label><textarea id="emBody" rows="9" ${off ? "disabled" : ""}>${esc(e.body)}</textarea>
      <label>Attached</label><div>${e.attachments.map(a => `<span class="tag" style="margin-right:6px">📎 ${esc(a)}</span>`).join("")}</div></div>
    <div id="emErr" style="color:var(--critical);margin-top:8px"></div>
    <div class="row" style="justify-content:flex-end;margin-top:14px"><button class="plain" onclick="this.closest('dialog').close()">Cancel</button>
      ${off ? `<button id="emRec">Record a submission instead…</button>` : `<button id="emGo">Send</button>`}</div>`);
  const key = `${r.response_id}:email:${Date.now()}`;   // one click = one send, even if pressed twice
  const go = d.querySelector("#emGo");
  if (go) go.onclick = async () => { const u = whoAsk(); if (!u) return; go.disabled = true; go.textContent = "Sending…";
    try { await post(`/api/responses/${rid}/send`, {user: u, to: d.querySelector("#emTo").value, cc: d.querySelector("#emCc").value,
            subject: d.querySelector("#emSub").value, message: d.querySelector("#emBody").value, idempotency_key: key}); d.close(); done(); }
    catch (err) { d.querySelector("#emErr").textContent = err.message; go.disabled = false; go.textContent = "Try again"; } };
  const rec = d.querySelector("#emRec");
  if (rec) rec.onclick = () => recordDialog(r, done);
}

function recordDialog(r, done) {
  const rid = encodeURIComponent(r.response_id);
  const d = bigDialog(`<h2>Record a submission</h2><p class="mono">For a response submitted outside Pioneer: the customer's portal, an approved secure channel, hand delivery. The approved PDFs are kept as evidence of what was submitted.</p>
    <div class="form2"><label>How</label><select id="rcCh">${["portal", "hand delivery", "email (outside Pioneer)", "secure file transfer", "other"].map(x => `<option>${x}</option>`).join("")}</select>
      <label>Receipt / confirmation reference</label><input id="rcRef" placeholder="e.g. the portal's confirmation number"></div>
    <div id="rcErr" style="color:var(--critical);margin-top:8px"></div>
    <div class="row" style="justify-content:flex-end;margin-top:14px"><button class="plain" onclick="this.closest('dialog').close()">Cancel</button><button id="rcGo">Record submission</button></div>`);
  d.querySelector("#rcGo").onclick = async () => { const u = whoAsk(); if (!u) return;
    try { await post(`/api/responses/${rid}/record-submission`, {user: u, channel: d.querySelector("#rcCh").value, receipt_reference: d.querySelector("#rcRef").value}); d.close(); done(); }
    catch (err) { d.querySelector("#rcErr").textContent = err.message; } };
}

// ------------------------------------------------------------------ Setup & Configuration → Response templates
async function viewTemplates(v) {
  const all = await api("/api/response-templates"), canEdit = (ME.modules || []).includes("configuration");
  const sel = decodeURIComponent((location.hash.split("?id=")[1] || "")) || (all.templates[0] || {}).template_id;
  let t = all.templates.find(x => x.template_id === sel) || all.templates[0];
  let draft = JSON.parse(JSON.stringify(t || {}));
  const kinds = all.kinds, ph = all.placeholders, dis = canEdit ? "" : "disabled";
  let lastArea = null;
  const secRow = (s, i) => `<div class="sec ${s.enabled ? "" : "off"}" data-i="${i}">
      <div class="row"><span class="num">${i + 1}</span><input class="st" value="${esc(s.title)}" placeholder="Section title" ${dis} style="flex:1;font-weight:600">
        <select class="sk" ${dis}>${Object.entries(kinds).map(([k, l]) => `<option value="${k}" ${s.kind === k ? "selected" : ""}>${esc(l)}</option>`).join("")}</select>
        <label class="mono" style="display:flex;gap:4px;align-items:center"><input type="checkbox" class="se" ${s.enabled ? "checked" : ""} ${dis}> include</label>
        ${canEdit ? `<button class="plain sm" data-mv="-1" title="Move up" ${i ? "" : "disabled"}>↑</button><button class="plain sm" data-mv="1" title="Move down" ${i < draft.sections.length - 1 ? "" : "disabled"}>↓</button><button class="plain sm" data-rm title="Remove">✕</button>` : ""}</div>
      <textarea class="sb" rows="${s.kind === "text" ? 5 : 2}" placeholder="${s.kind === "text" ? "Text: blank line = new paragraph; '- ' = bullet; {{placeholders}} are filled in" : "Optional text shown above the table"}" ${dis}>${esc(s.body || "").replace(/^—$/, "")}</textarea></div>`;
  const render = () => {
    v.innerHTML = head("Configuration", "Configuration", "Load data, and set up how a bid moves through the facility.") + cfgTabs("#config/templates") +
      `<div id="tMsg"></div><div class="tplgrid"><div class="panel"><h2>Templates</h2>
        ${all.templates.map(x => `<a class="tplitem ${x.template_id === t.template_id ? "on" : ""}" href="#config/templates?id=${encodeURIComponent(x.template_id)}"><b>${esc(x.name)}</b>${x.is_default ? ' <span class="badge live" style="margin:0">default</span>' : ""}<span class="sub">${esc(x.description || "")}</span><span class="sub">v${x.version} · ${esc(x.updated_by)}</span></a>`).join("")}
        ${canEdit ? '<button class="plain" id="tNew" style="width:100%;margin-top:8px">+ New template (copy of this one)</button>' : ""}
        <p class="mono" style="margin-top:14px">A response is generated from a template on the RFQ page once the bid is set to BID and priced. The company logo, address and contact come from <a href="#config/company">Company &amp; branding</a>.</p></div>
      <div>
        <div class="panel"><div class="row" style="justify-content:space-between"><h2 style="margin:0">Template</h2><div class="row">
            <button class="plain" id="tPrev">👁 Preview</button>${canEdit ? `${t.is_default ? "" : '<button class="plain" id="tDef">Make default</button><button class="plain" id="tArc">Archive</button>'}<button id="tSave">Save template</button>` : ""}</div></div>
          <div class="form2" style="margin-top:12px"><label>Name</label><input id="tName" value="${esc(draft.name)}" ${dis}>
            <label>Description</label><input id="tDesc" value="${esc(draft.description || "").replace(/^—$/, "")}" ${dis}>
            <label>Cover page</label><div class="row">${[["include_toc", "Table of contents", draft.include_toc], ["show_logo", "Company logo", draft.cover.show_logo], ["show_address", "Address", draft.cover.show_address], ["show_contact", "Contact person", draft.cover.show_contact]].map(([k, l, val]) =>
              `<label class="pill"><input type="checkbox" data-flag="${k}" ${val ? "checked" : ""} ${dis}> ${l}</label>`).join("")}</div>
            <label>Contact on this template</label><div class="row">${["name", "title", "email", "phone"].map(k => `<input data-co="${k}" value="${esc(draft.cover.contact_override[k] || "").replace(/^—$/, "")}" placeholder="${k} (blank = company profile)" style="flex:1;min-width:150px" ${dis}>`).join("")}</div></div></div>
        <div class="panel"><div class="row" style="justify-content:space-between"><h2 style="margin:0">Sections, in order · these make the table of contents</h2>${canEdit ? '<button class="plain" id="tAdd">+ Add section</button>' : ""}</div>
          <div class="phs"><span class="mono">Placeholders (click to insert):</span> ${Object.entries(ph).map(([k, l]) => `<button class="chip" data-ph="${k}" title="${esc(l)}">{{${k}}}</button>`).join("")}</div>
          <div id="secs">${draft.sections.map(secRow).join("")}</div></div>
        <div class="wfgrid" style="grid-template-columns:1fr 1fr"><div class="panel"><h2>Quotation</h2><div class="form2">
            <label>Valid for (days)</label><input type="number" min="1" max="365" id="qDays" value="${draft.quotation.validity_days}" ${dis}>
            <label>Payment terms</label><input id="qPay" value="${esc(draft.quotation.payment_terms).replace(/^—$/, "")}" ${dis}>
            <label>Delivery terms</label><input id="qDel" value="${esc(draft.quotation.delivery_terms).replace(/^—$/, "")}" ${dis}>
            <label>Notes</label><textarea id="qNotes" rows="3" ${dis}>${esc(draft.quotation.notes).replace(/^—$/, "")}</textarea></div></div>
          <div class="panel"><h2>Email to the buyer</h2><div class="form2"><label>Subject</label><input id="eSub" value="${esc(draft.email.subject)}" ${dis}>
            <label>Message</label><textarea id="eBody" rows="6" ${dis}>${esc(draft.email.body).replace(/^—$/, "")}</textarea></div></div></div>
      </div></div>`;
    wire();
  };
  const collect = () => {
    draft.name = $("#tName").value; draft.description = $("#tDesc").value;
    v.querySelectorAll("[data-flag]").forEach(x => { if (x.dataset.flag === "include_toc") draft.include_toc = x.checked; else draft.cover[x.dataset.flag] = x.checked; });
    v.querySelectorAll("[data-co]").forEach(x => draft.cover.contact_override[x.dataset.co] = x.value);
    draft.sections = [...v.querySelectorAll(".sec")].map(r => ({key: (draft.sections[+r.dataset.i] || {}).key, title: r.querySelector(".st").value, kind: r.querySelector(".sk").value,
      enabled: r.querySelector(".se").checked, body: r.querySelector(".sb").value}));
    draft.quotation = {validity_days: +$("#qDays").value, payment_terms: $("#qPay").value, delivery_terms: $("#qDel").value, notes: $("#qNotes").value};
    draft.email = {subject: $("#eSub").value, body: $("#eBody").value};
    return draft;
  };
  const msg = (m, bad) => { $("#tMsg").innerHTML = `<div class="banner ${bad ? "wait" : "ok"}">${bad ? "✗ " : "✓ "}${esc(m)}</div>`; window.scrollTo(0, 0); };
  const wire = () => {
    const on = (s, fn) => { const el = $(s); if (el) el.onclick = fn; };
    v.querySelectorAll("textarea, input").forEach(x => x.addEventListener("focus", () => { lastArea = x; }));
    v.querySelectorAll("[data-ph]").forEach(b => b.onclick = () => { if (!lastArea || lastArea.disabled || lastArea.type === "checkbox") return;
      const s = lastArea.selectionStart ?? lastArea.value.length; const ins = `{{${b.dataset.ph}}}`;
      lastArea.value = lastArea.value.slice(0, s) + ins + lastArea.value.slice(lastArea.selectionEnd ?? s); lastArea.focus(); lastArea.selectionStart = lastArea.selectionEnd = s + ins.length; });
    v.querySelectorAll(".sec").forEach(r => { const i = +r.dataset.i;
      r.querySelectorAll("[data-mv]").forEach(b => b.onclick = () => { collect(); const j = i + +b.dataset.mv; [draft.sections[i], draft.sections[j]] = [draft.sections[j], draft.sections[i]]; render(); });
      const rm = r.querySelector("[data-rm]"); if (rm) rm.onclick = () => { collect(); draft.sections.splice(i, 1); render(); };
      r.querySelector(".se").onchange = e => r.classList.toggle("off", !e.target.checked); });
    on("#tAdd", () => { collect(); draft.sections.push({title: "New section", kind: "text", enabled: true, body: ""}); render(); v.querySelector(".sec:last-child .st").select(); });
    on("#tPrev", () => { collect(); previewDialog({title: `Preview · ${draft.name} (sample data)`,
      htmlFor: doc => fetch(`/api/response-templates/${encodeURIComponent(t.template_id)}/preview`, {method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify(canEdit ? {template: draft, which: doc} : {which: doc})}).then(async r => r.ok ? r.text() : `<p style="font:14px sans-serif;color:#a51d24;padding:20px">${esc((await r.json().catch(() => ({}))).detail || r.status)}</p>`)}); });
    on("#tSave", async () => { collect(); const u = whoAsk(); if (!u) return;
      try { t = await send("PUT", `/api/response-templates/${encodeURIComponent(t.template_id)}`, {user: u, template: draft}); msg(`Saved: ${t.name}, version ${t.version}`);
        const keep = $("#tMsg").innerHTML; await viewTemplates(v); $("#tMsg").innerHTML = keep; } catch (e) { msg(e.message, true); } });
    on("#tNew", async () => { collect(); const name = prompt("Name of the new template:", `Copy of ${draft.name}`); if (!name) return; const u = whoAsk(); if (!u) return;
      try { const n = await post("/api/response-templates", {user: u, template: {...draft, name}}); location.hash = `#config/templates?id=${encodeURIComponent(n.template_id)}`; } catch (e) { msg(e.message, true); } });
    on("#tDef", async () => { const u = whoAsk(); if (!u) return; try { await post(`/api/response-templates/${encodeURIComponent(t.template_id)}/default`, {user: u}); await viewTemplates(v); msg(`${t.name} is now the default`); } catch (e) { msg(e.message, true); } });
    on("#tArc", async () => { if (!confirm(`Archive “${t.name}”? Responses already made from it keep it.`)) return; const u = whoAsk(); if (!u) return;
      try { await post(`/api/response-templates/${encodeURIComponent(t.template_id)}/archive`, {user: u}); location.hash = "#config/templates"; } catch (e) { msg(e.message, true); } });
  };
  if (!t) { v.innerHTML = head("Configuration", "Configuration", "") + cfgTabs("#config/templates") + '<p class="empty">No templates.</p>'; return; }
  render();
}

// a dialog never outlives the screen it was opened on
addEventListener("hashchange", () => { const d = document.getElementById("bigDlg"); if (d && d.open) d.close(); });
