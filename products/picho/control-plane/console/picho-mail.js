/* Picho Mail customer and operator console. */
(() => {
  const tokenKey="picho.operator.token";
  const token=()=>sessionStorage.getItem(tokenKey);
  const role=()=>sessionStorage.getItem("picho.session.role")||"operator";
  const esc=v=>String(v??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
  async function api(path,options={}) {
    const headers=new Headers(options.headers||{});
    if(token())headers.set("Authorization","Bearer "+token());
    if(options.body&&!headers.has("Content-Type"))headers.set("Content-Type","application/json");
    const res=await fetch(path,{...options,headers});
    const data=res.status===204?null:await res.json().catch(()=>({}));
    if(!res.ok)throw new Error(data?.detail||"Request failed ("+res.status+")");
    return data;
  }
  const notify=(msg,error=false)=>typeof toast==="function"&&toast((error?"Error: ":"")+msg);
  const date=v=>v?new Date(v).toLocaleString():"—";
  let mailRenderSequence=0;
  function panel(title,sub,body){return '<div class="panel"><div class="panel-head"><div><div class="panel-title">'+title+'</div><div class="panel-sub">'+sub+'</div></div></div>'+body+'</div>';}
  function field(label,id,type="text",placeholder="",required=true){return '<div class="field"><label for="'+id+'">'+label+'</label><input id="'+id+'" type="'+type+'" placeholder="'+placeholder+'" '+(required?"required":"")+'></div>';}
  async function customerMail() {
    if(state.page!=="mail"||state.mode!=="customer"){mailRenderSequence+=1;return;}
    const renderSequence=++mailRenderSequence;
    const isCurrent=()=>renderSequence===mailRenderSequence&&state.page==="mail"&&state.mode==="customer";
    const host=document.getElementById("page-content");if(!host)return;
    host.innerHTML='<div class="panel"><div class="empty">Loading Picho Mail…</div></div>';
    try{
      const [domains,boxes,aliases,settings,hostingDomains,domainConnections,brevoStatuses]=await Promise.all([
        api("/api/v1/customer/mail/domains"),api("/api/v1/customer/mail/mailboxes"),
        api("/api/v1/customer/mail/aliases"),api("/api/v1/customer/mail/settings"),
        api("/api/v1/customer/domains"),api("/api/v1/customer/domain-connections"),
        api("/api/v1/customer/mail/brevo-status")]);
      if(!isCurrent())return;
      const mailboxEligibleDomains=domains.filter(d=>["verified","active"].includes(d.status)&&d.registration_status==="registered"&&d.dns_publication_status==="prepared"&&d.dns_status==="verified");
      const domainOptions=mailboxEligibleDomains.map(d=>'<option value="'+esc(d.id)+'">'+esc(d.domain_name)+' · Verified</option>').join("");
      const verifiedHostingDomains=[...new Map(domainConnections.filter(d=>d.status==="active"&&d.connection_type==="ns").map(d=>[String(d.hostname).toLowerCase(),{hostname:d.hostname}])).values()];
      const hostingDomainOptions=verifiedHostingDomains.map(d=>'<option value="'+esc(d.hostname)+'">'+esc(d.hostname)+'</option>').join("");
      const nsManagedDomainNames=new Set(domainConnections.filter(d=>d.status==="active"&&d.connection_type==="ns").map(d=>String(d.hostname).toLowerCase()));
      const domainRows=domains.length?'<div class="table-wrap"><table><thead><tr><th>DOMAIN</th><th>MAIL ACTIVATION</th><th>MAIL DNS</th><th>BREVO</th><th>ACTION</th></tr></thead><tbody>'+
        domains.map(d=>'<tr><td><b>'+esc(d.domain_name)+'</b></td><td>'+(d.registration_status==="registered"&&d.dns_publication_status==="prepared"?'<span style="display:inline-block;padding:4px 8px;border-radius:12px;background:#16a34a;color:#fff;font-weight:700">Verified</span>':d.dns_initial_propagated?'<span style="display:inline-block;padding:4px 8px;border-radius:12px;background:#f59e0b;color:#241500;font-weight:700">DNS ACTIVE</span>':esc(d.status))+'</td><td>'+esc(d.dns_status||"unchecked")+'</td><td>'+esc(d.registration_status||"not_registered")+' · '+esc(d.dns_publication_status||"not_started")+'</td><td>'+(nsManagedDomainNames.has(String(d.domain_name).toLowerCase())?'<button class="btn" data-mail-brevo-dns-pull="'+esc(d.id)+'">Pull Brevo DNS details</button> <button class="btn" data-mail-brevo-customer-refresh="'+esc(d.id)+'">Refresh</button> ':'')+(d.status==="deleting"?'<span class="muted">Deletion in progress</span> <button class="btn" data-mail-domain-retry="'+esc(d.id)+'">Retry</button>':'<button class="btn" data-mail-domain-delete="'+esc(d.id)+'">Delete</button>')+'</td></tr>').join("")+'</tbody></table></div>':'<div class="empty"><p>No mail domains activated.</p></div>';
      const boxRows=boxes.length?'<div class="table-wrap"><table><thead><tr><th>MAILBOX</th><th>QUOTA</th><th>STATUS</th><th>ACTIONS</th></tr></thead><tbody>'+
        boxes.map(b=>'<tr><td><b>'+esc(b.local_part+"@"+b.domain_name)+'</b></td><td>'+esc((Number(b.quota_bytes)/1073741824).toFixed(2))+' GB</td><td><span class="status '+(b.status==="active"?"": "pending")+'">'+esc(b.status)+'</span></td><td><button class="btn" data-mail-password="'+esc(b.id)+'">Password</button> <button class="btn" data-mail-quota="'+esc(b.id)+'">Quota</button> '+(b.status==="active"?'<button class="btn" data-mail-suspend="'+esc(b.id)+'">Suspend</button>':b.status==="suspended"?'<button class="btn" data-mail-reactivate="'+esc(b.id)+'">Reactivate</button>':'')+' <button class="btn" data-mail-delete="'+esc(b.id)+'">Delete</button></td></tr>').join("")+'</tbody></table></div>':'<div class="empty"><h3>No mailboxes</h3><p>Once a domain is verified and mail provisioning is available, create your first mailbox.</p></div>';
      const aliasRows=aliases.length?'<div class="table-wrap"><table><thead><tr><th>ALIAS</th><th>DESTINATION</th><th>STATUS</th></tr></thead><tbody>'+aliases.map(a=>'<tr><td>'+esc(a.local_part+"@"+a.domain_name)+'</td><td>'+esc(a.destination)+'</td><td>'+esc(a.status)+'</td></tr>').join("")+'</tbody></table></div>':'<div class="empty"><p>No aliases created.</p></div>';
      const domainPicker=verifiedHostingDomains.length
        ? '<div class="panel mail-domain-picker"><div class="panel-head"><div><div class="panel-title">Choose a verified domain</div><div class="panel-sub">Select the domain you want to activate for Email.</div></div></div><div class="form-row" style="padding:0 18px 18px;align-items:end"><div class="field"><label for="mail-workspace-domain">Verified domain</label><select id="mail-workspace-domain" required><option value="">Select a verified domain</option>'+hostingDomainOptions+'</select></div><button class="btn primary" id="mail-workspace-activate" type="button">Activate</button> <button class="btn" id="mail-cloudflare-test" type="button">Register Brevo domain</button></div></div>'
        : '<div class="panel mail-domain-picker"><div class="panel-head"><div><div class="panel-title">Choose a verified domain</div><div class="panel-sub">No verified NS-managed domains are available yet.</div></div></div><div class="notice">Verify a domain in Hosting → Domains. It will appear here automatically.</div></div>';
      host.innerHTML=
        domainPicker+
        '<div class="notice"><b>Picho Mail setup:</b> Domain verification and mailbox records are available. Actual SMTP/IMAP service activation depends on the platform mail-server adapter being configured.</div>'+
        panel("Mail domains","Domains already activated for Email.",
          domainRows+'<div id="mail-dns-output" class="notice" hidden></div><div id="mail-brevo-dns-output" class="notice" hidden></div>')+
        panel("Mailboxes","Create and manage tenant mailboxes.",
          '<form id="mailbox-form" class="form-row" style="flex-wrap:wrap"><div class="field"><label for="mailbox-domain">Verified domain</label><select id="mailbox-domain" required><option value="">Choose domain</option>'+domainOptions+'</select></div>'+field("Mailbox name","mailbox-local","text","info")+field("Initial password","mailbox-password","password","14+ characters")+'<div class="field"><label for="mailbox-quota">Quota</label><select id="mailbox-quota"><option value="1073741824">1 GB</option><option value="5368709120">5 GB</option><option value="10737418240">10 GB</option></select></div><button class="btn primary" type="submit" style="align-self:end">Create mailbox</button></form>'+boxRows)+
        panel("Email aliases","Forward an address on your domain to an existing destination.",
          '<form id="mail-alias-form" class="form-row" style="flex-wrap:wrap"><div class="field"><label for="alias-domain">Verified domain</label><select id="alias-domain" required><option value="">Choose domain</option>'+domainOptions+'</select></div>'+field("Alias name","alias-local","text","sales")+field("Destination address","alias-destination","email","team@example.com")+'<button class="btn primary" type="submit" style="align-self:end">Create alias</button></form>'+aliasRows)+
        panel("Mail client settings","Use these settings in Outlook, Thunderbird or a mobile mail app.",
          '<div class="quick-list"><div class="quick-row"><div><b>IMAP</b><small>'+esc(settings.imap_host||"Not configured")+' · '+esc(settings.imap_port)+' · '+esc(settings.imap_security)+'</small></div></div><div class="quick-row"><div><b>SMTP submission</b><small>'+esc(settings.smtp_host||"Not configured")+' · '+esc(settings.smtp_port)+' · '+esc(settings.smtp_security)+'</small></div></div></div>'+
          (settings.webmail_url?'<div style="padding:0 18px 16px"><a class="btn primary" href="'+esc(settings.webmail_url)+'" target="_blank" rel="noopener noreferrer">Open webmail</a></div>':'<div class="notice">Webmail is not configured yet.</div>'));
    }catch(e){if(isCurrent())host.innerHTML='<div class="notice">Could not load mail management: '+esc(e.message)+'</div>';}
  }
  async function adminMail(){
    if(state.page!=="mail"||state.mode!=="admin"){mailRenderSequence+=1;return;}
    const renderSequence=++mailRenderSequence;
    const isCurrent=()=>renderSequence===mailRenderSequence&&state.page==="mail"&&state.mode==="admin";
    const host=document.getElementById("page-content");if(!host)return;
    host.innerHTML='<div class="panel"><div class="empty">Loading mail operations…</div></div>';
    try{
      const [overview,jobs,audit,domains,boxes,complaints,alerts,domainConnections,brevoStatuses]=await Promise.all([
        api("/api/v1/admin/mail/overview"),api("/api/v1/admin/mail/provisioning-jobs?limit=50"),
        api("/api/v1/admin/mail/audit?limit=50"),api("/api/v1/admin/mail/domains?limit=100"),
        api("/api/v1/admin/mail/mailboxes?limit=100"),api("/api/v1/admin/mail/complaints?limit=50"),
        api("/api/v1/admin/mail/operations/alerts?limit=50"),api("/api/v1/admin/domain-connections"),
        api("/api/v1/admin/mail/brevo-status")]);
      if(!isCurrent())return;
      const connectionByTenantDomain=new Map(domainConnections.map(d=>[String(d.tenant_id)+"|"+String(d.hostname).toLowerCase(),d.connection_type]));
      const brevoByDomain=new Map(brevoStatuses.map(d=>[String(d.tenant_id)+"|"+String(d.domain_name).toLowerCase(),d]));
      const stat=(label,value)=>'<div class="stat"><div class="stat-head"><span>'+label+'</span></div><div class="stat-value">'+esc(value)+'</div></div>';
      const jobRows=jobs.length?'<div class="table-wrap"><table><thead><tr><th>TIME</th><th>ACTION</th><th>RESOURCE</th><th>STATUS</th><th>ATTEMPTS</th><th>ERROR</th></tr></thead><tbody>'+jobs.map(j=>'<tr><td>'+esc(date(j.created_at))+'</td><td>'+esc(j.action)+'</td><td><code>'+esc(j.resource_id)+'</code></td><td>'+esc(j.status)+'</td><td>'+esc(j.attempts)+'</td><td>'+esc(j.last_error_code||"—")+(j.status==="dead"?' <button class="btn" data-mail-retry="'+esc(j.id)+'">Retry</button>':'')+'</td></tr>').join("")+'</tbody></table></div>':'<div class="empty"><p>No provisioning jobs have been queued.</p></div>';
      const auditRows=audit.length?'<div class="table-wrap"><table><thead><tr><th>TIME</th><th>TENANT</th><th>ACTION</th><th>RESOURCE</th></tr></thead><tbody>'+audit.map(a=>'<tr><td>'+esc(date(a.occurred_at))+'</td><td><code>'+esc(a.tenant_id)+'</code></td><td>'+esc(a.action)+'</td><td><code>'+esc(a.resource_id)+'</code></td></tr>').join("")+'</tbody></table></div>':'<div class="empty"><p>No mail audit events.</p></div>';
      const domainRows=domains.length?'<div class="table-wrap"><table><thead><tr><th>TENANT</th><th>DOMAIN</th><th>STATUS</th><th>DNS</th><th>DKIM</th><th>ACTION</th></tr></thead><tbody>'+domains.map(d=>'<tr><td>'+esc(d.tenant_name)+'</td><td>'+esc(d.domain_name)+'</td><td>'+esc(d.status)+'</td><td>'+esc(d.dns_status||"unchecked")+'</td><td>'+esc(d.dkim_status||"not_configured")+'</td><td>'+(d.status==="suspended"?'<button class="btn" data-mail-domain-reactivate="'+esc(d.id)+'">Reactivate</button>':''+(connectionByTenantDomain.get(String(d.tenant_id)+"|"+String(d.domain_name).toLowerCase())==="ns"?(()=>{const b=brevoByDomain.get(String(d.tenant_id)+"|"+String(d.domain_name).toLowerCase());return (b?'<div class="muted">Brevo: '+esc(b.registration_status)+' · verified: '+esc(b.verified===true?"yes":b.verified===false?"no":"unknown")+' · authenticated: '+esc(b.authenticated===true?"yes":b.authenticated===false?"no":"unknown")+' · DNS: '+esc(b.dns_publication_status)+'</div>':'<div class="muted">Brevo: not registered</div>')+'<button class="btn" data-mail-brevo-admin-status="'+esc(d.id)+'">Refresh Brevo</button> ';})():'<span class="muted">TXT-managed · no Brevo integration</span> ')+'<button class="btn" data-mail-domain-suspend="'+esc(d.id)+'">Suspend</button>')+'</td></tr>').join("")+'</tbody></table></div>':'<div class="empty"><p>No mail domains registered.</p></div>';
      const boxRows=boxes.length?'<div class="table-wrap"><table><thead><tr><th>TENANT</th><th>MAILBOX</th><th>STATUS</th><th>QUOTA</th><th>ACTION</th></tr></thead><tbody>'+boxes.map(b=>'<tr><td>'+esc(b.tenant_name)+'</td><td>'+esc(b.local_part+"@"+b.domain_name)+'</td><td>'+esc(b.status)+'</td><td>'+esc((Number(b.quota_bytes)/1073741824).toFixed(2))+' GB</td><td>'+(b.status==="active"?'<button class="btn" data-mail-admin-suspend="'+esc(b.id)+'">Suspend</button>':b.status==="suspended"?'<button class="btn" data-mail-admin-reactivate="'+esc(b.id)+'">Reactivate</button>':'')+'</td></tr>').join("")+'</tbody></table></div>':'<div class="empty"><p>No mailboxes registered.</p></div>';
      const targetOptions=domains.map(d=>'<option value="domain:'+esc(d.id)+'">Domain · '+esc(d.domain_name)+'</option>').concat(boxes.map(b=>'<option value="mailbox:'+esc(b.id)+'">Mailbox · '+esc(b.local_part+"@"+b.domain_name)+'</option>')).join("");
      const complaintRows=complaints.length?'<div class="table-wrap"><table><thead><tr><th>TIME</th><th>TENANT / TARGET</th><th>SOURCE</th><th>CATEGORY</th><th>SUMMARY</th><th>STATUS / ACTION</th></tr></thead><tbody>'+complaints.map(r=>'<tr data-mail-complaint-row-status="'+esc(r.status)+'"><td>'+esc(date(r.created_at))+'</td><td>'+esc(r.tenant_name)+'<br><small>'+esc(r.domain_name||"")+(r.local_part?" · "+esc(r.local_part):"")+'</small></td><td>'+esc(r.source)+'</td><td>'+esc(r.category)+'</td><td>'+esc(r.summary)+'</td><td>'+esc(r.status)+(r.status==="new"||r.status==="investigating"?' <button class="btn" data-mail-complaint-status="investigating" data-id="'+esc(r.id)+'">Investigate</button> <button class="btn" data-mail-complaint-status="actioned" data-id="'+esc(r.id)+'">Actioned</button> <button class="btn" data-mail-complaint-status="dismissed" data-id="'+esc(r.id)+'">Dismiss</button>':'')+'</td></tr>').join("")+'</tbody></table></div>':'<div class="empty"><p>No abuse complaints have been recorded.</p></div>';
      const alertRows=alerts.length?'<div class="table-wrap"><table><thead><tr><th>LAST SEEN</th><th>SEVERITY</th><th>ALERT</th><th>DETAILS</th><th>STATE</th><th>ACTION</th></tr></thead><tbody>'+alerts.map(a=>'<tr><td>'+esc(date(a.last_seen_at))+'</td><td>'+esc(a.severity)+'</td><td>'+esc(a.title)+'</td><td>'+esc(a.details)+'</td><td>'+esc(a.status)+' · email '+esc(a.notification_status)+'</td><td>'+(a.status==="open"?' <button class="btn" data-mail-alert-ack="'+esc(a.id)+'">Acknowledge</button>':'')+(a.notification_status==="dead"&&a.status!=="resolved"?' <button class="btn" data-mail-alert-retry="'+esc(a.id)+'">Retry email</button>':'')+'</td></tr>').join("")+'</tbody></table></div>':'<div class="empty"><p>No mail operations alerts.</p></div>';
      host.innerHTML='<div class="notice"><b>Provisioner:</b> '+(overview.provisioning_enabled?"Configured":"Not configured — queued jobs will not be dispatched")+'</div>'+
        '<div class="grid">'+stat("DOMAINS",overview.domains)+stat("MAILBOXES",overview.mailboxes)+stat("SUSPENDED",overview.suspended_mailboxes)+stat("PENDING JOBS",overview.pending_jobs)+stat("PROCESSING",overview.processing_jobs)+stat("DEAD LETTERS",overview.dead_jobs)+'</div>'+
        panel("Mail domains","Tenant ownership and DNS verification status.",domainRows)+
        panel("Mailbox inventory","Operator lifecycle controls.",boxRows)+
        panel("Provisioning queue","Mailbox lifecycle operations and adapter delivery status.",jobRows)+
        panel("Abuse complaints","Record provider feedback and customer reports. Do not paste message bodies or credentials.",
          '<form id="mail-complaint-form" class="form-row" style="flex-wrap:wrap"><div class="field"><label for="mail-complaint-target">Target domain or mailbox</label><select id="mail-complaint-target" required><option value="">Choose target</option>'+targetOptions+'</select></div><div class="field"><label for="mail-complaint-source">Source</label><select id="mail-complaint-source"><option value="provider_feedback_loop">Provider feedback loop</option><option value="customer_report">Customer report</option><option value="operator_report">Operator report</option><option value="external_provider">External provider</option></select></div><div class="field"><label for="mail-complaint-category">Category</label><select id="mail-complaint-category"><option>spam</option><option>phishing</option><option>malware</option><option>spoofing</option><option>abuse</option><option>delivery</option><option>other</option></select></div>'+field("Provider reference (optional)","mail-complaint-reference","text","Feedback ID",false)+field("Recipient address (optional)","mail-complaint-recipient","email","user@example.com",false)+'<div class="field" style="min-width:240px"><label for="mail-complaint-summary">Sanitized summary</label><textarea id="mail-complaint-summary" maxlength="1000" required></textarea></div><button class="btn primary" type="submit" style="align-self:end">Record complaint</button></form>'+complaintRows)+
        panel("Operations alerts","Provisioning backlog, dead-letter and expired-lease alerts. Email delivery is retried with backoff.",alertRows)+
        panel("Mail audit","Tenant-scoped lifecycle metadata. Credentials and message contents are excluded.",auditRows);
    }catch(e){if(isCurrent())host.innerHTML='<div class="notice">Could not load mail operations: '+esc(e.message)+'</div>';}
  }
  async function renderMail(){
    if(state.page!=="mail"){mailRenderSequence+=1;return;}
    if(state.mode==="customer")await customerMail();
    else await adminMail();
  }
  customerNav.push({section:"EMAIL"},{page:"mail",icon:"✉",label:"Email"});
  adminNav.push({section:"OPERATIONS"},{page:"mail",icon:"✉",label:"Mail operations"});
  meta.mail=["Email","Manage hosted mail domains, mailboxes and aliases."];
  const prior=window.renderPage;
  window.renderPage=function(){prior();if(state.page==="mail")renderMail();else mailRenderSequence+=1;};
  document.addEventListener("click",async e=>{
    const testDns=e.target.closest("#mail-cloudflare-test");
    if(testDns){
      const picker=document.getElementById("mail-workspace-domain");
      const domainName=picker?.value;
      if(!domainName){notify("Choose a verified NS-managed domain first.",true);return;}
      testDns.disabled=true;testDns.textContent="Registering…";
      try{
        const mailDomain=await api("/api/v1/customer/mail/domains",{method:"POST",body:JSON.stringify({domain_name:domainName})});
        const registered=await api("/api/v1/customer/mail/domains/"+encodeURIComponent(mailDomain.id)+"/brevo/register",{method:"POST"});
        const records=Array.isArray(registered.records?.provider)?registered.records.provider:[];
        const rows=records.length?records.map(r=>'<tr><td>'+esc(r.type)+'</td><td><code>'+esc(r.name)+'</code></td><td><code>'+esc(r.value)+'</code></td><td>'+esc(r.provider_status||"pending")+'</td></tr>').join(""):'<tr><td colspan="4">Brevo did not return DNS records. Refresh registration status or inspect the Brevo account.</td></tr>';
        const modal=document.createElement("div");
        modal.id="picho-brevo-records-modal";
        modal.setAttribute("role","dialog");modal.setAttribute("aria-modal","true");modal.setAttribute("aria-labelledby","picho-brevo-modal-title");
        modal.style.cssText="position:fixed;inset:0;z-index:10000;background:rgba(0,0,0,.68);display:flex;align-items:center;justify-content:center;padding:20px";
        modal.innerHTML='<div style="background:var(--panel,#fff);color:var(--text,#111);width:min(900px,100%);max-height:85vh;overflow:auto;border-radius:12px;padding:22px;box-shadow:0 20px 60px rgba(0,0,0,.35)"><div style="display:flex;align-items:center;justify-content:space-between;gap:12px"><h2 id="picho-brevo-modal-title" style="margin:0">Brevo DNS records · '+esc(domainName)+'</h2><button type="button" class="btn" data-close-brevo-modal>Close</button></div><p>Domain registration: '+esc(registered.registration_status||"registered")+'. DNS publication: '+esc(registered.dns_publication_status||"instructions_required")+'. These records are shown for review; Picho has not published them to Cloudflare.</p><div class="table-wrap"><table><thead><tr><th>TYPE</th><th>HOST / NAME</th><th>VALUE</th><th>BREVO STATUS</th></tr></thead><tbody>'+rows+'</tbody></table></div><p class="muted">No Cloudflare DNS records were changed by this registration step.</p></div>';
        document.body.appendChild(modal);
        const close=()=>modal.remove();
        modal.querySelector("[data-close-brevo-modal]").addEventListener("click",close);
        modal.addEventListener("click",ev=>{if(ev.target===modal)close();});
        document.addEventListener("keydown",function escModal(ev){if(ev.key==="Escape"&&document.getElementById("picho-brevo-records-modal")){close();document.removeEventListener("keydown",escModal);}});
        notify("Brevo sender domain registered. Review the DNS records in the modal.");
        renderMail();
      }catch(err){notify("Brevo registration failed: "+err.message,true);}
      finally{testDns.disabled=false;testDns.textContent="Register Brevo domain";}
      return;
    }
    const activate=e.target.closest("#mail-workspace-activate");
    if(!activate)return;
    const picker=document.getElementById("mail-workspace-domain");
    const domainName=picker?.value;
    if(!domainName){notify("Choose a verified domain first.",true);return;}
    activate.disabled=true;
    activate.textContent="Activating…";
    try{
      const activated=await api("/api/v1/customer/mail/domains",{method:"POST",body:JSON.stringify({domain_name:domainName})});
      const domainId=encodeURIComponent(activated.id);
      const dkim=await api("/api/v1/customer/mail/domains/"+domainId+"/dkim",{method:"POST"});
      let baseline=null,baselineError=null;
      try{baseline=await api("/api/v1/customer/mail/domains/"+domainId+"/dns/propagate",{method:"POST"});}
      catch(err){baselineError=err.message;}
      let brevo=null,brevoError=null,brevoPublication=null,brevoPublicationError=null;
      if(!baselineError){
        try{
          brevo=await api("/api/v1/customer/mail/domains/"+domainId+"/brevo/register",{method:"POST"});
          brevoPublication=await api("/api/v1/customer/mail/domains/"+domainId+"/brevo/publish",{method:"POST"});
        }catch(err){
          if(brevo)brevoPublicationError=err.message;
          else brevoError=err.message;
        }
      }
      const brevoStatus=brevoPublication?.dns_publication_status||brevo?.dns_publication_status||(baselineError?"not_started":"not_completed");
      const baselineStatus=baseline?.status||"pending";
      const dmarcRecords=Array.isArray(brevoPublication?.publication)?brevoPublication.publication:brevo?.records?.publication;
      const dmarc=Array.isArray(dmarcRecords)?dmarcRecords.find(x=>x.name==="_dmarc."+domainName):null;
      const details="Mail activation: "+(baselineError?"initial DNS publication needs attention":"initial DNS publication "+baselineStatus)+". DKIM key "+(dkim.status||"prepared")+". Brevo sender records: "+brevoStatus+(baselineError?" (not attempted until initial DNS succeeds: "+baselineError+")":"")+(brevoError?" ("+brevoError+")":"")+(brevoPublicationError?" (DNS publication: "+brevoPublicationError+")":"")+(dmarc?.publication_status?" DMARC: "+dmarc.publication_status+".":"")+". Existing/conflicting customer DNS records are not overwritten; review any reported conflicts.";
      notify(details,Boolean(baselineError||brevoError||brevoPublicationError||brevoStatus==="conflict"));
      renderMail();
    }catch(err){notify(err.message,true);activate.disabled=false;activate.textContent="Activate";}
  });
  document.addEventListener("submit",async e=>{
    const f=e.target;
    try{
      if(f.id==="mail-domain-form"){e.preventDefault();throw new Error("Use the NS-managed domain activation picker in the Mail panel.");}
      if(f.id==="mailbox-form"){e.preventDefault();await api("/api/v1/customer/mail/domains/"+encodeURIComponent(document.getElementById("mailbox-domain").value)+"/mailboxes",{method:"POST",body:JSON.stringify({local_part:document.getElementById("mailbox-local").value,password:document.getElementById("mailbox-password").value,quota_bytes:Number(document.getElementById("mailbox-quota").value)})});notify("Mailbox provisioning queued.");renderMail();}
      if(f.id==="mail-alias-form"){e.preventDefault();await api("/api/v1/customer/mail/domains/"+encodeURIComponent(document.getElementById("alias-domain").value)+"/aliases",{method:"POST",body:JSON.stringify({local_part:document.getElementById("alias-local").value,destination:document.getElementById("alias-destination").value})});notify("Alias provisioning queued.");renderMail();}
      if(f.id==="mail-complaint-form"){e.preventDefault();const target=document.getElementById("mail-complaint-target").value.split(":");if(target.length!==2)throw new Error("Choose a complaint target.");const payload={source:document.getElementById("mail-complaint-source").value,category:document.getElementById("mail-complaint-category").value,provider_reference:document.getElementById("mail-complaint-reference").value||null,recipient_address:document.getElementById("mail-complaint-recipient").value||null,summary:document.getElementById("mail-complaint-summary").value};payload[target[0]+"_id"]=target[1];await api("/api/v1/admin/mail/complaints",{method:"POST",body:JSON.stringify(payload)});notify("Abuse complaint recorded.");renderMail();}
    }catch(err){notify(err.message,true);}
  });
  document.addEventListener("click",async e=>{
    const b=e.target.closest("[data-mail-challenge],[data-mail-verify],[data-mail-dkim],[data-mail-spf],[data-mail-dns-status],[data-mail-records],[data-mail-password],[data-mail-quota],[data-mail-suspend],[data-mail-reactivate],[data-mail-delete],[data-mail-admin-suspend],[data-mail-admin-reactivate],[data-mail-domain-suspend],[data-mail-domain-reactivate],[data-mail-retry],[data-mail-complaint-status],[data-mail-alert-ack],[data-mail-alert-retry],[data-mail-brevo-register],[data-mail-brevo-dns-pull],[data-mail-brevo-status],[data-mail-brevo-admin-status],[data-mail-domain-delete],[data-mail-brevo-customer-refresh],[data-mail-domain-retry]");
    if(!b)return;
    try{
      const id=encodeURIComponent(b.dataset.mailChallenge||b.dataset.mailVerify||b.dataset.mailDkim||b.dataset.mailSpf||b.dataset.mailDnsStatus||b.dataset.mailRecords||b.dataset.mailPassword||b.dataset.mailQuota||b.dataset.mailSuspend||b.dataset.mailReactivate||b.dataset.mailDelete||b.dataset.mailAdminSuspend||b.dataset.mailAdminReactivate||b.dataset.mailDomainSuspend||b.dataset.mailDomainReactivate||b.dataset.mailRetry||b.dataset.id||b.dataset.mailAlertAck||b.dataset.mailAlertRetry||b.dataset.mailBrevoRegister||b.dataset.mailBrevoDnsPull||b.dataset.mailBrevoStatus||b.dataset.mailBrevoAdminStatus||b.dataset.mailDomainDelete||b.dataset.mailBrevoCustomerRefresh||b.dataset.mailDomainRetry);
      if(b.dataset.mailDomainDelete||b.dataset.mailDomainRetry){
        const retry=Boolean(b.dataset.mailDomainRetry);
        const domainName=b.closest("tr")?.querySelector("td b")?.textContent||"this mail domain";
        b.disabled=true;b.textContent=retry?"Retrying…":"Checking Brevo…";
        try{
          let result=await api("/api/v1/customer/mail/domains/"+id,{method:"DELETE"});
          if(result.confirmation_required){
            const confirmed=window.confirm("Brevo still has "+(result.domain_name||domainName)+". Delete it from Brevo and then remove its local mail records?");
            if(!confirmed){notify("Mail domain deletion cancelled.");return;}
            b.textContent="Deleting…";
            result=await api("/api/v1/customer/mail/domains/"+id+"?confirm_brevo_delete=true",{method:"DELETE"});
          }
          if(result.status!=="deleted")throw new Error("Mail domain deletion was not completed.");
          notify("Mail domain and its local mail records deleted.");
          renderMail();
        }finally{
          b.disabled=false;
          if(document.body.contains(b))b.textContent=retry?"Retry":"Delete";
        }
      }
      else if(b.dataset.mailBrevoRegister){const r=await api("/api/v1/customer/mail/domains/"+id+"/brevo/register",{method:"POST"});notify("Brevo sender domain registered; DNS preparation: "+r.dns_publication_status);renderMail();}
      else if(b.dataset.mailBrevoDnsPull){
        const out=document.getElementById("mail-brevo-dns-output");
        if(!out)throw new Error("DNS details panel is unavailable");
        b.disabled=true;b.textContent="Pulling…";
        try{
          // Use the shared authenticated API helper so the active Picho Bearer
          // token is attached automatically. Fetch raw provider JSON to expose
          // Brevo's exact schema when normalization rejects a record.
          const r=await api("/api/v1/customer/mail/domains/"+id+"/brevo/raw");
          out.hidden=false;
          out.innerHTML='<div style="display:flex;justify-content:space-between;gap:12px;align-items:center;flex-wrap:wrap"><b>Raw Brevo response</b><span>Read-only · no Cloudflare changes</span></div>'+
            '<p style="margin:8px 0">This is the unmodified response returned by Brevo. Review the DNS record field names and values below. Treat verification tokens and DKIM values as sensitive.</p>'+
            '<pre style="white-space:pre-wrap;overflow-wrap:anywhere;max-height:560px;overflow:auto;padding:12px;border-radius:8px;background:var(--surface-muted,#f3f4f6)">'+esc(JSON.stringify(r,null,2))+'</pre>';
          notify("Fetched the raw Brevo response. No Cloudflare changes made.");
        }finally{b.disabled=false;b.textContent="Pull Brevo DNS details";}
      }
      else if(b.dataset.mailBrevoStatus){const r=await api("/api/v1/customer/mail/domains/"+id+"/brevo");notify("Brevo status refreshed: verified="+r.verified+", authenticated="+r.authenticated);renderMail();}
      else if(b.dataset.mailBrevoCustomerRefresh){
        b.disabled=true;b.textContent="Refreshing…";
        const domain=b.closest("tr")?.querySelector("td b")?.textContent||"this domain";
        try{
          const result=await api("/api/v1/customer/mail/domains/"+id+"/brevo/refresh",{method:"POST"});
          const authenticated=result.authenticated===true;
          const message=authenticated
            ?"Brevo authentication confirmed for "+domain+"."
            :"Refresh stopped at "+(result.stage||"an incomplete stage")+" for "+domain+": "+(result.message||result.lifecycle_status||"review required")+".";
          await customerMail();
          const output=document.getElementById("mail-brevo-dns-output");
          if(output){
            output.hidden=false;
            const publication=Array.isArray(result.publication)?result.publication:[];
            const missing=Array.isArray(result.missing_records)?result.missing_records:[];
            output.innerHTML="<b>"+esc(message)+"</b>"+
              '<p>Registration: '+esc(result.registration_status||"unknown")+
              ' · DNS publication: '+esc(result.dns_publication_status||"unknown")+
              ' · Brevo verified: '+String(result.verified===true)+
              ' · Authenticated: '+String(authenticated)+'</p>'+
              (missing.length?'<p>Missing DNS: '+missing.map(record=>esc(record.type)+" · "+esc(record.name)).join(", ")+'</p>':"")+
              (publication.length?'<pre style="white-space:pre-wrap;overflow-wrap:anywhere;max-height:420px;overflow:auto;padding:12px;border-radius:8px;background:var(--surface-muted,#f3f4f6)">'+esc(JSON.stringify(publication,null,2))+'</pre>':"");
          }
          notify(message,!authenticated);
        }catch(err){notify("Brevo lifecycle refresh failed for "+domain+": "+err.message,true);}
        finally{
          const current=document.querySelector('[data-mail-brevo-customer-refresh="'+CSS.escape(decodeURIComponent(id))+'"]');
          if(current){current.disabled=false;current.textContent="Refresh";}
        }
      }
      else if(b.dataset.mailDomainSuspend||b.dataset.mailDomainReactivate){
        const action=b.dataset.mailDomainSuspend?"suspend":"reactivate";
        const result=await api("/api/v1/admin/mail/domains/"+id+"/"+action,{method:"POST"});
        notify("Domain "+action+" complete; "+result.mailboxes_queued+" mailbox operations queued.");renderMail();
      }
      else if(b.dataset.mailAdminSuspend||b.dataset.mailAdminReactivate){
        const action=b.dataset.mailAdminSuspend?"suspend":"reactivate";
        await api("/api/v1/admin/mail/mailboxes/"+id+"/"+action,{method:"POST"});
        notify("Operator "+action+" queued.");renderMail();
      }
      else if(b.dataset.mailRetry){await api("/api/v1/admin/mail/provisioning-jobs/"+id+"/retry",{method:"POST"});notify("Provisioning job requeued.");renderMail();}
      else if(b.dataset.mailComplaintStatus){const status=b.dataset.mailComplaintStatus;let note="";if(status==="actioned"||status==="dismissed"){note=prompt("Enter the operator resolution note:","");if(!note||!note.trim())return;}await api("/api/v1/admin/mail/complaints/"+id,{method:"PATCH",body:JSON.stringify({status,resolution_note:note||null})});notify("Complaint updated.");renderMail();}
      else if(b.dataset.mailAlertAck){await api("/api/v1/admin/mail/operations/alerts/"+id+"/acknowledge",{method:"POST"});notify("Alert acknowledged.");renderMail();}
      else if(b.dataset.mailAlertRetry){await api("/api/v1/admin/mail/operations/alerts/"+id+"/retry-notification",{method:"POST"});notify("Alert email requeued.");renderMail();}
      else if(b.dataset.mailChallenge){const r=await api("/api/v1/customer/mail/domains/"+id+"/dns/challenge",{method:"POST"});if(r.verified){notify("Domain ownership is already verified. No second TXT record is needed.");renderMail();}else{const out=document.getElementById("mail-dns-output");out.hidden=false;out.innerHTML="<b>Publish this DNS TXT record:</b><br>Name: <code>"+esc(r.record_name)+"</code><br>Value: <code>"+esc(r.record_value)+"</code>";}}
      else if(b.dataset.mailVerify){const r=await api("/api/v1/customer/mail/domains/"+id+"/dns/verify",{method:"POST"});const out=document.getElementById("mail-dns-output");if(out){out.hidden=false;out.textContent=JSON.stringify(r,null,2);}notify(r.verified?"All required Mail DNS checks passed. Domain verified.":"Mail DNS is incomplete. Review the failed checks below.",!r.verified);}
      else if(b.dataset.mailDkim){const r=await api("/api/v1/customer/mail/domains/"+id+"/dkim",{method:"POST"});const out=document.getElementById("mail-dns-output");out.hidden=false;out.innerHTML="<b>Publish this DKIM TXT record:</b><br>Name: <code>"+esc(r.record_name)+"</code><br>Value: <code>"+esc(r.record_value)+"</code>";notify("DKIM key generated; provisioning queued.");}
      else if(b.dataset.mailRecords){const r=await api("/api/v1/customer/mail/domains/"+id+"/dns/records");const out=document.getElementById("mail-dns-output");out.hidden=false;out.innerHTML="<b>Publish these DNS records:</b>"+r.records.map(x=>"<div><b>"+esc(x.type)+" · "+esc(x.name)+(x.priority?" (priority "+esc(x.priority)+")":"")+"</b><br><code>"+esc(x.value)+"</code><br><small>"+esc(x.purpose)+"</small></div>").join("")+(r.warnings.length?"<p>"+r.warnings.map(esc).join("<br>")+"</p>":"")+"<p><small>"+esc(r.note)+"</small></p>";}
      else if(b.dataset.mailSpf){const policy=prompt("Enter the complete SPF policy, including every authorised external sender (one policy only):","");if(policy===null)return;const r=await api("/api/v1/customer/mail/domains/"+id+"/dns/spf",{method:"PUT",body:JSON.stringify({record:policy})});const out=document.getElementById("mail-dns-output");out.hidden=false;out.innerHTML="<b>Customer SPF policy saved:</b><br>Name: <code>"+esc(r.record_name)+"</code><br>Value: <code>"+esc(r.record_value)+"</code>";notify("Customer SPF policy saved.");}
      else if(b.dataset.mailDnsStatus){const r=await api("/api/v1/customer/mail/domains/"+id+"/dns/status");const out=document.getElementById("mail-dns-output");out.hidden=false;out.textContent=JSON.stringify(r,null,2);}
      else if(b.dataset.mailPassword){const password=prompt("Enter a new mailbox password (14+ characters):");if(password){await api("/api/v1/customer/mail/mailboxes/"+id+"/password",{method:"PATCH",body:JSON.stringify({password})});notify("Password update queued.");}}
      else if(b.dataset.mailQuota){const quota=Number(prompt("New quota in GB (1–1024):","5"));if(Number.isFinite(quota)&&quota>=1&&quota<=1024){await api("/api/v1/customer/mail/mailboxes/"+id+"/quota",{method:"PATCH",body:JSON.stringify({quota_bytes:Math.round(quota*1073741824)})});notify("Quota update queued.");}}
      else if(b.dataset.mailSuspend||b.dataset.mailReactivate){const action=b.dataset.mailSuspend?"suspend":"reactivate";await api("/api/v1/customer/mail/mailboxes/"+id+"/"+action,{method:"POST"});notify("Mailbox "+action+" queued.");renderMail();}
      else if(b.dataset.mailDelete&&confirm("Delete this mailbox? Its server-side deletion will be queued.")){await api("/api/v1/customer/mail/mailboxes/"+id,{method:"DELETE"});notify("Mailbox deletion queued.");renderMail();}
    }catch(err){notify(err.message,true);}
  });

  async function renderFMail(){
    if(state.page!=="f_mail"||state.mode!=="customer")return;
    const host=document.getElementById("f-mail-root");if(!host)return;
    host.innerHTML='<div class="panel"><div class="empty">Loading mail activation…</div></div>';
    const current=()=>state.page==="f_mail"&&state.mode==="customer"&&document.getElementById("f-mail-root")===host;
    try{
      const [connections,domains,mailboxes,mailSettings]=await Promise.all([
        api("/api/v1/customer/domain-connections"),
        api("/api/v1/customer/mail/domains"),
        api("/api/v1/customer/mail/mailboxes"),
        api("/api/v1/customer/mail/settings")
      ]);
      if(!current())return;
      const verified=[...new Map(connections.filter(d=>d.status==="active"&&d.connection_type==="ns"&&d.hostname).map(d=>[String(d.hostname).toLowerCase(),String(d.hostname)])).values()].sort((a,b)=>a.localeCompare(b));
      const enrolled=new Set(domains.filter(d=>d.status!=="deleted").map(d=>String(d.domain_name).toLowerCase()));
      const available=verified.filter(d=>!enrolled.has(d.toLowerCase()));
      const options=available.map(d=>'<option value="'+esc(d)+'">'+esc(d)+'</option>').join("");
      const statusLabel=d=>{
        if(d.status==="deleting")return "Deleting";
        // NS activation is established before a domain enters this mail inventory.
        // Preserve the established customer-facing Active state; do not re-check
        // the separate mail DNS status here.
        if(d.registration_status==="registered"&&d.brevo_verified&&d.brevo_authenticated)return "Active";
        if(d.registration_status==="registered"&&d.dns_publication_status==="prepared")return "Awaiting Brevo authentication";
        return "Pending";
      };
      const brevoLabel=d=>{
        if(d.registration_status!=="registered")return "Not registered";
        if(d.brevo_authenticated)return "Authenticated";
        if(d.brevo_verified)return "Verified · authentication pending";
        return "Not authenticated";
      };
      const dnsLabel=d=>{
        if(d.dns_publication_status==="prepared")return "Published";
        if(d.dns_publication_status==="conflict")return "Conflict · review required";
        if(d.dns_publication_status==="unavailable")return "Unavailable";
        return "Pending";
      };
      // Gate creation on the same three states displayed in the domain table.
      const mailboxReadyDomains=domains.filter(d=>
        statusLabel(d)==="Active" &&
        dnsLabel(d)==="Published" &&
        brevoLabel(d)==="Authenticated"
      );
      const mailboxReadinessMessage=domains.length
        ? "Mailbox creation requires Active, Published and Authenticated on the same domain. Current states: "+domains.map(d=>d.domain_name+": "+statusLabel(d)+" / "+dnsLabel(d)+" / "+brevoLabel(d)).join("; ")+"."
        : "Add a mail domain first. Mailbox creation appears after a domain is Active, Published and Authenticated.";
      const rows=domains.length?'<div class="table-wrap"><table><thead><tr><th>DOMAIN</th><th>MAIL STATUS</th><th>DNS STATUS</th><th>BREVO AUTHENTICATION</th><th>ACTIONS</th></tr></thead><tbody>'+
        domains.map(d=>'<tr><td><b>'+esc(d.domain_name)+'</b></td><td>'+esc(statusLabel(d))+'</td><td>'+esc(dnsLabel(d))+'</td><td>'+esc(brevoLabel(d))+'</td><td>'+
          (d.status==="deleting"?'<span class="muted">Deletion in progress</span> · <button class="btn" data-f-mail-retry="'+esc(d.id)+'">Retry cleanup</button>':'<button class="btn primary" data-f-mail-deploy="'+esc(d.id)+'">Deploy</button> <button class="btn" data-f-mail-refresh="'+esc(d.id)+'">Refresh</button> <button class="btn" data-f-mail-auth-check="'+esc(d.id)+'">Test Auth API</button> <button class="btn" data-f-mail-delete="'+esc(d.id)+'">Delete</button>')+
          '</td></tr>').join("")+'</tbody></table></div>':'<div class="empty"><p>No mail domains activated yet.</p></div>';
      host.innerHTML=
        '<div class="panel"><div class="panel-head"><div><div class="panel-title">Activate mail for a domain</div><div class="panel-sub">Select an active NS-verified domain. Picho will publish its mail records and Brevo authentication records. The current Brevo shared-IP relay does not require a new SPF record; existing customer SPF is preserved.</div></div></div>'+
        '<div class="form-row" style="padding:0 18px 18px;align-items:end"><div class="field"><label for="f-mail-domain">Verified NS domain</label><select id="f-mail-domain" required><option value="">Select a verified domain</option>'+options+'</select></div><button class="btn primary" id="f-mail-activate" type="button" disabled>Activate</button></div>'+
        (verified.length?'': '<div class="notice">No active NS-verified domains are available. Verify a domain using NS delegation in Hosting → Domains.</div>')+
        (available.length?'':'<div class="notice">All eligible NS-verified domains are already enrolled in Mail.</div>')+'</div>'+
        '<div class="panel"><div class="panel-head"><div><div class="panel-title">Mail domains</div><div class="panel-sub">Mail and DNS readiness for each activated domain.</div></div></div>'+rows+'<div id="f-mail-feedback" class="notice" hidden></div></div>'+
        (mailboxReadyDomains.length
          ? '<div class="panel"><div class="panel-head"><div><div class="panel-title">Create mailbox</div><div class="panel-sub">Available because at least one domain is verified and fully activated.</div></div></div>'+
            '<form id="f-mailbox-create-form" class="form-row" style="align-items:end;flex-wrap:wrap">'+
            '<div class="field"><label for="f-mailbox-domain">Active mail domain</label><select id="f-mailbox-domain" required>'+mailboxReadyDomains.map(d=>'<option value="'+esc(d.id)+'">'+esc(d.domain_name)+'</option>').join("")+'</select></div>'+
            '<div class="field"><label for="f-mailbox-local">Mailbox name</label><input id="f-mailbox-local" type="text" maxlength="64" pattern="[a-z0-9][a-z0-9._+\\-]{0,63}" placeholder="hello" required></div>'+
            '<div class="field"><label for="f-mailbox-password">Password (minimum 8 characters)</label><input id="f-mailbox-password" type="password" minlength="8" maxlength="256" autocomplete="new-password" required></div>'+
            '<div class="field"><label for="f-mailbox-quota">Quota (GB)</label><input id="f-mailbox-quota" type="number" min="0.01" max="1024" step="0.01" value="5" required></div>'+
            '<button class="btn primary" id="f-mailbox-create" type="submit">Create mailbox</button></form></div>'
          : '<div class="notice">'+esc(mailboxReadinessMessage)+'</div>')+
        (mailboxes.length
          ? '<div class="panel"><div class="panel-head"><div><div class="panel-title">Mailboxes</div><div class="panel-sub">Provisioning status and connection details for your mailboxes.</div></div></div><div class="table-wrap"><table><thead><tr><th>MAILBOX</th><th>QUOTA</th><th>STATUS</th><th>ACTIONS</th></tr></thead><tbody>'+
            mailboxes.map(b=>'<tr><td><b>'+esc(b.local_part+"@"+b.domain_name)+'</b></td><td>'+esc((Number(b.quota_bytes)/1073741824).toFixed(2))+' GB</td><td><span class="status '+(b.status==="active"?"":"pending")+'">'+esc(b.status)+'</span></td><td><button class="btn" type="button" data-f-mailbox-details="'+esc(b.id)+'">Details</button></td></tr>').join("")+
            '</tbody></table></div><div id="f-mailbox-details" class="notice" hidden style="margin:0 18px 18px"></div></div>'
          : (mailboxReadyDomains.length ? '<div class="panel"><div class="empty"><h3>No mailboxes yet</h3><p>Create your first mailbox using the form above.</p></div></div>' : ''));
      host.querySelectorAll("[data-f-mailbox-details]").forEach(button=>button.addEventListener("click",()=>{
        const panel=document.getElementById("f-mailbox-details");
        const mailbox=mailboxes.find(b=>String(b.id)===button.getAttribute("data-f-mailbox-details"));
        if(!panel||!mailbox)return;
        if(!panel.hidden&&panel.getAttribute("data-mailbox-id")===String(mailbox.id)){panel.hidden=true;return;}
        panel.hidden=false;panel.setAttribute("data-mailbox-id",String(mailbox.id));
        const address=mailbox.local_part+"@"+mailbox.domain_name;
        const mailboxHost="mail."+String(mailbox.domain_name||"").trim().toLowerCase();
        panel.innerHTML='<div style="display:flex;justify-content:space-between;gap:12px;align-items:center;flex-wrap:wrap"><b>Mail client details · '+esc(address)+'</b><button class="btn" type="button" data-f-mailbox-details-close>Close</button></div>'+
          (mailSettings.service_configured
            ? '<div class="quick-list"><div class="quick-row"><div><b>Username</b><small>'+esc(address)+'</small></div></div><div class="quick-row"><div><b>Incoming · IMAP</b><small>'+esc(mailboxHost)+' · Port '+esc(mailSettings.imap_port)+' · '+esc(mailSettings.imap_security)+'</small></div></div><div class="quick-row"><div><b>Outgoing · SMTP</b><small>'+esc(mailboxHost)+' · Port '+esc(mailSettings.smtp_port)+' · '+esc(mailSettings.smtp_security)+'</small></div></div></div>'+
              (mailSettings.webmail_url?'<p><a class="btn primary" href="'+esc(mailSettings.webmail_url)+'" target="_blank" rel="noopener noreferrer">Open webmail</a></p>':'')
            : '<p>Mail client connection settings are not configured on this Picho server yet. Ask the operator to enable the mail service.</p>');
        panel.querySelector("[data-f-mailbox-details-close]")?.addEventListener("click",()=>{panel.hidden=true;});
      }));
      const mailboxForm=document.getElementById("f-mailbox-create-form");
      mailboxForm?.addEventListener("submit",async event=>{
        event.preventDefault();
        const domainId=document.getElementById("f-mailbox-domain")?.value;
        const localPart=document.getElementById("f-mailbox-local")?.value.trim().toLowerCase();
        const password=document.getElementById("f-mailbox-password")?.value||"";
        const quotaGb=Number(document.getElementById("f-mailbox-quota")?.value);
        const submit=document.getElementById("f-mailbox-create");
        if(!domainId||!localPart||password.length<8||!Number.isFinite(quotaGb)||quotaGb<0.01||quotaGb>1024)return;
        submit.disabled=true;submit.textContent="Creating…";
        try{
          await api("/api/v1/customer/mail/domains/"+encodeURIComponent(domainId)+"/mailboxes",{
            method:"POST",
            body:JSON.stringify({local_part:localPart,password,quota_bytes:Math.round(quotaGb*1073741824)})
          });
          notify("Mailbox creation queued. It will appear as active after the mail provisioner confirms it.");
          await renderFMail();
        }catch(err){
          notify("Mailbox creation failed: "+err.message,true);
          submit.disabled=false;submit.textContent="Create mailbox";
        }
      });
      const select=document.getElementById("f-mail-domain"),activate=document.getElementById("f-mail-activate");
      select?.addEventListener("change",()=>{activate.disabled=!select.value;});
      activate?.addEventListener("click",async()=>{
        const domain=select?.value;if(!domain)return;
        activate.disabled=true;activate.textContent="Activating…";
        try{
          const created=await api("/api/v1/customer/mail/domains",{method:"POST",body:JSON.stringify({domain_name:domain})});
          let message="Mail domain record created.",brevoRaw=null;
          try{
            await api("/api/v1/customer/mail/domains/"+encodeURIComponent(created.id)+"/brevo/register",{method:"POST"});
            brevoRaw=await api("/api/v1/customer/mail/domains/"+encodeURIComponent(created.id)+"/brevo/raw");
            message="Mail domain created and Brevo sender-domain details retrieved. Review the JSON below. No Cloudflare DNS records were changed.";
          }catch(err){message="Mail domain created. Brevo registration or detail retrieval needs attention: "+err.message;}
          notify(message,!brevoRaw);await renderFMail();
          if(brevoRaw){
            const output=document.getElementById("f-mail-brevo-json");
            if(output){
              output.hidden=false;
              output.innerHTML='<div style="display:flex;justify-content:space-between;gap:12px;align-items:center;flex-wrap:wrap"><b>Brevo sender-domain response · '+esc(domain)+'</b><span>Read-only · no DNS publication</span></div><pre style="white-space:pre-wrap;overflow-wrap:anywhere;max-height:560px;overflow:auto;padding:12px;border-radius:8px;background:var(--surface-muted,#f3f4f6)">'+esc(JSON.stringify(brevoRaw,null,2))+'</pre>';
            }
          }
        }catch(err){notify("Activation failed: "+err.message,true);activate.disabled=false;activate.textContent="Activate";}
      });
      host.querySelectorAll("[data-f-mail-deploy]").forEach(button=>button.addEventListener("click",async()=>{
        const id=button.getAttribute("data-f-mail-deploy");
        const domain=button.closest("tr")?.querySelector("td b")?.textContent||"this domain";
        if(!confirm("Publish the complete Picho and Brevo DNS records for "+domain+" to its assigned Cloudflare zone? This publishes DNS only; it does not activate mail service. Existing customer records will not be overwritten; conflicts stop publication for review."))return;
        button.disabled=true;button.textContent="Deploying…";
        const output=document.getElementById("f-mail-feedback");
        try{
          // Each step is idempotent: retain an existing DKIM key, publish the
          // initial Picho baseline only once, then register/reuse Brevo and
          // add its DNS instructions plus the managed DMARC policy.
          const base="/api/v1/customer/mail/domains/"+encodeURIComponent(id);
          // Brevo shared-IP authentication does not require SPF. Do not invent or
          // overwrite an SPF policy; provider-supplied DNS instructions are
          // published additively, and any existing customer SPF is preserved.
          const dkim=await api(base+"/dkim",{method:"POST"});
          const baseline=await api(base+"/dns/propagate",{method:"POST"});
          const registration=await api(base+"/brevo/register",{method:"POST"});
          const publication=await api(base+"/brevo/publish",{method:"POST"});
          await renderFMail();
          const result={domain,dkim,initial_dns:baseline,brevo_registration:registration,dns_publication:publication};
          const target=document.getElementById("f-mail-feedback");
          if(target){
            target.hidden=false;
            target.innerHTML='<b>Deploy result · '+esc(domain)+'</b><pre style="white-space:pre-wrap;overflow-wrap:anywhere;max-height:560px;overflow:auto;padding:12px;border-radius:8px;background:var(--surface-muted,#f3f4f6)">'+esc(JSON.stringify(result,null,2))+'</pre>';
          }
          const status=publication.dns_publication_status||"unknown";
          notify(status==="prepared"?"Mail DNS records published for "+domain+".":"DNS publication finished with status "+status+" for "+domain+".",status!=="prepared");
        }catch(err){
          if(output){output.hidden=false;output.textContent="Deploy failed for "+domain+": "+err.message+" Any earlier successful idempotent steps remain recorded; retry after resolving the reported issue.";}
          notify("DNS publication failed: "+err.message,true);
          button.disabled=false;button.textContent="Deploy";
        }
      }));
      host.querySelectorAll("[data-f-mail-auth-check]").forEach(button=>button.addEventListener("click",async()=>{
        const id=button.getAttribute("data-f-mail-auth-check");
        const domain=button.closest("tr")?.querySelector("td b")?.textContent||"this domain";
        button.disabled=true;button.textContent="Checking…";
        const output=document.getElementById("f-mail-feedback");
        try{
          const headers=new Headers();
          if(token())headers.set("Authorization","Bearer "+token());
          const response=await fetch("/api/v1/customer/mail/domains/"+encodeURIComponent(id)+"/brevo/raw",{method:"GET",headers});
          const raw=await response.text();
          let body=raw;
          try{body=raw?JSON.parse(raw):null;}catch(_){}
          if(output){
            output.hidden=false;
            output.innerHTML='<b>Brevo authentication status check · '+esc(domain)+' · HTTP '+response.status+'</b>'+
              '<p class="muted">Read-only GET to Brevo configuration. No authentication request and no DNS changes.</p>'+
              '<pre style="white-space:pre-wrap;overflow-wrap:anywhere;max-height:560px;overflow:auto;padding:12px;border-radius:8px;background:var(--surface-muted,#f3f4f6)">'+esc(typeof body==="string"?body:JSON.stringify(body,null,2))+'</pre>';
          }
          notify("Brevo status check returned HTTP "+response.status,!response.ok);
        }catch(err){
          if(output){output.hidden=false;output.innerHTML='<b>Brevo status check failed · '+esc(domain)+'</b><pre>'+esc(err.message)+'</pre>';}
          notify("Brevo status check failed: "+err.message,true);
        }finally{button.disabled=false;button.textContent="Test Auth API";}
      }));
      host.querySelectorAll("[data-f-mail-refresh]").forEach(button=>button.addEventListener("click",async()=>{
        const id=button.getAttribute("data-f-mail-refresh");
        const domain=button.closest("tr")?.querySelector("td b")?.textContent||"this domain";
        button.disabled=true;button.textContent="Refreshing…";
        try{
          const result=await api("/api/v1/customer/mail/domains/"+encodeURIComponent(id)+"/brevo/refresh",{method:"POST"});
          const authenticated=result.authenticated===true;
          const message=authenticated
            ?"Brevo authentication confirmed for "+domain+"."
            :"Refresh stopped at "+(result.stage||"an incomplete stage")+" for "+domain+": "+(result.message||result.lifecycle_status||"review required")+".";
          await renderFMail();
          const output=document.getElementById("f-mail-feedback");
          if(output){
            output.hidden=false;
            const publication=Array.isArray(result.publication)?result.publication:[];
            const missing=Array.isArray(result.missing_records)?result.missing_records:[];
            output.innerHTML="<b>"+esc(message)+"</b>"+
              '<p>Registration: '+esc(result.registration_status||"unknown")+
              ' · DNS publication: '+esc(result.dns_publication_status||"unknown")+
              ' · Brevo verified: '+String(result.verified===true)+
              ' · Authenticated: '+String(authenticated)+'</p>'+
              (missing.length?'<p>Missing DNS: '+missing.map(record=>esc(record.type)+" · "+esc(record.name)).join(", ")+'</p>':"")+
              (publication.length?'<pre style="white-space:pre-wrap;overflow-wrap:anywhere;max-height:420px;overflow:auto;padding:12px;border-radius:8px;background:var(--surface-muted,#f3f4f6)">'+esc(JSON.stringify(publication,null,2))+'</pre>':"");
          }
          notify(message,!authenticated);
        }catch(err){
          notify("Brevo lifecycle refresh failed for "+domain+": "+err.message,true);
        }finally{
          const current=host.querySelector('[data-f-mail-refresh="'+CSS.escape(id)+'"]');
          if(current){current.disabled=false;current.textContent="Refresh";}
        }
      }));
      const queueDomainDeletion=async(button,id,retry)=>{
        const promptText=retry?"Retry unfinished cleanup for this mail domain? Only linked mail resources and DNS records Picho recorded as created will be processed.":"Delete this mail-domain setup? Only linked mail resources and DNS records Picho recorded as created will be processed; hosting and website resources remain untouched.";
        if(!confirm(promptText))return;
        button.disabled=true;button.textContent=retry?"Retrying…":"Deleting…";
        try{const result=await api("/api/v1/customer/mail/domains/"+encodeURIComponent(id),{method:"DELETE"});notify(retry?"Mail-domain cleanup retry queued.":"Mail-domain deletion queued. "+(result.mailboxes_queued||0)+" mailbox and "+(result.aliases_queued||0)+" alias cleanup jobs queued.");await renderFMail();}
        catch(err){notify((retry?"Retry":"Delete")+" request failed: "+err.message,true);button.disabled=false;button.textContent=retry?"Retry cleanup":"Delete";}
      };
      host.querySelectorAll("[data-f-mail-delete]").forEach(button=>button.addEventListener("click",()=>queueDomainDeletion(button,button.getAttribute("data-f-mail-delete"),false)));
      host.querySelectorAll("[data-f-mail-retry]").forEach(button=>button.addEventListener("click",()=>queueDomainDeletion(button,button.getAttribute("data-f-mail-retry"),true)));
    }catch(err){if(current())host.innerHTML='<div class="notice">Could not load mail activation: '+esc(err.message)+'</div>';}
  }
  window.renderFMail=renderFMail;
})();
