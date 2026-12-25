/* PH-10.3.3 operator notification delivery dashboard. */
(() => {
  const opsToken = () => sessionStorage.getItem("picho.operator.token");
  const esc = value => String(value ?? "").replace(/[&<>"']/g, c =>
    ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
  const date = value => value ? new Date(value).toLocaleString() : "—";
  let currentStatus = "";
  let notificationRenderSequence = 0;
  async function opsApi(path, options = {}) {
    const headers = new Headers(options.headers || {});
    if (opsToken()) headers.set("Authorization", "Bearer " + opsToken());
    const response = await fetch(path, {...options, headers});
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data?.detail || ("Request failed (" + response.status + ")"));
    return data;
  }
  function addOpsNav() {
    if (typeof adminNav !== "undefined" && !adminNav.some(x => x.page === "notifications")) {
      adminNav.push({section:"SUPPORT"}, {page:"notifications",icon:"↗",label:"Email delivery"});
    }
  }
  async function renderNotifications() {
    if (state.page !== "notifications" || state.mode !== "admin") { notificationRenderSequence += 1; return; }
    const renderSequence = ++notificationRenderSequence;
    const isCurrent = () => renderSequence === notificationRenderSequence && state.page === "notifications" && state.mode === "admin";
    document.getElementById("crumb").textContent = "Email delivery";
    document.getElementById("page-title").textContent = "Support email delivery";
    document.getElementById("page-description").textContent =
      "Monitor notification delivery, inspect failures and retry dead-letter events.";
    document.getElementById("eyebrow").textContent = "PLATFORM OPERATIONS";
    document.getElementById("navigation").innerHTML = navMarkup();
    document.getElementById("heading-actions").innerHTML =
      '<button class="btn" id="notification-refresh">Refresh</button>';
    const host = document.getElementById("page-content");
    host.innerHTML = '<div class="panel"><div class="panel-title">Loading delivery status…</div></div>';
    try {
      const [summary, rows] = await Promise.all([
        opsApi("/api/v1/admin/support/notifications/summary"),
        opsApi("/api/v1/admin/support/notifications?limit=50&offset=0" + (currentStatus ? "&status=" + encodeURIComponent(currentStatus) : ""))
      ]);
      if (!isCurrent()) return;
      const cards = ["pending","processing","sent","dead"].map(key =>
        '<div class="panel"><div class="panel-sub">' + key.toUpperCase() +
        '</div><div style="font-size:28px;font-weight:700;margin-top:8px">' +
        esc(summary[key] || 0) + '</div></div>').join("");
      const table = rows.length ? '<div class="table-wrap"><table><thead><tr>' +
        '<th>EVENT</th><th>RECIPIENT</th><th>STATUS</th><th>ATTEMPTS</th>' +
        '<th>LAST ERROR</th><th>CREATED</th><th></th></tr></thead><tbody>' +
        rows.map(row => '<tr><td><strong>' + esc(row.event_type.replaceAll("_"," ")) +
          '</strong><br><small>' + esc(row.ticket_id) + '</small></td><td>' +
          esc(row.recipient_email || row.recipient_kind) + '</td><td><span class="status ' +
          (row.status === "dead" ? "pending" : "") + '">' + esc(row.status) +
          '</span></td><td>' + esc(row.attempts) + '</td><td style="max-width:260px;white-space:normal">' +
          esc(row.last_error || "—") + '</td><td>' + esc(date(row.created_at)) +
          '</td><td>' + (row.status === "dead" ?
            '<button class="btn" data-notification-retry="' + esc(row.id) + '">Retry</button>' : "—") +
          '</td></tr>').join("") + '</tbody></table></div>' :
          '<div class="empty"><h3>No notification events</h3><p>New support email events will appear here.</p></div>';
      host.innerHTML = '<div class="grid" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px">' +
        cards + '</div><div class="panel"><div class="panel-head"><div><div class="panel-title">Recent notification events</div>' +
        '<div class="panel-sub">Latest 50 events · message content is not displayed</div></div>' +
        '<select id="notification-status-filter" aria-label="Filter notification status">' +
        ['','pending','processing','sent','dead'].map(x => '<option value="' + x + '"' + (currentStatus === x ? ' selected' : '') + '>' + (x || 'All statuses') + '</option>').join('') +
        '</select></div>' +
        table + '<p id="notification-feedback" role="status" style="padding:12px"></p></div>';
    } catch (error) {
      if (isCurrent()) host.innerHTML = '<div class="notice api-error">' + esc(error.message) + '</div>';
    }
  }
  const priorRender = window.renderPage;
  window.renderPage = function() {
    priorRender();
    if (state.page === "notifications" && state.mode === "admin") renderNotifications();
    else notificationRenderSequence += 1;
  };
  addOpsNav();
  document.addEventListener("change", event => {
    if (event.target.id === "notification-status-filter") { currentStatus = event.target.value; renderNotifications(); }
  });
  document.addEventListener("click", async event => {
    if (event.target.closest("#notification-refresh")) renderNotifications();
    const retry = event.target.closest("[data-notification-retry]");
    if (retry) {
      retry.disabled = true;
      try {
        await opsApi("/api/v1/admin/support/notifications/" +
          encodeURIComponent(retry.dataset.notificationRetry) + "/retry", {method:"POST"});
        renderNotifications();
      } catch (error) {
        const feedback = document.getElementById("notification-feedback");
        if (feedback) feedback.textContent = error.message;
        retry.disabled = false;
      }
    }
  });
})();
