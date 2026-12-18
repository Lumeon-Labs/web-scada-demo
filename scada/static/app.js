/* Plant Monitor - vanilla JS single page app. */
(function () {
  "use strict";

  const $ = (sel, el) => (el || document).querySelector(sel);
  const view = $("#view");
  const store = { cfg: null, snap: null, me: { user: null, role: null }, live: false };
  let current = null; // active page object: {onSnapshot, onAlarm, destroy}

  // ---------- helpers ----------
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const pad2 = (n) => String(n).padStart(2, "0");
  const hms = (ts) => { if (!ts) return "-"; const d = new Date(ts * 1000); return pad2(d.getHours()) + ":" + pad2(d.getMinutes()) + ":" + pad2(d.getSeconds()); };
  const dt = (ts) => { if (!ts) return "-"; const d = new Date(ts * 1000); return pad2(d.getMonth() + 1) + "-" + pad2(d.getDate()) + " " + hms(ts); };
  const dur = (s) => { s = Math.max(0, Math.round(s)); if (s < 60) return s + " s"; if (s < 3600) return Math.floor(s / 60) + " min " + (s % 60) + " s"; return Math.floor(s / 3600) + " h " + Math.floor((s % 3600) / 60) + " min"; };
  const toLocalInput = (ts) => { const d = new Date(ts * 1000); return d.getFullYear() + "-" + pad2(d.getMonth() + 1) + "-" + pad2(d.getDate()) + "T" + pad2(d.getHours()) + ":" + pad2(d.getMinutes()); };
  const device = (id) => store.cfg.devices.find((d) => d.id === id);
  const reg = (dev, name) => dev.registers.find((r) => r.name === name);
  const fmt = (dev, name, v) => (v == null ? "-" : Number(v).toFixed(reg(dev, name).decimals));
  const STATUS_TEXT = { running: "Running", stopped: "Stopped", alarm: "Alarm", fault: "Fault", comm_lost: "Comm lost", connecting: "Connecting", unknown: "Unknown" };
  const chip = (s) => `<span class="chip ${esc(s)}">${esc(STATUS_TEXT[s] || s)}</span>`;
  const KIND_TEXT = { high: "High", low: "Low", fault: "Fault", comm_lost: "Comm lost" };
  const isOperator = () => store.me.role === "operator" || store.me.role === "admin";
  const isAdmin = () => store.me.role === "admin";

  async function api(path, opts) {
    const res = await fetch(path, Object.assign({ headers: { "Content-Type": "application/json" } }, opts));
    if (!res.ok) {
      let msg = res.status + " " + res.statusText;
      try { const j = await res.json(); if (j.detail) msg = typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail); } catch (e) { /* ignore */ }
      const err = new Error(msg); err.status = res.status; throw err;
    }
    return res.json();
  }
  function toast(text, kind) {
    const el = document.createElement("div");
    el.className = "toast " + (kind || "");
    el.textContent = text;
    $("#toasts").appendChild(el);
    setTimeout(() => el.remove(), kind === "info" || kind === "ok" ? 3500 : 7000);
  }

  // ---------- live feed ----------
  let ws = null, wsRetry = 0;
  function setLive(on) {
    store.live = on;
    $("#live-dot").className = "dot " + (on ? "on" : "off");
    $("#live-text").textContent = on ? "live" : "reconnecting...";
  }
  function connectWs() {
    const url = (location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/ws";
    ws = new WebSocket(url);
    ws.onopen = () => { wsRetry = 0; setLive(true); };
    ws.onclose = () => { setLive(false); setTimeout(connectWs, Math.min(5000, 500 * 2 ** wsRetry++)); };
    ws.onerror = () => ws.close();
    ws.onmessage = (ev) => {
      const m = JSON.parse(ev.data);
      if (m.type === "snapshot") {
        store.snap = m; updateBadge();
        if (current && current.onSnapshot) current.onSnapshot(m);
      } else if (m.type === "alarm") {
        if (m.action === "raise") toast("ALARM  " + m.alarm.message);
        if (m.action === "clear") toast("Cleared  " + m.alarm.message, "ok");
        if (current && current.onAlarm) current.onAlarm(m);
      }
    };
  }
  function updateBadge() {
    const b = $("#alarm-badge"), n = store.snap ? store.snap.unacked_alarms : 0;
    b.textContent = n; b.classList.toggle("hidden", !n);
  }

  // ---------- auth UI ----------
  function renderUserbox() {
    const box = $("#userbox");
    if (store.me.user) {
      box.innerHTML = `<span class="role-pill">${esc(store.me.role)}</span><span>${esc(store.me.user)}</span><button class="btn small" id="btn-logout">Sign out</button>`;
      $("#btn-logout").onclick = async () => { await api("/api/logout", { method: "POST" }); store.me = { user: null, role: null }; renderUserbox(); route(); };
    } else {
      box.innerHTML = `<span class="muted">Read-only</span><button class="btn small primary" id="btn-login">Sign in</button>`;
      $("#btn-login").onclick = openLogin;
    }
  }
  function openLogin() { $("#login-err").textContent = ""; $("#login-dialog").showModal(); $("#login-user").focus(); }
  $("#login-cancel").onclick = () => $("#login-dialog").close();
  $("#login-form").onsubmit = async (e) => {
    e.preventDefault();
    try {
      store.me = await api("/api/login", { method: "POST", body: JSON.stringify({ username: $("#login-user").value, password: $("#login-pass").value }) });
      $("#login-dialog").close(); $("#login-pass").value = "";
      renderUserbox(); route(); toast("Signed in as " + store.me.user + " (" + store.me.role + ")", "ok");
    } catch (err) { $("#login-err").textContent = err.message; }
  };

  // ---------- router ----------
  function route() {
    if (current && current.destroy) current.destroy();
    current = null;
    const hash = location.hash || "#/overview";
    const [, page, arg] = hash.split("/");
    document.querySelectorAll("nav a").forEach((a) => a.classList.toggle("active", a.dataset.route === (page === "machine" ? "overview" : page)));
    const pages = { overview: pageOverview, machine: pageMachine, alarms: pageAlarms, settings: pageSettings };
    (pages[page] || pageOverview)(arg);
  }
  window.addEventListener("hashchange", route);

  // ---------- Overview ----------
  function pageOverview() {
    view.innerHTML = `
      <div class="page-head"><div><h1>Plant overview</h1><p>Live status of all machines &middot; updated every second</p></div></div>
      <div class="summary" id="summary"></div>
      <div class="cards" id="cards"></div>
      <div class="panel"><div class="panel-head"><h2>Active alarms</h2><span class="spacer"></span><a href="#/alarms">All alarms &rarr;</a></div>
        <div id="ov-alarms"></div></div>`;
    const cardsEl = $("#cards");
    cardsEl.innerHTML = store.cfg.devices.map((d) => `<a class="panel card" id="card-${d.id}" href="#/machine/${d.id}"></a>`).join("");
    let lastKey = "";
    async function loadAlarms() {
      try { const rows = await api("/api/alarms?status=active&limit=8"); $("#ov-alarms").innerHTML = alarmTable(rows, false); wireAck($("#ov-alarms"), loadAlarms); } catch (e) { /* page closed */ }
    }
    function render(s) {
      const n = (st) => s.devices.filter((d) => d.status === st).length;
      $("#summary").innerHTML = [
        ["ok", n("running"), "Running normally"], ["idle", n("stopped"), "Stopped"],
        ["bad", n("alarm"), "In alarm"], ["dark", n("comm_lost"), "Comm lost"],
      ].map(([c, v, l]) => `<div class="panel stat ${c}"><span class="bar"></span><div><div class="n num">${v}</div><div class="l">${l}</div></div></div>`).join("");
      for (const d of s.devices) {
        const dev = device(d.id), el = $("#card-" + d.id);
        if (!el) continue;
        el.className = "panel card " + d.status;
        const v = (name) => d.values[name] || {};
        const cell = (name) => {
          const x = v(name), flag = x.flag;
          return `<div class="val ${flag || ""}"><div class="l">${esc(reg(dev, name).label)}</div>
            <div class="v num">${fmt(dev, name, x.value)}<span class="u">${esc(reg(dev, name).unit)}</span></div>
            ${flag ? `<div class="flag">${flag === "high" ? "HIGH" : "LOW"} LIMIT</div>` : ""}</div>`;
        };
        const lastTs = d.ts;
        el.innerHTML = `
          <div class="card-top"><div><h3>${esc(d.name)}</h3><div class="kind">${esc(d.kind)}</div></div>${chip(d.status)}</div>
          <div class="lostbar">Comm lost &middot; showing last good values from ${hms(lastTs)}</div>
          <div class="alarmbar">${d.alarms} active alarm${d.alarms === 1 ? "" : "s"}${d.unacked ? " &middot; " + d.unacked + " unacknowledged" : ""}</div>
          <div class="vals">${cell("temperature")}${cell("pressure")}${cell("motor_current")}</div>
          <div class="card-mid"><span>Production <b class="num">${fmt(dev, "production_count", v("production_count").value)}</b> pcs</span>
            <span>Machine state <b>${esc(d.machine_state || "-")}</b></span></div>
          <div class="card-foot"><span>Last update <b class="num">${hms(lastTs)}</b></span><span>Details &rarr;</span></div>`;
      }
      const key = s.active_alarms + ":" + s.unacked_alarms;
      if (key !== lastKey) { lastKey = key; loadAlarms(); }
    }
    current = { onSnapshot: render, onAlarm: () => loadAlarms() };
    if (store.snap) render(store.snap);
  }

  // ---------- Alarm table (shared) ----------
  function alarmTable(rows, history) {
    if (!rows.length) return `<table><tbody><tr><td class="empty">${history ? "No alarm history yet" : "No active alarms - all clear"}</td></tr></tbody></table>`;
    const head = history ? "<th>Raised</th><th>Cleared</th><th>Machine</th><th>Type</th><th>Message</th><th>Acknowledged</th>"
      : "<th>Raised</th><th>Machine</th><th>Type</th><th>Message</th><th>Status</th><th></th>";
    const body = rows.map((a) => {
      const dev = device(a.device), name = dev ? dev.name : a.device;
      const ackTxt = a.acked ? `<span class="tag-ack">Ack by ${esc(a.acked_by)} ${hms(a.acked_at)}</span>` : `<span class="tag-unack">Unacknowledged</span>`;
      if (history) {
        return `<tr><td class="num">${dt(a.raised_at)}</td><td class="num">${dt(a.cleared_at)} <span class="muted">(${dur(a.cleared_at - a.raised_at)})</span></td><td>${esc(name)}</td>
          <td><span class="sev ${a.kind}">${KIND_TEXT[a.kind] || a.kind}</span></td><td>${esc(a.message)}</td><td>${ackTxt}</td></tr>`;
      }
      const btn = a.acked ? "" : `<button class="btn small" data-ack="${a.id}" ${isOperator() ? "" : 'disabled title="Sign in to acknowledge"'}>Acknowledge</button>`;
      return `<tr><td class="num">${dt(a.raised_at)}</td><td>${esc(name)}</td><td><span class="sev ${a.kind}">${KIND_TEXT[a.kind] || a.kind}</span></td>
        <td>${esc(a.message)}</td><td>${ackTxt}</td><td style="text-align:right">${btn}</td></tr>`;
    }).join("");
    return `<table><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table>`;
  }
  function wireAck(root, reload) {
    root.querySelectorAll("[data-ack]").forEach((b) => {
      b.onclick = async () => {
        try { await api("/api/alarms/" + b.dataset.ack + "/ack", { method: "POST" }); toast("Alarm acknowledged", "ok"); reload(); }
        catch (e) { toast(e.message, "info"); }
      };
    });
  }

  // ---------- Alarms page ----------
  function pageAlarms() {
    let tab = "active", dev = "";
    view.innerHTML = `
      <div class="page-head"><div><h1>Alarms</h1><p>High/low limits, device faults and communication loss</p></div></div>
      <div class="panel"><div class="toolbar">
        <div class="tabs"><button class="tab active" data-tab="active">Active</button><button class="tab" data-tab="history">History</button></div>
        <span class="spacer"></span>
        <label>Machine <select id="al-dev"><option value="">All machines</option>${store.cfg.devices.map((d) => `<option value="${d.id}">${esc(d.name)}</option>`).join("")}</select></label>
      </div><div id="al-body"></div></div>
      ${isOperator() ? "" : '<p class="muted" style="margin-top:12px">Sign in as operator or admin to acknowledge alarms.</p>'}`;
    async function load() {
      const rows = await api(`/api/alarms?status=${tab}&limit=200${dev ? "&device=" + dev : ""}`);
      const body = $("#al-body"); if (!body) return;
      body.innerHTML = alarmTable(rows, tab === "history"); wireAck(body, load);
    }
    document.querySelectorAll(".tab").forEach((b) => b.onclick = () => {
      tab = b.dataset.tab; document.querySelectorAll(".tab").forEach((x) => x.classList.toggle("active", x === b)); load();
    });
    $("#al-dev").onchange = (e) => { dev = e.target.value; load(); };
    load();
    const timer = setInterval(load, 5000);
    current = { onAlarm: load, destroy: () => clearInterval(timer) };
  }

  // ---------- Machine detail ----------
  const LIVE_TAGS = ["temperature", "pressure", "motor_current"];
  const TAG_COLORS = { temperature: "#d9622b", pressure: "#1f5fd6", motor_current: "#7a4bd6", production_count: "#148a4a" };
  const LIVE_SECONDS = 900;

  function pageMachine(id) {
    const dev = store.cfg.devices.find((d) => d.id === id);
    if (!dev) { view.innerHTML = '<p>Unknown machine. <a href="#/overview">Back</a></p>'; return; }
    const histTags = dev.registers.filter((r) => r.name !== "state").map((r) => r.name);
    view.innerHTML = `
      <a class="crumb" href="#/overview">&larr; Overview</a>
      <div class="page-head"><div><h1>${esc(dev.name)}</h1><p>${esc(dev.kind)} &middot; last update <span class="num" id="md-upd">-</span></p></div><span class="spacer"></span><div id="md-chip"></div></div>
      <div class="tiles" id="md-tiles"></div>
      <div class="panel"><div class="panel-head"><h2>Live trend &middot; last 15 minutes</h2><span class="spacer"></span><span class="muted">dashed red = alarm limits &middot; grey = communication gap</span></div>
        ${LIVE_TAGS.map((t) => `<div class="chart-wrap"><div class="chart-title"><b>${esc(reg(dev, t).label)} (${esc(reg(dev, t).unit)})</b><span class="num" id="cv-${t}"></span></div><canvas id="ch-${t}"></canvas></div>`).join("")}
      </div>
      <div class="panel" style="margin-top:16px"><div class="panel-head"><h2>History &amp; export</h2></div>
        <div class="toolbar">
          <label>Range <select id="h-range"><option value="900">Last 15 min</option><option value="3600" selected>Last 1 hour</option><option value="21600">Last 6 hours</option><option value="86400">Last 24 hours</option><option value="604800">Last 7 days</option><option value="custom">Custom...</option></select></label>
          <span id="h-custom" class="hidden" style="display:flex;gap:8px;align-items:center"><input type="datetime-local" id="h-from"> <span class="muted">to</span> <input type="datetime-local" id="h-to"></span>
          <label>Value <select id="h-tag">${histTags.map((t) => `<option value="${t}">${esc(reg(dev, t).label)}</option>`).join("")}</select></label>
          <button class="btn primary" id="h-run">Query</button><span class="spacer"></span>
          <a class="btn" id="h-csv" href="#" download>Download CSV</a>
        </div>
        <div class="chart-wrap"><canvas id="ch-hist"></canvas></div>
        <div class="stats-row" id="h-stats"><span class="muted">Run a query to see history.</span></div>
      </div>`;

    // tiles
    const tileNames = ["temperature", "pressure", "motor_current", "state", "production_count"];
    $("#md-tiles").innerHTML = tileNames.map((n) => {
      const r = reg(dev, n), lim = dev.limits[n];
      return `<div class="panel tile" id="tile-${n}"><div class="l">${esc(r.label)}</div><div class="v num"><span id="tv-${n}">-</span> <span class="u">${esc(r.unit)}</span></div>
        <div class="lim">${lim ? "limits " + (lim.low != null ? lim.low : "-") + " ... " + (lim.high != null ? lim.high : "-") : "&nbsp;"}</div></div>`;
    }).join("");

    // live charts
    const charts = {}, buf = {}, gaps = {};
    for (const t of LIVE_TAGS) {
      charts[t] = new LineChart($("#ch-" + t), { color: TAG_COLORS[t], unit: reg(dev, t).unit, decimals: reg(dev, t).decimals, limits: dev.limits[t], height: 112, gapAfter: 4 });
      buf[t] = []; gaps[t] = [];
    }
    function drawLive() {
      const t1 = (store.snap ? store.snap.now : Date.now() / 1000), t0 = t1 - LIVE_SECONDS;
      for (const t of LIVE_TAGS) {
        buf[t] = buf[t].filter((p) => p[0] >= t0 - 5);
        charts[t].setData(buf[t], gaps[t], t0, t1);
      }
    }
    async function loadLive() {
      for (const t of LIVE_TAGS) {
        try {
          const h = await api(`/api/machines/${id}/history?tag=${t}&minutes=15&max_points=900`);
          const last = h.points.length ? h.points[h.points.length - 1][0] : 0;
          const extra = buf[t].filter((p) => p[0] > last);
          buf[t] = h.points.map((p) => [p[0], p[1]]).concat(extra);
          gaps[t] = h.gaps;
        } catch (e) { /* page closed */ }
      }
      drawLive();
    }
    let lastTs = 0;
    function render(s) {
      const d = s.devices.find((x) => x.id === id); if (!d) return;
      $("#md-chip").innerHTML = chip(d.status); $("#md-upd").textContent = hms(d.ts);
      for (const n of tileNames) {
        const x = d.values[n] || {}; const el = $("#tv-" + n); if (!el) continue;
        el.textContent = n === "state" ? (d.machine_state || "-") : fmt(dev, n, x.value);
        $("#tile-" + n).className = "panel tile " + (x.flag || "");
        if (LIVE_TAGS.includes(n)) { const cv = $("#cv-" + n); cv.textContent = d.status === "comm_lost" ? "no data" : ""; }
      }
      if (d.ts && d.ts !== lastTs) {
        lastTs = d.ts;
        for (const t of LIVE_TAGS) if (d.values[t]) buf[t].push([d.ts, d.values[t].value]);
      }
      // open gap while link is down
      for (const t of LIVE_TAGS) {
        gaps[t] = gaps[t].filter((g) => g[1] != null && !g.open && g[1] < s.now - 3);
        if (d.status === "comm_lost" && d.ts) { const g = [d.ts, s.now]; g.open = true; gaps[t].push(g); }
      }
      drawLive();
    }
    loadLive().then(() => { if (store.snap) render(store.snap); });
    const resync = setInterval(loadLive, 30000);

    // history
    const hist = new LineChart($("#ch-hist"), { color: "#1f5fd6", height: 200, gapAfter: 4 });
    const rangeSel = $("#h-range");
    $("#h-from").value = toLocalInput(Date.now() / 1000 - 3600); $("#h-to").value = toLocalInput(Date.now() / 1000);
    function histRange() {
      if (rangeSel.value === "custom") {
        return [new Date($("#h-from").value).getTime() / 1000, new Date($("#h-to").value).getTime() / 1000];
      }
      const now = Date.now() / 1000; return [now - Number(rangeSel.value), now];
    }
    function updateCsvLink() {
      const [a, b] = histRange();
      $("#h-csv").href = `/api/machines/${id}/export.csv?start=${a.toFixed(0)}&end=${b.toFixed(0)}`;
    }
    rangeSel.onchange = () => { $("#h-custom").classList.toggle("hidden", rangeSel.value !== "custom"); updateCsvLink(); };
    ["h-from", "h-to"].forEach((i) => $("#" + i).onchange = updateCsvLink);
    $("#h-csv").onmousedown = updateCsvLink;
    async function runHistory() {
      const [a, b] = histRange(), tag = $("#h-tag").value, r = reg(dev, tag);
      if (!(a < b)) { toast("Start must be before end", "info"); return; }
      try {
        const h = await api(`/api/machines/${id}/history?tag=${tag}&start=${a.toFixed(0)}&end=${b.toFixed(0)}&max_points=700`);
        hist.o.color = TAG_COLORS[tag] || "#1f5fd6"; hist.o.unit = r.unit; hist.o.decimals = r.decimals; hist.o.limits = dev.limits[tag] || null;
        hist.o.gapAfter = h.bucket_s ? 3 : 4;
        hist.setData(h.points.map((p) => [p[0], p[1], p[2], p[3]]), h.gaps, h.start, h.end);
        const vals = h.points, mn = Math.min(...vals.map((p) => p[2])), mx = Math.max(...vals.map((p) => p[3]));
        const avg = vals.reduce((s, p) => s + p[1], 0) / (vals.length || 1);
        $("#h-stats").innerHTML = vals.length
          ? `<span>Min <b class="num">${mn.toFixed(r.decimals)} ${esc(r.unit)}</b></span><span>Avg <b class="num">${avg.toFixed(r.decimals)} ${esc(r.unit)}</b></span><span>Max <b class="num">${mx.toFixed(r.decimals)} ${esc(r.unit)}</b></span>
             <span>Points <b class="num">${vals.length}</b>${h.bucket_s ? " (averaged per " + dur(h.bucket_s) + ")" : " (raw, 1 per poll)"}</span>
             <span>Comm gaps <b class="num">${h.gaps.length}</b>${h.gaps.length ? " (" + dur(h.gaps.reduce((s, g) => s + (g[1] - g[0]), 0)) + " total)" : ""}</span>`
          : '<span class="muted">No data in this range.</span>';
        updateCsvLink();
      } catch (e) { toast(e.message, "info"); }
    }
    $("#h-run").onclick = runHistory;
    updateCsvLink(); runHistory();

    current = { onSnapshot: render, destroy: () => { clearInterval(resync); Object.values(charts).forEach((c) => c.destroy()); hist.destroy(); } };
  }

  // ---------- Settings ----------
  function pageSettings() {
    const admin = isAdmin();
    const rows = [];
    for (const d of store.cfg.devices) for (const [tag, lim] of Object.entries(d.limits)) rows.push({ d, tag, lim, r: reg(d, tag) });
    view.innerHTML = `
      <div class="page-head"><div><h1>Settings</h1><p>Alarm limits are stored in the database and take effect immediately.</p></div></div>
      ${admin ? "" : '<div class="note">Read-only. Sign in as <b>admin</b> to change limits or use the demo controls.</div>'}
      <div class="panel"><div class="panel-head"><h2>Alarm limits</h2></div>
        <table><thead><tr><th>Machine</th><th>Value</th><th>Unit</th><th>Low limit</th><th>High limit</th><th></th></tr></thead><tbody>
        ${rows.map((x, i) => `<tr><td>${esc(x.d.name)}</td><td>${esc(x.r.label)}</td><td class="muted">${esc(x.r.unit)}</td>
          <td><input class="limit-input num" type="number" step="any" id="lo-${i}" value="${x.lim.low == null ? "" : x.lim.low}" ${admin ? "" : "disabled"}></td>
          <td><input class="limit-input num" type="number" step="any" id="hi-${i}" value="${x.lim.high == null ? "" : x.lim.high}" ${admin ? "" : "disabled"}></td>
          <td style="text-align:right"><button class="btn small primary" data-save="${i}" ${admin ? "" : "disabled"}>Save</button></td></tr>`).join("")}
        </tbody></table></div>
      <div class="panel" style="margin-top:16px"><div class="panel-head"><h2>Simulator controls</h2><span class="muted">demo only - makes the built-in fake machines misbehave</span></div>
        <div class="panel-body">${store.cfg.simulator ? `
          <div class="toolbar" style="padding:0 0 12px;border:0"><label>Machine <select id="sim-dev">${store.cfg.devices.map((d) => `<option value="${d.id}">${esc(d.name)}</option>`).join("")}</select></label></div>
          <div class="demo-grid">${[
            ["overtemp", "Cooling failure", "temperature climbs past the high limit"],
            ["overcurrent", "Mechanical jam", "motor current spikes"],
            ["pressure_loss", "Leak", "pressure collapses below the low limit"],
            ["estop", "Emergency stop", "device reports FAULT, machine halts"],
            ["comm_drop", "Pull network cable", "device stops answering - watch auto-reconnect"],
            ["stop", "Planned stop", "machine stops, no alarm (low limits inhibited)"],
          ].map(([k, t, s]) => `<button class="btn fault-btn" data-fault="${k}" ${admin ? "" : "disabled"}>${t}<small>${s}</small></button>`).join("")}</div>`
          : '<span class="muted">Simulator is disabled in config - connected to real devices.</span>'}</div></div>`;
    document.querySelectorAll("[data-save]").forEach((b) => b.onclick = async () => {
      const i = Number(b.dataset.save), x = rows[i];
      const num = (id) => { const v = $(id).value; return v === "" ? null : Number(v); };
      try {
        await api(`/api/limits/${x.d.id}/${x.tag}`, { method: "PUT", body: JSON.stringify({ low: num("#lo-" + i), high: num("#hi-" + i) }) });
        x.lim.low = num("#lo-" + i); x.lim.high = num("#hi-" + i);
        toast(`Saved limits for ${x.d.name} / ${x.r.label}`, "ok");
      } catch (e) { toast(e.message, "info"); }
    });
    document.querySelectorAll("[data-fault]").forEach((b) => b.onclick = async () => {
      try {
        const r = await api("/api/sim/inject", { method: "POST", body: JSON.stringify({ device: $("#sim-dev").value, fault: b.dataset.fault }) });
        toast(`Injected: ${r.text} (${r.duration_s} s)`, "info");
      } catch (e) { toast(e.message, "info"); }
    });
  }

  // ---------- boot ----------
  async function boot() {
    [store.cfg, store.me, store.snap] = await Promise.all([api("/api/config"), api("/api/me"), api("/api/state")]);
    renderUserbox(); updateBadge(); connectWs(); route();
  }
  boot().catch((e) => { view.innerHTML = `<div class="note">Cannot reach the server: ${esc(e.message)}</div>`; });
})();
