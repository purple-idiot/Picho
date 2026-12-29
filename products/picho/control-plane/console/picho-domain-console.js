/* PH-DOMAIN-11 customer and operator domain lifecycle console. */
(() => {
  const token=()=>sessionStorage.getItem("picho.operator.token");
  const role=()=>sessionStorage.getItem("picho.session.role")||"operator";
  const esc=v=>String(v??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
  const api=async(path,options={})=>{
    const headers=new Headers(options.headers||{});
    if(token())headers.set("Authorization","Bearer "+token());
    if(options.body&&!headers.has("Content-Type"))headers.set("Content-Type","application/json");
    const response=await fetch(path,{...options,headers});
    const data=response.status===204?null:await response.json().catch(()=>({}));
    if(!response.ok)throw new Error(data?.detail||("Request failed ("+response.status+")"));
    return data;
  };
  const notify=(message,error=false)=>typeof toast==="function"&&toast((error?"Error: ":"")+message);
  const panel=(title,subtitle,body)=>'<section class="panel"><div class="panel-head"><div><div class="panel-title">'+title+'</div><div class="panel-sub">'+subtitle+'</div></div></div>'+body+'</section>';
  const date=v=>v?new Date(v).toLocaleString():"—";
  let selectedDomain=null;
  async function customerDomains(){
    const host=document.getElementById("page-content");
    host.innerHTML='<div class="panel">Loading domain connections…</div>';
    try{
      const [domains,sites]=await Promise.all([api("/api/v1/customer/domain-connections"),api("/api/v1/customer/sites")]);
      const siteOptions=sites.map(s=>'<option value="'+esc(s.id)+'">'+esc(s.name)+'</option>').join("");
      const rows=domains.length?'<div class="table-wrap"><table><thead><tr><th>DOMAIN</th><th>MODE</th><th>STATUS</th><th>PROVIDER / NAMESERVERS</th><th>ACTIONS</th></tr></thead><tbody>'+
        domains.map(d=>{const ns=(d.nameservers||[]).map(n=>'<div style="display:flex;gap:8px;align-items:center"><code>'+esc(n)+'</code> <button class="btn" data-copy-ns="'+esc(n)+'">Copy</button></div>').join("");const assignment=!d.site_id&&sites.length?'<select data-domain-site-select="'+esc(d.id)+'"><option value="">Choose website</option>'+siteOptions+'</select> <button class="btn" data-domain-assign="'+esc(d.id)+'">Assign website</button>':d.site_id?'<small>Website linked</small>':'';const actions=d.connection_type==="txt"?'<button class="btn" data-domain-detail="'+esc(d.id)+'">Details / diagnostics</button> <button class="btn" data-domain-instructions="'+esc(d.id)+'">TXT instructions</button> <button class="btn" data-domain-verify="'+esc(d.id)+'">Verify TXT</button>':!d.provider_zone_id?'<button class="btn primary" data-domain-provision="'+esc(d.id)+'">Get Picho nameservers</button>':d.status!=="active"?'<button class="btn primary" data-domain-verify-ns="'+esc(d.id)+'">Verify nameservers</button> <button class="btn" data-domain-detail="'+esc(d.id)+'">Details / diagnostics</button>':'<button class="btn" data-domain-records="'+esc(d.id)+'">Manage DNS</button> <button class="btn" data-domain-verify-ns="'+esc(d.id)+'">Retry website DNS</button> <button class="btn" data-domain-detail="'+esc(d.id)+'">Details / diagnostics</button>';const statusLabel=({pending_zone_provisioning:"Setting up",awaiting_nameserver_delegation:"Awaiting nameserver changes",active:"Connected",failed:"Setup needs retry",pending_txt_verification:"Awaiting ownership verification"})[d.status]||"In progress";return '<tr><td><b>'+esc(d.hostname)+'</b><br><small>Updated '+esc(date(d.updated_at))+'</small></td><td>'+esc(d.connection_type.toUpperCase())+'</td><td><span class="status '+(d.status==="active"?"":"pending")+'">'+esc(statusLabel)+'</span></td><td>'+esc(d.provider_name||"Picho DNS setup")+(ns?'<br>'+ns:'')+(d.connection_type==="ns"&&d.provider_zone_id&&d.status!=="active"?'<br><small>Update these nameservers at your domain registrar, then verify delegation.</small>':"")+'</td><td>'+actions+assignment+(d.status!=="active"?' <button class="btn" data-domain-remove="'+esc(d.id)+'">Remove</button>':"")+'</td></tr>';}) .join("")+
        '</tbody></table></div>':'<div class="empty"><h3>No domain connections</h3><p>Add a domain using Cloudflare nameservers or keep your current DNS provider with TXT verification.</p></div>';
      host.innerHTML=panel("Connect a domain","Choose who manages DNS. Picho never writes to external TXT-mode DNS.",'<form id="domain-connection-form" class="form-row" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:14px;padding:18px"><div class="field"><label for="dc-hostname">Domain</label><input id="dc-hostname" placeholder="example.com" required></div><fieldset class="field" style="border:0;padding:0;margin:0"><legend>DNS management</legend><label style="display:flex;align-items:center;gap:8px;margin:8px 0"><input type="radio" name="dc-type" value="ns" checked> NS · Picho manages DNS with Cloudflare nameservers</label><label style="display:flex;align-items:center;gap:8px;margin:8px 0"><input type="radio" name="dc-type" value="txt"> TXT · Keep my current DNS provider</label></fieldset><div class="field"><label for="dc-site">Website (optional)</label><select id="dc-site"><option value="">Not associated</option>'+siteOptions+'</select></div><button class="btn primary" type="submit" style="align-self:end">Add domain</button><p id="dc-feedback" role="status" style="grid-column:1/-1"></p></form>')+
        panel("Your domain connections","Lifecycle state, nameservers and available actions.",rows)+
        '<div id="domain-detail-panel"></div>'+
        '<div class="notice">NS mode creates a dedicated Cloudflare zone and requires nameserver delegation. TXT mode leaves DNS management, propagation and security with your existing provider; Picho only verifies its ownership TXT challenge.</div>';
    }catch(e){host.innerHTML='<div class="notice api-error">'+esc(e.message)+'</div>';}
  }
  async function showTxtInstructions(id){
    const out=document.getElementById("domain-detail-panel");out.innerHTML='<div class="panel">Loading TXT instructions…</div>';
    try{const d=await api("/api/v1/customer/domain-connections/"+encodeURIComponent(id)+"/dns-instructions");
      out.innerHTML=panel("External DNS instructions","Publish this ownership challenge at your current DNS provider.",
        '<p><b>Record type:</b> TXT</p><p><b>Name:</b> <code>'+esc(d.record_name)+'</code></p><p><b>Value:</b> <code>'+esc(d.record_value)+'</code></p><button class="btn" data-copy-value="'+esc(d.record_value)+'">Copy value</button><p>'+esc(d.purpose)+'</p><p><b>Website routing:</b> '+esc(d.website_dns?.message||"Not associated")+'</p><p><b>Mail DNS:</b> '+esc(d.mail_dns?.message||"Use the mail domain setup instructions.")+'</p>');
    }catch(e){out.innerHTML='<div class="notice api-error">'+esc(e.message)+'</div>';}
  }
  async function showCustomerDetail(id,mode="diagnostics"){
    selectedDomain=id;const out=document.getElementById("domain-detail-panel");out.innerHTML='<div class="panel">Loading domain details…</div>';
    try{
      const [d,h]=await Promise.all([api("/api/v1/customer/domain-connections/"+encodeURIComponent(id)+"/dns-diagnostics"),api("/api/v1/customer/domain-connections/"+encodeURIComponent(id)+"/dns-diagnostics/history?limit=20")]);
      const checks=(d.checks||[]).map(c=>'<tr><td>'+esc(c.name||c.record_name||c.check)+'</td><td>'+esc(c.status)+'</td><td>'+esc(c.detail||c.message||"")+'</td></tr>').join("");
      const history=h.map(x=>'<tr><td>'+esc(date(x.checked_at))+'</td><td>'+esc(x.overall_status)+'</td><td>'+esc(x.id)+'</td></tr>').join("");
      out.innerHTML=panel("DNS diagnostics","Read-only inspection; no DNS records are changed.",'<p><b>'+esc(d.domain)+'</b> · '+esc(d.status)+'</p><div class="table-wrap"><table><thead><tr><th>CHECK</th><th>STATUS</th><th>DETAIL</th></tr></thead><tbody>'+checks+'</tbody></table></div>')+
        panel("Diagnostic history","Previous timestamped checks.",'<div class="table-wrap"><table><thead><tr><th>TIME</th><th>STATUS</th><th>RUN</th></tr></thead><tbody>'+history+'</tbody></table></div>')+
        (mode==="records"?await recordsPanel(id):"");
    }catch(e){out.innerHTML='<div class="notice api-error">'+esc(e.message)+'</div>';}
  }
  function dnsRecordPayload(type,name,content,ttl,seed={}){
    const payload={type,name,ttl,proxied:false};
    if(type==="MX"){
      const raw=prompt("MX priority (0–65535):",String(seed.priority??10));
      if(raw===null)throw new Error("DNS record edit cancelled.");
      const priority=Number(raw);
      if(!Number.isInteger(priority)||priority<0||priority>65535)throw new Error("MX priority must be between 0 and 65535.");
      payload.content=content;payload.priority=priority;
    }else if(type==="SRV"){
      const current=seed.data||{};
      const ask=(label,key,fallback)=>{const value=prompt(label,String(current[key]??fallback));if(value===null)throw new Error("DNS record edit cancelled.");return value;};
      const service=ask("SRV service (for example _sip)","service","_service");
      const proto=ask("SRV protocol (for example _tcp)","proto","_tcp");
      const priority=Number(ask("SRV priority","priority",10));
      const weight=Number(ask("SRV weight","weight",5));
      const port=Number(ask("SRV port","port",5060));
      const target=ask("SRV target hostname","target",name);
      if([priority,weight,port].some(v=>!Number.isInteger(v)||v<0||v>65535))throw new Error("SRV priority, weight and port must be between 0 and 65535.");
      payload.data={service,proto,name,priority,weight,port,target};
    }else payload.content=content;
    return payload;
  }
  async function recordsPanel(id){
    const records=await api("/api/v1/customer/domain-connections/"+encodeURIComponent(id)+"/dns-records");
    const audit=await api("/api/v1/customer/domain-connections/"+encodeURIComponent(id)+"/dns-audit?limit=20");
    const rows=records.map(r=>'<tr><td>'+esc(r.type)+'</td><td>'+esc(r.name)+'</td><td>'+esc(r.content||JSON.stringify(r.data||{}))+'</td><td>'+esc(r.ttl)+'</td><td><button class="btn" data-dns-edit="'+esc(r.id)+'" data-dns-type="'+esc(r.type)+'" data-dns-name="'+esc(r.name)+'" data-dns-content="'+esc(r.content||"")+'" data-dns-priority="'+esc(r.priority??"")+'" data-dns-data="'+esc(JSON.stringify(r.data||{}))+'" data-dns-ttl="'+esc(r.ttl)+'">Edit</button> <button class="btn" data-dns-delete="'+esc(r.id)+'">Delete</button></td></tr>').join("");
    const logs=audit.map(a=>'<tr><td>'+esc(date(a.created_at))+'</td><td>'+esc(a.action)+'</td><td>'+esc(a.record_name)+'</td><td>'+esc(a.outcome)+'</td></tr>').join("");
    return panel("Cloudflare DNS records","Only NS-managed domains with a provisioned Cloudflare zone can be managed here.",'<form id="dns-record-form" class="form-row" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:10px;padding:14px"><div class="field"><label>Type</label><select id="dns-type"><option>A</option><option>AAAA</option><option>CNAME</option><option>TXT</option><option>MX</option><option>SRV</option></select></div><div class="field"><label>Name</label><input id="dns-name" required></div><div class="field"><label>Content</label><input id="dns-content"></div><div class="field"><label>TTL</label><input id="dns-ttl" type="number" min="1" max="86400" value="1"></div><button class="btn primary" type="submit" style="align-self:end">Add record</button><p id="dns-feedback" role="status" style="grid-column:1/-1"></p></form>'+(rows?'<div class="table-wrap"><table><thead><tr><th>TYPE</th><th>NAME</th><th>VALUE</th><th>TTL</th><th>ACTION</th></tr></thead><tbody>'+rows+'</tbody></table></div>':'<div class="empty">No records found.</div>'))+
      panel("DNS change audit","Recent customer DNS record operations.",'<div class="table-wrap"><table><thead><tr><th>TIME</th><th>ACTION</th><th>RECORD</th><th>RESULT</th></tr></thead><tbody>'+logs+'</tbody></table></div>');
  }
  async function adminDomains(){
    const host=document.getElementById("page-content");host.innerHTML='<div class="panel">Loading customer domain inventory…</div>';
    try{
      const rows=await api("/api/v1/admin/domain-connections");
      host.innerHTML=panel("Customer domain inventory","Operator view of NS/TXT lifecycle and provider state.",rows.length?'<div class="table-wrap"><table><thead><tr><th>TENANT</th><th>DOMAIN</th><th>MODE</th><th>STATUS</th><th>CLOUDFLARE / NAMESERVERS</th><th>LAST CHECK</th><th>ACTIONS</th></tr></thead><tbody>'+
        rows.map(d=>'<tr><td>'+esc(d.tenant_name||d.tenant_id)+'</td><td><b>'+esc(d.hostname)+'</b><br><small>'+esc(d.id)+'</small></td><td>'+esc(d.connection_type.toUpperCase())+'</td><td>'+esc(d.status.replaceAll("_"," "))+(d.provisioning_error?'<br><small>'+esc(d.provisioning_error)+'</small>':"")+(d.activation_error?'<br><small>'+esc(d.activation_error)+'</small>':"")+'</td><td>'+esc(d.provider_zone_id||"Not provisioned")+(d.nameservers?.length?'<br><small>'+d.nameservers.map(esc).join("<br>")+'</small>':"")+'</td><td>'+esc(date(d.activation_checked_at))+'</td><td>'+(d.connection_type==="ns"?'<button class="btn" data-admin-provision="'+esc(d.id)+'">Provision / retry zone</button> <button class="btn" data-admin-activate="'+esc(d.id)+'">Check activation</button>':"External DNS · read-only")+' <button class="btn" data-admin-diagnostics="'+esc(d.id)+'">Diagnostics</button></td></tr>').join("")+
        '</tbody></table></div>':'<div class="empty"><h3>No domain connections</h3><p>Customer NS/TXT registrations will appear here.</p></div>')+'<div id="admin-domain-detail"></div>';
    }catch(e){host.innerHTML='<div class="notice api-error">'+esc(e.message)+'</div>';}
  }
  async function adminDiagnostics(id){
    const out=document.getElementById("admin-domain-detail");out.innerHTML='<div class="panel">Loading diagnostics…</div>';
    try{const [d,h,a]=await Promise.all([api("/api/v1/admin/domain-connections/"+encodeURIComponent(id)+"/dns-diagnostics"),api("/api/v1/admin/domain-connections/"+encodeURIComponent(id)+"/dns-diagnostics/history?limit=20"),api("/api/v1/admin/domain-connections/"+encodeURIComponent(id)+"/dns-audit?limit=50")]);
      out.innerHTML=panel("Operator DNS diagnostics","Read-only checks and timestamped history.",'<p><b>'+esc(d.domain)+'</b> · '+esc(d.status)+'</p><div class="table-wrap"><table><thead><tr><th>CHECK</th><th>STATUS</th><th>DETAIL</th></tr></thead><tbody>'+(d.checks||[]).map(c=>'<tr><td>'+esc(c.name||c.record_name||c.check)+'</td><td>'+esc(c.status)+'</td><td>'+esc(c.detail||c.message||"")+'</td></tr>').join("")+'</tbody></table></div>')+
        panel("Diagnostic history","Previous checks.",'<div class="table-wrap"><table><thead><tr><th>TIME</th><th>STATUS</th></tr></thead><tbody>'+h.map(x=>'<tr><td>'+esc(date(x.checked_at))+'</td><td>'+esc(x.overall_status)+'</td></tr>').join("")+'</tbody></table></div>')+
        panel("DNS change audit","Customer DNS operations, outcomes and provider failure codes.",'<div class="table-wrap"><table><thead><tr><th>TIME</th><th>TENANT</th><th>ACTOR</th><th>ACTION</th><th>RECORD</th><th>RESULT</th><th>ERROR</th></tr></thead><tbody>'+a.map(x=>'<tr><td>'+esc(date(x.created_at))+'</td><td>'+esc(x.tenant_name||x.tenant_id)+'</td><td>'+esc(x.actor_identifier)+'</td><td>'+esc(x.action)+'</td><td>'+esc(x.record_name||"—")+'</td><td>'+esc(x.outcome)+'</td><td>'+esc(x.error_code||"—")+'</td></tr>').join("")+'</tbody></table></div>');
    }catch(e){out.innerHTML='<div class="notice api-error">'+esc(e.message)+'</div>';}
  }
  const originalRender=window.renderPage;
  window.renderPage=function(){
    originalRender();
    if(!token())return;
    if(role()==="customer"&&state.page==="domain-connections")customerDomains();
    if(role()==="operator"&&state.page==="domain-connections")adminDomains();
    const nav=document.getElementById("navigation");
    if(nav&&role()==="operator"&&!nav.querySelector('[data-page="domain-connections"]'))nav.insertAdjacentHTML("beforeend",'<button class="nav-item '+(state.page==="domain-connections"?"active":"")+'" data-page="domain-connections"><span class="nav-icon">◎</span><span class="nav-text">Domain connections</span></button>');
    if(nav&&role()==="customer"&&!nav.querySelector('[data-page="domain-connections"]'))nav.insertAdjacentHTML("beforeend",'<button class="nav-item '+(state.page==="domain-connections"?"active":"")+'" data-page="domain-connections"><span class="nav-icon">◎</span><span class="nav-text">DNS connections</span></button>');
  };
  document.addEventListener("click",async e=>{
    const b=e.target.closest("button");if(!b)return;
    try{
      if(b.dataset.page==="domain-connections"){state.page="domain-connections";window.renderPage();return;}
      if(b.dataset.domainRemove){if(!confirm("Remove this pending domain registration? Picho will preserve any existing Cloudflare zone, DNS records and audit history. You can add the same domain again later."))return;await api("/api/v1/customer/domain-connections/"+encodeURIComponent(b.dataset.domainRemove),{method:"DELETE"});notify("Domain registration removed. Existing DNS data was preserved; you can add this domain again.");await customerDomains();return;}
      if(b.dataset.domainAssign){const row=b.closest("tr");const siteId=row?.querySelector("[data-domain-site-select]")?.value;if(!siteId)throw new Error("Choose a website before assigning this domain.");const result=await api("/api/v1/customer/domain-connections/"+encodeURIComponent(b.dataset.domainAssign)+"/site",{method:"PATCH",body:JSON.stringify({site_id:siteId})});notify("Website association saved: "+result.hosting_status);await customerDomains();return;}
      if(b.dataset.domainProvision){await api("/api/v1/customer/domain-connections/"+encodeURIComponent(b.dataset.domainProvision)+"/provision-zone",{method:"POST"});notify("Picho nameservers are ready. Update them at your domain registrar, then verify delegation.");await customerDomains();return;}
      if(b.dataset.domainVerifyNs){const r=await api("/api/v1/customer/domain-connections/"+encodeURIComponent(b.dataset.domainVerifyNs)+"/verify-nameservers",{method:"POST"});notify(r.status==="active"?"Nameserver delegation verified. Website DNS: "+(r.website_routing_status||"pending")+". DNS management is enabled.":"Nameservers are not fully delegated yet: "+(r.activation_error||r.status));await customerDomains();return;}
      if(b.dataset.copyNs){await navigator.clipboard.writeText(b.dataset.copyNs);notify("Nameserver copied.");return;}
      if(b.dataset.domainInstructions){await showTxtInstructions(b.dataset.domainInstructions);return;}
      if(b.dataset.domainVerify){const r=await api("/api/v1/customer/domain-connections/"+encodeURIComponent(b.dataset.domainVerify)+"/verify",{method:"POST"});notify(r.verified?"TXT ownership verified. Website: "+(r.hosting_status||"pending"):"TXT record not verified: "+(r.dns_status||r.status));await customerDomains();return;}
      if(b.dataset.domainDetail){await showCustomerDetail(b.dataset.domainDetail);return;}
      if(b.dataset.domainRecords){await showCustomerDetail(b.dataset.domainRecords,"records");return;}
      if(b.dataset.copyValue){await navigator.clipboard.writeText(b.dataset.copyValue);notify("TXT value copied.");return;}
      if(b.dataset.dnsEdit){const type=b.dataset.dnsType;const value=type==="SRV"?"":prompt("New DNS record value:",b.dataset.dnsContent||"");if(value===null)return;const ttlRaw=prompt("TTL (seconds; 1 = automatic):",b.dataset.dnsTtl||"1");if(ttlRaw===null)return;const ttl=Number(ttlRaw);if(!Number.isInteger(ttl)||ttl<1||ttl>86400)throw new Error("TTL must be between 1 and 86400.");let data={};try{data=JSON.parse(b.dataset.dnsData||"{}");}catch(_){}const payload=dnsRecordPayload(type,b.dataset.dnsName,value,ttl,{priority:b.dataset.dnsPriority,data});await api("/api/v1/customer/domain-connections/"+encodeURIComponent(selectedDomain)+"/dns-records/"+encodeURIComponent(b.dataset.dnsEdit),{method:"PATCH",body:JSON.stringify(payload)});notify("DNS record updated.");await showCustomerDetail(selectedDomain,"records");return;}
      if(b.dataset.dnsDelete){if(!confirm("Delete this DNS record? This action affects the live DNS zone."))return;await api("/api/v1/customer/domain-connections/"+encodeURIComponent(selectedDomain)+"/dns-records/"+encodeURIComponent(b.dataset.dnsDelete),{method:"DELETE",body:JSON.stringify({confirm:true})});notify("DNS record deleted.");await showCustomerDetail(selectedDomain,"records");return;}
      if(b.dataset.adminProvision){if(!confirm("Provision or retry the dedicated Cloudflare zone for this domain?"))return;await api("/api/v1/admin/domain-connections/"+encodeURIComponent(b.dataset.adminProvision)+"/provision-zone",{method:"POST"});notify("Zone provisioning request completed.");await adminDomains();return;}
      if(b.dataset.adminActivate){await api("/api/v1/admin/domain-connections/"+encodeURIComponent(b.dataset.adminActivate)+"/check-activation",{method:"POST"});notify("Activation check completed.");await adminDomains();return;}
      if(b.dataset.adminDiagnostics){await adminDiagnostics(b.dataset.adminDiagnostics);return;}
    }catch(err){notify(err.message,true);}
  });
  document.addEventListener("submit",async e=>{
    if(e.target.id==="domain-connection-form"){
      e.preventDefault();const feedback=document.getElementById("dc-feedback");feedback.textContent="Registering domain connection…";
      try{const result=await api("/api/v1/customer/domain-connections",{method:"POST",body:JSON.stringify({hostname:document.getElementById("dc-hostname").value,connection_type:document.querySelector('input[name="dc-type"]:checked').value,site_id:document.getElementById("dc-site").value||null})});
        if(result.connection_type==="txt"){notify("Domain registered. Publish the ownership TXT challenge, then verify it.");await customerDomains();return;}
        notify("Domain registered. Select Get Picho nameservers to provision its DNS zone.");
        await customerDomains();
      }catch(err){feedback.textContent=err.message;}
    }
    if(e.target.id==="dns-record-form"){
      e.preventDefault();const feedback=document.getElementById("dns-feedback");
      try{const type=document.getElementById("dns-type").value;const name=document.getElementById("dns-name").value;const content=document.getElementById("dns-content").value;const ttl=Number(document.getElementById("dns-ttl").value);if(!Number.isInteger(ttl)||ttl<1||ttl>86400)throw new Error("TTL must be between 1 and 86400.");const payload=dnsRecordPayload(type,name,content,ttl);await api("/api/v1/customer/domain-connections/"+encodeURIComponent(selectedDomain)+"/dns-records",{method:"POST",body:JSON.stringify(payload)});notify("DNS record added.");await showCustomerDetail(selectedDomain,"records");}
      catch(err){feedback.textContent=err.message;}
    }
  });
})();
