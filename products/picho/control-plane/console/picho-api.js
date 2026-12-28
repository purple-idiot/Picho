/* Picho console integration for operator and customer APIs. */
(() => {
  const tokenKey = "picho.operator.token";
  const roleKey = "picho.session.role";
  const token = () => sessionStorage.getItem(tokenKey);
  const role = () => sessionStorage.getItem(roleKey) || "operator";
  let pendingMfaChallengeToken = null;
  let pendingMfaRole = null;
  let pendingMfaSecret = null;
  let pendingMfaUri = null;
  const esc = value => String(value ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
  async function api(path, options = {}) {
    const headers = new Headers(options.headers || {});
    if (token()) headers.set("Authorization", "Bearer " + token());
    if (options.body && !(options.body instanceof FormData) && !headers.has("Content-Type")) headers.set("Content-Type", "application/json");
    const response = await fetch(path, {...options, headers});
    const data = response.status === 204 ? null : await response.json().catch(() => ({}));
    if (!response.ok) {
      const detail = data?.detail;
      let readable;
      if (Array.isArray(detail)) {
        readable = detail.map(item => {
          if (item && typeof item === "object") {
            const location = Array.isArray(item.loc) ? item.loc.join(".") : "";
            return [location, item.msg || item.message || JSON.stringify(item)].filter(Boolean).join(": ");
          }
          return String(item);
        }).join("; ");
      } else if (detail && typeof detail === "object") {
        readable = detail.message || detail.error || JSON.stringify(detail);
      } else {
        readable = detail;
      }
      throw new Error(readable || ("Request failed (" + response.status + ")"));
    }
    return data;
  }
  function showError(node, error) { if (node) node.textContent = error.message || String(error); }
  function message(value, error = false) { if (typeof toast === "function") toast((error ? "Error: " : "") + String(value)); }
  function showMfaChallenge(accountRole, challengeToken) {
    pendingMfaRole = accountRole;
    pendingMfaChallengeToken = challengeToken;
    document.getElementById("crumb").textContent = "Second-factor verification";
    document.getElementById("page-title").textContent = "Verify your identity";
    document.getElementById("page-description").textContent = "Enter the six-digit code from your authenticator app, or use one unused recovery code.";
    document.getElementById("eyebrow").textContent = "MULTI-FACTOR AUTHENTICATION";
    document.getElementById("navigation").innerHTML = "";
    document.getElementById("heading-actions").innerHTML = "";
    document.body.classList.add("picho-auth-screen");
    document.getElementById("page-content").innerHTML =
      '<div class="picho-auth-wrap"><div class="picho-auth-card"><div class="picho-auth-brand"><span class="picho-auth-mark">p</span><span>picho<span>.</span><small>HOSTING PLATFORM</small></span></div>' +
      '<div class="picho-auth-kicker">MULTI-FACTOR AUTHENTICATION</div><h1>One more step.</h1><p class="picho-auth-intro">Enter your authenticator code or an unused recovery code for '+(accountRole==="customer"?"your customer workspace":"platform operator access")+'.</p>' +
      '<form id="picho-mfa-challenge-form" class="picho-auth-form"><div class="field"><label for="picho-mfa-challenge-code">Authenticator or recovery code</label><input id="picho-mfa-challenge-code" type="text" autocomplete="one-time-code" required></div>' +
      '<button class="btn primary picho-auth-submit" type="submit">Verify and sign in</button><button class="btn" id="picho-mfa-cancel" type="button">Back to sign in</button><p id="picho-mfa-challenge-feedback" class="picho-auth-feedback" role="alert"></p></form></div></div>';
  }

  function loginView() {
    document.body.classList.add("picho-auth-screen");
    document.getElementById("crumb").textContent = "Sign in";
    document.getElementById("page-title").textContent = "Welcome to Picho";
    document.getElementById("page-description").textContent = "";
    document.getElementById("eyebrow").textContent = "";
    document.getElementById("navigation").innerHTML = "";
    document.getElementById("heading-actions").innerHTML = "";
    document.getElementById("page-content").innerHTML =
      '<div class="picho-auth-wrap"><div class="picho-auth-card">' +
      '<div class="picho-auth-brand"><span class="picho-auth-mark">p</span><span>picho<span>.</span><small>HOSTING PLATFORM</small></span></div>' +
      '<div class="picho-auth-kicker">YOUR SPACE ON THE WEB</div><h1>Welcome back.</h1><p class="picho-auth-intro">Sign in to continue to your Picho workspace.</p>' +
      '<p class="picho-auth-context" id="picho-auth-context">One sign-in for platform operators and customer workspaces. Picho opens the right workspace automatically.</p>' +
      '<form id="picho-login-form" class="picho-auth-form">' +
      '<div class="field"><label for="picho-email">Email address</label><input id="picho-email" type="email" autocomplete="username" placeholder="you@example.com" required></div>' +
      '<div class="field"><label for="picho-password">Password</label><input id="picho-password" type="password" autocomplete="current-password" placeholder="Your password" required></div>' +
      '<button class="btn primary picho-auth-submit" type="submit" id="picho-login-submit">Sign in</button>' +
      '<p id="picho-login-error" class="picho-auth-feedback" role="alert"></p></form>' +
      '<div class="picho-customer-tools"><div class="picho-auth-links"><button type="button" data-auth-panel="reset">Forgot password?</button></div>' +
      '<form id="picho-password-reset-request" class="picho-auth-subform" data-auth-panel-content="reset" hidden><label for="password-reset-email">Email address</label><input id="password-reset-email" type="email" placeholder="you@example.com" required><button class="btn" type="submit">Send reset link</button><p id="password-reset-request-feedback" role="status"></p></form></div>' +
      '<p class="picho-auth-foot">Customer accounts are created by the Picho platform team.</p>' +
      '<div class="picho-auth-foot">Secure access to Picho Hosting</div></div></div>';
  }
  async function loadDeployments() {
    const host = document.getElementById("picho-deployment-list");
    if (!host) return;
    host.innerHTML = '<p class="panel-sub">Loading deployments…</p>';
    try {
      const rows = await api(role()==="operator" ? "/api/v1/admin/deployments?limit=100" : "/api/v1/deployments?limit=100");
      if (!rows.length) { host.innerHTML = '<div class="empty"><h3>No deployment intents yet</h3><p>Submit an intent below. It is recorded as queued; no code is built or published.</p></div>'; return; }
      host.innerHTML = '<div class="table-wrap"><table><thead><tr><th>PROJECT</th><th>RUNTIME</th><th>PLAN</th><th>STATUS</th><th>CREATED</th><th>ID</th><th>ACTIONS</th></tr></thead><tbody>' +
        rows.map(row => { const req=row.request||{}; const actions=role()==="customer"?(row.status==="queued" ? '<button class="btn" data-edit-deployment="'+esc(row.id)+'" data-request="'+esc(JSON.stringify(req))+'">Edit</button> <button class="btn" data-cancel-deployment="'+esc(row.id)+'">Cancel</button>' : row.status==="failed" ? '<button class="btn" data-retry-deployment="'+esc(row.id)+'">Retry intent</button>' : '—'):'—'; return '<tr><td>'+esc(req.name)+'</td><td>'+esc(req.runtime)+'</td><td>'+esc(req.plan)+'</td><td>'+esc(row.status)+'</td><td>'+esc(row.created_at?new Date(row.created_at).toLocaleString():"—")+'</td><td>'+esc(String(row.id||"").slice(0,8))+'</td><td>'+actions+'</td></tr>'; }).join("") +
        '</tbody></table></div>';
    } catch(error) { host.innerHTML='<p class="notice api-error">'+esc(error.message)+'</p>'; }
  }
  function deploymentView() {
    document.getElementById("crumb").textContent="Deployments";
    document.getElementById("page-title").textContent="Deployments";
    document.getElementById("page-description").textContent="Deployment intents recorded by the Picho control plane.";
    document.getElementById("eyebrow").textContent=role()==="operator"?"PLATFORM OPERATIONS":"CUSTOMER WORKSPACE";
    document.getElementById("navigation").innerHTML=navMarkup();
    document.getElementById("heading-actions").innerHTML='<button class="btn" id="picho-refresh-deployments" type="button">Refresh</button>';
    document.getElementById("page-content").innerHTML =
      '<div class="panel"><div class="panel-head"><div><div class="panel-title">New deployment intent</div><div class="panel-sub">Public HTTPS GitHub/GitLab repository; static, Python or Node runtime.</div></div></div>' +
      '<form id="picho-deployment-form" class="form-row" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:14px;padding:22px">' +
      '<div class="field"><label for="picho-project-name">Project name</label><input id="picho-project-name" pattern="[a-z0-9]+(?:-[a-z0-9]+)*" maxlength="48" required></div>' +
      '<div class="field" style="grid-column:span 2"><label for="picho-repository">Repository URL</label><input id="picho-repository" type="url" required></div>' +
      '<div class="field"><label for="picho-branch">Branch</label><input id="picho-branch" value="main" required></div>' +
      '<div class="field"><label for="picho-runtime">Runtime</label><select id="picho-runtime"><option value="static">Static</option><option value="python">Python</option><option value="node">Node</option></select></div>' +
      '<div class="field"><label for="picho-plan">Plan</label><select id="picho-plan"><option value="shared">Shared</option><option value="dedicated">Dedicated</option></select></div>' +
      '<button class="btn primary" type="submit">Record deployment intent</button><p id="picho-deployment-feedback" style="grid-column:1/-1" role="status"></p></form></div>' +
      '<div class="panel"><div class="panel-head"><div><div class="panel-title">Deployment history</div><div class="panel-sub">Tenant-scoped live records.</div></div></div><div id="picho-deployment-list" style="padding:0 20px 20px"></div></div>' +
      '<div class="notice">Queued means the intent was saved. Build execution and website publishing are not enabled yet.</div>';
    loadDeployments();
  }
  async function loadSites() {
    const host=document.getElementById("picho-sites-list");
    if(!host)return;
    host.innerHTML='<p class="panel-sub">Loading websites…</p>';
    try {
      const rows=await api("/api/v1/customer/sites");
      if(!rows.length){host.innerHTML='<div class="empty"><h3>No websites yet</h3><p>Create your first website project above. Publishing is a later milestone.</p></div>';return;}
      host.innerHTML='<div class="table-wrap"><table><thead><tr><th>WEBSITE</th><th>SLUG</th><th>PLAN</th><th>STATUS</th><th>CREATED</th><th></th></tr></thead><tbody>'+
        rows.map(x=>'<tr><td><strong>'+esc(x.name)+'</strong></td><td>'+esc(x.slug)+'</td><td>'+esc(x.plan)+'</td><td>'+esc(x.status)+'</td><td>'+esc(x.created_at?new Date(x.created_at).toLocaleString():"—")+'</td><td><button class="btn" data-edit-site="'+esc(x.id)+'" data-site-name="'+esc(x.name)+'" data-site-slug="'+esc(x.slug)+'" data-site-plan="'+esc(x.plan)+'">Edit</button> <button class="btn" data-open-site-releases="'+esc(x.id)+'">Manage releases</button> '+(x.status==="active"?'<button class="btn" data-suspend-site="'+esc(x.id)+'">Suspend</button>':x.status==="suspended"?'<button class="btn" data-reactivate-site="'+esc(x.id)+'">Reactivate</button>':'')+' <button class="btn" data-delete-site="'+esc(x.id)+'">Delete</button></td></tr>').join("")+
        '</tbody></table></div>';
    }catch(error){host.innerHTML='<p class="notice api-error">'+esc(error.message)+'</p>';}
  }
  function customerSitesView() {
    document.getElementById("crumb").textContent="Websites";
    document.getElementById("page-title").textContent="Websites";
    document.getElementById("page-description").textContent="Create and manage website projects in your workspace.";
    document.getElementById("eyebrow").textContent="CUSTOMER WORKSPACE";
    document.getElementById("navigation").innerHTML=navMarkup();
    document.getElementById("heading-actions").innerHTML="";
    document.getElementById("page-content").innerHTML=
      '<div class="panel"><div class="panel-head"><div><div class="panel-title">Choose how to create your website</div><div class="panel-sub">Start with the Purple Idiot framework or bring a website you already built.</div></div></div>'+
      '<div class="grid" style="padding:0 22px 22px;grid-template-columns:repeat(auto-fit,minmax(240px,1fr))">'+
      '<div class="panel" style="margin:0"><div class="panel-head"><div><div class="panel-title">Create with Purple Idiot AI</div><div class="panel-sub">Describe your website and build it with the Purple Idiot framework.</div></div><span class="status pending">Coming soon</span></div><div style="padding:0 18px 18px"><button class="btn" type="button" disabled aria-disabled="true">Create with Purple Idiot AI</button></div></div>'+
      '<div class="panel" style="margin:0"><div class="panel-head"><div><div class="panel-title">Upload an existing website</div><div class="panel-sub">Upload your static website as a ZIP archive and publish it through Picho Releases.</div></div></div><div style="padding:0 18px 18px"><button class="btn primary" type="button" data-page="releases">Upload website</button></div></div>'+
      '</div></div>'+
      '<div class="panel"><div class="panel-head"><div><div class="panel-title">Create a website project</div><div class="panel-sub">Set up the website workspace that will hold your releases.</div></div></div>'+
      '<form id="picho-site-form" class="form-row" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:14px;padding:22px">'+
      '<div class="field"><label for="site-name">Website name</label><input id="site-name" minlength="2" required></div>'+
      '<div class="field"><label for="site-slug">Project slug</label><input id="site-slug" pattern="[a-z0-9]+(?:-[a-z0-9]+)*" required></div>'+
      '<div class="field"><label for="site-plan">Hosting plan</label><select id="site-plan"><option value="shared">Shared</option><option value="dedicated">Dedicated</option></select></div>'+
      '<button class="btn primary" type="submit">Create website</button><p id="picho-site-feedback" style="grid-column:1/-1" role="status"></p></form></div>'+
      '<div class="panel"><div class="panel-head"><div><div class="panel-title">Your websites</div><div class="panel-sub">Projects belonging to this tenant.</div></div></div><div id="picho-sites-list" style="padding:0 20px 20px"></div></div>'+
      '<div class="notice">Upload and publish validated static ZIP releases from the Releases section. Custom-domain routing is a separate platform capability.</div>';
    loadSites();
  }
  async function customerOverviewView() {
    if (window.PICHO_CUSTOMER_HOME) return;
    document.getElementById("eyebrow").textContent="CUSTOMER WORKSPACE";
    document.getElementById("page-title").textContent="Your workspace";
    document.getElementById("page-description").textContent="Manage your Picho website projects and deployment requests.";
    document.getElementById("navigation").innerHTML=navMarkup();
    document.getElementById("page-content").innerHTML=
      '<div class="grid"><div class="stat"><div class="stat-head"><span>WEBSITES</span><span class="stat-icon">▣</span></div><div class="stat-value" id="customer-site-count">—</div><div class="stat-note">Projects in your workspace</div></div>'+
      '<div class="stat"><div class="stat-head"><span>HOSTING</span><span class="stat-icon">◉</span></div><div class="stat-value">Setup</div><div class="stat-note">Static release publishing</div></div>'+
      '<div class="stat"><div class="stat-head"><span>DOMAINS</span><span class="stat-icon">◎</span></div><div class="stat-value">—</div><div class="stat-note">DNS ownership and routing</div></div>'+
      '<div class="stat"><div class="stat-head"><span>RELEASES</span><span class="stat-icon">⇧</span></div><div class="stat-value">—</div><div class="stat-note">Validated ZIP release archives</div></div></div>'+
      '<div class="two-col"><div class="panel"><div class="panel-head"><div><div class="panel-title">Your websites</div><div class="panel-sub">Tenant-owned website projects</div></div><button class="btn primary" data-page="sites">Create website</button></div><div id="customer-overview-sites" style="padding:0 20px 20px"><p class="panel-sub">Loading…</p></div></div>'+
      '<div class="panel"><div class="panel-head"><div><div class="panel-title">Quick actions</div><div class="panel-sub">Available workspace tasks</div></div></div><div class="quick-list">'+
      '<button class="quick-row" data-page="sites"><div class="quick-icon">＋</div><div><b>Create a website</b><small>Start a project in your workspace</small></div><span class="arrow">→</span></button>'+
      '<button class="quick-row" data-page="deployments"><div class="quick-icon">↗</div><div><b>Deployment intents</b><small>Submit and inspect a repository deployment request</small></div><span class="arrow">→</span></button>'+
      '</div></div></div>'+
      '<div class="notice">Manage website projects, custom domains, validated static releases and rollback from your workspace.</div>';
    try {
      const rows=await api("/api/v1/customer/sites");
      const count=document.getElementById("customer-site-count");
      const host=document.getElementById("customer-overview-sites");
      if(count)count.textContent=String(rows.length);
      if(host)host.innerHTML=rows.length?'<div class="table-wrap"><table><thead><tr><th>WEBSITE</th><th>SLUG</th><th>STATUS</th></tr></thead><tbody>'+rows.slice(0,5).map(x=>'<tr><td>'+esc(x.name)+'</td><td>'+esc(x.slug)+'</td><td>'+esc(x.status)+'</td></tr>').join("")+'</tbody></table></div>':'<div class="empty"><h3>No websites yet</h3><p>Create your first website project to get started.</p></div>';
    } catch(error) {
      const host=document.getElementById("customer-overview-sites");
      if(host)host.innerHTML='<p class="notice api-error">'+esc(error.message)+'</p>';
    }
  }
  async function adminOverviewView() {
    document.getElementById("eyebrow").textContent="PLATFORM OPERATIONS";
    document.getElementById("page-title").textContent="Overview";
    document.getElementById("page-description").textContent="Live customer, tenant, website and deployment records.";
    document.getElementById("navigation").innerHTML=navMarkup();
    document.getElementById("page-content").innerHTML=
      '<div class="grid">'+
      '<div class="stat"><div class="stat-head"><span>CUSTOMERS</span><span class="stat-icon">♙</span></div><div class="stat-value" id="admin-customer-count">—</div><div class="stat-note">Registered customer accounts</div></div>'+
      '<div class="stat"><div class="stat-head"><span>TENANTS</span><span class="stat-icon">▦</span></div><div class="stat-value" id="admin-tenant-count">—</div><div class="stat-note">Customer workspaces</div></div>'+
      '<div class="stat"><div class="stat-head"><span>WEBSITES</span><span class="stat-icon">▣</span></div><div class="stat-value" id="admin-site-count">—</div><div class="stat-note">Website project records</div></div>'+
      '<div class="stat"><div class="stat-head"><span>DEPLOYMENTS</span><span class="stat-icon">↗</span></div><div class="stat-value" id="admin-deployment-count">—</div><div class="stat-note">Recorded deployment intents</div></div></div>'+
      '<div class="two-col"><div class="panel"><div class="panel-head"><div><div class="panel-title">Recent customers</div><div class="panel-sub">New customer accounts</div></div><button class="btn" data-page="customers">View all</button></div><div id="admin-recent-customers" style="padding:0 20px 20px">Loading…</div></div>'+
      '<div class="panel"><div class="panel-head"><div><div class="panel-title">Recent deployments</div><div class="panel-sub">Recorded deployment intents</div></div><button class="btn" data-page="deployments">View all</button></div><div id="admin-recent-deployments" style="padding:0 20px 20px">Loading…</div></div></div>'+
      '<div class="notice">Static publishing and verified-domain routing are available. Dynamic workload execution remains disabled; deployment requests are stored as intents only.</div>';
    try {
      const [summary,customers,deployments]=await Promise.all([api("/api/v1/admin/summary"),api("/api/v1/admin/customers"),api("/api/v1/admin/deployments?limit=5")]);
      [["admin-customer-count",summary.customers],["admin-tenant-count",summary.tenants],["admin-site-count",summary.sites],["admin-deployment-count",summary.deployments]].forEach(([id,value])=>{const n=document.getElementById(id);if(n)n.textContent=String(value);});
      const ch=document.getElementById("admin-recent-customers");
      if(ch)ch.innerHTML=customers.length?'<div class="table-wrap"><table><thead><tr><th>EMAIL</th><th>WORKSPACES</th></tr></thead><tbody>'+customers.slice(0,5).map(x=>'<tr><td>'+esc(x.email)+'</td><td>'+esc(x.tenant_count)+'</td></tr>').join("")+'</tbody></table></div>':'<p class="panel-sub">No customer accounts yet.</p>';
      const dh=document.getElementById("admin-recent-deployments");
      if(dh)dh.innerHTML=deployments.length?'<div class="table-wrap"><table><thead><tr><th>PROJECT</th><th>STATUS</th></tr></thead><tbody>'+deployments.map(x=>'<tr><td>'+esc((x.request||{}).name)+'</td><td>'+esc(x.status)+'</td></tr>').join("")+'</tbody></table></div>':'<p class="panel-sub">No deployment intents yet.</p>';
    } catch(error) { const n=document.getElementById("page-content");n.insertAdjacentHTML("beforeend",'<p class="notice api-error">'+esc(error.message)+'</p>'); }
  }
  async function adminCollectionView(page) {
    const config={
      customers:{title:"Customers",desc:"Create and manage customer accounts and workspace ownership.",url:"/api/v1/admin/customers",heads:["EMAIL","WORKSPACES","STATUS","CREATED"],cells:x=>[x.email,x.tenant_count,x.account_status,x.created_at]},
      tenants:{title:"Tenants",desc:"Customer workspaces and owned website project counts.",url:"/api/v1/admin/tenants",heads:["WORKSPACE","SLUG","CUSTOMERS","WEBSITES","CREATED"],cells:x=>[x.name,x.slug,x.customer_count,x.site_count,x.created_at]},
      projects:{title:"Projects",desc:"Website projects across customer workspaces.",url:"/api/v1/admin/sites",heads:["WEBSITE","SLUG","WORKSPACE","PLAN","STATUS"],cells:x=>[x.name,x.slug,x.tenant_name,x.plan,x.status]},
      domains:{title:"Domains",desc:"Custom domains and DNS ownership verification status.",url:"/api/v1/admin/domains",heads:["DOMAIN","WEBSITE","WORKSPACE","STATUS","CREATED"],cells:x=>[x.hostname,x.site_name,x.tenant_name,x.status,x.created_at]}
    }[page];
    if(!config)return;
    document.getElementById("eyebrow").textContent="PLATFORM MANAGEMENT";
    document.getElementById("page-title").textContent=config.title;
    document.getElementById("page-description").textContent=config.desc;
    document.getElementById("navigation").innerHTML=navMarkup();
    document.getElementById("heading-actions").innerHTML=(page==="customers"?'<button class="btn primary" id="picho-show-customer-create">＋ Create customer</button> ':'')+'<button class="btn" id="picho-admin-refresh">Refresh</button>';
    const createForm=page==="customers"?'<div class="panel" id="picho-customer-create-panel" hidden><div class="panel-head"><div><div class="panel-title">Create customer account</div><div class="panel-sub">Creates an active customer workspace. No verification email is required.</div></div></div><form id="picho-admin-customer-form" class="form-row" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:12px"><div class="field"><label for="admin-customer-email">Owner email</label><input id="admin-customer-email" type="email" required></div><div class="field"><label for="admin-customer-password">Temporary password (12+ characters)</label><input id="admin-customer-password" type="password" minlength="12" required></div><div class="field"><label for="admin-workspace-name">Workspace name</label><input id="admin-workspace-name" minlength="2" required></div><div class="field"><label for="admin-workspace-slug">Workspace URL (generated from name)</label><input id="admin-workspace-slug" pattern="[a-z0-9]+(?:-[a-z0-9]+)*" required></div><div class="field"><label for="admin-hosting-plan">Hosting plan</label><select id="admin-hosting-plan"><option value="picho-test-shared">Picho Test Shared Hosting — 500 millicores · 512 MB RAM · 1 GB storage · 100 GB bandwidth</option></select></div><button class="btn primary" type="submit">Create active workspace</button><p id="admin-customer-feedback" role="status" style="grid-column:1/-1"></p></form></div>':'';
    document.getElementById("page-content").innerHTML=createForm+'<div class="panel"><div class="panel-head"><div><div class="panel-title">'+config.title+'</div><div class="panel-sub">Live records from the operator API.</div></div></div><div id="picho-admin-list" style="padding:0 20px 20px">Loading…</div></div>';
    async function load(){const host=document.getElementById("picho-admin-list");try{const rows=await api(config.url);host.innerHTML=rows.length?'<div class="table-wrap"><table><thead><tr>'+config.heads.map(h=>'<th>'+h+'</th>').join("")+((page==="domains"||page==="customers")?"<th>ACTION</th>":"")+'</tr></thead><tbody>'+rows.map(x=>'<tr>'+config.cells(x).map(v=>'<td>'+esc(v??"—")+'</td>').join("")+(page==="domains"?'<td><button class="btn" data-admin-delete-domain="'+esc(x.id)+'" data-domain-status="'+esc(x.status)+'">Delete</button></td>':page==="customers"?'<td><button class="btn" data-admin-customer-status="'+esc(x.id)+'" data-next-status="'+(x.account_status==="suspended"?"active":"suspended")+'">'+(x.account_status==="suspended"?"Reactivate":"Suspend")+'</button></td>':"")+'</tr>').join("")+'</tbody></table></div>':'<div class="empty"><h3>No '+config.title.toLowerCase()+' yet</h3><p>New records will appear here when created.</p></div>';}catch(error){host.innerHTML='<p class="notice api-error">'+esc(error.message)+'</p>';}}
    await load();
    if(page==="customers"){
      const nameInput=document.getElementById("admin-workspace-name");
      const slugInput=document.getElementById("admin-workspace-slug");
      const slugify=value=>value.toLowerCase().normalize("NFKD").replace(/[\u0300-\u036f]/g,"").replace(/[^a-z0-9]+/g,"-").replace(/^-+|-+$/g,"").slice(0,48).replace(/-+$/g,"");
      if(nameInput&&slugInput)nameInput.addEventListener("input",()=>{if(!slugInput.dataset.edited)slugInput.value=slugify(nameInput.value);});
      if(slugInput)slugInput.addEventListener("input",()=>{slugInput.dataset.edited="true";});
    }
    const refresh=document.getElementById("picho-admin-refresh");if(refresh)refresh.onclick=load;
  }
  async function customerReleasesView() {
    document.getElementById("crumb").textContent="Releases";
    document.getElementById("page-title").textContent="Releases";
    document.getElementById("page-description").textContent="Upload ZIP archives and select a release version for a website project.";
    document.getElementById("eyebrow").textContent="CUSTOMER WORKSPACE";
    document.getElementById("navigation").innerHTML=navMarkup();
    document.getElementById("heading-actions").innerHTML='<button class="btn" id="picho-refresh-releases" type="button">Refresh history</button>';
    document.getElementById("page-content").innerHTML=
      '<div class="panel"><div class="panel-head"><div><div class="panel-title">Upload a release archive</div><div class="panel-sub">ZIP only · maximum 50 MB · archives are validated and stored without execution.</div></div></div>'+
      '<form id="picho-release-form" class="form-row" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:14px;padding:22px">'+
      '<div class="field"><label for="release-site">Website</label><select id="release-site" required><option value="">Loading websites…</option></select></div>'+
      '<div class="field"><label for="release-archive">ZIP archive</label><input id="release-archive" type="file" accept=".zip,application/zip" required></div>'+
      '<button class="btn primary" type="submit">Upload archive</button><p id="picho-release-feedback" style="grid-column:1/-1" role="status"></p></form></div>'+
      '<div class="panel"><div class="panel-head"><div><div class="panel-title">Release history</div><div class="panel-sub">Publication state, current live version and rollback actions.</div></div></div><div id="picho-release-list" style="padding:0 20px 20px">Choose a website to view releases.</div></div>'+
      '<div class="notice">Verified domains route to the current published static release with managed TLS authorization. Release archives are immutable and retained; website deletion is blocked while domains, releases or publication jobs remain.</div>';
    const select=document.getElementById("release-site");
    try {
      const sites=await api("/api/v1/customer/sites");
      select.innerHTML='<option value="">Select website</option>'+sites.map(s=>'<option value="'+esc(s.id)+'">'+esc(s.name)+' ('+esc(s.slug)+')</option>').join("");
      const preferredSite=sessionStorage.getItem("picho.release.site");
      const initialSite=sites.find(s=>s.id===preferredSite)?.id||(sites.length===1?sites[0].id:"");
      if(initialSite){select.value=initialSite;sessionStorage.setItem("picho.release.site",initialSite);await loadReleaseRows(initialSite);}
    } catch(error) { select.innerHTML='<option value="">Unable to load websites</option>'; }
    select.addEventListener("change",()=>{sessionStorage.setItem("picho.release.site",select.value);loadReleaseRows(select.value);});
    document.getElementById("picho-refresh-releases")?.addEventListener("click",()=>loadReleaseRows(select.value));
  }
  async function loadReleaseRows(siteId) {
    const host=document.getElementById("picho-release-list");
    if(!host)return;
    if(!siteId){host.textContent="Choose a website to view releases.";return;}
    host.textContent="Loading releases…";
    try {
      const [rows,publications]=await Promise.all([
        api("/api/v1/customer/sites/"+encodeURIComponent(siteId)+"/releases"),
        api("/api/v1/customer/sites/"+encodeURIComponent(siteId)+"/publications")
      ]);
      const states=new Map(publications.map(p=>[p.id,p]));
      const live=publications.find(p=>p.is_live);
      const liveSummary=live
        ? '<div class="notice" style="margin-bottom:14px"><b>Currently live:</b> '+esc(live.original_filename||live.id)+' · published '+esc(live.published_at?new Date(live.published_at).toLocaleString():"time unavailable")+'</div>'
        : '<div class="notice" style="margin-bottom:14px">No release is currently marked live for this website.</div>';
      host.innerHTML=liveSummary+(rows.length?'<div class="table-wrap"><table><thead><tr><th>ARCHIVE</th><th>SIZE</th><th>RELEASE</th><th>PUBLISH STATUS</th><th>PUBLISHED</th><th>UPLOADED</th><th>ACTIONS</th></tr></thead><tbody>'+
        rows.map(r=>{
          const p=states.get(r.id)||{};
          const pending=["queued","processing"].includes(p.publish_status);
          const action=p.is_live?'<span class="status">Live</span>':p.publish_status==="published"?'<button class="btn" data-rollback-release="'+esc(r.id)+'">Roll back to this</button>':pending?'<span class="status pending">'+esc(p.publish_status)+'</span>':p.publish_status==="failed"?'<button class="btn primary" data-publish-release="'+esc(r.id)+'">Retry publication</button>':'<button class="btn primary" data-publish-release="'+esc(r.id)+'">Publish</button>';
          return '<tr><td><strong>'+esc(r.original_filename)+'</strong><br><small>'+esc(String(r.sha256||"").slice(0,16))+'</small></td><td>'+esc((Number(r.size_bytes)/1024/1024).toFixed(2))+' MB</td><td>'+esc(r.status)+'</td><td>'+esc(p.publish_status||"not published")+(p.publish_error_code?' · '+esc(p.publish_error_code):'')+'</td><td>'+esc(p.published_at?new Date(p.published_at).toLocaleString():"—")+'</td><td>'+esc(r.created_at?new Date(r.created_at).toLocaleString():"—")+'</td><td>'+action+'</td></tr>';
        }).join("")+
        '</tbody></table></div>':'<div class="empty"><h3>No releases uploaded</h3><p>Upload a ZIP archive to create the first release record.</p></div>');
    }catch(error){host.innerHTML='<p class="notice api-error">'+esc(error.message)+'</p>';}
  }
  async function customerDomainsView() {
    document.getElementById("crumb").textContent="Domains";
    document.getElementById("page-title").textContent="Domains";
    document.getElementById("page-description").textContent="Register and verify a domain now; attach it to a website whenever you are ready.";
    document.getElementById("eyebrow").textContent="CUSTOMER WORKSPACE";
    document.getElementById("navigation").innerHTML=navMarkup();
    document.getElementById("heading-actions").innerHTML="";
    document.getElementById("page-content").innerHTML=
      '<div class="panel"><div class="panel-head"><div><div class="panel-title">Register a domain</div><div class="panel-sub">A website is optional. You can verify domain ownership first and attach a website later.</div></div></div>'+
      '<form id="picho-domain-form" class="form-row" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:14px;padding:22px">'+
      '<div class="field"><label for="domain-hostname">Domain name</label><input id="domain-hostname" placeholder="www.example.com" required></div>'+
      '<div class="field"><label for="domain-site">Website (optional)</label><select id="domain-site"><option value="">Not attached — I will connect a website later</option></select></div>'+
      '<button class="btn primary" type="submit">Register domain</button><p id="picho-domain-feedback" style="grid-column:1/-1" role="status"></p></form></div>'+
      '<div class="panel"><div class="panel-head"><div><div class="panel-title">Your domains</div><div class="panel-sub">DNS ownership status and optional website association.</div></div></div><div id="picho-domain-list" style="padding:0 20px 20px">Loading…</div></div>'+
      '<div class="notice">Domain registration and DNS ownership verification do not publish a website. Attach a domain to a website with a live release when you are ready to route traffic.</div>';
    try {
      const sites=await api("/api/v1/customer/sites");
      document.getElementById("domain-site").innerHTML=
        '<option value="">Not attached — I will connect a website later</option>'+
        sites.map(s=>'<option value="'+esc(s.id)+'">'+esc(s.name)+'</option>').join("");
      await loadCustomerDomains();
    }catch(error){document.getElementById("picho-domain-list").textContent=error.message;}
  }
  async function loadCustomerDomains(){
    const host=document.getElementById("picho-domain-list");if(!host)return;
    try{
      const [rows,sites]=await Promise.all([api("/api/v1/customer/domains"),api("/api/v1/customer/sites")]);
      host.innerHTML=rows.length?'<div class="table-wrap"><table><thead><tr><th>DOMAIN</th><th>WEBSITE</th><th>STATUS</th><th>DNS TXT RECORD</th><th>ACTIONS</th></tr></thead><tbody>'+
        rows.map(d=>{
          const options=sites.map(site=>'<option value="'+esc(site.id)+'" '+(site.id===d.site_id?'selected':'')+'>'+esc(site.name)+'</option>').join("");
          const association=d.site_id
            ? '<select id="domain-site-'+esc(d.id)+'">'+options+'</select>'
            : '<select id="domain-site-'+esc(d.id)+'"><option value="">Not attached</option>'+options+'</select>';
          const attachButton=sites.length
            ? '<button class="btn" data-reassign-domain="'+esc(d.id)+'">'+(d.site_id?'Move':'Attach')+'</button>'
            : '<span class="muted">Create a website to attach later</span>';
          const routeEligible=Boolean(d.site_id&&d.status==="verified"&&d.site_status==="active"&&d.published_release_id);
          const routeState=!d.site_id?'Not attached · no traffic routing':routeEligible?'Routing enabled':d.status==="verified"?'Verified · waiting for an active website release':'Website attached · awaiting verification';
          const actions=d.status==="verified"
            ? '<button class="btn" data-disable-domain="'+esc(d.id)+'">Disable domain</button>'
            : d.status==="disabled"
              ? '<button class="btn" data-verify-domain="'+esc(d.id)+'">Re-verify and enable</button> <button class="btn" data-delete-disabled-domain="'+esc(d.id)+'">Delete disabled domain</button>'
              : '<button class="btn" data-verify-domain="'+esc(d.id)+'">Verify DNS</button> <button class="btn" data-regenerate-domain="'+esc(d.id)+'">New TXT token</button> <button class="btn" data-delete-domain="'+esc(d.id)+'">Delete</button>';
          return '<tr><td>'+esc(d.hostname)+'</td><td>'+(d.site_name?esc(d.site_name):'Not attached')+'<br>'+association+' '+attachButton+'</td><td>'+esc(d.status)+'<br><small>'+routeState+'</small></td><td><small>Type: TXT<br>Name: _picho-verification.'+esc(d.hostname)+'</small><br><code>'+esc(d.verification_token)+'</code><br><button class="btn" data-copy-domain-txt="'+esc(d.id)+'" data-txt-value="'+esc(d.verification_token)+'">Copy TXT value</button></td><td>'+actions+'</td></tr>';
        }).join("")+
        '</tbody></table></div>':'<div class="empty"><h3>No domains registered</h3><p>Register a hostname even if you have not created a website yet.</p></div>';
    }catch(error){host.innerHTML='<p class="notice api-error">'+esc(error.message)+'</p>';}
  }
  async function adminPlatformView() {
    document.getElementById("eyebrow").textContent="PLATFORM OPERATIONS";
    document.getElementById("page-title").textContent="Platform status";
    document.getElementById("page-description").textContent="Live control-plane and database readiness checks.";
    document.getElementById("navigation").innerHTML=navMarkup();
    document.getElementById("page-content").innerHTML=
      '<div class="grid"><div class="stat"><div class="stat-head"><span>CONTROL PLANE</span><span class="stat-icon">⌘</span></div><div class="stat-value" id="picho-live-status">Checking</div><div class="stat-note">Process liveness</div></div>'+
      '<div class="stat"><div class="stat-head"><span>DATABASE</span><span class="stat-icon">▤</span></div><div class="stat-value" id="picho-ready-status">Checking</div><div class="stat-note">PostgreSQL readiness</div></div>'+
      '<div class="stat"><div class="stat-head"><span>PROVISIONING</span><span class="stat-icon">⚙</span></div><div class="stat-value">Disabled</div><div class="stat-note">No customer workloads executed</div></div>'+
      '<div class="stat"><div class="stat-head"><span>DOMAIN ROUTING</span><span class="stat-icon">◎</span></div><div class="stat-value">HTTP active</div><div class="stat-note">Verified domains with published releases</div></div></div>'+
      '<div class="panel"><div class="panel-head"><div><div class="panel-title">Platform capability boundary</div><div class="panel-sub">Implemented service capabilities and remaining work.</div></div><button class="btn" id="picho-refresh-platform">Refresh</button></div>'+
      '<div class="quick-list"><div class="quick-row"><div class="quick-icon">✓</div><div><b>Operator/customer authentication</b><small>Role and tenant scoped API access</small></div></div>'+
      '<div class="quick-row"><div class="quick-icon">✓</div><div><b>Customer website records</b><small>Tenant-owned website projects</small></div></div>'+
      '<div class="quick-row"><div class="quick-icon">✓</div><div><b>Release archive registry</b><small>Validated ZIP archives and SHA-256 metadata</small></div></div>'+
      '<div class="quick-row"><div class="quick-icon">✓</div><div><b>Domain ownership checks</b><small>DNS TXT verification only</small></div></div>'+
      '<div class="quick-row"><div class="quick-icon">—</div><div><b>Static website origin</b><small>Verified custom domains route to published static releases; TLS remains future work</small></div></div></div></div>';
    async function refresh(){
      const live=document.getElementById("picho-live-status"),ready=document.getElementById("picho-ready-status");
      if(live)live.textContent="Checking";
      if(ready)ready.textContent="Checking";
      try{await api("/health/live");if(live)live.textContent="Healthy";}catch(error){if(live)live.textContent="Unavailable";}
      try{await api("/health/ready");if(ready)ready.textContent="Ready";}catch(error){if(ready)ready.textContent="Unavailable";}
    }
    await refresh();
    document.getElementById("picho-refresh-platform")?.addEventListener("click",refresh);
  }
  async function customerSettingsView() {
    document.getElementById("crumb").textContent="Settings";
    document.getElementById("page-title").textContent="Workspace settings";
    document.getElementById("page-description").textContent="Review your account and workspace details.";
    document.getElementById("eyebrow").textContent="CUSTOMER WORKSPACE";
    document.getElementById("navigation").innerHTML=navMarkup();
    document.getElementById("page-content").innerHTML='<div class="panel"><div class="panel-head"><div><div class="panel-title">Account and workspace</div><div class="panel-sub">Current identity and tenant information.</div></div></div><div id="picho-workspace-settings" style="padding:22px">Loading…</div></div>'+
      '<div class="notice">Multi-factor authentication and account recovery are available in the Security section.</div>';
    try{
      const [identity,workspace]=await Promise.all([api("/api/v1/auth/me"),api("/api/v1/customer/workspace")]);
      document.getElementById("picho-workspace-settings").innerHTML=
        '<div class="quick-list"><div class="quick-row"><div><b>Account email</b><small>'+esc(identity.email)+'</small></div></div>'+
        '<div class="quick-row"><div><b>Workspace name</b><small>'+esc(workspace.name)+'</small></div></div>'+
        '<div class="quick-row"><div><b>Workspace slug</b><small>'+esc(workspace.slug)+'</small></div></div>'+
        '<div class="quick-row"><div><b>Workspace ID</b><small>'+esc(workspace.id)+'</small></div></div>'+
        '<div class="quick-row"><div><b>Account role</b><small>Customer workspace owner</small></div></div></div>';
    }catch(error){document.getElementById("picho-workspace-settings").textContent=error.message;}
  }
  async function securityView() {
    document.getElementById("crumb").textContent="Security";
    document.getElementById("page-title").textContent="Account security";
    document.getElementById("page-description").textContent="Manage authenticator-based multi-factor authentication and recovery codes.";
    document.getElementById("eyebrow").textContent="ACCOUNT PROTECTION";
    document.getElementById("navigation").innerHTML=navMarkup();
    document.getElementById("heading-actions").innerHTML="";
    document.getElementById("page-content").innerHTML=
      '<div class="panel"><div class="panel-head"><div><div class="panel-title">Multi-factor authentication</div><div class="panel-sub">TOTP authenticator app plus single-use recovery codes.</div></div></div><div id="picho-mfa-panel" style="padding:22px">Loading security status…</div></div>'+
      '<div class="panel" style="margin-top:18px"><div class="panel-head"><div><div class="panel-title">Active sessions</div><div class="panel-sub">Sessions for this workspace. Revoke devices you no longer use.</div></div></div><div id="picho-sessions-panel" style="padding:22px">Loading sessions…</div></div>';
    const host=document.getElementById("picho-mfa-panel");
    try{
      const status=await api("/api/v1/auth/mfa/status");
      if(status.enabled){
        host.innerHTML='<p><b>Status:</b> Enabled</p><p>Sign-in requires your authenticator code or one unused recovery code.</p><p><b>Unused recovery codes:</b> '+esc(status.recovery_codes_remaining)+'</p>'+
          '<form id="picho-mfa-disable-form" style="display:grid;gap:12px;max-width:28rem"><div class="field"><label for="picho-mfa-disable-password">Current password</label><input id="picho-mfa-disable-password" type="password" autocomplete="current-password" required></div>'+
          '<div class="field"><label for="picho-mfa-disable-code">Authenticator or recovery code</label><input id="picho-mfa-disable-code" type="text" autocomplete="one-time-code" required></div>'+
          '<button class="btn" type="submit">Disable MFA</button><p id="picho-mfa-disable-feedback" role="alert"></p></form>';
      }else if(pendingMfaSecret){
        host.innerHTML='<p><b>Status:</b> Setup pending. Add this account to your authenticator app, then confirm a current code.</p>'+
          '<p><b>Manual setup key</b></p><p><code>'+esc(pendingMfaSecret)+'</code></p>'+
          '<p><b>Authenticator URI</b></p><p style="overflow-wrap:anywhere"><code>'+esc(pendingMfaUri)+'</code></p>'+
          '<form id="picho-mfa-confirm-form" style="display:grid;gap:12px;max-width:28rem"><div class="field"><label for="picho-mfa-confirm-code">Six-digit authenticator code</label><input id="picho-mfa-confirm-code" type="text" inputmode="numeric" autocomplete="one-time-code" pattern="[0-9]{6}" minlength="6" maxlength="6" required></div>'+
          '<button class="btn primary" type="submit">Confirm and enable MFA</button><p id="picho-mfa-confirm-feedback" role="alert"></p></form>';
      }else{
        host.innerHTML='<p><b>Status:</b> Not enabled</p><p>Use an authenticator app that supports standard TOTP codes. If a previous setup was interrupted, starting again replaces it.</p>'+
          '<form id="picho-mfa-enroll-form" style="display:grid;gap:12px;max-width:28rem"><div class="field"><label for="picho-mfa-enroll-password">Confirm your current password</label><input id="picho-mfa-enroll-password" type="password" autocomplete="current-password" required></div>'+
          '<button class="btn primary" type="submit">Start authenticator setup</button><p id="picho-mfa-enroll-feedback" role="alert"></p></form>';
      }
    }catch(error){host.textContent=error.message||String(error);}
    const sessionsHost=document.getElementById("picho-sessions-panel");
    try{
      const sessionData=await api("/api/v1/auth/sessions");
      if(!sessionData.sessions.length){
        sessionsHost.textContent="No active sessions were found.";
      }else{
        const formatDate=value=>value?new Date(value).toLocaleString():"Unknown";
        sessionsHost.innerHTML=sessionData.sessions.map(session=>{
          const title=session.is_current?"This device":(session.legacy?"Older session":"Other session");
          const revoke=session.can_revoke?'<button class="btn" type="button" data-revoke-session="'+esc(session.session_id)+'">Revoke</button>':"";
          const legacy=session.legacy&&!session.is_current?'<p class="notice">This older session cannot be revoked individually. Use “Sign out all sessions” to clear it.</p>':"";
          return '<div class="quick-row"><div><b>'+title+'</b><small>'+esc(session.user_agent||"Browser/device not recorded")+' · Started '+esc(formatDate(session.created_at))+' · Last active '+esc(formatDate(session.last_seen_at))+' · Expires '+esc(formatDate(session.expires_at))+'</small>'+legacy+'</div>'+revoke+'</div>';
        }).join("")+
        '<div style="padding-top:16px"><button class="btn" id="picho-logout-all-sessions" type="button">Sign out all sessions</button></div>';
      }
    }catch(error){sessionsHost.textContent=error.message||String(error);}
  }

  const originalRenderPage=window.renderPage;
  window.renderPage=function(){
    if(!token())return loginView();
    document.body.classList.remove("picho-auth-screen");
    originalRenderPage();
    if(state.mode==="customer"&&state.page==="sites")customerSitesView();
    else if(state.mode==="customer"&&state.page==="overview")customerOverviewView();
    else if(state.mode==="customer"&&state.page==="releases")customerReleasesView();
    else if(state.mode==="customer"&&state.page==="domains")customerDomainsView();
    else if(state.mode==="customer"&&state.page==="settings")customerSettingsView();
    else if(state.page==="security")securityView();
    else if(state.page==="deployments")deploymentView();
    else if(state.mode==="admin"&&state.page==="overview")adminOverviewView();
    else if(state.mode==="admin"&&state.page==="platform")adminPlatformView();
    else if(state.mode==="admin"&&["customers","tenants","projects","domains"].includes(state.page))adminCollectionView(state.page);
  };
  function addSessionControls() {
    const actions=document.querySelector(".top-actions");
    if(!actions||document.getElementById("picho-logout"))return;
    const button=document.createElement("button");
    button.id="picho-logout";button.type="button";button.className="btn";button.textContent="Sign out";
    actions.appendChild(button);
  }
  function enterSession(accessToken, accountRole) {
    sessionStorage.setItem(tokenKey,accessToken);
    sessionStorage.setItem(roleKey,accountRole);
    state.mode=accountRole==="customer"?"customer":"admin";
    state.page="overview";
    document.getElementById("workspace-name").textContent=accountRole==="customer"?"My workspace":"Platform operations";
    document.getElementById("workspace-subtitle").textContent=accountRole==="customer"?"Customer workspace":"Admin workspace";
    document.querySelectorAll("[data-mode]").forEach(b=>b.classList.toggle("selected",b.dataset.mode===state.mode));
    window.renderPage();
    addSessionControls();
  }
  document.addEventListener("submit",async event=>{
    if(event.target.id==="picho-mfa-challenge-form"){
      event.preventDefault();const out=document.getElementById("picho-mfa-challenge-feedback");out.textContent="Verifying second factor…";
      try{const r=await api("/api/v1/auth/mfa/challenge",{method:"POST",body:JSON.stringify({challenge_token:pendingMfaChallengeToken,code:document.getElementById("picho-mfa-challenge-code").value})});
        const accountRole=pendingMfaRole;pendingMfaChallengeToken=null;pendingMfaRole=null;enterSession(r.access_token,accountRole);
      }catch(error){showError(out,error);}
    }
    if(event.target.id==="picho-mfa-enroll-form"){
      event.preventDefault();const out=document.getElementById("picho-mfa-enroll-feedback");out.textContent="Starting secure authenticator setup…";
      try{const r=await api("/api/v1/auth/mfa/enroll",{method:"POST",body:JSON.stringify({current_password:document.getElementById("picho-mfa-enroll-password").value})});
        pendingMfaSecret=r.secret;pendingMfaUri=r.provisioning_uri;await securityView();
      }catch(error){showError(out,error);}
    }
    if(event.target.id==="picho-mfa-confirm-form"){
      event.preventDefault();const out=document.getElementById("picho-mfa-confirm-feedback");out.textContent="Confirming authenticator…";
      try{const r=await api("/api/v1/auth/mfa/confirm",{method:"POST",body:JSON.stringify({code:document.getElementById("picho-mfa-confirm-code").value})});
        pendingMfaSecret=null;pendingMfaUri=null;
        document.getElementById("picho-mfa-panel").innerHTML='<h3>MFA enabled</h3><p>Save these recovery codes somewhere secure. Each code works once. They will not be shown again.</p><pre style="white-space:pre-wrap;padding:16px;background:var(--surface-muted)">'+esc(r.recovery_codes.join("\n"))+'</pre><p>You have been signed out of all sessions. Sign in again using your authenticator.</p><button class="btn" id="picho-mfa-return-login" type="button">Return to sign in</button>';
        sessionStorage.removeItem(tokenKey);sessionStorage.removeItem(roleKey);document.getElementById("picho-logout")?.remove();
      }catch(error){showError(out,error);}
    }
    if(event.target.id==="picho-mfa-disable-form"){
      event.preventDefault();const out=document.getElementById("picho-mfa-disable-feedback");out.textContent="Verifying and disabling MFA…";
      try{const r=await api("/api/v1/auth/mfa/disable",{method:"POST",body:JSON.stringify({current_password:document.getElementById("picho-mfa-disable-password").value,code:document.getElementById("picho-mfa-disable-code").value})});
        sessionStorage.removeItem(tokenKey);sessionStorage.removeItem(roleKey);document.getElementById("picho-logout")?.remove();pendingMfaSecret=null;pendingMfaUri=null;loginView();message(r.message||"MFA disabled.");
      }catch(error){showError(out,error);}
    }
    if(event.target.id==="picho-login-form"){
      event.preventDefault();const out=document.getElementById("picho-login-error");out.textContent="Signing in…";
      try{
        const r=await api("/api/v1/auth/login",{method:"POST",body:JSON.stringify({email:document.getElementById("picho-email").value,password:document.getElementById("picho-password").value})});
        const accountRole=r.role;
        if(accountRole!=="operator"&&accountRole!=="customer")throw new Error("Account role was not returned by authentication.");
        if(r.mfa_required){showMfaChallenge(accountRole,r.challenge_token);return;}
        enterSession(r.access_token,accountRole);
      }catch(error){
        if(error.message==="customer_email_verification_required"){
          out.textContent="Verify your email first. You can request another verification link below.";
          const resend=document.getElementById("resend-email");if(resend)resend.value=document.getElementById("picho-email").value;
        }else showError(out,error);
      }
    }
    if(event.target.id==="picho-customer-register"){
      event.preventDefault();const out=document.getElementById("customer-register-error");const email=document.getElementById("register-email").value;out.textContent="Creating workspace and sending verification email…";
      try{await api("/api/v1/customers/register",{method:"POST",body:JSON.stringify({email:email,password:document.getElementById("register-password").value,workspace_name:document.getElementById("register-workspace-name").value,workspace_slug:document.getElementById("workspace-slug").value})});
        out.textContent="Workspace created. Check your inbox and confirm your email before signing in.";
        document.getElementById("picho-customer-register").reset();
        document.getElementById("resend-email").value=email;
      }catch(error){showError(out,error);}
    }
    if(event.target.id==="picho-password-reset-request"){
      event.preventDefault();const out=document.getElementById("password-reset-request-feedback");out.textContent="Requesting a password reset…";
      try{const r=await api("/api/v1/customers/password-reset/request",{method:"POST",body:JSON.stringify({email:document.getElementById("password-reset-email").value})});
        out.textContent=r.message||"If an eligible account exists, a password reset email will be sent.";event.target.reset();
      }catch(error){showError(out,error);}
    }
    if(event.target.id==="picho-resend-verification"){
      event.preventDefault();const out=document.getElementById("resend-feedback");out.textContent="Requesting a verification email…";
      try{const r=await api("/api/v1/customers/resend-verification",{method:"POST",body:JSON.stringify({email:document.getElementById("resend-email").value})});
        out.textContent=r.message||"If the account needs verification, an email will be sent.";
      }catch(error){showError(out,error);}
    }
    if(event.target.id==="picho-domain-form"){
      event.preventDefault();const out=document.getElementById("picho-domain-feedback");out.textContent="Creating DNS challenge…";
      try{const result=await api("/api/v1/customer/domains",{method:"POST",body:JSON.stringify({site_id:document.getElementById("domain-site").value||null,hostname:document.getElementById("domain-hostname").value})});out.textContent="Domain added. Create TXT record _picho-verification."+result.hostname+" with value "+result.verification_token;event.target.reset();await loadCustomerDomains();}
      catch(error){showError(out,error);}
    }
    if(event.target.id==="picho-release-form"){
      event.preventDefault();const out=document.getElementById("picho-release-feedback");const file=document.getElementById("release-archive").files[0];const siteId=document.getElementById("release-site").value;
      if(!file||!siteId){out.textContent="Choose a website and ZIP archive.";return;}
      out.textContent="Uploading and validating archive…";
      try{const form=new FormData();form.append("file",file);const result=await api("/api/v1/customer/sites/"+encodeURIComponent(siteId)+"/releases",{method:"POST",body:form});out.textContent="Archive stored. SHA-256: "+result.sha256;await loadReleaseRows(siteId);}
      catch(error){showError(out,error);}
    }
    if(event.target.id==="picho-admin-customer-form"){
      event.preventDefault();const out=document.getElementById("admin-customer-feedback");out.textContent="Creating and activating customer workspace…";
      try{const result=await api("/api/v1/admin/customers",{method:"POST",body:JSON.stringify({email:document.getElementById("admin-customer-email").value,password:document.getElementById("admin-customer-password").value,workspace_name:document.getElementById("admin-workspace-name").value,workspace_slug:document.getElementById("admin-workspace-slug").value,hosting_plan_slug:document.getElementById("admin-hosting-plan").value})});
        event.target.reset();out.textContent="Customer workspace is active. Share the temporary password securely with "+result.customer.email+".";const refresh=document.getElementById("picho-admin-refresh");if(refresh)refresh.click();
      }catch(error){showError(out,error);}
    }
    if(event.target.id==="picho-site-form"){
      event.preventDefault();const out=document.getElementById("picho-site-feedback");out.textContent="Creating website…";
      try{await api("/api/v1/customer/sites",{method:"POST",body:JSON.stringify({name:document.getElementById("site-name").value,slug:document.getElementById("site-slug").value,plan:document.getElementById("site-plan").value})});event.target.reset();out.textContent="Website project created.";await loadSites();}
      catch(error){showError(out,error);}
    }
    if(event.target.id==="picho-deployment-form"){
      event.preventDefault();const out=document.getElementById("picho-deployment-feedback");out.textContent="Recording deployment intent…";
      try{const key=crypto.randomUUID?crypto.randomUUID():"picho-"+Date.now()+"-"+Math.random().toString(16).slice(2);
        const r=await api("/api/v1/deployments",{method:"POST",headers:{"Idempotency-Key":key},body:JSON.stringify({name:document.getElementById("picho-project-name").value,repository_url:document.getElementById("picho-repository").value,branch:document.getElementById("picho-branch").value,runtime:document.getElementById("picho-runtime").value,plan:document.getElementById("picho-plan").value})});
        out.textContent="Intent "+r.deployment_id+" recorded ("+r.status+"). Workload execution is not enabled.";event.target.reset();document.getElementById("picho-branch").value="main";await loadDeployments();
      }catch(error){showError(out,error);}
    }
  });
  document.addEventListener("click",event=>{
    const portal=event.target.closest("[data-login-portal]");
    if(portal){
      document.querySelectorAll("[data-login-portal]").forEach(button=>button.classList.toggle("active",button===portal));
      const context=document.getElementById("picho-auth-context");
      if(context)context.textContent=portal.dataset.loginPortal==="customer"?"Sign in to manage your websites, domains, releases and support.":"Sign in to manage Picho customers, tenants and platform operations.";
      return;
    }
    const authPanel=event.target.closest("[data-auth-panel]");
    if(authPanel){
      const panel=authPanel.dataset.authPanel;
      document.querySelectorAll("[data-auth-panel-content]").forEach(node=>node.hidden=node.dataset.authPanelContent!==panel);
      document.querySelectorAll("[data-auth-panel]").forEach(node=>node.classList.toggle("active",node===authPanel));
      return;
    }
    const revokeSession=event.target.closest("[data-revoke-session]");
    if(revokeSession){
      api("/api/v1/auth/sessions/"+encodeURIComponent(revokeSession.dataset.revokeSession),{method:"DELETE"})
        .then(()=>{message("Session revoked.");securityView();}).catch(error=>message(error.message,true));
      return;
    }
    if(event.target.closest("#picho-logout-all-sessions")){
      api("/api/v1/auth/logout-all",{method:"POST"}).then(()=>{
        sessionStorage.removeItem(tokenKey);sessionStorage.removeItem(roleKey);document.getElementById("picho-logout")?.remove();
        loginView();message("All sessions have been signed out.");
      }).catch(error=>message(error.message,true));
      return;
    }
    if(event.target.closest("#picho-mfa-cancel")){pendingMfaChallengeToken=null;pendingMfaRole=null;loginView();return;}
    if(event.target.closest("#picho-mfa-return-login")){loginView();return;}
    if(event.target.closest("#picho-logout")){event.preventDefault();sessionStorage.removeItem(tokenKey);sessionStorage.removeItem(roleKey);state.mode="admin";state.page="overview";document.getElementById("picho-logout")?.remove();loginView();return;}
    if(event.target.closest("#picho-show-customer-create")){const panel=document.getElementById("picho-customer-create-panel");if(panel)panel.hidden=!panel.hidden;return;}
    if(event.target.closest("#picho-refresh-deployments"))loadDeployments();

    const editDeployment=event.target.closest("[data-edit-deployment]");
    if(editDeployment){
      let req={};try{req=JSON.parse(editDeployment.dataset.request||"{}");}catch(_){}
      const name=window.prompt("Project name:",req.name||"");if(name===null)return;
      const repository_url=window.prompt("Repository URL:",req.repository_url||"");if(repository_url===null)return;
      const branch=window.prompt("Branch:",req.branch||"main");if(branch===null)return;
      const runtime=window.prompt("Runtime (static, python, node):",req.runtime||"static");if(runtime===null)return;
      const plan=window.prompt("Plan (shared or dedicated):",req.plan||"shared");if(plan===null)return;
      api("/api/v1/deployments/"+encodeURIComponent(editDeployment.dataset.editDeployment),{method:"PATCH",body:JSON.stringify({name,repository_url,branch,runtime,plan,commit_sha:req.commit_sha||null})})
        .then(()=>{message("Deployment intent updated; no workload was started.");loadDeployments();}).catch(error=>message(error.message,true));
      return;
    }
    const cancelDeployment=event.target.closest("[data-cancel-deployment]");
    if(cancelDeployment){if(!confirm("Cancel this queued deployment intent? No workload has been started."))return;api("/api/v1/deployments/"+encodeURIComponent(cancelDeployment.dataset.cancelDeployment)+"/cancel",{method:"POST"}).then(()=>{message("Deployment intent cancelled.");loadDeployments();}).catch(error=>message(error.message,true));return;}
    const retryDeployment=event.target.closest("[data-retry-deployment]");
    if(retryDeployment){if(!confirm("Re-queue this failed deployment intent? This records a retry only; workload execution remains disabled."))return;api("/api/v1/deployments/"+encodeURIComponent(retryDeployment.dataset.retryDeployment)+"/retry",{method:"POST"}).then(()=>{message("Deployment intent re-queued; no workload was started.");loadDeployments();}).catch(error=>message(error.message,true));return;}

    const openSiteReleases=event.target.closest("[data-open-site-releases]");
    if(openSiteReleases){sessionStorage.setItem("picho.release.site",openSiteReleases.dataset.openSiteReleases);state.page="releases";window.renderPage();return;}
    const suspendSite=event.target.closest("[data-suspend-site]");
    if(suspendSite){if(!confirm("Suspend this website? Its public domain routing will stop until you reactivate it."))return;api("/api/v1/customer/sites/"+encodeURIComponent(suspendSite.dataset.suspendSite)+"/suspend",{method:"POST"}).then(()=>{message("Website suspended.");loadSites();}).catch(error=>message(error.message,true));return;}
    const reactivateSite=event.target.closest("[data-reactivate-site]");
    if(reactivateSite){if(!confirm("Reactivate this website and restore its published release?"))return;api("/api/v1/customer/sites/"+encodeURIComponent(reactivateSite.dataset.reactivateSite)+"/reactivate",{method:"POST"}).then(()=>{message("Website reactivated.");loadSites();}).catch(error=>message(error.message,true));return;}
    const deleteSite=event.target.closest("[data-delete-site]");
    if(deleteSite){
      if(!confirm("Delete this website project? Picho permits deletion only when it has no domains, releases or publication jobs."))return;
      api("/api/v1/customer/sites/"+encodeURIComponent(deleteSite.dataset.deleteSite),{method:"DELETE"})
        .then(()=>{message("Website project deleted.");loadSites();})
        .catch(error=>message(error.message,true));
      return;
    }
    const editSite=event.target.closest("[data-edit-site]");
    if(editSite){
      const name=window.prompt("Website name:",editSite.dataset.siteName);
      if(name===null)return;
      const slug=window.prompt("Project slug (lowercase letters, numbers and hyphens):",editSite.dataset.siteSlug);
      if(slug===null)return;
      const plan=window.prompt("Hosting plan (shared or dedicated):",editSite.dataset.sitePlan);
      if(plan===null)return;
      api("/api/v1/customer/sites/"+encodeURIComponent(editSite.dataset.editSite),{
        method:"PATCH",body:JSON.stringify({name,slug,plan})
      }).then(()=>{message("Website details updated.");loadSites();})
        .catch(error=>message(error.message,true));
      return;
    }
    const adminCustomerStatus=event.target.closest("[data-admin-customer-status]");
    if(adminCustomerStatus){const next=adminCustomerStatus.dataset.nextStatus;const reason=window.prompt((next==="suspended"?"Suspend":"Reactivate")+" customer — enter an audit reason:");if(reason===null)return;if(reason.trim().length<3){message("Please enter an audit reason of at least 3 characters.",true);return;}adminCustomerStatus.disabled=true;api("/api/v1/admin/customers/"+encodeURIComponent(adminCustomerStatus.dataset.adminCustomerStatus)+"/status",{method:"PATCH",body:JSON.stringify({status:next,reason:reason.trim()})}).then(()=>{message("Customer account "+next+".");adminCollectionView("customers");}).catch(error=>{adminCustomerStatus.disabled=false;message(error.message,true);});return;}
    const adminDeleteDomain=event.target.closest("[data-admin-delete-domain]");
    if(adminDeleteDomain){const verified=adminDeleteDomain.dataset.domainStatus==="verified";const warning=verified?"This is a VERIFIED domain. Force-delete its registration? This may affect live routing.":"Delete this pending domain registration?";if(!confirm(warning))return;const force=verified?"?force=true":"";api("/api/v1/admin/domains/"+encodeURIComponent(adminDeleteDomain.dataset.adminDeleteDomain)+force,{method:"DELETE"}).then(()=>{message("Domain registration deleted.");adminCollectionView("domains");}).catch(error=>message(error.message,true));return;}
    const copyDomainTxt=event.target.closest("[data-copy-domain-txt]");
    if(copyDomainTxt){
      navigator.clipboard.writeText(copyDomainTxt.dataset.txtValue)
        .then(()=>message("TXT verification value copied."))
        .catch(()=>message("Clipboard access was unavailable. Select and copy the displayed TXT value.",true));
      return;
    }
    const reassignDomain=event.target.closest("[data-reassign-domain]");
    if(reassignDomain){
      const select=document.getElementById("domain-site-"+reassignDomain.dataset.reassignDomain);
      if(!select)return;
      if(!select.value){message("Choose a website before attaching this domain.",true);return;}
      if(!confirm("Move this domain to the selected website? Verified routing will switch to that website."))return;
      api("/api/v1/customer/domains/"+encodeURIComponent(reassignDomain.dataset.reassignDomain),{
        method:"PATCH",body:JSON.stringify({site_id:select.value})
      }).then(async()=>{await loadCustomerDomains();message("Domain association updated.");})
        .catch(error=>message(error.message,true));
      return;
    }
    const disableDomain=event.target.closest("[data-disable-domain]");
    if(disableDomain){if(!confirm("Disable this domain now? Its hostname will stop serving the website and new TLS authorization will be blocked."))return;api("/api/v1/customer/domains/"+encodeURIComponent(disableDomain.dataset.disableDomain)+"/disable",{method:"POST"}).then(()=>{message("Domain routing disabled.");loadCustomerDomains();}).catch(error=>message(error.message,true));return;}
    const deleteDisabledDomain=event.target.closest("[data-delete-disabled-domain]");
    if(deleteDisabledDomain){if(!confirm("Permanently delete this disabled domain registration? The domain must be re-added and verified to use it again."))return;api("/api/v1/customer/domains/"+encodeURIComponent(deleteDisabledDomain.dataset.deleteDisabledDomain)+"/disabled",{method:"DELETE"}).then(()=>{message("Disabled domain deleted.");loadCustomerDomains();}).catch(error=>message(error.message,true));return;}
    const verifyDomain=event.target.closest("[data-verify-domain]");
    if(verifyDomain){api("/api/v1/customer/domains/"+encodeURIComponent(verifyDomain.dataset.verifyDomain)+"/verify",{method:"POST"}).then(result=>{if(result.status==="verified")message("Domain ownership verified.");else message("TXT challenge not found yet. Check your DNS record and try again.",true);loadCustomerDomains();}).catch(error=>message(error.message,true));}
    const regenerateDomain=event.target.closest("[data-regenerate-domain]");
    if(regenerateDomain){if(!confirm("Generate a new TXT verification token? Replace the old TXT value in your DNS provider."))return;api("/api/v1/customer/domains/"+encodeURIComponent(regenerateDomain.dataset.regenerateDomain)+"/regenerate-token",{method:"POST"}).then(async()=>{await loadCustomerDomains();message("New TXT token generated. Update your DNS record.");}).catch(error=>message(error.message,true));}
    const deleteDomain=event.target.closest("[data-delete-domain]");
    if(deleteDomain){if(!confirm("Delete this pending domain registration? This cannot be undone."))return;api("/api/v1/customer/domains/"+encodeURIComponent(deleteDomain.dataset.deleteDomain),{method:"DELETE"}).then(()=>{message("Pending domain registration deleted.");loadCustomerDomains();}).catch(error=>message(error.message,true));}
    const publishRelease=event.target.closest("[data-publish-release]");
    if(publishRelease){const siteId=document.getElementById("release-site")?.value;const releaseId=publishRelease.dataset.publishRelease;if(siteId&&releaseId){publishRelease.disabled=true;api("/api/v1/customer/sites/"+encodeURIComponent(siteId)+"/releases/"+encodeURIComponent(releaseId)+"/publish",{method:"POST"}).then(result=>{message(result.status==="queued"?"Publication queued. Your current live release remains active until publishing succeeds.":"Release activated.");loadReleaseRows(siteId);}).catch(error=>message(error.message,true));}}
    const rollbackRelease=event.target.closest("[data-rollback-release]");
    if(rollbackRelease){const siteId=document.getElementById("release-site")?.value;const releaseId=rollbackRelease.dataset.rollbackRelease;if(siteId&&releaseId){rollbackRelease.disabled=true;api("/api/v1/customer/sites/"+encodeURIComponent(siteId)+"/releases/"+encodeURIComponent(releaseId)+"/rollback",{method:"POST"}).then(()=>{message("Previous release restored.");loadReleaseRows(siteId);}).catch(error=>message(error.message,true));}}
    const selectRelease=event.target.closest("[data-select-release]");
    if(selectRelease){const siteId=document.getElementById("release-site")?.value;const releaseId=selectRelease.dataset.selectRelease;if(siteId&&releaseId){api("/api/v1/customer/sites/"+encodeURIComponent(siteId)+"/releases/"+encodeURIComponent(releaseId)+"/select",{method:"POST"}).then(()=>loadReleaseRows(siteId)).catch(error=>alert(error.message));}}
    const mode=event.target.closest("[data-mode]");
    if(!mode)return;
    event.preventDefault();event.stopImmediatePropagation();
    if(mode.dataset.mode==="customer"&&role()==="customer"){state.mode="customer";state.page="overview";window.renderPage();}
    else if(mode.dataset.mode==="admin"&&role()==="operator"){state.mode="admin";state.page="overview";window.renderPage();}
    else if(mode.dataset.mode==="customer")message("Sign in with a customer account to open a customer workspace.",true);
    else message("Operator access is required for platform administration.",true);
  },true);
  if(token()){
    api("/api/v1/auth/me").then(identity=>{sessionStorage.setItem(roleKey,identity.role);state.mode=identity.role==="customer"?"customer":"admin";addSessionControls();document.querySelectorAll("[data-mode]").forEach(b=>b.classList.toggle("selected",b.dataset.mode===state.mode));window.renderPage();})
      .catch(()=>{sessionStorage.removeItem(tokenKey);sessionStorage.removeItem(roleKey);loginView();});
  }else loginView();
})();