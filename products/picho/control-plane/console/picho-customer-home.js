/* Picho customer home: live workspace summary and next actions. */
(() => {
  window.PICHO_CUSTOMER_HOME = true;
  const esc = value => String(value ?? "").replace(/[&<>"']/g, c =>
    ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
  const date = value => value ? new Date(value).toLocaleDateString() : "—";
  let customerHomeRenderSequence = 0;
  const api = async path => {
    const headers = new Headers();
    const token = sessionStorage.getItem("picho.operator.token");
    if (token) headers.set("Authorization", "Bearer " + token);
    const response = await fetch(path, {headers});
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data?.detail || ("Request failed (" + response.status + ")"));
    return data;
  };
  async function renderCustomerHome() {
    if (state.mode !== "customer" || state.page !== "overview") { customerHomeRenderSequence += 1; return; }
    const renderSequence = ++customerHomeRenderSequence;
    const isCurrent = () => renderSequence === customerHomeRenderSequence && state.mode === "customer" && state.page === "overview";
    const host = document.getElementById("page-content");
    if (!host) return;
    host.innerHTML = '<div class="panel"><div class="panel-head"><div class="panel-title">Loading your workspace…</div></div></div>';
    const results = await Promise.allSettled([
      api("/api/v1/customer/workspace"),
      api("/api/v1/customer/sites"),
      api("/api/v1/customer/domains"),
      api("/api/v1/customer/tickets"),
      api("/api/v1/customer/domain-connections")
    ]);
    if (!isCurrent()) return;
    const [workspaceResult, sitesResult, domainsResult, ticketsResult, connectionsResult] = results;
    const workspace = workspaceResult.status === "fulfilled" ? workspaceResult.value : {};
    const sites = sitesResult.status === "fulfilled" ? sitesResult.value : [];
    const domains = domainsResult.status === "fulfilled" ? domainsResult.value : [];
    const tickets = ticketsResult.status === "fulfilled" ? ticketsResult.value : [];
    const managedDomains = connectionsResult.status === "fulfilled" ? connectionsResult.value : [];
    const errors = results.filter(x => x.status === "rejected").map(x => x.reason.message);
    const openTickets = tickets.filter(t => !["resolved","closed"].includes(t.status));
    // Both legacy website-domain verification and the current NS/TXT
    // connection lifecycle represent the same customer-owned domain inventory.
    // In the connection model, "active" means ownership/delegation verified.
    const domainInventory = [...new Map([
      ...domains.map(d => [String(d.hostname).toLowerCase(), {...d, ownership_status: d.status}]),
      ...managedDomains.filter(d => d.status === "active").map(d => [
        String(d.hostname).toLowerCase(),
        {hostname: d.hostname, site_name: d.site_id ? (sites.find(s => String(s.id) === String(d.site_id))?.name || "Website") : "Not attached",
         status: "verified", ownership_status: "verified", connection_type: d.connection_type}
      ])
    ]).values()];
    const verifiedDomains = domainInventory.filter(d => d.ownership_status === "verified" || d.status === "verified");
    const publicationResults = await Promise.allSettled(sites.map(s => api("/api/v1/customer/sites/" + encodeURIComponent(s.id) + "/publications")));
    if (!isCurrent()) return;
    const liveSites = publicationResults.filter(x => x.status === "fulfilled" && x.value.some(p => p.is_live)).length;
    const card = (label,value,note,icon) =>
      '<div class="stat"><div class="stat-head"><span>' + label + '</span><span class="stat-icon">' + icon +
      '</span></div><div class="stat-value">' + esc(value) + '</div><div class="stat-note">' + note + '</div></div>';
    const siteRows = sites.length ? '<div class="table-wrap"><table><thead><tr><th>WEBSITE</th><th>PLAN</th><th>STATUS</th><th>CREATED</th><th></th></tr></thead><tbody>' +
      sites.slice(0,5).map(s => '<tr><td><strong>' + esc(s.name) + '</strong><br><small>' + esc(s.slug) +
        '</small></td><td>' + esc(s.plan) + '</td><td>' + esc(s.status) + '</td><td>' + esc(date(s.created_at)) +
        '</td><td><button class="btn" data-customer-page="releases">Releases</button></td></tr>').join("") +
      '</tbody></table></div>' : '<div class="empty"><h3>Your first website starts here</h3><p>Create a website project, upload a ZIP release, then publish it.</p><button class="btn primary" data-customer-page="sites">Create website</button></div>';
    const ticketRows = tickets.length ? '<div class="quick-list">' + tickets.slice(0,4).map(t =>
      '<div class="quick-row"><div><b>' + esc(t.subject) + '</b><small>' + esc(t.category) + ' · ' +
      esc(t.status.replaceAll("_"," ")) + ' · ' + esc(date(t.last_activity_at)) +
      '</small></div><button class="btn" data-customer-page="tickets">Open support</button></div>').join("") +
      '</div>' : '<div class="empty"><h3>No support requests</h3><p>Our support team is available through your customer portal.</p><button class="btn" data-customer-page="tickets">Contact support</button></div>';
    const domainRows = domainInventory.length ? '<div class="quick-list">' + domainInventory.slice(0,4).map(d =>
      '<div class="quick-row"><div><b>' + esc(d.hostname) + '</b><small>' + esc(d.site_name || "Not attached") +
      (d.connection_type ? ' · ' + esc(d.connection_type.toUpperCase()) : '') +
      '</small></div><span class="status ' + (d.status === "verified" ? "" : "pending") + '">' +
      esc(d.status === "active" ? "verified" : d.status) + '</span></div>').join("") + '</div>' :
      '<div class="empty"><h3>No domains connected</h3><p>Add a custom domain and verify its DNS ownership.</p><button class="btn" data-customer-page="domains">Connect domain</button></div>';
    const managedDomainRows = managedDomains.length ? '<div class="quick-list">' + managedDomains.map(d =>
      '<div class="quick-row"><div><b>' + esc(d.hostname) + '</b><small>' +
      esc(d.connection_type.toUpperCase()) + ' · ' + esc(d.status.replaceAll("_"," ")) +
      (d.nameservers && d.nameservers.length ? '<br>Assigned nameservers: ' +
        d.nameservers.map(esc).join(' · ') : '<br>Nameservers pending') +
      (d.activation_error ? '<br>' + esc(d.activation_error) : '') +
      '</small></div><span class="status ' + (d.status === "active" ? "" : "pending") + '">' +
      esc(d.status.replaceAll("_"," ")) + '</span></div>').join("") + '</div>' :
      '<div class="empty"><p>No NS/TXT domain connections yet.</p></div>';
    host.innerHTML =
      '<div class="notice" style="margin:0 0 16px"><b>' + esc(workspace.name || "Customer workspace") +
      '</b> · ' + esc(workspace.slug || "Workspace overview") +
      '<span style="float:right">Workspace owner</span></div>' +
      '<div class="grid">' +
      card("WEBSITES",sites.length,"Projects in your workspace","▣") +
      card("VERIFIED DOMAINS",verifiedDomains.length,domainInventory.length + " connected","◎") +
      card("PUBLISHED SITES",liveSites,"Live static websites","↗") +
      card("OPEN SUPPORT",openTickets.length,"Requests awaiting closure","✉") + '</div>' +
      '<div class="two-col"><div class="panel"><div class="panel-head"><div><div class="panel-title">Your websites</div><div class="panel-sub">Website projects and current status</div></div><button class="btn primary" data-customer-page="sites">＋ New website</button></div>' +
      siteRows + '</div><div class="panel"><div class="panel-head"><div><div class="panel-title">Domains</div><div class="panel-sub">DNS ownership and verification</div></div><button class="btn" data-customer-page="domains">Manage</button></div>' +
      domainRows + '</div></div>' +
      '<div class="panel"><div class="panel-head"><div><div class="panel-title">Picho-managed domain DNS</div><div class="panel-sub">Assigned Cloudflare nameservers and activation status</div></div></div>' +
      managedDomainRows + '</div>' +
      '<div class="panel"><div class="panel-head"><div><div class="panel-title">Support requests</div><div class="panel-sub">Recent conversations with Picho Support</div></div><button class="btn" data-customer-page="tickets">View support</button></div>' +
      ticketRows + '</div>' +
      (errors.length ? '<div class="notice"><b>Some workspace information could not be loaded.</b><br>' + errors.map(esc).join(" · ") + '</div>' : '') +
      '<div class="notice">Picho currently supports static website releases and publication. Dynamic application runtimes and mailbox hosting are not enabled.</div>';
  }
  const previousRender = window.renderPage;
  window.renderPage = function() {
    previousRender();
    if (state.mode === "customer" && state.page === "overview") renderCustomerHome();
    else customerHomeRenderSequence += 1;
  };
  document.addEventListener("click", event => {
    const button = event.target.closest("[data-customer-page]");
    if (!button || state.mode !== "customer") return;
    state.page = button.dataset.customerPage;
    window.renderPage();
  });
})();
