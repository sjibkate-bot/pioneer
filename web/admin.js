// Admin console and "my account" (copied from Maestro-SC). Loaded before the main Pioneer script
// (web/pioneer.html); uses its helpers ($, esc, dt, api, ME, loadAlerts) at call time.
(() => {
const send = (url, method, body) => fetch(url, {method, headers: {"Content-Type": "application/json"}, body: body ? JSON.stringify(body) : undefined})
  .then(async r => { const j = await r.json().catch(() => ({})); if (!r.ok) throw new Error(j.detail || r.status); return j; });
const head = (title, sub) => `<div class="titlebar"><div><div class="mono eyebrow">Admin console</div><h1>${typeof tcase === "function" ? tcase(title) : title}</h1>${sub ? `<div class="mono" style="color:var(--muted)">${sub}</div>` : ""}</div></div>`;
const STATUS = {ACTIVE: "good", PENDING: "warning", DISABLED: "", REJECTED: "critical"};
const TABS = [["requests", "Access requests"], ["users", "Users & clearances"], ["teams", "Teams (need-to-know)"], ["groups", "Groups & modules"], ["resets", "Password resets"], ["log", "Sign-in log"], ["modules", "Packs & demo data"], ["alerts", "Alert rules"]];
const LEVELS = ["Public", "Internal", "Commercially confidential", "CUI", "ITAR"];

async function viewAdmin(v) {
  if (!(ME.modules || []).includes("admin")) { v.innerHTML = head("ADMIN CONSOLE") + '<p class="empty">Administrators only.</p>'; return; }
  const tab = (location.hash.split("/")[1] || "requests");
  const [users, gr, resets] = await Promise.all([api("/api/admin/users"), api("/api/admin/groups"), api("/api/admin/reset-requests")]);
  const pending = users.filter(u => u.status === "PENDING");
  v.innerHTML = head("ADMIN CONSOLE", `${users.filter(u => u.status === "ACTIVE").length} active users · ${pending.length} waiting for approval · ${resets.filter(r => r.status === "REQUESTED").length} password reset request(s)`) +
    `<div class="row" style="margin-bottom:14px">${TABS.map(([k, l]) => `<a class="tag" href="#admin/${k}" style="text-decoration:none;${k === tab ? "color:var(--accent);border-color:var(--accent)" : "color:var(--ink2)"}">${l}${k === "requests" && pending.length ? ` · ${pending.length}` : ""}${k === "resets" && resets.length ? ` · ${resets.length}` : ""}</a>`).join("")}</div>
    <div id="aMsg"></div><div id="aBody"></div>`;
  const msg = (t, bad) => $("#aMsg").innerHTML = `<p style="color:${bad ? "var(--critical)" : "var(--good)"}">${bad ? "✗ " : "✓ "}${esc(t)}</p>`;
  const groupBoxes = (sel, name) => gr.groups.map(g => `<label style="display:inline-flex;gap:4px;margin:2px 8px 2px 0;font-size:12px"><input type="checkbox" name="${name}" value="${esc(g.name)}" ${sel.includes(g.name) ? "checked" : ""}>${esc(g.name)}</label>`).join("");
  const B = $("#aBody");

  if (tab === "requests") {
    B.innerHTML = pending.length ? pending.map(u => `<div class="panel" data-u="${esc(u.username)}"><div class="row" style="justify-content:space-between">
        <div><b style="font-size:16px">${esc(u.username)}</b> · ${esc(u.email)} · ${esc(u.department)}<div style="color:var(--muted);font-size:12px">requested ${new Date(u.requested_at || u.created_at).toLocaleString()}</div></div>
        <div class="row"><select class="role"><option value="USER">User</option><option value="ADMIN">Administrator</option></select>
          <button class="ok-btn">Approve</button><button class="plain rej" style="color:var(--critical)">Reject</button></div></div>
        <div style="margin-top:8px"><span class="mono" style="font-size:10px">Groups:</span> ${groupBoxes([], "g-" + u.username)}</div></div>`).join("")
      : '<p class="empty">No access requests waiting.</p>';
    B.querySelectorAll("[data-u]").forEach(p => {
      const u = p.dataset.u;
      p.querySelector(".ok-btn").onclick = async () => {
        const groups = [...p.querySelectorAll(`input[name="g-${CSS.escape(u)}"]:checked`)].map(x => x.value), role = p.querySelector(".role").value;
        if (!groups.length && role !== "ADMIN") return msg("Choose at least one group, so the user can see something", true);
        try { await send(`/api/admin/users/${encodeURIComponent(u)}/approve`, "POST", {groups, role}); await viewAdmin(v); msg(`${u} approved`); } catch (e) { msg(e.message, true); } };
      p.querySelector(".rej").onclick = async () => { const reason = prompt(`Reason for rejecting ${u} (recorded)`, ""); if (reason === null) return;
        try { await send(`/api/admin/users/${encodeURIComponent(u)}/reject`, "POST", {reason}); await viewAdmin(v); msg(`${u} rejected`); } catch (e) { msg(e.message, true); } };
    });
  }

  if (tab === "users") {
    const addForm = `<details class="panel" id="addUser" ${users.filter(u => u.status !== "PENDING").length <= 1 ? "open" : ""}><summary style="font-size:15px;color:var(--ink);font-weight:600;margin:0">+ Add a user</summary>
      <div class="stagecfg" style="grid-template-columns:repeat(4,1fr);gap:4px 14px;margin-top:8px">
        <div><label class="f">Username</label><input id="nuU" placeholder="e.g. j.reyes" autocomplete="off"></div><div><label class="f">Name</label><input id="nuN" placeholder="Jordan Reyes"></div>
        <div><label class="f">Email</label><input id="nuE" type="email" placeholder="j.reyes@company.com"></div><div><label class="f">Department</label><input id="nuD" placeholder="Contracts"></div></div>
      <label class="f" style="font-size:12px;color:var(--ink2);margin-top:10px;display:block">Groups (which screens)</label><div>${groupBoxes([], "nu-g")}</div>
      <label class="f" style="font-size:12px;color:var(--ink2);margin-top:10px;display:block">Clearances (which records)</label>
      <div style="font-size:12px">${LEVELS.map(c => `<label style="display:inline-flex;gap:4px;margin:2px 8px 2px 0"><input type="checkbox" name="nu-c" value="${c}" ${["Public", "Internal"].includes(c) ? "checked" : ""}>${c}</label>`).join("")}
        ${[["cui_trained", "CUI trained"], ["us_person", "US person"], ["org_wide", "Organisation-wide"]].map(([k, l]) => `<label style="display:inline-flex;gap:4px;margin:2px 8px 2px 0"><input type="checkbox" class="nu-${k}">${l}</label>`).join("")}</div>
      <div class="row" style="margin-top:12px"><select id="nuR"><option value="USER">User</option><option value="ADMIN">Administrator</option></select><button id="nuGo">Add user</button>
        <span class="mono" style="color:var(--muted)">They get a temporary password, shown once, and must change it when they first sign in.</span></div></details>`;
    B.innerHTML = addForm + `<p style="color:var(--ink2)">Groups give modules (which screens). Clearances give classifications (which records): CUI also needs <i>CUI trained</i>, ITAR also needs <i>US person</i>. <i>Organisation-wide</i> sees every opportunity and sourcing event, not only those of the user's teams. Administrators get no data access of their own.</p>
      <div class="panel" style="padding:0;overflow:auto"><table><tr><th>User</th><th>Department</th><th>Status</th><th>Role</th><th>Groups</th><th>Clearances</th><th>Last sign-in</th><th></th></tr>
      ${users.filter(u => u.status !== "PENDING").map(u => `<tr data-u="${esc(u.username)}"><td><b>${esc(u.username)}</b><div style="color:var(--muted);font-size:12px">${esc(u.email)}</div></td>
        <td>${esc(u.department)}</td><td><span class="tag ${STATUS[u.status] || ""}">${esc(u.status)}</span>${u.must_change && u.status === "ACTIVE" ? ' <span class="tag warning" title="Signs in with a temporary password and must change it">temporary password</span>' : ""}${u.locked_until && new Date(u.locked_until) > new Date() ? ' <span class="tag critical">LOCKED</span>' : ""}</td>
        <td><select class="role" ${u.status === "REJECTED" ? "disabled" : ""}><option ${u.role === "USER" ? "selected" : ""} value="USER">User</option><option ${u.role === "ADMIN" ? "selected" : ""} value="ADMIN">Administrator</option></select></td>
        <td style="min-width:220px">${groupBoxes(u.groups || [], "g-" + u.username)}</td>
        <td style="min-width:240px;font-size:12px">${LEVELS.map(c => `<label style="display:inline-flex;gap:4px;margin:2px 8px 2px 0"><input type="checkbox" name="c-${esc(u.username)}" value="${c}" ${(u.clearances || []).includes(c) ? "checked" : ""}>${c}</label>`).join("")}<br>
          ${[["cui_trained", "CUI trained"], ["us_person", "US person"], ["org_wide", "Organisation-wide"]].map(([k, l]) => `<label style="display:inline-flex;gap:4px;margin:2px 8px 2px 0"><input type="checkbox" class="${k}" ${u[k] ? "checked" : ""}>${l}</label>`).join("")}</td>
        <td>${u.last_login ? new Date(u.last_login).toLocaleString() : "never"}</td>
        <td style="white-space:nowrap"><button class="plain save" style="padding:3px 8px;font-size:10px">Save</button>
          ${u.status === "ACTIVE" ? `<button class="plain dis" style="padding:3px 8px;font-size:10px;color:var(--critical)">Disable</button>` : u.status === "DISABLED" || u.status === "REJECTED" ? `<button class="plain ena" style="padding:3px 8px;font-size:10px">Enable</button>` : ""}
          <button class="plain code" style="padding:3px 8px;font-size:10px" title="Issue a one-time code to reset their password">Reset password</button></td></tr>`).join("")}</table></div>`;
    $("#nuGo").onclick = async () => {
      const body = {username: $("#nuU").value.trim(), display_name: $("#nuN").value.trim(), email: $("#nuE").value.trim(), department: $("#nuD").value.trim(),
        role: $("#nuR").value, groups: [...B.querySelectorAll('input[name="nu-g"]:checked')].map(x => x.value),
        clearances: [...B.querySelectorAll('input[name="nu-c"]:checked')].map(x => x.value),
        cui_trained: B.querySelector(".nu-cui_trained").checked, us_person: B.querySelector(".nu-us_person").checked, org_wide: B.querySelector(".nu-org_wide").checked};
      try { const r = await send("/api/admin/users", "POST", body); await viewAdmin(v);
        $("#aMsg").innerHTML = `<div class="panel" style="border-color:var(--accent)"><b>${esc(r.username)} added.</b> Temporary password: <span class="mono" style="font-size:20px;letter-spacing:.08em;user-select:all;color:var(--ink)">${esc(r.temporary_password)}</span>
          <p style="margin:6px 0 0;color:var(--ink2)">Give it to them in person or by phone. They sign in with it and must choose their own password straight away. It is not shown again (issue a reset code if it is lost).</p></div>`;
        window.scrollTo(0, 0); } catch (e) { msg(e.message, true); } };
    B.querySelectorAll("tr[data-u]").forEach(tr => {
      const u = tr.dataset.u, patch = async body => { try { await send(`/api/admin/users/${encodeURIComponent(u)}`, "PATCH", body); await viewAdmin(v); msg(`${u} updated`); } catch (e) { msg(e.message, true); } };
      tr.querySelector(".save").onclick = () => patch({role: tr.querySelector(".role").value, groups: [...tr.querySelectorAll(`input[name="g-${CSS.escape(u)}"]:checked`)].map(x => x.value),
        clearances: [...tr.querySelectorAll(`input[name="c-${CSS.escape(u)}"]:checked`)].map(x => x.value),
        cui_trained: tr.querySelector(".cui_trained").checked, us_person: tr.querySelector(".us_person").checked, org_wide: tr.querySelector(".org_wide").checked});
      const d = tr.querySelector(".dis"), e = tr.querySelector(".ena");
      if (d) d.onclick = () => confirm(`Disable ${u}? Their sessions end now.`) && patch({status: "DISABLED"});
      if (e) e.onclick = () => patch({status: "ACTIVE"});
      tr.querySelector(".code").onclick = () => issueCode(u);
    });
  }

  if (tab === "teams") {
    const T = await api("/api/admin/teams");
    const line = t => (t.members || []).map(m => `${m.username}:${m.role}`).join(", ");
    B.innerHTML = `<p style="color:var(--ink2)">A record scoped to an opportunity or sourcing event is visible only to its team (and to organisation-wide users). Role <b>opener</b> may open a sealed sourcing event after its opening time. Every change is audited. Members are written <span class="mono">username:role</span>, separated by commas.</p>
      <div class="panel" style="padding:0;overflow:auto"><table><tr><th>Kind</th><th>Opportunity / event</th><th>Members</th><th>Changed</th><th></th></tr>
      ${T.map(t => `<tr data-k="${esc(t.kind)}" data-id="${esc(t.scope_id)}"><td>${esc(t.kind.replace("_", " "))}</td><td class="mono">${esc(t.scope_id)}</td>
        <td><input class="mem" value="${esc(line(t))}" style="width:100%;min-width:320px"></td><td style="font-size:12px">${esc(t.updated_by)}<br>${dt(t.updated_at)}</td>
        <td><button class="plain save" style="padding:3px 8px;font-size:10px">Save</button></td></tr>`).join("") || '<tr><td colspan=5 class="empty">No teams yet</td></tr>'}</table></div>
      <div class="panel"><h2 class="mono">New team</h2><div class="row"><select id="tk"><option value="opportunity">Opportunity</option><option value="sourcing_event">Sourcing event</option></select>
        <input id="tid" placeholder="e.g. OPP-2026-0147"><input id="tm" placeholder="bid.manager:owner, engineer.one:engineering" style="flex:1"><button id="tadd">Save team</button></div></div>`;
    const parse = txt => txt.split(",").map(x => x.trim()).filter(Boolean).map(x => { const [username, role] = x.split(":"); return {username: username.trim(), role: (role || "member").trim()}; });
    const save = async (kind, id, txt) => { try { await send(`/api/admin/teams/${kind}/${encodeURIComponent(id)}`, "PUT", {members: parse(txt)}); await viewAdmin(v); msg(`Team for ${id} saved`); } catch (e) { msg(e.message, true); } };
    B.querySelectorAll("tr[data-k]").forEach(tr => tr.querySelector(".save").onclick = () => save(tr.dataset.k, tr.dataset.id, tr.querySelector(".mem").value));
    $("#tadd").onclick = () => $("#tid").value.trim() && save($("#tk").value, $("#tid").value.trim(), $("#tm").value);
  }

  if (tab === "groups") {
    const mods = gr.modules;
    B.innerHTML = `<p style="color:var(--ink2)">A user sees the modules of all their groups. Administrators see everything and the admin console. Access is enforced on the server, not only hidden in the menu.</p>
      <div class="panel" style="padding:0;overflow:auto"><table><tr><th>Group</th><th class="n">Members</th>${Object.values(mods).map(l => `<th style="font-size:11px">${esc(l)}</th>`).join("")}<th></th></tr>
      ${gr.groups.map(g => `<tr data-g="${esc(g.name)}"><td><b>${esc(g.name)}</b><div style="color:var(--muted);font-size:12px">${esc(g.description)}</div></td><td class="n">${g.members}</td>
        ${Object.keys(mods).map(m => `<td style="text-align:center"><input type="checkbox" value="${m}" aria-label="${esc(g.name)}: ${esc(mods[m])}" ${g.modules.includes(m) ? "checked" : ""}></td>`).join("")}
        <td style="white-space:nowrap"><button class="plain save" style="padding:3px 8px;font-size:10px">Save</button>${g.members ? "" : ` <button class="plain del" style="padding:3px 8px;font-size:10px;color:var(--critical)">Delete</button>`}</td></tr>`).join("")}</table></div>
      <div class="panel"><h2 class="mono">New group</h2><div class="row"><input id="ng" placeholder="Group name"><input id="nd" placeholder="Description" style="flex:1"><button id="nadd">Create</button></div></div>`;
    B.querySelectorAll("tr[data-g]").forEach(tr => {
      const g = tr.dataset.g, cur = gr.groups.find(x => x.name === g);
      tr.querySelector(".save").onclick = async () => { try { await send(`/api/admin/groups/${encodeURIComponent(g)}`, "PUT", {description: cur.description, modules: [...tr.querySelectorAll("input:checked")].map(x => x.value)}); await viewAdmin(v); msg(`${g} saved`); } catch (e) { msg(e.message, true); } };
      const d = tr.querySelector(".del"); if (d) d.onclick = async () => { if (!confirm(`Delete group ${g}?`)) return; try { await send(`/api/admin/groups/${encodeURIComponent(g)}`, "DELETE"); await viewAdmin(v); msg(`${g} deleted`); } catch (e) { msg(e.message, true); } };
    });
    $("#nadd").onclick = async () => { const n = $("#ng").value.trim(); if (!n) return; try { await send(`/api/admin/groups/${encodeURIComponent(n)}`, "PUT", {description: $("#nd").value, modules: []}); await viewAdmin(v); msg(`${n} created: tick its modules and save`); } catch (e) { msg(e.message, true); } };
  }

  if (tab === "resets") {
    B.innerHTML = `<p style="color:var(--ink2)">Check that the request is genuine (for example by phone), then issue a one-time code and give it to the user. Codes are valid for 24 hours and work once. The app sends no email.</p>` +
      (resets.length ? `<div class="panel" style="padding:0"><table><tr><th>User</th><th>Requested</th><th>Status</th><th></th></tr>${resets.map(r => `<tr><td><b>${esc(r.username)}</b></td><td>${r.requested_at ? new Date(r.requested_at).toLocaleString() : "—"}</td>
        <td>${r.status === "ISSUED" ? `code issued by ${esc(r.issued_by)}, expires ${new Date(r.expires_at).toLocaleString()}` : "waiting"}</td><td><button class="plain" data-code="${esc(r.username)}" style="padding:3px 8px;font-size:10px">${r.status === "ISSUED" ? "Issue new code" : "Issue code"}</button></td></tr>`).join("")}</table></div>`
        : '<p class="empty">No reset requests.</p>');
    B.querySelectorAll("[data-code]").forEach(b => b.onclick = () => issueCode(b.dataset.code));
  }

  if (tab === "log") {
    const L = await api("/api/admin/sign-in-log");
    B.innerHTML = `<div class="panel" style="padding:0;overflow:auto"><table><tr><th>When</th><th>Event</th><th>User</th><th>Result</th><th>Detail</th><th>From</th></tr>
      ${L.map(x => `<tr><td>${new Date(x.at).toLocaleString()}</td><td>${esc(x.event.replaceAll("_", " "))}</td><td>${esc(x.username)}</td>
        <td>${x.ok ? '<span class="tag good">OK</span>' : '<span class="tag critical">FAILED</span>'}</td><td>${esc(x.detail)}</td><td style="font-size:11px;color:var(--muted)">${esc(x.ip)}</td></tr>`).join("") || '<tr><td colspan=6 class="empty">No events</td></tr>'}</table></div>`;
  }

  if (tab === "modules") {
    const P = await api("/api/packs");
    B.innerHTML = `<div class="panel"><h2 class="mono">Packs</h2>
      <p style="color:var(--ink2);margin-top:0">The Pioneer core pack is always on. A pack adds an industry's fields and names (Defense: NSN, CAGE, FAR / DFARS, ITAR; Commercial: commercial names) and its AI and retention settings. Enabling a pack can't be undone from here.</p>
      <table><tr><th>Pack</th><th>Adds</th><th>Status</th><th></th></tr>
      ${P.map(p => `<tr><td><b>${esc(p.name)}</b><div style="font-size:12px;color:var(--muted)">${esc(p.description)}</div></td>
        <td style="font-size:12px">${p.entities.length ? p.entities.length + " entities" : ""}${p.extends.length ? (p.entities.length ? "; " : "") + p.extends.map(x => `${esc(x.name)}: ${x.fields.map(esc).join(", ")}`).join("; ") : ""}</td>
        <td>${p.enabled ? `<span class="tag good">ENABLED</span><div style="font-size:11px;color:var(--muted)">${esc(p.enabled_by)} · ${new Date(p.enabled_at).toLocaleDateString()}</div>` : '<span class="tag">off</span>'}</td>
        <td>${p.enabled ? "" : `<button class="ghost" data-pack="${esc(p.id)}">Enable</button>`}</td></tr>`).join("")}</table></div>
      <div class="panel"><h2 class="mono">Demo data</h2><p style="color:var(--ink2);margin-top:0">Loads the fictional data set (Northfield Precision Works, its customers, 90 RFQs, the worked bracket example, four sealed sourcing events with supplier quotes) through the normal ingestion path.</p>
        <button id="demo">Load demo data</button></div>`;
    B.querySelectorAll("[data-pack]").forEach(b => b.onclick = async () => {
      if (!confirm("Enable this pack? It adds its fields and names.")) return;
      try { await send(`/api/packs/${b.dataset.pack}/enable`, "POST", {user: ME.username || "admin"}); await viewAdmin(v); msg("Pack enabled"); }
      catch (e) { msg(e.message, true); } });
    $("#demo").onclick = async () => { const b = $("#demo"); b.disabled = true; b.textContent = "Loading…";
      try { const j = await send("/api/admin/demo-data", "POST", {user: ME.username || "admin"}); msg(`Demo data loaded: ${j.records} records from ${j.files} files`); }
      catch (e) { msg(e.message, true); } b.disabled = false; b.textContent = "Load demo data"; };
  }

  if (tab === "alerts") {
    const R = await api("/api/admin/alert-rules"), r = R.rules, ch = R.channels;
    const box = (name, val, on) => `<label style="display:inline-flex;gap:4px;margin:2px 12px 2px 0;font-size:13px"><input type="checkbox" name="${name}" value="${esc(val)}" ${on ? "checked" : ""}>${esc(val)}</label>`;
    const num = (name, label, help) => `<label style="display:block;margin:8px 0"><span class="mono" style="font-size:11px">${label}</span><br><input name="${name}" type="number" min="0" step="1" value="${r[name]}" style="width:90px"> <span style="color:var(--muted);font-size:12px">${help}</span></label>`;
    B.innerHTML = `<form id="arForm"><div class="split"><div class="panel"><h2 class="mono">What raises an alert</h2>
        <p style="color:var(--ink2);font-size:13px">Phase 1: data quality and AI safeguards. The bid rules (deadlines, late stages, quote validity, awaiting approval) come in Phase 4.</p>
        <p class="mono" style="font-size:11px;margin:12px 0 4px">Categories switched on</p>${R.categories.map(x => box("categories", x, r.categories[x])).join("<br>")}</div>
      <div class="panel"><h2 class="mono">Notifications</h2>
        <p style="margin-top:0">Teams or Slack webhook: ${ch.webhook ? '<span class="tag good">CONFIGURED</span>' : '<span class="tag">NOT SET</span>'}<br>Email: ${ch.email ? '<span class="tag good">CONFIGURED</span>' : '<span class="tag">NOT SET</span>'}</p>
        <p style="color:var(--ink2);font-size:13px">Channels are set on the server, not here, because they hold secrets: <code>ALERT_WEBHOOK_URL</code> (a Teams or Slack incoming webhook), or <code>SMTP_HOST</code>, <code>SMTP_PORT</code>, <code>SMTP_USER</code>, <code>SMTP_PASSWORD</code>, <code>ALERT_EMAIL_FROM</code>, <code>ALERT_EMAIL_TO</code>. Optional: <code>PIONEER_PUBLIC_URL</code> for the link in messages, <code>ALERT_CHECK_MINUTES</code> (default 15).</p>
        <p class="mono" style="font-size:11px;margin:12px 0 4px">Notify on new alerts at these levels</p>${["critical", "warning", "info"].map(x => box("notify_levels", x, r.notify_levels.includes(x))).join("")}
        <div class="row" style="margin-top:14px"><button type="button" class="plain" id="arTest" ${ch.webhook || ch.email ? "" : "disabled"}>Send a test message</button><button type="button" class="plain" id="arNow" ${ch.webhook || ch.email ? "" : "disabled"}>Send new alerts now</button></div></div></div>
      <button>Save alert rules</button></form>`;
    const f = $("#arForm"), checked = n => [...f.querySelectorAll(`input[name="${n}"]:checked`)].map(x => x.value);
    f.onsubmit = async e => { e.preventDefault();
      const body = {notify_levels: checked("notify_levels"),
                    categories: Object.fromEntries(R.categories.map(x => [x, checked("categories").includes(x)]))};
      try { await send("/api/admin/alert-rules", "PUT", body); msg("Alert rules saved"); loadAlerts && loadAlerts(); } catch (err) { msg(err.message, true); } };
    const fire = async test => { try { const j = await send("/api/admin/alerts/notify", "POST", {test});
      const res = Object.entries(j.sent || {}).map(([k, v]) => `${k}: ${v === true ? "sent" : v}`).join(", ");
      msg(test ? `Test: ${res || j.detail}` : `${j.alerts} new alert(s); ${res || j.detail || "nothing new to send"}`, Object.values(j.sent || {}).some(v => v !== true)); } catch (err) { msg(err.message, true); } };
    $("#arTest").onclick = () => fire(true); $("#arNow").onclick = () => fire(false);
  }

  async function issueCode(u) {
    if (!confirm(`Issue a one-time password reset code for ${u}? Any earlier code stops working.`)) return;
    try { const r = await send(`/api/admin/users/${encodeURIComponent(u)}/reset-code`, "POST");
      $("#aMsg").innerHTML = `<div class="panel" style="border-color:var(--accent)"><b>Reset code for ${esc(u)}:</b> <span class="mono" style="font-size:20px;letter-spacing:.15em;user-select:all">${esc(r.code)}</span>
        <p style="margin:6px 0 0;color:var(--ink2)">Give it to the user in person or by phone. They enter it on the sign-in page under <b>Forgot password?</b>. Valid ${r.expires_in_hours} hours, once. It is not shown again.</p></div>`;
      window.scrollTo(0, 0);
    } catch (e) { msg(e.message, true); }
  }
}

async function viewAccount(v) {
  v.innerHTML = head("MY ACCOUNT", `${esc(ME.username || "sign-in off")} · ${esc(ME.role || "")}`) +
    (ME.must_change ? `<div class="panel" style="border-color:var(--warning)"><b>Choose your own password before you continue: you signed in with a temporary one.</b></div>` : "") +
    `<div class="split"><div class="panel"><h2 class="mono">Change password</h2>
      <form id="cp"><label class="mono" for="c0">Current password</label><input id="c0" type="password" autocomplete="current-password" style="width:100%">
      <label class="mono" for="c1" style="display:block;margin-top:8px">New password</label><input id="c1" type="password" autocomplete="new-password" style="width:100%">
      <label class="mono" for="c2" style="display:block;margin-top:8px">Confirm new password</label><input id="c2" type="password" autocomplete="new-password" style="width:100%">
      <p style="color:var(--muted);font-size:12px">At least 10 characters, with letters and digits.</p><button>Change password</button><div id="cpMsg"></div></form></div>
    <div class="panel"><h2 class="mono">Access</h2><p><b>Groups:</b> ${esc((ME.groups || []).join(", ") || "—")}</p>
      <p><b>Clearances:</b> ${esc((ME.clearances || []).join(", ") || "—")}${ME.cui_trained ? " · CUI trained" : ""}${ME.us_person ? " · US person" : ""}${ME.org_wide ? " · organisation-wide" : ""}</p>
      <p><b>Modules:</b></p><ul>${(ME.modules || []).map(m => `<li>${esc((ME.module_labels || {})[m] || (m === "admin" ? "Admin console" : m))}</li>`).join("")}</ul></div></div>`;
  $("#cp").onsubmit = async e => { e.preventDefault();
    if ($("#c1").value !== $("#c2").value) { $("#cpMsg").innerHTML = '<p style="color:var(--critical)">The passwords don’t match</p>'; return; }
    try { await send("/api/auth/change-passcode", "POST", {current: $("#c0").value, passcode: $("#c1").value}); ME.must_change = false;
      $("#cpMsg").innerHTML = '<p style="color:var(--good)">✓ Password changed. You can now use every screen your access allows.</p>'; e.target.reset(); }
    catch (err) { $("#cpMsg").innerHTML = `<p style="color:var(--critical)">${esc(err.message)}</p>`; } };
}

window.ADMIN_VIEWS = {admin: viewAdmin, account: viewAccount};
})();
