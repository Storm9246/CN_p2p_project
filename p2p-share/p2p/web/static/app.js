// P2P Share front end: polls the local peer's JSON API and renders the panels.
const $ = (sel) => document.querySelector(sel);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

function fmtBytes(n) {
  if (!n) return "0 B";
  const u = ["B", "KB", "MB", "GB", "TB"];
  const i = Math.min(Math.floor(Math.log(n) / Math.log(1024)), u.length - 1);
  return `${(n / 1024 ** i).toFixed(i ? 1 : 0)} ${u[i]}`;
}
function fmtTime(s) {
  if (s == null || !isFinite(s)) return "–";
  s = Math.round(s);
  return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m ${s % 60}s`;
}

async function api(path, opts = {}) {
  const res = await fetch(path, opts);
  if (res.status === 401) { location.href = "/login"; throw new Error("login required"); }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || res.statusText);
  return data;
}
const post = (path, body) => api(path, {
  method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}),
});

function toast(msg, kind = "info") {
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.textContent = msg;
  $("#toasts").appendChild(el);
  setTimeout(() => el.remove(), 4000);
}

// Only touch the DOM when the HTML actually changed, so buttons don't flicker.
function render(el, html) {
  if (el._last !== html) { el.innerHTML = html; el._last = html; }
}

const STATE_KIND = {
  ready: "good", done: "good", downloading: "accent", verifying: "accent",
  hashing: "warn", paused: "warn", queued: "warn", failed: "bad", cancelled: "muted", error: "bad",
};
const badge = (state) => `<span class="badge ${STATE_KIND[state] || ""}">${esc(state)}</span>`;

// ---------------------------------------------------------------- status + peers
const pct = (raw, wire) => (raw ? Math.round(100 * (1 - wire / raw)) : 0);

function statsGrid(items) {
  return `<div class="stats">${items.map(([v, label, cls]) =>
    `<div><b class="${cls || ""}">${v}</b><span>${label}</span></div>`).join("")}</div>`;
}

async function refreshStatus() {
  const s = await api("/api/status");
  $("#online-badge").textContent = `${s.peers_online} peer${s.peers_online === 1 ? "" : "s"} online`;
  $("#online-badge").className = `badge ${s.peers_online ? "good" : ""}`;
  $("#downloads-dir").textContent = `Downloads are saved to ${s.downloads_dir}`;
  const v = s.served;
  render($("#served"), v.chunks ? statsGrid([
    [v.chunks, "chunks sent"],
    [`${v.compressed} / ${v.chunks}`, "of them compressed"],
    [fmtBytes(v.raw), "file data sent"],
    [fmtBytes(v.wire), "actually on the network"],
    [`${fmtBytes(v.raw - v.wire)} (${pct(v.raw, v.wire)}%)`, "saved by compression", v.raw > v.wire ? "good-text" : ""],
  ]) : `<p class="empty">Nothing sent yet. When another peer downloads from you, the chunks you send show up here.</p>`);
}

async function refreshPeers() {
  const peers = await api("/api/peers");
  render($("#peers"), peers.length ? peers.map((p) => `
    <div class="row">
      <span class="dot ${p.last_seen_ago < 8 ? "on" : "stale"}"></span>
      <div class="grow">
        <div class="title">${esc(p.name)}</div>
        <div class="sub mono">${esc(p.ip)}:${p.tcp_port} · found via ${esc(p.via)}</div>
      </div>
      <span class="muted small">${p.file_count} file${p.file_count === 1 ? "" : "s"}</span>
    </div>`).join("") : `<p class="empty">Looking for peers on the network…</p>`);
}

// ---------------------------------------------------------------- my files
async function refreshShared() {
  const files = await api("/api/shared");
  render($("#shared"), files.length ? files.map((f) => `
    <div class="row">
      <div class="grow">
        <div class="title">${esc(f.name)}</div>
        <div class="sub">${fmtBytes(f.size)} · ${f.n_chunks} chunk${f.n_chunks === 1 ? "" : "s"}
          ${f.origin === "downloaded" ? " · downloaded" : ""}
          ${f.file_id ? ` · <span class="mono" title="SHA-256 ${esc(f.file_id)}">${esc(f.file_id.slice(0, 10))}…</span>` : ""}</div>
      </div>
      ${badge(f.state)}
      ${f.file_id ? `<button class="btn ghost small" data-act="unshare" data-id="${esc(f.file_id)}" title="Stop sharing and delete this copy">Remove</button>` : ""}
    </div>`).join("") : `<p class="empty">You are not sharing anything yet.</p>`);
}

// ---------------------------------------------------------------- search
let lastQuery = null;
async function runSearch(q) {
  lastQuery = q;
  const results = await api(`/api/search?q=${encodeURIComponent(q)}`);
  render($("#results"), results.length ? results.map((f) => `
    <div class="row">
      <div class="grow">
        <div class="title">${esc(f.name)}</div>
        <div class="sub">${fmtBytes(f.size)} · on ${f.sources.map((s) => esc(s.name)).join(", ")}</div>
      </div>
      <span class="badge ${f.sources.length > 1 ? "accent" : ""}">${f.sources.length} peer${f.sources.length === 1 ? "" : "s"}</span>
      ${f.have ? `<span class="badge good">you have it</span>` :
        `<button class="btn primary small" data-act="download" data-id="${esc(f.file_id)}">Download</button>`}
    </div>`).join("") : `<p class="empty">No files found${q ? ` for “${esc(q)}”` : ""}.</p>`);
}

// ---------------------------------------------------------------- transfers
const PALETTE = ["#2f6bff", "#e8590c", "#2b8a3e", "#9c36b5", "#d6336c", "#0b7285", "#f2b705", "#495057"];
// Each peer gets its own colour the first time it appears, and keeps it everywhere on the page.
const colorByPeer = new Map();
function peerColor(name) {
  if (!colorByPeer.has(name)) colorByPeer.set(name, PALETTE[colorByPeer.size % PALETTE.length]);
  return colorByPeer.get(name);
}
const EARLIER_COLOR = "#adb5bd";
const detailsOpen = new Map();  // job_id -> open/closed, once the user has toggled it

function chunkMap(j) {
  const colorOf = (k) => (k === 255 ? EARLIER_COLOR : peerColor(j.legend[k - 1] || ""));
  const cells = j.chunk_map.map((v) => {
    if (!v) return "<i></i>";
    return `<i style="background:${colorOf(Math.abs(v))}${v < 0 ? ";opacity:.45" : ""}"></i>`;
  }).join("");
  const legend = j.legend.map((n) => `<span><i style="background:${peerColor(n)}"></i>${esc(n)}</span>`);
  if (j.has_earlier) legend.push(`<span><i style="background:${EARLIER_COLOR}"></i>before restart</span>`);
  legend.push(`<span><i></i>not yet</span>`);
  const scale = j.chunks_per_cell > 1
    ? `each square = ${j.chunks_per_cell} chunks of ${fmtBytes(j.chunk_size)}`
    : `each square = 1 chunk of ${fmtBytes(j.chunk_size)}`;
  return `<div class="chunkmap">${cells}</div>
    <div class="legend">${legend.join("")}<span class="muted">${scale}</span></div>`;
}

function compressionStats(j) {
  const total = j.compressed_chunks + j.raw_chunks;
  if (!total) return "";
  const saved = j.raw_bytes - j.wire_bytes;
  return statsGrid([
    [fmtBytes(j.raw_bytes), "file data received"],
    [fmtBytes(j.wire_bytes), "actually on the network"],
    [saved > 0 ? `${fmtBytes(saved)} (${j.compression_saved}%)` : "0 B", "saved by compression", saved > 0 ? "good-text" : ""],
    [`${j.compressed_chunks} / ${total}`, "chunks compressed (rest sent raw)"],
  ]);
}

function jobDetails(j) {
  if (!j.per_source.length && !j.recent.length) return "";
  const open = detailsOpen.has(j.job_id) ? detailsOpen.get(j.job_id) : ["downloading", "paused"].includes(j.state);
  const rows = j.per_source.map((s) => `
    <tr><td><i class="sw" style="background:${peerColor(s.name)}"></i>${esc(s.name)}</td>
      <td>${s.chunks}</td><td>${fmtBytes(s.raw)}</td><td>${fmtBytes(s.wire)}</td><td>${pct(s.raw, s.wire)}%</td></tr>`).join("");
  const log = j.recent.map((c) => `
    <li><span class="mono">chunk #${c.index}</span> from ${esc(c.peer)}:
      ${c.compressed
        ? `${fmtBytes(c.raw)} → <b>${fmtBytes(c.wire)}</b> with zlib (−${pct(c.raw, c.wire)}%)`
        : `${fmtBytes(c.raw)} sent raw (zlib would not make it smaller)`}
      · CRC32 ok</li>`).join("");
  return `
    <details data-job="${j.job_id}" ${open ? "open" : ""}>
      <summary>Per-peer split and latest chunks</summary>
      <table class="mini">
        <tr><th>Peer</th><th>Chunks</th><th>Data</th><th>On network</th><th>Saved</th></tr>${rows}
      </table>
      ${log ? `<div class="sub" style="margin-top:8px">Latest chunks received:</div><ul class="chunklog">${log}</ul>` : ""}
    </details>`;
}

async function refreshDownloads() {
  const jobs = await api("/api/downloads");
  render($("#downloads"), jobs.length ? jobs.map((j) => {
    const active = j.state === "downloading";
    const btns = [];
    if (j.state === "done") btns.push(["openfile", "Open file"], ["openfolder", "Show in folder"]);
    if (active) btns.push(["pause", "Pause"], ["cancel", "Cancel"]);
    if (j.state === "paused") btns.push(["resume", "Resume"], ["cancel", "Cancel"]);
    if (["done", "failed", "cancelled"].includes(j.state)) btns.push(["remove", "Clear from list"]);
    const bits = [`${fmtBytes(j.bytes_done)} of ${fmtBytes(j.size)}`, `${j.chunks_done}/${j.n_chunks} chunks`];
    if (active) bits.push(`${fmtBytes(j.speed)}/s`, `ETA ${fmtTime(j.eta)}`);
    return `
    <div class="job">
      <div class="row">
        <div class="grow"><div class="title">${esc(j.name)}</div></div>
        ${badge(j.state)}
        <span class="pct">${j.percent.toFixed(1)}%</span>
      </div>
      <div class="bar ${j.state}"><div style="width:${j.percent}%"></div></div>
      <div class="sub">${bits.join(" · ")}</div>
      ${j.sources.length ? `<div class="chips">receiving from ${j.sources.map((s) => `<span class="chip">${esc(s)}</span>`).join("")}</div>` : ""}
      ${j.error && j.state !== "downloading" ? `<div class="sub warn-text">${esc(j.error)}</div>` : ""}
      ${j.state === "done" ? `<div class="sub mono">Saved to ${esc(j.path)}</div>` : ""}
      ${chunkMap(j)}
      ${compressionStats(j)}
      ${jobDetails(j)}
      <div class="actions">
        ${btns.map(([a, l], i) => `<button class="btn ${i === 0 && j.state === "done" ? "primary" : "ghost"} small" data-act="${a}" data-id="${j.job_id}">${l}</button>`).join("")}
      </div>
    </div>`;
  }).join("") : `<p class="empty">No downloads yet.</p>`);
}

// Remember when the user opens or closes a job's details (re-rendering would otherwise reset it).
document.addEventListener("click", (ev) => {
  const summary = ev.target.closest("summary");
  const d = summary?.parentElement;
  if (d?.dataset?.job) detailsOpen.set(Number(d.dataset.job), !d.open);
}, true);

// ---------------------------------------------------------------- activity
let lastEvent = 0;
async function refreshEvents() {
  const events = await api(`/api/events?since=${lastEvent}`);
  const list = $("#events");
  for (const e of events) {
    lastEvent = e.id;
    const li = document.createElement("li");
    li.className = e.kind;
    li.innerHTML = `<span class="time">${new Date(e.ts * 1000).toLocaleTimeString()}</span>${esc(e.text)}`;
    list.prepend(li);
  }
  while (list.children.length > 60) list.lastChild.remove();
}

// ---------------------------------------------------------------- actions
document.addEventListener("click", async (ev) => {
  const opener = ev.target.closest("[data-open]");
  if (opener) {
    post("/api/open", { what: opener.dataset.open }).catch((e) => toast(e.message, "bad"));
    return;
  }
  const btn = ev.target.closest("[data-act]");
  if (!btn) return;
  const { act, id } = btn.dataset;
  btn.disabled = true;
  try {
    if (act === "download") {
      const job = await post("/api/downloads", { file_id: id });
      toast(`Downloading ${job.name}`, "good");
    } else if (act === "openfile" || act === "openfolder") {
      await post("/api/open", { what: act === "openfile" ? "file" : "folder", job_id: Number(id) });
    } else if (act === "unshare") {
      await api(`/api/shared/${id}`, { method: "DELETE" });
      toast("Stopped sharing");
      refreshShared();
    } else {
      await post(`/api/downloads/${id}/${act}`);
    }
    refreshDownloads();
  } catch (e) {
    toast(e.message, "bad");
  } finally {
    btn.disabled = false;
  }
});

$("#search").addEventListener("submit", (ev) => {
  ev.preventDefault();
  runSearch(ev.target.q.value.trim()).catch((e) => toast(e.message, "bad"));
});

$("#add-peer").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const f = ev.target;
  try {
    const p = await post("/api/peers", { host: f.host.value.trim(), port: f.port.value.trim() });
    toast(`Connected to ${p.name}`, "good");
    f.host.value = "";
    refreshPeers();
  } catch (e) {
    toast(e.message, "bad");
  }
});

// Upload with a progress readout (XHR, because fetch has no upload progress).
$("#upload").addEventListener("submit", (ev) => {
  ev.preventDefault();
  const form = ev.target;
  const file = form.file.files[0];
  if (!file) return;
  const data = new FormData();
  data.append("file", file);
  const xhr = new XMLHttpRequest();
  const status = $("#upload-progress");
  status.hidden = false;
  xhr.upload.onprogress = (e) => {
    if (e.lengthComputable) status.textContent = `Adding ${file.name}: ${Math.round((100 * e.loaded) / e.total)}%`;
  };
  xhr.onload = () => {
    status.hidden = true;
    if (xhr.status === 200) {
      toast(`Sharing ${file.name} (hashing first)`, "good");
      form.reset();
      refreshShared();
    } else {
      toast("Could not share the file", "bad");
    }
  };
  xhr.onerror = () => { status.hidden = true; toast("Upload failed", "bad"); };
  xhr.open("POST", "/api/shared");
  xhr.send(data);
});

async function saveSettings() {
  await post("/api/settings", {
    compression: $("#set-compression").checked,
    max_workers: Number($("#set-workers").value),
  });
  toast("Settings saved");
}
$("#set-compression").addEventListener("change", saveSettings);
$("#set-workers").addEventListener("change", saveSettings);

// ---------------------------------------------------------------- polling
async function loadSettings() {
  const s = await api("/api/settings");
  $("#set-compression").checked = s.compression;
  $("#set-workers").value = String(s.max_workers);
}

let ticks = 0;
async function tick() {
  ticks++;
  const jobs = [refreshStatus(), refreshPeers(), refreshDownloads(), refreshEvents()];
  if (ticks % 2 === 0) jobs.push(refreshShared());
  if (ticks % 5 === 0 && lastQuery !== null) jobs.push(runSearch(lastQuery));
  await Promise.allSettled(jobs);
}

loadSettings();
refreshShared();
runSearch("").catch(() => {});
tick();
setInterval(tick, 1000);
