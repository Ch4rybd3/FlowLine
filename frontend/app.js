// FlowLine light UI. Consumes the REST API only. Every value coming from the API is
// rendered with textContent (never innerHTML): analysis results are untrusted data.
"use strict";

const API = "/api/v1";
const ACTIVE = new Set(["pending", "queued", "running", "cancel_requested"]);
let pollTimer = null;

// Token kept for the browser tab only (sessionStorage), never in the URL.
const tokenStore = {
  get: () => sessionStorage.getItem("flowline-token") || "",
  set: (t) => sessionStorage.setItem("flowline-token", t),
  clear: () => sessionStorage.removeItem("flowline-token"),
};

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (key === "class") node.className = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value);
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

function say(text, isError = false) {
  const box = document.getElementById("message");
  box.textContent = text;
  box.className = isError ? "error" : "";
}

async function api(path, options = {}) {
  const headers = Object.assign({}, options.headers || {}, { Authorization: "Bearer " + tokenStore.get() });
  const response = await fetch(API + path, Object.assign({}, options, { headers }));
  if (!response.ok) {
    let detail = response.statusText;
    try { detail = (await response.json()).error.message; } catch (_) { /* not JSON */ }
    throw new Error(`${response.status} ${detail}`);
  }
  return response;
}
const getJSON = async (path) => (await api(path)).json();
const postJSON = async (path, body) =>
  (await api(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) })).json();

function statusCell(status) {
  return el("span", { class: "status status-" + status }, status);
}
function fmtDate(value) {
  return value ? new Date(value).toLocaleString() : "";
}
function table(headers, rows) {
  return el("table", {}, el("thead", {}, el("tr", {}, headers.map((h) => el("th", {}, h)))),
    el("tbody", {}, rows.map((r) => el("tr", {}, r.map((c) => el("td", {}, c))))));
}
function show(...sections) {
  const view = document.getElementById("view");
  view.replaceChildren(...sections);
}
function stopPolling() {
  if (pollTimer) clearTimeout(pollTimer);
  pollTimer = null;
}

// ---- views ----------------------------------------------------------------------------

async function viewCases() {
  stopPolling();
  const page = await getJSON("/cases?limit=200");
  const form = el("form", { class: "inline" },
    el("input", { name: "reference", placeholder: "Référence (ex. CASE-001)", required: "" }),
    el("input", { name: "title", placeholder: "Titre", required: "" }),
    el("button", { type: "submit" }, "Créer"));
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    try {
      const data = new FormData(form);
      const created = await postJSON("/cases", { reference: data.get("reference"), title: data.get("title") });
      say("Investigation créée.");
      await viewCase(created.id);
    } catch (err) { say(err.message, true); }
  });
  show(
    el("section", {}, el("h2", {}, "Nouvelle investigation"), form),
    el("section", {}, el("h2", {}, `Investigations (${page.total})`),
      table(["Référence", "Titre", "Créée le", ""], page.items.map((c) => [
        c.reference, c.title, fmtDate(c.created_at),
        el("button", { type: "button", onclick: () => viewCase(c.id) }, "Ouvrir"),
      ]))));
}

async function viewCase(caseId) {
  stopPolling();
  const [kase, evidence, jobs, profiles] = await Promise.all([
    getJSON(`/cases/${caseId}`), getJSON(`/cases/${caseId}/evidence?limit=200`),
    getJSON(`/cases/${caseId}/jobs?limit=200`), getJSON("/profiles"),
  ]);

  const fileInput = el("input", { type: "file", required: "" });
  const upload = el("form", { class: "inline" }, fileInput, el("button", { type: "submit" }, "Téléverser"));
  upload.addEventListener("submit", async (event) => {
    event.preventDefault();
    const file = fileInput.files[0];
    if (!file) return;
    say(`Téléversement de ${file.name}…`);
    try {
      await api(`/cases/${caseId}/evidence?filename=${encodeURIComponent(file.name)}`, {
        method: "POST", headers: { "Content-Type": "application/octet-stream" }, body: file,
      });
      say("Preuve enregistrée (SHA-256 calculé côté serveur).");
      await viewCase(caseId);
    } catch (err) { say(err.message, true); }
  });

  const checks = evidence.items.map((e) => el("input", { type: "checkbox", value: e.id }));
  const profileSelect = el("select", {}, profiles.map((p) => el("option", { value: p.id }, `${p.id} (v${p.version})`)));
  const jobForm = el("form", { class: "inline" }, el("label", {}, "Profil ", profileSelect),
    el("button", { type: "submit" }, "Lancer un job sur les preuves cochées"));
  jobForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    const ids = checks.filter((c) => c.checked).map((c) => c.value);
    if (!ids.length) { say("Cochez au moins une preuve.", true); return; }
    try {
      const job = await postJSON(`/cases/${caseId}/jobs`, { evidence_ids: ids, profile: profileSelect.value });
      await viewJob(job.id);
    } catch (err) { say(err.message, true); }
  });

  show(
    el("section", {}, el("h2", {}, `${kase.reference} — ${kase.title}`),
      el("p", { class: "muted" }, kase.description || ""),
      el("button", { type: "button", onclick: viewCases }, "← Investigations")),
    el("section", {}, el("h2", {}, "Preuves"), upload,
      table(["", "Nom d'origine", "Taille", "SHA-256", "Déposée le"], evidence.items.map((e, i) => [
        checks[i], e.original_filename, String(e.size_bytes), el("span", { class: "mono" }, e.sha256), fmtDate(e.ingested_at),
      ])), jobForm),
    el("section", {}, el("h2", {}, "Jobs"),
      table(["Créé le", "Profil", "Statut", "Raison", ""], jobs.items.map((j) => [
        fmtDate(j.created_at), `${j.profile} v${j.profile_version}`, statusCell(j.status), j.status_reason,
        el("button", { type: "button", onclick: () => viewJob(j.id) }, "Détail"),
      ]))));
}

async function download(artifact) {
  try {
    const response = await api(`/artifacts/${artifact.id}/content`);
    const blob = await response.blob();
    const url = URL.createObjectURL(blob);
    const link = el("a", { href: url, download: artifact.storage_key.split("/").pop() });
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
  } catch (err) { say(err.message, true); }
}

async function viewJob(jobId) {
  stopPolling();
  const [detail, artifacts] = await Promise.all([getJSON(`/jobs/${jobId}`), getJSON(`/jobs/${jobId}/artifacts`)]);
  const job = detail.job;
  const actions = el("div", { class: "inline" },
    el("button", { type: "button", onclick: () => viewCase(job.case_id) }, "← Investigation"),
    el("button", { type: "button", onclick: async () => {
      try { await postJSON(`/jobs/${jobId}/cancel`); await viewJob(jobId); } catch (err) { say(err.message, true); }
    } }, "Annuler"),
    el("button", { type: "button", onclick: async () => {
      try { await postJSON(`/jobs/${jobId}/retry`); await viewJob(jobId); } catch (err) { say(err.message, true); }
    } }, "Relancer les tâches en échec"));
  const attemptRows = [];
  for (const task of detail.tasks) {
    if (!task.attempts.length) {
      attemptRows.push([task.engine_id, "—", statusCell(task.status), task.status_reason, "", ""]);
    }
    for (const a of task.attempts) {
      attemptRows.push([
        task.engine_id, String(a.number), statusCell(a.status),
        a.errors.map((e) => `${e.category}: ${e.message}`).join(" | ") || task.status_reason,
        a.engine_version || "", el("span", { class: "mono" }, (a.invocation || []).join(" ")),
      ]);
    }
  }
  show(
    el("section", {}, el("h2", {}, "Job"), actions,
      table(["Statut", "Raison", "Profil", "Créé", "Démarré", "Terminé"], [[
        statusCell(job.status), job.status_reason, `${job.profile} v${job.profile_version}`,
        fmtDate(job.created_at), fmtDate(job.started_at), fmtDate(job.finished_at),
      ]])),
    el("section", {}, el("h2", {}, "Plan d'exécution"),
      table(["Moteur", "Décision", "Raison"], job.plan.map((p) => [p.engine_id, p.status, p.reason]))),
    el("section", {}, el("h2", {}, "Tâches et tentatives"),
      table(["Moteur", "Tentative", "Statut", "Erreurs", "Version", "Invocation"], attemptRows)),
    el("section", {}, el("h2", {}, "Artefacts (sorties natives et logs)"),
      table(["Type", "Clé", "Taille", "SHA-256", ""], artifacts.map((a) => [
        a.kind, el("span", { class: "mono" }, a.storage_key), String(a.size_bytes),
        el("span", { class: "mono" }, a.sha256),
        el("button", { type: "button", onclick: () => download(a) }, "Télécharger"),
      ]))));
  if (ACTIVE.has(job.status)) {
    pollTimer = setTimeout(() => viewJob(jobId).catch((err) => say(err.message, true)), 2000);
  }
}

async function viewEngines() {
  stopPolling();
  const data = await getJSON("/engines");
  show(
    el("section", {}, el("h2", {}, "Moteurs déclarés"),
      table(["Moteur", "Niveau d'intégration", "Activé", "Worker", "État rapporté"], data.engines.map((e) => [
        `${e.id} — ${e.name}`, e.integration_status, e.enabled ? "oui" : "non", e.worker,
        e.reported.map((r) => `${r.worker_id}: ${r.available ? "disponible" : "indisponible"} ${r.version || ""}`).join(" | ") || "—",
      ]))),
    el("section", {}, el("h2", {}, "Workers"),
      table(["Worker", "En ligne", "Dernier signal", "Tentatives en cours"], data.workers.map((w) => [
        w.worker_id, w.online ? "oui" : "non", fmtDate(w.last_seen), String(w.running.length),
      ]))));
}

async function viewSettings() {
  stopPolling();
  const data = await getJSON("/settings");
  show(el("section", {}, el("h2", {}, "Limites et paramètres (non secrets)"),
    el("pre", { class: "mono" }, JSON.stringify(data, null, 2))));
}

// ---- wiring ---------------------------------------------------------------------------

const VIEWS = { cases: viewCases, engines: viewEngines, settings: viewSettings };

async function connect() {
  try {
    const me = await getJSON("/whoami");
    document.getElementById("identity").textContent = `${me.name} (${me.scopes.join(", ")})`;
    say("");
    await viewCases();
  } catch (err) {
    document.getElementById("identity").textContent = "";
    show(el("section", {}, el("p", {}, "Saisissez un token API pour continuer.")));
    if (tokenStore.get()) say(err.message, true);
  }
}

document.addEventListener("DOMContentLoaded", () => {
  document.getElementById("token-save").addEventListener("click", () => {
    const input = document.getElementById("token");
    tokenStore.set(input.value.trim());
    input.value = "";
    connect();
  });
  document.getElementById("token-clear").addEventListener("click", () => {
    tokenStore.clear();
    stopPolling();
    connect();
  });
  for (const button of document.querySelectorAll("nav button")) {
    button.addEventListener("click", () => VIEWS[button.dataset.view]().catch((err) => say(err.message, true)));
  }
  connect();
});
