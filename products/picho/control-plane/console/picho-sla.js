/* PH-10.3.4.5 operator SLA monitoring dashboard. */
(() => {
  const opsToken = () => sessionStorage.getItem("picho.operator.token");
  const esc = value => String(value ?? "").replace(/[&<>"']/g, c =>
    ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
  const date = value => value ? new Date(value).toLocaleString() : "—";
  let bucket = "all";
  let approachingMinutes = 60;
  let selectedTicket = "";
  let currentRules = [];
  let editingRule = "";
  let slaRenderSequence = 0;
  let slaRulesRenderSequence = 0;
  let slaRuleAuditSequence = 0;
  let slaTicketAuditSequence = 0;
  async function opsApi(path, options = {}) {
    const headers = new Headers(options.headers || {});
    if (opsToken()) headers.set("Authorization", "Bearer " + opsToken());
    const response = await fetch(path, {...options, headers});
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data?.detail || ("Request failed (" + response.status + ")"));
    return data;
  }
  function addSlaNav() {
    if (typeof adminNav !== "undefined" && !adminNav.some(x => x.page === "sla")) {
      if (!adminNav.some(x => x.section === "SUPPORT")) adminNav.push({section:"SUPPORT"});
      adminNav.push({page:"sla",icon:"◷",label:"SLA monitor"});
      adminNav.push({page:"sla-rules",icon:"⚙",label:"SLA rules"});
    }
  }
  const health = value => {
    const label = String(value || "not_scheduled").replaceAll("_", " ");
    const tone = value === "breached" ? "pending" : "";
    return '<span class="status ' + tone + '">' + esc(label) + '</span>';
  };
  async function renderSla() {
    if (state.page !== "sla" || state.mode !== "admin") { slaRenderSequence += 1; return; }
    const renderSequence = ++slaRenderSequence;
    const isCurrent = () => renderSequence === slaRenderSequence && state.page === "sla" && state.mode === "admin";
    document.getElementById("crumb").textContent = "SLA monitor";
    document.getElementById("page-title").textContent = "Support SLA monitor";
    document.getElementById("page-description").textContent =
      "Track response and resolution commitments, compliance and escalation history.";
    document.getElementById("eyebrow").textContent = "PLATFORM OPERATIONS";
    document.getElementById("navigation").innerHTML = navMarkup();
    document.getElementById("heading-actions").innerHTML =
      '<button class="btn" id="sla-manage-rules">Manage rules</button><button class="btn" id="sla-refresh">Refresh</button>';
    const host = document.getElementById("page-content");
    host.innerHTML = '<div class="panel"><div class="panel-title">Loading SLA status…</div></div>';
    try {
      const params = "?approaching_minutes=" + approachingMinutes;
      const [summary, rows] = await Promise.all([
        opsApi("/api/v1/admin/support/sla/summary" + params),
        opsApi("/api/v1/admin/support/sla/tickets?bucket=" + encodeURIComponent(bucket) +
          "&limit=100&offset=0&approaching_minutes=" + approachingMinutes)
      ]);
      if (!isCurrent()) return;
      const metrics = [
        ["ACTIVE", summary.active], ["PAUSED", summary.paused], ["BREACHED", summary.breached],
        ["APPROACHING", summary.approaching], ["ON TRACK", summary.on_track],
        ["COMPLETED", summary.completed], ["BREACH EVENTS · 24H", summary.breach_events_24h]
      ];
      const cards = metrics.map(([label,value]) =>
        '<div class="panel"><div class="panel-sub">' + esc(label) +
        '</div><div style="font-size:28px;font-weight:700;margin-top:8px">' +
        esc(value) + '</div></div>').join("");
      const compliance = '<div class="grid" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:12px;margin-top:12px">' +
        '<div class="panel"><div class="panel-sub">FIRST RESPONSE COMPLIANCE</div><div style="font-size:26px;font-weight:700;margin-top:8px">' +
        esc(summary.response_compliance_percent) + '%</div><small>' + esc(summary.response_compliant) +
        ' of ' + esc(summary.response_samples) + ' measured</small></div>' +
        '<div class="panel"><div class="panel-sub">RESOLUTION COMPLIANCE</div><div style="font-size:26px;font-weight:700;margin-top:8px">' +
        esc(summary.resolution_compliance_percent) + '%</div><small>' + esc(summary.resolution_compliant) +
        ' of ' + esc(summary.resolution_samples) + ' measured</small></div></div>';
      const table = rows.length ? '<div class="table-wrap"><table><thead><tr>' +
        '<th>TICKET</th><th>WORKSPACE</th><th>PRIORITY</th><th>STATUS</th>' +
        '<th>FIRST RESPONSE</th><th>RESOLUTION</th><th>ASSIGNED TO</th><th></th></tr></thead><tbody>' +
        rows.map(row => '<tr><td><strong>' + esc(row.subject) + '</strong><br><small>' +
          esc(row.ticket_id) + '</small></td><td>' + esc(row.tenant_name) + '</td><td>' +
          esc(row.priority) + '</td><td>' + esc(row.ticket_status) + '</td><td>' +
          health(row.response_health) + '<br><small>' + esc(date(row.first_response_due_at)) +
          '</small></td><td>' + health(row.resolution_health) + '<br><small>' +
          esc(date(row.resolution_due_at)) + '</small></td><td>' +
          esc(row.assigned_to || "Unassigned") + '</td><td><button class="btn" data-sla-audit="' +
          esc(row.ticket_id) + '">History</button></td></tr>').join("") +
        '</tbody></table></div>' :
        '<div class="empty"><h3>No tickets in this SLA view</h3><p>Tickets with initialized SLA records will appear here.</p></div>';
      host.innerHTML = '<div class="grid" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:12px">' +
        cards + '</div>' + compliance +
        '<div class="panel" style="margin-top:16px"><div class="panel-head"><div><div class="panel-title">SLA ticket queue</div>' +
        '<div class="panel-sub">Approaching window: ' + approachingMinutes +
        ' minutes · SLA metadata only; conversation content is not shown</div></div>' +
        '<div style="display:flex;gap:8px;flex-wrap:wrap"><select id="sla-bucket" aria-label="Filter SLA tickets">' +
        ["all","breached","approaching","on_track","paused","completed"].map(x =>
          '<option value="' + x + '"' + (bucket === x ? ' selected' : '') + '>' +
          (x === "all" ? "All tickets" : x.replaceAll("_"," ")) + '</option>').join("") +
        '</select><select id="sla-window" aria-label="Approaching deadline window">' +
        [30,60,120,240,480].map(x => '<option value="' + x + '"' +
          (approachingMinutes === x ? ' selected' : '') + '>' + x + ' min window</option>').join("") +
        '</select></div></div>' + table +
        '<div id="sla-audit-panel"></div><p id="sla-feedback" role="status" style="padding:12px"></p></div>';
      if (selectedTicket) loadAudit(selectedTicket);
    } catch (error) {
      if (isCurrent()) host.innerHTML = '<div class="notice api-error">' + esc(error.message) + '</div>';
    }
  }
  async function renderSlaRules() {
    if (state.page !== "sla-rules" || state.mode !== "admin") { slaRulesRenderSequence += 1; return; }
    const renderSequence = ++slaRulesRenderSequence;
    const isCurrent = () => renderSequence === slaRulesRenderSequence && state.page === "sla-rules" && state.mode === "admin";
    document.getElementById("crumb").textContent = "SLA rules";
    document.getElementById("page-title").textContent = "SLA warning and escalation rules";
    document.getElementById("page-description").textContent =
      "Configure business-minute warning windows and escalation tiers by priority.";
    document.getElementById("eyebrow").textContent = "PLATFORM OPERATIONS";
    document.getElementById("navigation").innerHTML = navMarkup();
    document.getElementById("heading-actions").innerHTML =
      '<button class="btn" id="sla-rules-back">Back to SLA monitor</button><button class="btn" id="sla-rules-refresh">Refresh</button>';
    const host = document.getElementById("page-content");
    host.innerHTML = '<div class="panel"><div class="panel-title">Loading SLA rules…</div></div>';
    try {
      currentRules = await opsApi("/api/v1/admin/support/sla/rules");
      if (!isCurrent()) return;
      const rows = currentRules.map(rule =>
        '<tr><td>' + esc(rule.priority) + '</td><td>' + esc(rule.metric) + '</td><td>' +
        esc(rule.trigger_type.replaceAll("_"," ")) + '</td><td>' +
        esc(rule.threshold_business_minutes) + ' min</td><td>' + esc(rule.escalation_level) +
        '</td><td>' + (rule.enabled ? '<span class="status">Enabled</span>' : '<span class="status pending">Disabled</span>') +
        '</td><td><button class="btn" data-rule-edit="' + esc(rule.id) + '">Edit</button> ' +
        '<button class="btn" data-rule-toggle="' + esc(rule.id) + '">' +
        (rule.enabled ? 'Disable' : 'Enable') + '</button></td></tr>'
      ).join("");
      host.innerHTML =
        '<div class="notice">Thresholds are measured in the ticket’s snapshotted business calendar. A before-deadline rule warns when the remaining business time reaches its threshold; an after-breach rule escalates once the configured business time has elapsed. No defaults are created automatically.</div>' +
        '<div class="panel" style="margin-top:14px"><div class="panel-head"><div><div class="panel-title" id="sla-rule-form-title">' +
        (editingRule ? 'Edit rule' : 'Add SLA rule') + '</div><div class="panel-sub">One row represents one priority, metric, trigger, threshold and escalation level.</div></div></div>' +
        '<form id="sla-rule-form" class="form-row" style="align-items:end;flex-wrap:wrap">' +
        '<div class="field"><label for="rule-priority">Priority</label><select id="rule-priority">' +
        ["low","normal","high","urgent"].map(x=>'<option>'+x+'</option>').join("") + '</select></div>' +
        '<div class="field"><label for="rule-metric">Metric</label><select id="rule-metric"><option value="response">First response</option><option value="resolution">Resolution</option></select></div>' +
        '<div class="field"><label for="rule-trigger">Trigger</label><select id="rule-trigger"><option value="before_deadline">Before deadline warning</option><option value="after_breach">After breach escalation</option></select></div>' +
        '<div class="field"><label for="rule-threshold">Business minutes</label><input id="rule-threshold" type="number" min="1" max="525600" value="30" required></div>' +
        '<div class="field"><label for="rule-level">Escalation level</label><input id="rule-level" type="number" min="1" max="10" value="1" required></div>' +
        '<div class="field"><label for="rule-enabled">Status</label><select id="rule-enabled"><option value="true">Enabled</option><option value="false">Disabled</option></select></div>' +
        '<button class="btn primary" type="submit">' + (editingRule ? 'Save changes' : 'Create rule') + '</button>' +
        (editingRule ? '<button class="btn" type="button" id="rule-cancel">Cancel</button>' : '') +
        '</form><p id="sla-rule-feedback" role="status" style="padding:8px 0"></p></div>' +
        '<div class="panel" style="margin-top:14px"><div class="panel-head"><div><div class="panel-title">Configured rules</div><div class="panel-sub">' +
        currentRules.length + ' rule(s) · Changes are audited</div></div></div>' +
        (rows ? '<div class="table-wrap"><table><thead><tr><th>PRIORITY</th><th>METRIC</th><th>TRIGGER</th><th>THRESHOLD</th><th>LEVEL</th><th>STATUS</th><th>ACTIONS</th></tr></thead><tbody>' + rows + '</tbody></table></div>' :
        '<div class="empty"><h3>No SLA rules configured</h3><p>Add explicit warning and escalation thresholds. Until then, the monitor will not generate warning or tiered escalation events.</p></div>') +
        '</div><div class="panel" style="margin-top:14px"><div class="panel-head"><div><div class="panel-title">Recent rule changes</div><div class="panel-sub">Operator audit history</div></div></div><div id="sla-rule-audit">Loading audit history…</div></div>';
      if (editingRule) {
        const rule = currentRules.find(item => item.id === editingRule);
        if (rule) {
          document.getElementById("rule-priority").value = rule.priority;
          document.getElementById("rule-metric").value = rule.metric;
          document.getElementById("rule-trigger").value = rule.trigger_type;
          document.getElementById("rule-threshold").value = rule.threshold_business_minutes;
          document.getElementById("rule-level").value = rule.escalation_level;
          document.getElementById("rule-enabled").value = String(rule.enabled);
        }
      }
      loadRuleAudit();
    } catch (error) {
      if (isCurrent()) host.innerHTML = '<div class="notice api-error">' + esc(error.message) + '</div>';
    }
  }
  async function loadRuleAudit() {
    if (state.page !== "sla-rules" || state.mode !== "admin") return;
    const renderSequence = slaRulesRenderSequence;
    const auditSequence = ++slaRuleAuditSequence;
    const isCurrent = () => auditSequence === slaRuleAuditSequence && renderSequence === slaRulesRenderSequence && state.page === "sla-rules" && state.mode === "admin";
    const host = document.getElementById("sla-rule-audit");
    if (!host) return;
    try {
      const events = await opsApi("/api/v1/admin/support/sla/rules/audit?limit=50");
      if (!isCurrent()) return;
      host.innerHTML = events.length ? '<div class="table-wrap"><table><thead><tr><th>CHANGE</th><th>RULE</th><th>OPERATOR</th><th>NEW VALUES</th><th>TIME</th></tr></thead><tbody>' +
        events.map(event => '<tr><td>' + esc(event.action) + '</td><td>' + esc(event.rule_id) +
          '</td><td>' + esc(event.actor_identifier) + '</td><td>' + esc(JSON.stringify(event.new_values || {})) +
          '</td><td>' + esc(date(event.occurred_at)) + '</td></tr>').join("") +
        '</tbody></table></div>' : '<p style="padding:14px">No rule changes recorded.</p>';
    } catch (error) {
      if (isCurrent()) host.innerHTML = '<p class="notice api-error">' + esc(error.message) + '</p>';
    }
  }
  async function saveRule(event) {
    event.preventDefault();
    const feedback = document.getElementById("sla-rule-feedback");
    const payload = {
      priority: document.getElementById("rule-priority").value,
      metric: document.getElementById("rule-metric").value,
      trigger_type: document.getElementById("rule-trigger").value,
      threshold_business_minutes: Number(document.getElementById("rule-threshold").value),
      escalation_level: Number(document.getElementById("rule-level").value),
      enabled: document.getElementById("rule-enabled").value === "true"
    };
    try {
      await opsApi("/api/v1/admin/support/sla/rules" + (editingRule ? "/" + encodeURIComponent(editingRule) : ""), {
        method: editingRule ? "PATCH" : "POST",
        headers: {"Content-Type":"application/json"},
        body: JSON.stringify(payload)
      });
      editingRule = "";
      await renderSlaRules();
    } catch (error) {
      if (feedback) feedback.textContent = error.message;
    }
  }
  async function toggleRule(ruleId) {
    const rule = currentRules.find(item => item.id === ruleId);
    if (!rule) return;
    try {
      await opsApi("/api/v1/admin/support/sla/rules/" + encodeURIComponent(ruleId), {
        method: "PATCH", headers: {"Content-Type":"application/json"},
        body: JSON.stringify({...rule, enabled: !rule.enabled})
      });
      await renderSlaRules();
    } catch (error) {
      const feedback = document.getElementById("sla-rule-feedback");
      if (feedback) feedback.textContent = error.message;
    }
  }
  async function loadAudit(ticketId) {
    if (state.page !== "sla" || state.mode !== "admin") return;
    const renderSequence = slaRenderSequence;
    const auditSequence = ++slaTicketAuditSequence;
    const isCurrent = () => auditSequence === slaTicketAuditSequence && renderSequence === slaRenderSequence && state.page === "sla" && state.mode === "admin";
    const panel = document.getElementById("sla-audit-panel");
    if (!panel) return;
    panel.innerHTML = '<div class="panel-sub" style="padding:14px">Loading escalation history…</div>';
    try {
      const events = await opsApi("/api/v1/admin/support/sla/tickets/" +
        encodeURIComponent(ticketId) + "/audit?limit=100");
      if (!isCurrent()) return;
      panel.innerHTML = '<div style="padding:16px;border-top:1px solid #e6ebf1"><div class="panel-title">SLA audit and escalation history</div>' +
        '<div class="panel-sub">Ticket ' + esc(ticketId) + '</div>' +
        (events.length ? '<div class="table-wrap"><table><thead><tr><th>EVENT</th><th>ACTOR</th><th>DETAILS</th><th>TIME</th></tr></thead><tbody>' +
          events.map(event => '<tr><td>' + esc(event.event_type.replaceAll("_"," ")) +
            '</td><td>' + esc(event.actor_role) + (event.actor_identifier ? '<br><small>' + esc(event.actor_identifier) + '</small>' : '') +
            '</td><td>' + esc(JSON.stringify(event.details || {})) + '</td><td>' +
            esc(date(event.occurred_at)) + '</td></tr>').join("") +
          '</tbody></table></div>' : '<p>No SLA audit events recorded.</p>') + '</div>';
    } catch (error) {
      if (isCurrent()) panel.innerHTML = '<p class="notice api-error">' + esc(error.message) + '</p>';
    }
  }
  const priorRender = window.renderPage;
  window.renderPage = function() {
    priorRender();
    if (state.page === "sla" && state.mode === "admin") renderSla();
    else slaRenderSequence += 1;
    if (state.page === "sla-rules" && state.mode === "admin") renderSlaRules();
    else slaRulesRenderSequence += 1;
  };
  addSlaNav();
  document.addEventListener("submit", event => {
    if (event.target.id === "sla-rule-form") saveRule(event);
  });
  document.addEventListener("change", event => {
    if (event.target.id === "sla-bucket") {
      bucket = event.target.value;
      selectedTicket = "";
      renderSla();
    } else if (event.target.id === "sla-window") {
      approachingMinutes = Number(event.target.value);
      selectedTicket = "";
      renderSla();
    }
  });
  document.addEventListener("click", event => {
    if (event.target.closest("#sla-refresh")) renderSla();
    if (event.target.closest("#sla-manage-rules")) { state.page = "sla-rules"; renderPage(); }
    if (event.target.closest("#sla-rules-back")) { state.page = "sla"; renderPage(); }
    if (event.target.closest("#sla-rules-refresh")) renderSlaRules();
    if (event.target.closest("#rule-cancel")) { editingRule = ""; renderSlaRules(); }
    const editRule = event.target.closest("[data-rule-edit]");
    if (editRule) { editingRule = editRule.dataset.ruleEdit; renderSlaRules(); }
    const toggle = event.target.closest("[data-rule-toggle]");
    if (toggle) toggleRule(toggle.dataset.ruleToggle);
    const audit = event.target.closest("[data-sla-audit]");
    if (audit) {
      selectedTicket = audit.dataset.slaAudit;
      loadAudit(selectedTicket);
    }
  });
})();
