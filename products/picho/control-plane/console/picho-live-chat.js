/* PH-10.3.5.1 — customer live chat and operator live support queue. */
(() => {
  const token = () => sessionStorage.getItem("picho.operator.token");
  const esc = value => String(value ?? "").replace(/[&<>"']/g, c =>
    ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
  const date = value => value ? new Date(value).toLocaleString() : "—";
  let socket = null;
  let activeConversation = null;
  let lastSequence = 0;
  let socketState = "disconnected";
  let conversationStatus = "";
  let messageRows = [];
  let reconnecting = false;
  let chatRenderSequence = 0;
  let socketSequence = 0;

  async function api(path, options = {}) {
    const headers = new Headers(options.headers || {});
    if (token()) headers.set("Authorization", "Bearer " + token());
    if (options.body && !headers.has("Content-Type")) headers.set("Content-Type", "application/json");
    const response = await fetch(path, {...options, headers});
    const data = response.status === 204 ? null : await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data?.detail || ("Request failed (" + response.status + ")"));
    return data;
  }
  function disconnect() {
    socketSequence += 1;
    if (socket) {
      const old = socket;
      socket = null;
      old.close(1000, "navigation");
    }
    socketState = "disconnected";
  }
  function nav() {
    if (!adminNav.some(x => x.page === "live-chat")) adminNav.push(
      ...(!adminNav.some(x => x.section === "SUPPORT") ? [{section:"SUPPORT"}] : []),
      {page:"live-chat",icon:"◉",label:"Live chat"});
    if (!customerNav.some(x => x.page === "live-chat")) customerNav.push(
      ...(!customerNav.some(x => x.section === "SUPPORT") ? [{section:"SUPPORT"}] : []),
      {page:"live-chat",icon:"◉",label:"Live chat"});
  }
  function messageMarkup(message) {
    const own = (state.mode === "admin" && message.author_role === "operator") ||
      (state.mode !== "admin" && message.author_role === "customer");
    return '<div class="quick-row" style="display:block;max-width:88%;margin:' +
      (own ? "8px 0 8px auto" : "8px auto 8px 0") +
      ';padding:12px 14px;border:1px solid #e2e8f0;border-radius:12px;background:' +
      (own ? "#edf5ff" : "#f8fafc") + '">' +
      '<div style="display:flex;justify-content:space-between;gap:12px"><b>' +
      esc(message.author_role === "operator" ? "Picho Support" : message.author_email) +
      '</b><small>' + esc(date(message.created_at)) + '</small></div>' +
      '<p style="white-space:pre-wrap;line-height:1.55;margin:8px 0 0">' + esc(message.body) + '</p></div>';
  }
  function paintMessages() {
    const host = document.getElementById("live-chat-messages");
    if (!host) return;
    host.innerHTML = messageRows.length ? messageRows.map(messageMarkup).join("") :
      '<div class="empty"><h3>Start the conversation</h3><p>Your messages will appear here.</p></div>';
    host.scrollTop = host.scrollHeight;
  }
  function conversationMarkup() {
    if (!activeConversation) return "";
    return '<div class="panel"><div class="panel-head"><div><div class="panel-title">' +
      (state.mode === "admin" ? esc(activeConversation.tenant_name || activeConversation.customer_email) : "Picho Support") +
      '</div><div class="panel-sub">' + esc(activeConversation.customer_email) + ' · ' +
      esc(activeConversation.id) + '</div></div><div style="display:flex;gap:8px;align-items:center">' +
      '<span class="status ' + (conversationStatus === "closed" ? "" : "pending") +
      '" id="live-chat-status">' + esc(conversationStatus.replaceAll("_"," ")) + '</span>' +
      (state.mode === "admin" && conversationStatus !== "closed" ?
        '<button class="btn" id="live-chat-close">Close chat</button>' : '') +
      '<button class="btn" id="live-chat-reconnect">Reconnect</button></div></div>' +
      '<div id="live-chat-messages" style="height:min(54vh,520px);overflow:auto;padding:12px;background:#fff"></div>' +
      '<form id="live-chat-send" class="form-row" style="display:flex;gap:10px;align-items:end;border-top:1px solid #e8edf3;padding-top:14px">' +
      '<div class="field" style="flex:1"><label for="live-chat-body">Message</label>' +
      '<textarea id="live-chat-body" rows="2" maxlength="4000" required placeholder="Write a message…"></textarea></div>' +
      '<button class="btn primary" type="submit">Send</button></form>' +
      '<p id="live-chat-feedback" role="status" aria-live="polite"></p></div>';
  }
  async function openSession() {
    if (state.page !== "live-chat") return;
    const renderSequence = chatRenderSequence;
    const mode = state.mode;
    disconnect();
    const path = state.mode === "admin"
      ? "/api/v1/admin/live-chat/conversations/" + encodeURIComponent(activeConversation.id) + "/connect"
      : "/api/v1/customer/live-chat/session";
    const result = await api(path, {method:"POST"});
    if (renderSequence !== chatRenderSequence || state.page !== "live-chat" || state.mode !== mode) return;
    activeConversation = result.conversation;
    conversationStatus = activeConversation.status;
    messageRows = activeConversation.messages || [];
    lastSequence = Number(result.last_sequence || 0);
    renderChat();
    const socketRenderSequence = ++socketSequence;
    const isCurrentSocket = () => socketRenderSequence === socketSequence && state.page === "live-chat" && state.mode === mode;
    const scheme = location.protocol === "https:" ? "wss:" : "ws:";
    const url = scheme + "//" + location.host + "/api/v1/live-chat/ws?token=" +
      encodeURIComponent(result.socket_token) + "&after=" + lastSequence;
    socketState = "connecting";
    socket = new WebSocket(url);
    socket.onopen = () => {
      if (!isCurrentSocket()) return;
      socketState = "connected";
      const node = document.getElementById("live-chat-feedback");
      if (node) node.textContent = "Live connection established.";
    };
    socket.onmessage = event => {
      if (!isCurrentSocket()) return;
      let data;
      try { data = JSON.parse(event.data); } catch (_) { return; }
      if (data.type === "message" && data.message) {
        const seq = Number(data.message.sequence_id || 0);
        if (seq > lastSequence) {
          lastSequence = seq;
          messageRows.push(data.message);
          paintMessages();
        }
      } else if (data.type === "status") {
        conversationStatus = data.status;
        const status = document.getElementById("live-chat-status");
        if (status) status.textContent = data.status.replaceAll("_"," ");
      } else if (data.type === "error") {
        const feedback = document.getElementById("live-chat-feedback");
        if (feedback) feedback.textContent = data.detail;
      }
    };
    socket.onerror = () => {
      if (!isCurrentSocket()) return;
      const node = document.getElementById("live-chat-feedback");
      if (node) node.textContent = "Live connection interrupted. Reconnect to continue.";
    };
    socket.onclose = event => {
      if (!isCurrentSocket()) return;
      socketState = "disconnected";
      const node = document.getElementById("live-chat-feedback");
      if (node && event.code !== 1000) node.textContent =
        event.code === 4409 ? "This conversation is closed." : "Disconnected. Reconnect to continue.";
    };
  }
  async function renderChat() {
    if (state.page !== "live-chat") { chatRenderSequence += 1; return; }
    const renderSequence = ++chatRenderSequence;
    const admin = state.mode === "admin";
    const isCurrent = () => renderSequence === chatRenderSequence && state.page === "live-chat" && state.mode === (admin ? "admin" : "customer");
    document.getElementById("crumb").textContent = "Live chat";
    document.getElementById("page-title").textContent = admin ? "Live support" : "Live chat";
    document.getElementById("page-description").textContent = admin
      ? "Respond to customers in real time and manage active conversations."
      : "Talk directly with the Picho Support team.";
    document.getElementById("eyebrow").textContent = admin ? "PLATFORM OPERATIONS" : "CUSTOMER WORKSPACE";
    document.getElementById("navigation").innerHTML = navMarkup();
    document.getElementById("heading-actions").innerHTML =
      admin ? '<button class="btn" id="live-chat-refresh">Refresh queue</button>' : "";
    const host = document.getElementById("page-content");
    if (activeConversation) {
      host.innerHTML = conversationMarkup();
      paintMessages();
      return;
    }
    if (!admin) {
      host.innerHTML = '<div class="panel"><div class="empty"><div class="empty-icon">◉</div>' +
        '<h3>Chat with Picho Support</h3><p>Start a live conversation with our support team. ' +
        'You can leave this page and return while the conversation remains open.</p>' +
        '<button class="btn primary" id="live-chat-start">Start live chat</button>' +
        '<p id="live-chat-feedback" role="status"></p></div></div>';
      return;
    }
    host.innerHTML = '<div class="panel"><div class="panel-head"><div><div class="panel-title">Conversation queue</div>' +
      '<div class="panel-sub">Open, active and waiting conversations</div></div></div>' +
      '<div id="live-chat-queue" class="table-wrap"><p style="padding:18px">Loading conversations…</p></div></div>';
    try {
      const rows = await api("/api/v1/admin/live-chat/conversations?limit=200");
      if (!isCurrent()) return;
      const active = rows.filter(row => row.status !== "closed");
      const queue = document.getElementById("live-chat-queue");
      if (!queue) return;
      queue.innerHTML = active.length ?
        '<table><thead><tr><th>CUSTOMER</th><th>WORKSPACE</th><th>STATUS</th><th>ASSIGNED TO</th><th>LAST ACTIVITY</th><th></th></tr></thead><tbody>' +
        active.map(row => '<tr><td>' + esc(row.customer_email) + '</td><td>' +
          esc(row.tenant_name || row.tenant_slug || "—") + '</td><td><span class="status pending">' +
          esc(row.status.replaceAll("_"," ")) + '</span></td><td>' + esc(row.assigned_to || "Unassigned") +
          '</td><td>' + esc(date(row.last_activity_at)) + '</td><td><button class="btn" data-live-chat-open="' +
          esc(row.id) + '">Open</button></td></tr>').join("") +
        '</tbody></table>' : '<div class="empty"><h3>No active conversations</h3><p>New customer chats will appear here.</p></div>';
    } catch (error) {
      if (!isCurrent()) return;
      const queue = document.getElementById("live-chat-queue");
      if (queue) queue.innerHTML = '<div class="notice api-error">' + esc(error.message) + '</div>';
    }
  }
  const priorRender = window.renderPage;
  window.renderPage = function() {
    if (state.page !== "live-chat") {
      chatRenderSequence += 1;
      disconnect();
      activeConversation = null;
      messageRows = [];
      lastSequence = 0;
    }
    priorRender();
    if (state.page === "live-chat") renderChat();
  };
  nav();

  document.addEventListener("click", async event => {
    if (event.target.closest("#live-chat-start")) {
      const feedback = document.getElementById("live-chat-feedback");
      try { await openSession(); }
      catch (error) { if (feedback) feedback.textContent = error.message; }
    }
    if (event.target.closest("#live-chat-refresh")) renderChat();
    if (event.target.closest("#live-chat-reconnect")) {
      try { await openSession(); }
      catch (error) {
        const feedback = document.getElementById("live-chat-feedback");
        if (feedback) feedback.textContent = error.message;
      }
    }
    if (event.target.closest("#live-chat-close") && activeConversation) {
      try {
        await api("/api/v1/admin/live-chat/conversations/" + encodeURIComponent(activeConversation.id),
          {method:"PATCH",body:JSON.stringify({status:"closed"})});
        conversationStatus = "closed";
        disconnect();
        renderChat();
      } catch (error) {
        const feedback = document.getElementById("live-chat-feedback");
        if (feedback) feedback.textContent = error.message;
      }
    }
    const open = event.target.closest("[data-live-chat-open]");
    if (open) {
      activeConversation = {id:open.dataset.liveChatOpen};
      try { await openSession(); }
      catch (error) {
        activeConversation = null;
        const queue = document.getElementById("live-chat-queue");
        if (queue) queue.innerHTML = '<div class="notice api-error">' + esc(error.message) + '</div>';
      }
    }
  });
  document.addEventListener("submit", event => {
    if (event.target.id !== "live-chat-send") return;
    event.preventDefault();
    const input = document.getElementById("live-chat-body");
    const feedback = document.getElementById("live-chat-feedback");
    if (!socket || socket.readyState !== WebSocket.OPEN) {
      if (feedback) feedback.textContent = "Not connected. Reconnect before sending.";
      return;
    }
    const body = input.value.trim();
    if (!body) return;
    socket.send(JSON.stringify({type:"message",body}));
    input.value = "";
  });
})();
