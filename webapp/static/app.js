const state = {
  connected: false,
  overview: null,
  catalogue: null,
};

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

function toast(msg, isError = false) {
  const el = $("#toast");
  $("#toast-msg").textContent = msg;
  el.classList.toggle("error", isError);
  el.classList.remove("hidden");
  clearTimeout(toast._t);
  if (!isError) {
    toast._t = setTimeout(() => el.classList.add("hidden"), 4500);
  }
}

$("#toast-close").addEventListener("click", () => {
  clearTimeout(toast._t);
  $("#toast").classList.add("hidden");
});

async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...opts,
  });
  const text = await res.text();
  let data = null;
  try { data = JSON.parse(text); } catch { data = text; }
  if (!res.ok) {
    const msg = (data && data.detail) ? data.detail : (typeof data === "string" ? data : res.statusText);
    throw new Error(msg);
  }
  return data;
}

function fmtBytes(n) {
  if (n == null || isNaN(n)) return "—";
  const units = ["B", "KB", "MB", "GB"];
  let i = 0, v = Number(n);
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
  return `${v.toFixed(i === 0 ? 0 : 1)} ${units[i]}`;
}

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function openModal(title, html) {
  $("#modal-title").textContent = title;
  $("#modal-body").innerHTML = html;
  $("#modal-backdrop").classList.remove("hidden");
}

function closeModal() {
  $("#modal-backdrop").classList.add("hidden");
}

$("#modal-close").addEventListener("click", closeModal);
$("#modal-backdrop").addEventListener("click", (e) => {
  if (e.target === $("#modal-backdrop")) closeModal();
});

function switchTab(tabName) {
  $$(".nav-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === tabName));
  $$(".tab").forEach((t) => t.classList.toggle("active", t.id === `tab-${tabName}`));
}

// Tabs
$$(".nav-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    switchTab(btn.dataset.tab);
    if (btn.dataset.tab === "catalogue" && !state.catalogue) loadCatalogue();
    if (btn.dataset.tab === "installed") loadOverview();
    if (btn.dataset.tab === "checks" && state.connected) loadChecks();
  });
});

// Connection & Overview
let _livenessTimer = null;

function handleDisconnect(reason) {
  const wasConnected = state.connected;
  setConnUI(false, "");
  $("#overview-grid").classList.add("hidden");
  $("#setup-banner").classList.add("hidden");
  $("#restart-banner").classList.add("hidden");
  renderInstalled([]);
  if (state.catalogue) renderCatalogue();
  if (wasConnected) {
    closeModal();
    switchTab("overview");
    toast(reason || "SSH connection lost — please reconnect", true);
  }
}

function startLivenessPolling() {
  if (_livenessTimer) return;
  _livenessTimer = setInterval(async () => {
    if (!state.connected) return;
    try {
      const info = await api("/api/connection");
      if (!info.connected) {
        handleDisconnect(info.disconnect_reason);
      }
    } catch {
      handleDisconnect("Lost connection to local NBTApps Web server");
    }
  }, 4000);
}

function setConnUI(connected, host) {
  state.connected = connected;
  const pill = $("#conn-pill");
  pill.classList.toggle("connected", connected);
  pill.classList.toggle("disconnected", !connected);
  $("#conn-pill-text").textContent = connected ? `Connected (${host})` : "Disconnected";
  $("#btn-disconnect").disabled = !connected;
  $("#btn-restart-hmi").disabled = !connected;
  if (connected) startLivenessPolling();
}

async function loadOverview() {
  try {
    const ov = await api("/api/headunit/overview");
    state.overview = ov;
    setConnUI(Boolean(ov.connection?.connected), ov.connection?.host || "");

    const grid = $("#overview-grid");
    const setupBanner = $("#setup-banner");
    const restartBanner = $("#restart-banner");

    if (!ov.connection?.connected) {
      grid.classList.add("hidden");
      setupBanner.classList.add("hidden");
      restartBanner.classList.add("hidden");
      renderInstalled([]);
      return;
    }

    grid.classList.remove("hidden");
    const info = ov.info || {};
    const pkgs = ov.packages?.packages || [];
    const hasPlugin = pkgs.some((p) => p.id === "org.nbtapp.plugin");

    setupBanner.classList.toggle("hidden", !ov.agent_running || hasPlugin);
    restartBanner.classList.toggle("hidden", !info.restartNeeded || info.restartNeeded === "none");

    $("#profile-dl").innerHTML = ov.agent_running ? `
      <dt>Agent Version</dt><dd>${esc(info.agentVersion)}</dd>
      <dt>Head Unit ID</dt><dd>${esc(info.headUnitId)}</dd>
      <dt>Manifest Ver</dt><dd>${esc(info.manifestVersion)}</dd>
      <dt>Restart Needed</dt><dd>${esc(info.restartNeeded || "none")}</dd>
      <dt>Installed Apps</dt><dd>${pkgs.length}</dd>
    ` : `<dt>Agent</dt><dd style="color:#fca5a5">${esc(ov.agent_error || "Not running")}</dd>`;

    const free = info.free || {};
    $("#storage-dl").innerHTML = `
      <dt>/var/opt (app)</dt><dd>${fmtBytes(free.app ?? info["free.app"])}</dd>
      <dt>/var/opt (staging)</dt><dd>${fmtBytes(free.staging ?? info["free.staging"])}</dd>
      <dt>/fs/sda0 (plugins)</dt><dd>${fmtBytes(free.plugins ?? info["free.plugins"])}</dd>
    `;

    const auto = ov.autostart || {};
    const chk = $("#chk-autostart");
    chk.checked = Boolean(auto.on);
    chk.disabled = !ov.agent_running || auto.available === false;
    $("#autostart-sub").textContent = auto.available === false
      ? `Unavailable (${auto.reason || "install iDrive plugin first"})`
      : (auto.on ? "Enabled — agent starts with iDrive" : "Disabled — start manually");

    const ser = ov.serial || {};
    $("#serial-dl").innerHTML = ov.serial ? `
      <dt>Registered</dt><dd>${esc(ser.registered)}</dd>
      <dt>Link Open</dt><dd>${esc(ser.linkOpen ?? ser.connected ?? "—")}</dd>
      <dt>Dial</dt><dd>${esc(ser.dial ?? "—")}</dd>
    ` : `<dt>Status</dt><dd class="muted">${esc(ov.serial_error || "—")}</dd>`;

    const phones = ov.phones?.phones || [];
    $("#phones-list").innerHTML = phones.length
      ? phones.map((ph) => `
          <div class="toggle-row" style="padding:6px 0;border-bottom:1px solid var(--border)">
            <div>
              <div class="strong">${esc(ph.name || ph.id)}</div>
              <div class="muted small">${esc(ph.id)}</div>
            </div>
            <button class="btn btn-danger btn-forget-one" data-id="${esc(ph.id)}">Forget</button>
          </div>
        `).join("")
      : `<div class="muted small">No phones paired</div>`;

    $$(".btn-forget-one").forEach((b) => {
      b.addEventListener("click", async () => {
        try {
          await api("/api/headunit/phones/forget", { method: "POST", body: JSON.stringify({ id: b.dataset.id }) });
          toast("Phone forgotten");
          loadOverview();
        } catch (e) { toast(e.message, true); }
      });
    });

    renderInstalled(pkgs);
    loadCarConfig();
  } catch (e) {
    toast(e.message, true);
  }
}

async function loadCarConfig() {
  try {
    const cfg = await api("/api/headunit/config");
    const disc = cfg.discovery || {};
    const gw = disc.primary_gateway;
    const fwBadge = cfg.firmware_supported === true
      ? `<span class="badge ok">Supported</span>`
      : (cfg.firmware_supported === false ? `<span class="badge warn">Untested</span>` : "");

    $("#car-config-dl").innerHTML = `
      <dt>NBTevo Firmware</dt><dd>${esc(cfg.firmware || "—")} ${fwBadge}</dd>
      <dt>ZGW Detected</dt><dd>${gw ? `${esc(gw.ip)} (${esc(gw.diag_addr || "ZGW")} • MAC ${esc(gw.mac || "—")}${gw.vin ? ` • VIN ${esc(gw.vin)}` : ""})` : "Not detected (ensure ignition is on)"}</dd>
      <dt>Saved Gateway IP</dt><dd>${esc(cfg.gateway_ip || "Not set (apps will try 169.254.21.3)")}</dd>
      <dt>ID5 Config Files</dt><dd>${esc((cfg.id5_files || []).filter((f) => f !== "Plugins").join(", ") || "None")}</dd>
    `;
    if (cfg.gateway_ip) $("#inp-gw-ip").value = cfg.gateway_ip;
    else if (gw && gw.ip) $("#inp-gw-ip").value = gw.ip;
  } catch {}
}

$("#btn-detect-car").addEventListener("click", async () => {
  const btn = $("#btn-detect-car");
  const out = $("#detect-summary");
  btn.disabled = true;
  btn.textContent = "Scanning ENET...";
  try {
    const d = await api("/api/discover");
    const gw = d.primary_gateway;
    const parts = [
      `ENET: ${d.enet_connected ? d.enet_ips.join(", ") : "No 169.254.x.x link"}`,
      `Head Unit (${d.headunit_ip}): SSH ${d.headunit_ssh_open ? "open" : "closed/unreachable"}`,
      gw ? `Gateway: ${gw.ip} (${gw.diag_addr || "ZGW"}${gw.vin ? `, VIN ${gw.vin}` : ""})` : "Gateway: no ZGW reply on UDP 6811",
    ];
    out.textContent = parts.join(" • ");
    out.classList.remove("hidden");
    if (d.headunit_ip) $("#inp-host").value = d.headunit_ip;
    if (gw && gw.ip) $("#inp-gw-ip").value = gw.ip;
  } catch (err) {
    toast(err.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = "Detect Car & Gateway";
  }
});

$("#btn-auto-gw").addEventListener("click", async () => {
  const btn = $("#btn-auto-gw");
  btn.disabled = true;
  btn.textContent = "Detecting...";
  try {
    const r = await api("/api/headunit/config/auto-configure", { method: "POST" });
    toast(`Saved diagnostic gateway ${r.saved.gateway_ip} to /var/opt/hmi/data/ID5/gateway-ip.txt`);
    loadCarConfig();
  } catch (err) {
    toast(err.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = "Auto-Detect & Save Gateway";
  }
});

$("#gateway-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    const r = await api("/api/headunit/config/gateway", {
      method: "POST",
      body: JSON.stringify({ gateway_ip: $("#inp-gw-ip").value.trim() }),
    });
    toast(`Saved gateway IP: ${r.gateway_ip}`);
    loadCarConfig();
  } catch (err) {
    toast(err.message, true);
  }
});

$("#btn-clear-gw").addEventListener("click", async () => {
  try {
    await api("/api/headunit/config/gateway", { method: "POST", body: JSON.stringify({ gateway_ip: null }) });
    $("#inp-gw-ip").value = "";
    toast("Cleared gateway-ip.txt");
    loadCarConfig();
  } catch (err) {
    toast(err.message, true);
  }
});

$("#connect-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const btn = $("#btn-connect");
  btn.disabled = true;
  btn.textContent = "Connecting...";
  try {
    await api("/api/connection/connect", {
      method: "POST",
      body: JSON.stringify({
        host: $("#inp-host").value,
        user: $("#inp-user").value,
        password: $("#inp-pass").value || null,
        key_path: $("#inp-key").value || null,
      }),
    });
    toast("Connected to head unit");
    await loadOverview();
    if (state.catalogue) loadCatalogue();
  } catch (err) {
    toast(err.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = "Connect";
  }
});

$("#btn-disconnect").addEventListener("click", async () => {
  await api("/api/connection/disconnect", { method: "POST" });
  toast("Disconnected");
  loadOverview();
});

$("#btn-refresh-overview").addEventListener("click", loadOverview);
$("#btn-refresh-installed").addEventListener("click", loadOverview);

$("#chk-autostart").addEventListener("change", async (e) => {
  try {
    await api("/api/headunit/autostart", { method: "POST", body: JSON.stringify({ on: e.target.checked }) });
    toast(`Autostart ${e.target.checked ? "enabled" : "disabled"}`);
    loadOverview();
  } catch (err) {
    e.target.checked = !e.target.checked;
    toast(err.message, true);
  }
});

$("#btn-setup-plugin").addEventListener("click", async () => {
  const btn = $("#btn-setup-plugin");
  btn.disabled = true;
  btn.textContent = "Installing plugin...";
  try {
    const res = await api("/api/headunit/setup-plugin", { method: "POST" });
    toast(`Installed org.nbtapp.plugin ${res.version} and enabled autostart. Restart iDrive to load it.`);
    await loadOverview();
    if (state.catalogue) loadCatalogue();
  } catch (err) {
    toast(err.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = "Install Plugin & Enable Autostart";
  }
});

async function doRestartHmi() {
  if (!confirm("Restart iDrive now? On NBT Evo this reboots the head unit and drops the SSH connection for ~30 seconds.")) return;
  try {
    await api("/api/headunit/restart-hmi", { method: "POST" });
    toast("iDrive restart requested. Reconnect after the head unit comes back up.");
  } catch (err) {
    toast(err.message, true);
  }
}

$("#btn-restart-hmi").addEventListener("click", doRestartHmi);
$("#btn-banner-restart").addEventListener("click", doRestartHmi);

$("#btn-start-agent").addEventListener("click", async () => {
  try {
    await api("/api/headunit/agent/start", { method: "POST" });
    toast("Agent started");
    loadOverview();
  } catch (err) { toast(err.message, true); }
});

$("#btn-stop-agent").addEventListener("click", async () => {
  if (!confirm("Stop nbtagent on the head unit?")) return;
  try {
    await api("/api/headunit/agent/stop", { method: "POST" });
    toast("Agent stopped");
    loadOverview();
  } catch (err) { toast(err.message, true); }
});

$("#btn-agent-logs").addEventListener("click", () => openLogsModal("org.nbtapp.agent"));

$("#btn-serial-reset").addEventListener("click", async () => {
  try {
    const r = await api("/api/headunit/serial/reset", { method: "POST" });
    toast(`Bluetooth link reset: ${JSON.stringify(r)}`);
  } catch (err) { toast(err.message, true); }
});

$("#btn-serial-dial").addEventListener("click", async () => {
  try {
    const r = await api("/api/headunit/serial/dial", { method: "POST" });
    toast(`Serial dial: ${JSON.stringify(r)}`);
  } catch (err) { toast(err.message, true); }
});

$("#btn-forget-all").addEventListener("click", async () => {
  if (!confirm("Forget all paired phones?")) return;
  try {
    await api("/api/headunit/phones/forget", { method: "POST", body: JSON.stringify({ all: true }) });
    toast("All paired phones forgotten");
    loadOverview();
  } catch (err) { toast(err.message, true); }
});

// Catalogue
async function loadCatalogue(refresh = false) {
  try {
    $("#cat-meta").textContent = "Loading signed catalogue...";
    const data = await api(`/api/catalogue?refresh=${refresh ? "true" : "false"}`);
    state.catalogue = data;
    $("#cat-meta").textContent = `Official catalogue (Ed25519 verified) • Serial ${data.serial} • ${data.packages.length} packages`;
    renderCatalogue();
  } catch (err) {
    $("#cat-meta").textContent = `Error: ${err.message}`;
    toast(err.message, true);
  }
}

function renderCatalogue() {
  if (!state.catalogue) return;
  const q = $("#cat-search").value.trim().toLowerCase();
  const showPre = $("#cat-prerelease").checked;
  const grid = $("#cat-grid");

  const list = state.catalogue.packages.filter((p) => {
    if (!showPre && p.versions.length === 0) return false;
    if (!q) return true;
    return (p.name + " " + p.id + " " + p.summary + " " + p.author).toLowerCase().includes(q);
  });

  grid.innerHTML = list.map((p) => {
    const badges = [];
    if (p.community) badges.push(`<span class="badge community">Community</span>`);
    else badges.push(`<span class="badge">Official</span>`);
    if (p.versions.length === 0 && p.prereleases.length > 0) {
      badges.push(`<span class="badge warn">Pre-release</span>`);
    }
    if (p.installed) {
      if (p.updateAvailable) badges.push(`<span class="badge update">Update ${esc(p.installedVersion)} → ${esc(p.latest)}</span>`);
      else badges.push(`<span class="badge ok">Installed ${esc(p.installedVersion)}</span>`);
    }
    return `
      <div class="pkg-card">
        <div class="pkg-head">
          <div>
            <div class="pkg-name">${esc(p.name)}</div>
            <div class="pkg-id">${esc(p.id)}</div>
          </div>
          <span class="badge">${esc(p.latest)}</span>
        </div>
        <div class="muted small">${esc(p.summary)}</div>
        <div class="badges">${badges.join("")}</div>
        <div class="row-actions" style="margin-top:auto">
          <button class="btn btn-primary btn-pkg-install" data-id="${esc(p.id)}" ${(!state.connected || (p.installed && !p.updateAvailable)) ? "disabled" : ""}>
            ${p.updateAvailable ? "Update" : (p.installed ? "Installed" : "Install")}
          </button>
          <button class="btn btn-ghost btn-pkg-details" data-id="${esc(p.id)}">Details</button>
        </div>
      </div>
    `;
  }).join("") || `<div class="muted">No packages match your filter.</div>`;

  $$(".btn-pkg-install").forEach((b) => {
    b.addEventListener("click", () => installPackage(b.dataset.id, null, b));
  });
  $$(".btn-pkg-details").forEach((b) => {
    b.addEventListener("click", () => openPackageModal(b.dataset.id));
  });
}

async function installPackage(packageId, version = null, btn = null) {
  const prev = btn ? btn.textContent : "";
  if (btn) { btn.disabled = true; btn.textContent = "Installing..."; }
  try {
    const res = await api("/api/packages/install", {
      method: "POST",
      body: JSON.stringify({ package_id: packageId, version }),
    });
    toast(`Installed ${res.package} ${res.version}`);
    await loadOverview();
    await loadCatalogue();
  } catch (err) {
    toast(err.message, true);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = prev; }
  }
}

async function removePackage(packageId, deleteData = false) {
  if (!confirm(`Remove ${packageId}${deleteData ? " and delete its saved data" : ""}?`)) return;
  try {
    await api("/api/packages/remove", {
      method: "POST",
      body: JSON.stringify({ package_id: packageId, delete_data: deleteData }),
    });
    toast(`Removed ${packageId}`);
    closeModal();
    await loadOverview();
    if (state.catalogue) loadCatalogue();
  } catch (err) {
    toast(err.message, true);
  }
}

async function openPackageModal(packageId) {
  const pkg = state.catalogue?.packages.find((p) => p.id === packageId);
  if (!pkg) return;
  openModal(pkg.name, `<div class="muted">Loading details...</div>`);
  let details = {};
  try { details = await api(`/api/catalogue/${encodeURIComponent(packageId)}`); } catch {}

  const versions = [...pkg.versions, ...pkg.prereleases];
  const opts = versions.map((v) => `<option value="${esc(v.version)}">${esc(v.version)} (${fmtBytes(v.size)})</option>`).join("");
  const changelog = (details.changelog || []).map((c) => `
    <div style="margin-bottom:10px">
      <div class="strong">${esc(c.version)} <span class="muted small">${esc(c.date || "")}</span></div>
      <div class="muted small" style="white-space:pre-wrap">${esc(c.notes || "")}</div>
    </div>
  `).join("") || `<div class="muted small">No changelog entries.</div>`;

  openModal(`${pkg.name} (${pkg.id})`, `
    <p>${esc(details.description || pkg.summary)}</p>
    <dl class="kv" style="margin-bottom:14px">
      <dt>Author</dt><dd>${esc(pkg.author)}</dd>
      <dt>Installed</dt><dd>${esc(pkg.installedVersion || "Not installed")}</dd>
      <dt>Source</dt><dd>${pkg.community ? "Community (signed)" : "Official"}</dd>
    </dl>
    <div class="form-grid" style="margin-bottom:14px">
      <label>
        <span>Version</span>
        <select id="modal-ver-select">${opts}</select>
      </label>
      <div class="form-actions">
        <button id="modal-install-btn" class="btn btn-primary" ${!state.connected ? "disabled" : ""}>Install Selected</button>
        ${pkg.installed ? `<button id="modal-remove-btn" class="btn btn-danger">Remove</button>` : ""}
      </div>
    </div>
    <div class="card-title">Changelog</div>
    ${changelog}
  `);

  $("#modal-install-btn").addEventListener("click", (e) => {
    installPackage(pkg.id, $("#modal-ver-select").value, e.target);
  });
  const remBtn = $("#modal-remove-btn");
  if (remBtn) remBtn.addEventListener("click", () => removePackage(pkg.id, false));
}

$("#cat-search").addEventListener("input", renderCatalogue);
$("#cat-prerelease").addEventListener("change", renderCatalogue);
$("#btn-refresh-cat").addEventListener("click", () => loadCatalogue(true));

// Installed tab
function renderInstalled(pkgs) {
  const el = $("#installed-list");
  if (!state.connected) {
    el.innerHTML = `<div class="muted">Connect to your head unit first.</div>`;
    return;
  }
  el.innerHTML = pkgs.map((p) => `
    <div class="pkg-card">
      <div class="pkg-head">
        <div>
          <div class="pkg-name">${esc(p.name || p.id)}</div>
          <div class="pkg-id">${esc(p.id)}</div>
        </div>
        <span class="badge ok">${esc(p.version)}</span>
      </div>
      <div class="row-actions" style="margin-top:auto">
        <button class="btn btn-ghost btn-inst-settings" data-id="${esc(p.id)}">Settings</button>
        <button class="btn btn-ghost btn-inst-logs" data-id="${esc(p.id)}">Logs</button>
        <button class="btn btn-danger btn-inst-remove" data-id="${esc(p.id)}">Remove</button>
      </div>
    </div>
  `).join("") || `<div class="muted">No packages installed on the head unit yet.</div>`;

  $$(".btn-inst-settings").forEach((b) => b.addEventListener("click", () => openSettingsModal(b.dataset.id)));
  $$(".btn-inst-logs").forEach((b) => b.addEventListener("click", () => openLogsModal(b.dataset.id)));
  $$(".btn-inst-remove").forEach((b) => b.addEventListener("click", () => removePackage(b.dataset.id, false)));
}

async function openSettingsModal(pkgId) {
  openModal(`Settings — ${pkgId}`, `<div class="muted">Loading settings...</div>`);
  try {
    const res = await api(`/api/packages/${encodeURIComponent(pkgId)}/settings`);
    const opts = res.options || res.settings || [];
    if (!opts.length) {
      openModal(`Settings — ${pkgId}`, `<div class="muted">This package has no configurable settings.</div>`);
      return;
    }
    const rows = opts.map((o) => {
      const val = o.value ?? o.default ?? "";
      let input = `<input type="text" data-key="${esc(o.key)}" data-type="${esc(o.type)}" value="${esc(val)}" />`;
      if (o.type === "bool") {
        input = `<input type="checkbox" data-key="${esc(o.key)}" data-type="bool" ${val ? "checked" : ""} />`;
      } else if (o.type === "int") {
        input = `<input type="number" data-key="${esc(o.key)}" data-type="int" value="${esc(val)}" />`;
      } else if (o.type === "select" && Array.isArray(o.choices)) {
        input = `<select data-key="${esc(o.key)}" data-type="select">${o.choices.map((c) => `<option value="${esc(c)}" ${c === val ? "selected" : ""}>${esc(c)}</option>`).join("")}</select>`;
      }
      return `
        <div class="card" style="padding:12px;margin-bottom:10px">
          <div class="toggle-row">
            <div>
              <div class="strong">${esc(o.label || o.key)}</div>
              <div class="muted small">${esc(o.description || o.key)} • applies: ${esc(o.applies || "now")}</div>
            </div>
            <div style="min-width:160px;text-align:right">${input}</div>
          </div>
        </div>
      `;
    }).join("");
    openModal(`Settings — ${pkgId}`, `
      <form id="settings-form">
        ${rows}
        <button type="submit" class="btn btn-primary">Save Settings</button>
      </form>
    `);
    $("#settings-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const values = {};
      $$("#settings-form [data-key]").forEach((inp) => {
        const t = inp.dataset.type;
        if (t === "bool") values[inp.dataset.key] = inp.checked;
        else if (t === "int") values[inp.dataset.key] = Number(inp.value);
        else values[inp.dataset.key] = inp.value;
      });
      try {
        await api(`/api/packages/${encodeURIComponent(pkgId)}/settings`, {
          method: "POST",
          body: JSON.stringify({ values }),
        });
        toast("Settings saved");
        closeModal();
      } catch (err) { toast(err.message, true); }
    });
  } catch (err) {
    openModal(`Settings — ${pkgId}`, `<div style="color:#fca5a5">${esc(err.message)}</div>`);
  }
}

async function openLogsModal(pkgId) {
  openModal(`Logs — ${pkgId}`, `<div class="muted">Listing log files...</div>`);
  try {
    const res = await api(`/api/packages/${encodeURIComponent(pkgId)}/logs`);
    const files = res.files || [];
    if (!files.length) {
      openModal(`Logs — ${pkgId}`, `<div class="muted">No log files available for ${esc(pkgId)}.</div>`);
      return;
    }
    const items = files.map((f) => `
      <div class="toggle-row" style="padding:8px 0;border-bottom:1px solid var(--border)">
        <div>
          <div class="strong">${esc(f.path)}</div>
          <div class="muted small">${fmtBytes(f.size)} • ${esc(f.mtime || "")}</div>
        </div>
        <button class="btn btn-ghost btn-pull-log" data-path="${esc(f.path)}">View</button>
      </div>
    `).join("");
    openModal(`Logs — ${pkgId}`, `
      <div>${items}</div>
      <pre id="log-preview" class="terminal" style="margin-top:12px">Select a log file above to pull it from the head unit.</pre>
    `);
    $$(".btn-pull-log").forEach((b) => {
      b.addEventListener("click", async () => {
        $("#log-preview").textContent = "Pulling log...";
        try {
          const text = await api(`/api/packages/${encodeURIComponent(pkgId)}/logs/pull?path=${encodeURIComponent(b.dataset.path)}`);
          $("#log-preview").textContent = text || "(empty)";
        } catch (err) {
          $("#log-preview").textContent = `Error: ${err.message}`;
        }
      });
    });
  } catch (err) {
    openModal(`Logs — ${pkgId}`, `<div style="color:#fca5a5">${esc(err.message)}</div>`);
  }
}

// Checks
async function loadChecks() {
  const el = $("#checks-list");
  el.innerHTML = `<div class="muted">Running compatibility checks...</div>`;
  try {
    const res = await api("/api/checks");
    const checks = res.checks || [];
    el.innerHTML = checks.map((c) => `
      <div class="card">
        <div class="toggle-row">
          <div>
            <div class="strong">${esc(c.id)}</div>
            <div class="muted small">State: <strong>${esc(c.state)}</strong>${c.detail ? ` — ${esc(c.detail)}` : ""}</div>
          </div>
          ${c.state === "problem" && c.token
            ? `<button class="btn btn-warn btn-fix-check" data-id="${esc(c.id)}" data-token="${esc(c.token)}">Fix</button>`
            : `<span class="badge ${c.state === "ok" ? "ok" : "warn"}">${esc(c.state)}</span>`}
        </div>
      </div>
    `).join("") || `<div class="muted">No checks returned.</div>`;

    $$(".btn-fix-check").forEach((b) => {
      b.addEventListener("click", async () => {
        if (!confirm(`Run fix for check '${b.dataset.id}'?`)) return;
        try {
          await api("/api/checks/fix", {
            method: "POST",
            body: JSON.stringify({ id: b.dataset.id, token: b.dataset.token }),
          });
          toast(`Fix applied for ${b.dataset.id}`);
          loadChecks();
          loadOverview();
        } catch (err) { toast(err.message, true); }
      });
    });
  } catch (err) {
    el.innerHTML = `<div class="card" style="color:#fca5a5">${esc(err.message)}</div>`;
  }
}
$("#btn-run-checks").addEventListener("click", loadChecks);

// Terminal
async function runTermCmd(command) {
  const out = $("#term-out");
  out.textContent = `$ ${command}\nRunning...`;
  try {
    const res = await api("/api/terminal/exec", {
      method: "POST",
      body: JSON.stringify({ command }),
    });
    out.textContent = `$ ${command}\n${res.stdout || ""}${res.stderr ? "\n[stderr]\n" + res.stderr : ""}\n[exit ${res.returncode}]`;
  } catch (err) {
    out.textContent = `$ ${command}\nError: ${err.message}`;
  }
}

$("#term-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const cmd = $("#term-cmd").value.trim();
  if (cmd) runTermCmd(cmd);
});

$$(".quick-cmd").forEach((b) => {
  b.addEventListener("click", () => {
    $("#term-cmd").value = b.dataset.cmd;
    runTermCmd(b.dataset.cmd);
  });
});

$("#btn-run-probe").addEventListener("click", async () => {
  const out = $("#term-out");
  out.textContent = "Running headunit/agent/hu_probe.sh on hu-omap...";
  try {
    const res = await api("/api/terminal/probe", { method: "POST" });
    out.textContent = res.output;
  } catch (err) {
    out.textContent = `Error: ${err.message}`;
  }
});

// Initial load
loadOverview();
loadCatalogue();
