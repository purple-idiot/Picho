/* PH-10.3.1 customer ticket centre and operator service desk. */
(() => {
  const ticketToken = () => sessionStorage.getItem("picho.operator.token");
  const ticketEsc = value => String(value ?? "").replace(/[&<>"']/g, c =>
    ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
  const ticketDate = value => value ? new Date(value).toLocaleString() : "—";
  let selectedTicket = null;
  let ticketRenderSequence = 0;
  async function ticketApi(path, options = {}) {
    const headers = new Headers(options.headers || {});
    if (ticketToken()) headers.set("Authorization", "Bearer " + ticketToken());
    if (options.body && !headers.has("Content-Type")) headers.set("Content-Type", "application/json");
    const response = await fetch(path, {...options, headers});
    const data = response.status === 204 ? null : await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data?.detail || ("Request failed (" + response.status + ")"));
    return data;
  }
  function ticketMessage(message, error = false) {
    const node = document.getElementById("ticket-feedback");
    if (node) { node.textContent = message; node.style.color = error ? "#c0525b" : "#278765"; }
  }
  function ticketNav() {
    if (typeof adminNav !== "undefined" && !adminNav.some(x => x.page === "tickets")) {
      adminNav.push({section:"SUPPORT"}, {page:"tickets",icon:"✉",label:"Support tickets"});
    }
    if (typeof customerNav !== "undefined" && !customerNav.some(x => x.page === "tickets")) {
      customerNav.push({section:"SUPPORT"}, {page:"tickets",icon:"✉",label:"Support tickets"});
    }
  }
  function ticketRepliesMarkup(ticket) {
    const replies = ticket.replies || [];
    if (!replies.length) return '<div class="empty"><h3>No replies yet</h3><p>Send a message to continue this support request.</p></div>';
    return '<div class="quick-list">' + replies.map(reply =>
      '<div class="quick-row" style="display:block"><div style="display:flex;justify-content:space-between;gap:10px"><b>' +
      ticketEsc(reply.author_role === "operator" ? "Picho Support" : reply.author_email) +
      (reply.internal_note ? ' <span class="status pending">Internal note</span>' : '') +
      '</b><small>' + ticketEsc(ticketDate(reply.created_at)) + '</small></div><p style="white-space:pre-wrap;line-height:1.6">' +
      ticketEsc(reply.body) + '</p></div>').join("") + '</div>';
  }
  async function ticketDetail(id) {
    selectedTicket = id;
    await renderTickets();
  }
  async function renderTickets() {
    if (state.page !== "tickets") { ticketRenderSequence += 1; return; }
    const isAdmin = state.mode === "admin";
    const renderSequence = ++ticketRenderSequence;
    const isCurrent = () => renderSequence === ticketRenderSequence &&
      state.page === "tickets" && state.mode === (isAdmin ? "admin" : "customer");
    document.getElementById("crumb").textContent = "Support tickets";
    document.getElementById("page-title").textContent = isAdmin ? "Support desk" : "Support";
    document.getElementById("page-description").textContent = isAdmin
      ? "Review customer requests, manage ownership and respond to support issues."
      : "Create a support request and follow every reply from Picho Support.";
    document.getElementById("eyebrow").textContent = isAdmin ? "PLATFORM OPERATIONS" : "CUSTOMER WORKSPACE";
    document.getElementById("navigation").innerHTML = navMarkup();
    document.getElementById("heading-actions").innerHTML = '<button class="btn" id="ticket-refresh">Refresh</button>';
    const host = document.getElementById("page-content");
    host.innerHTML = '<div class="panel"><div class="panel-head"><div><div class="panel-title">Loading support tickets…</div></div></div></div>';
    try {
      const rows = await ticketApi(isAdmin ? "/api/v1/admin/tickets" : "/api/v1/customer/tickets");
      if (!isCurrent()) return;
      let list = '<div class="panel"><div class="panel-head"><div><div class="panel-title">' +
        (isAdmin ? "All customer tickets" : "Your support requests") +
        '</div><div class="panel-sub">' + rows.length + ' ticket(s)</div></div></div>';
      list += rows.length ? '<div class="table-wrap"><table><thead><tr><th>SUBJECT</th>' +
        (isAdmin ? '<th>CUSTOMER / WORKSPACE</th>' : '') +
        '<th>PRIORITY</th><th>STATUS</th><th>UPDATED</th><th></th></tr></thead><tbody>' +
        rows.map(t => '<tr><td><strong>' + ticketEsc(t.subject) + '</strong><br><small>' + ticketEsc(t.category) +
          '</small></td>' + (isAdmin ? '<td>' + ticketEsc(t.created_by_email) + '<br><small>' + ticketEsc(t.tenant_name || t.tenant_slug || "") + '</small></td>' : '') +
          '<td>' + ticketEsc(t.priority) + '</td><td><span class="status ' + (["resolved","closed"].includes(t.status) ? "" : "pending") + '">' + ticketEsc(t.status.replaceAll("_"," ")) +
          '</span></td><td>' + ticketEsc(ticketDate(t.last_activity_at)) + '</td><td><button class="btn" data-ticket-open="' + ticketEsc(t.id) + '">Open</button></td></tr>').join("") +
        '</tbody></table></div>' : '<div class="empty"><h3>No support tickets yet</h3><p>' +
        (isAdmin ? "Customer requests will appear here." : "If you need help, create a support ticket below.") + '</p></div>';
      list += '</div>';
      let createForm = '';
      if (!isAdmin) {
        createForm = '<div class="panel"><div class="panel-head"><div><div class="panel-title">Create a support ticket</div><div class="panel-sub">Describe the issue and our team will respond here.</div></div></div>' +
          '<form id="ticket-create-form" class="form-row" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:12px">' +
          '<div class="field"><label for="ticket-subject">Subject</label><input id="ticket-subject" minlength="5" maxlength="160" required placeholder="Briefly describe the issue"></div>' +
          '<div class="field"><label for="ticket-category">Category</label><select id="ticket-category"><option value="technical">Technical</option><option value="website">Website</option><option value="domain">Domain</option><option value="billing">Billing</option><option value="account">Account</option><option value="other">Other</option></select></div>' +
          '<div class="field"><label for="ticket-priority">Priority</label><select id="ticket-priority"><option value="low">Low</option><option value="normal" selected>Normal</option><option value="high">High</option></select></div>' +
          '<div class="field" style="grid-column:1/-1"><label for="ticket-body">Describe what happened</label><textarea id="ticket-body" required maxlength="10000" rows="4" style="border:1px solid #dfe5ed;border-radius:6px;padding:10px;font:12px DM Sans"></textarea></div>' +
          '<button class="btn primary" type="submit">Submit ticket</button><p id="ticket-feedback" role="status"></p></form></div>';
      }
      let detail = '';
      if (selectedTicket) {
        const endpoint = isAdmin ? "/api/v1/admin/tickets/" : "/api/v1/customer/tickets/";
        try {
          const t = await ticketApi(endpoint + encodeURIComponent(selectedTicket));
          if (!isCurrent()) return;
          detail = '<div class="panel"><div class="panel-head"><div><div class="panel-title">' + ticketEsc(t.subject) +
            '</div><div class="panel-sub">Ticket ' + ticketEsc(t.id) + ' · ' + ticketEsc(t.created_by_email) +
            ' · ' + ticketEsc(t.category) + '</div></div><button class="btn" id="ticket-back">Back to list</button></div>' +
            '<div class="quick-list"><div class="quick-row"><div><b>Status</b><small>' + ticketEsc(t.status.replaceAll("_"," ")) +
            '</small></div><div><b>Priority</b><small>' + ticketEsc(t.priority) + '</small></div><div><b>Assigned to</b><small>' +
            ticketEsc(t.assigned_to || "Unassigned") + '</small></div></div></div>' + ticketRepliesMarkup(t);
          if (isAdmin) {
            detail += '<form id="ticket-update-form" class="form-row" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr))">' +
              '<div class="field"><label for="ticket-status">Status</label><select id="ticket-status">' +
              ["open","in_progress","waiting_customer","resolved","closed"].map(x => '<option value="' + x + '"' + (t.status === x ? " selected" : "") + '>' + x.replaceAll("_"," ") + '</option>').join("") +
              '</select></div><div class="field"><label for="ticket-admin-priority">Priority</label><select id="ticket-admin-priority">' +
              ["low","normal","high","urgent"].map(x => '<option value="' + x + '"' + (t.priority === x ? " selected" : "") + '>' + x + '</option>').join("") +
              '</select></div><div class="field"><label for="ticket-assignee">Assign to (email)</label><input id="ticket-assignee" type="email" value="' + ticketEsc(t.assigned_to || "") + '" placeholder="support@example.com"></div>' +
              '<button class="btn primary" type="submit">Save ticket</button></form>';
          }
          if (!["resolved","closed"].includes(t.status)) {
            detail += '<form id="ticket-reply-form" class="form-row" style="display:grid;gap:10px">' +
              '<div class="field"><label for="ticket-reply">Your reply</label><textarea id="ticket-reply" rows="4" maxlength="10000" required style="border:1px solid #dfe5ed;border-radius:6px;padding:10px;font:12px DM Sans"></textarea></div>' +
              (isAdmin ? '<label style="font-size:11px"><input type="checkbox" id="ticket-internal"> Add as internal note (not visible to customer)</label>' : '') +
              '<button class="btn primary" type="submit">Send reply</button><p id="ticket-feedback" role="status"></p></form>';
          }
          detail += '</div>';
        } catch (error) {
          detail = '<div class="notice api-error">' + ticketEsc(error.message) + '</div>';
        }
      }
      if (!isCurrent()) return;
      host.innerHTML = detail + list + createForm;
    } catch (error) {
      if (isCurrent()) host.innerHTML = '<div class="notice api-error">' + ticketEsc(error.message) + '</div>';
    }
  }
  const priorRender = window.renderPage;
  window.renderPage = function() {
    priorRender();
    if (state.page === "tickets") renderTickets();
    else ticketRenderSequence += 1;
  };
  ticketNav();
  document.addEventListener("click", event => {
    const open = event.target.closest("[data-ticket-open]");
    if (open) { selectedTicket = open.dataset.ticketOpen; renderTickets(); }
    if (event.target.closest("#ticket-back")) { selectedTicket = null; renderTickets(); }
    if (event.target.closest("#ticket-refresh")) renderTickets();
  });
  document.addEventListener("submit", async event => {
    if (event.target.id === "ticket-create-form") {
      event.preventDefault();
      try {
        const result = await ticketApi("/api/v1/customer/tickets", {method:"POST",body:JSON.stringify({
          subject:document.getElementById("ticket-subject").value,
          category:document.getElementById("ticket-category").value,
          priority:document.getElementById("ticket-priority").value,
          body:document.getElementById("ticket-body").value
        })});
        selectedTicket = result.id;
        renderTickets();
      } catch (error) { ticketMessage(error.message, true); }
    }
    if (event.target.id === "ticket-reply-form") {
      event.preventDefault();
      const isAdmin = state.mode === "admin";
      const path = (isAdmin ? "/api/v1/admin/tickets/" : "/api/v1/customer/tickets/") +
        encodeURIComponent(selectedTicket) + "/replies";
      try {
        await ticketApi(path, {method:"POST",body:JSON.stringify({
          body:document.getElementById("ticket-reply").value,
          ...(isAdmin ? {internal_note:!!document.getElementById("ticket-internal")?.checked} : {})
        })});
        renderTickets();
      } catch (error) { ticketMessage(error.message, true); }
    }
    if (event.target.id === "ticket-update-form") {
      event.preventDefault();
      try {
        await ticketApi("/api/v1/admin/tickets/" + encodeURIComponent(selectedTicket), {method:"PATCH",body:JSON.stringify({
          status:document.getElementById("ticket-status").value,
          priority:document.getElementById("ticket-admin-priority").value,
          assigned_to:document.getElementById("ticket-assignee").value || null
        })});
        renderTickets();
      } catch (error) { ticketMessage(error.message, true); }
    }
  });
})();
