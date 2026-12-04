"use strict";

const SLIDERS = [
  { key: "exposure",     label: "Exposition",       min: 0.25, max: 4,    step: 0.01, def: 1.0 },
  { key: "gamma",        label: "Gamma",            min: 0.4,  max: 2.5,  step: 0.01, def: 1.0 },
  { key: "contrast",     label: "Contraste",        min: -1,   max: 1,    step: 0.01, def: 0.0 },
  { key: "shadows",      label: "Ombres",           min: -0.5, max: 1,    step: 0.01, def: 0.0 },
  { key: "highlights",   label: "Hautes lumières",  min: -1,   max: 0.5,  step: 0.01, def: 0.0 },
  { key: "black_point",  label: "Point noir",       min: 0,    max: 0.3,  step: 0.005, def: 0.0 },
  { key: "saturation",   label: "Saturation",       min: 0,    max: 2,    step: 0.01, def: 1.0 },
  { key: "vibrance",     label: "Vibrance",         min: 0,    max: 1,    step: 0.01, def: 0.0 },
  { key: "temperature",  label: "Température",      min: -1,   max: 1,    step: 0.01, def: 0.0 },
  { key: "tint",         label: "Teinte",           min: -1,   max: 1,    step: 0.01, def: 0.0 },
  { key: "sharpen",      label: "Netteté",          min: 0,    max: 1,    step: 0.01, def: 0.0 },
];

const $ = (id) => document.getElementById(id);
const params = {};
let pollTimer = null;
let adjustTimer = null;
let currentJob = null;

function formatElapsed(sec) {
  sec = Math.max(0, Math.floor(sec));
  const m = Math.floor(sec / 60), s = sec % 60;
  return m > 0 ? m + " min " + String(s).padStart(2, "0") : s + " s";
}

function renderJobMessage() {
  if (!currentJob) return;
  let text = currentJob.message || "";
  if (currentJob.running) {
    const now = Date.now() / 1000;
    if (currentJob.phase_started) {
      text += " · sur cette étape : " + formatElapsed(now - currentJob.phase_started);
    }
    if (currentJob.updated_at && now - currentJob.updated_at > 180) {
      text += " ⚠ aucun progrès depuis " + formatElapsed(now - currentJob.updated_at)
            + " (un long calcul reste possible — vérifie le terminal)";
    }
  }
  $("job-message").textContent = text;
}
setInterval(renderJobMessage, 1000);

function setStatus(text, cls) {
  const el = $("status");
  el.textContent = text;
  el.className = "status" + (cls ? " " + cls : "");
}

function buildSliders() {
  const box = $("sliders");
  for (const s of SLIDERS) {
    params[s.key] = s.def;
    const row = document.createElement("div");
    row.className = "slider-row";
    row.innerHTML = `
      <div class="head"><span>${s.label}</span><span class="value" id="val-${s.key}">${s.def}</span></div>
      <input type="range" id="sl-${s.key}" min="${s.min}" max="${s.max}" step="${s.step}" value="${s.def}">`;
    box.appendChild(row);
    row.querySelector("input").addEventListener("input", (e) => {
      params[s.key] = parseFloat(e.target.value);
      $("val-" + s.key).textContent = e.target.value;
      scheduleAdjust();
    });
  }
}

function setSliders(values) {
  for (const s of SLIDERS) {
    const v = values[s.key] !== undefined ? values[s.key] : s.def;
    params[s.key] = v;
    $("sl-" + s.key).value = v;
    $("val-" + s.key).textContent = v;
  }
}

function scheduleAdjust() {
  clearTimeout(adjustTimer);
  adjustTimer = setTimeout(sendAdjust, 150);
}

async function sendAdjust() {
  try {
    const res = await fetch("/api/adjust", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(params),
    });
    const data = await res.json();
    if (data.preview) showPreview(data.preview);
    if (data.error) setStatus(data.error, "error");
  } catch (e) {
    setStatus("Serveur injoignable", "error");
  }
}

function showPreview(dataUrl) {
  $("preview").src = dataUrl;
  $("viewer").classList.add("loaded");
}

async function startStack() {
  const lights = $("lights").value.trim();
  if (!lights) { setStatus("Indique le dossier des poses", "error"); return; }
  $("btn-stack").disabled = true;
  $("report").innerHTML = "";
  setStatus("Empilement en cours…", "busy");
  const res = await fetch("/api/stack", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      lights,
      darks: $("darks").value.trim() || null,
      flats: $("flats").value.trim() || null,
    }),
  });
  const data = await res.json();
  if (data.error) {
    setStatus(data.error, "error");
    $("btn-stack").disabled = false;
    return;
  }
  pollTimer = setInterval(pollStatus, 800);
}

async function pollStatus() {
  const res = await fetch("/api/status");
  const job = await res.json();
  currentJob = job;
  $("progress-bar").style.width = job.pct + "%";
  $("progress-bar").classList.toggle("active", !!job.running);
  renderJobMessage();
  if (job.error) {
    clearInterval(pollTimer);
    $("btn-stack").disabled = false;
    setStatus("Erreur : " + job.error, "error");
    return;
  }
  if (!job.running && job.pct === 100) {
    clearInterval(pollTimer);
    $("btn-stack").disabled = false;
    setStatus("Prêt — réglez puis exportez");
    $("adjust-panel").classList.remove("disabled");
    $("identify-panel").classList.remove("disabled");
    for (const r of job.report || []) {
      const li = document.createElement("li");
      li.textContent = `${r.file} · ${r.matches} étoiles (${r.method})`;
      $("report").appendChild(li);
    }
    sendAdjust();
  }
}

async function resetOrAuto(endpoint) {
  const res = await fetch(endpoint, { method: "POST" });
  const data = await res.json();
  if (data.preview) showPreview(data.preview);
  if (data.params) setSliders(data.params);
}

async function exportImage() {
  const path = prompt("Chemin du fichier de sortie (.png = 16 bits, .jpg = 8 bits) :", "stacked.png");
  if (!path) return;
  const res = await fetch("/api/export", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ path }),
  });
  const data = await res.json();
  if (data.ok) setStatus("Exporté : " + data.path);
  if (data.error) setStatus(data.error, "error");
}

buildSliders();
$("btn-stack").addEventListener("click", startStack);
$("btn-auto").addEventListener("click", () => resetOrAuto("/api/auto"));
$("btn-reset").addEventListener("click", () => resetOrAuto("/api/reset"));
$("btn-export").addEventListener("click", exportImage);

let browseTarget = null;
let browsePath = null;
let browseParent = null;

async function loadBrowse(path) {
  const res = await fetch("/api/browse?path=" + encodeURIComponent(path || ""));
  const data = await res.json();
  if (data.error) { setStatus(data.error, "error"); return; }
  browsePath = data.path;
  browseParent = data.parent;
  $("browser-path").textContent = data.path;
  const list = $("browser-list");
  list.innerHTML = "";
  if (!data.entries.length) {
    const empty = document.createElement("div");
    empty.className = "browser-empty";
    empty.textContent = "Aucun sous-dossier";
    list.appendChild(empty);
  }
  for (const e of data.entries) {
    const div = document.createElement("div");
    div.className = "browser-entry";
    div.textContent = "📁 " + e.name + (e.images ? "   · " + e.images + " image" + (e.images > 1 ? "s" : "") : "");
    div.addEventListener("click", () => loadBrowse(e.path));
    list.appendChild(div);
  }
}

async function openBrowser(target) {
  browseTarget = target;
  $("browser").classList.remove("hidden");
  await loadBrowse("");
}

function selectFolder() {
  if (browsePath && browseTarget) {
    $(browseTarget).value = browsePath;
    $("browser").classList.add("hidden");
  }
}

document.querySelectorAll("button.browse").forEach((btn) =>
  btn.addEventListener("click", () => openBrowser(btn.dataset.target))
);
$("browser-close").addEventListener("click", () => $("browser").classList.add("hidden"));
$("browser-up").addEventListener("click", () => loadBrowse(browseParent || ""));
$("browser-select").addEventListener("click", selectFolder);

const IDENTIFY_KEY_STORAGE = "astrostack_api_key";

async function identify() {
  const key = $("api-key").value.trim();
  if (!key) { setStatus("Indique ta clé API nova.astrometry.net", "error"); return; }
  localStorage.setItem(IDENTIFY_KEY_STORAGE, key);
  $("btn-identify").disabled = true;
  $("solve-result").classList.add("hidden");
  const res = await fetch("/api/identify", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ api_key: key }),
  });
  const data = await res.json();
  if (data.error) {
    $("btn-identify").disabled = false;
    setStatus(data.error, "error");
    return;
  }
  pollIdentify();
}

let identifyTimer = null;

function pollIdentify() {
  identifyTimer = setInterval(async () => {
    const res = await fetch("/api/identify/status");
    const solve = await res.json();
    $("solve-message").textContent = solve.error
      ? ("Erreur : " + solve.error)
      : (solve.message || "");
    if (!solve.running) {
      clearInterval(identifyTimer);
      $("btn-identify").disabled = false;
      if (solve.result) showSolveResult(solve.result);
    }
  }, 2000);
}

function showSolveResult(r) {
  const objects = r.objects && r.objects.length ? r.objects : r.tags;
  const box = $("solve-objects");
  box.innerHTML = "";
  if (objects && objects.length) {
    for (const name of objects) {
      const div = document.createElement("div");
      div.className = "solve-object";
      div.textContent = "★ " + name;
      box.appendChild(div);
    }
  } else {
    box.innerHTML = '<div class="solve-object">Champ identifié, mais aucun objet catalogué célèbre dans la zone</div>';
  }
  const dec = r.dec !== null && r.dec !== undefined ? r.dec.toFixed(4) : "?";
  const ra = r.ra !== null && r.ra !== undefined ? r.ra.toFixed(4) : "?";
  const scale = r.pixscale ? r.pixscale.toFixed(2) + "″/px" : "?";
  $("solve-coords").textContent = `AD ${ra}° · Dec ${dec}° · échelle ${scale}`;
  $("solve-result").classList.remove("hidden");
}

$("btn-identify").addEventListener("click", identify);
const savedKey = localStorage.getItem(IDENTIFY_KEY_STORAGE);
if (savedKey) $("api-key").value = savedKey;
