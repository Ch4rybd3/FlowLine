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
  const kindSelect = el("select", { title: "Type déclaré (facultatif) : le type réel est détecté depuis le contenu" },
    el("option", { value: "" }, "Type : détection automatique"),
    KINDS.map((k) => el("option", { value: k }, k)));
  const upload = el("form", { class: "inline" }, fileInput, kindSelect, el("button", { type: "submit" }, "Téléverser"));
  upload.addEventListener("submit", async (event) => {
    event.preventDefault();
    const file = fileInput.files[0];
    if (!file) return;
    say(`Téléversement de ${file.name}…`);
    try {
      const kind = kindSelect.value ? `&kind=${encodeURIComponent(kindSelect.value)}` : "";
      await api(`/cases/${caseId}/evidence?filename=${encodeURIComponent(file.name)}${kind}`, {
        method: "POST", headers: { "Content-Type": "application/octet-stream" }, body: file,
      });
      say("Preuve enregistrée (SHA-256 calculé côté serveur).");
      await viewCase(caseId);
    } catch (err) { say(err.message, true); }
  });

  const checks = evidence.items.map((e) => el("input", { type: "checkbox", value: e.id }));
  // Archive passwords: sent once with the job, never stored by the UI.
  const passwords = evidence.items.map(() => passwordInput());
  const profileSelect = el("select", {}, profiles.map((p) => el("option", { value: p.id }, `${p.id} (v${p.version})`)));
  const jobForm = el("form", { class: "inline" }, el("label", {}, "Profil ", profileSelect),
    el("button", { type: "submit" }, "Lancer un job sur les preuves cochées"));
  jobForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    const ids = checks.filter((c) => c.checked).map((c) => c.value);
    if (!ids.length) { say("Cochez au moins une preuve.", true); return; }
    const archivePasswords = collectPasswords(checks.map((c, i) => [c.checked ? c.value : null, passwords[i]]));
    try {
      const job = await postJSON(`/cases/${caseId}/jobs`,
        { evidence_ids: ids, profile: profileSelect.value, archive_passwords: archivePasswords });
      await viewJob(job.id);
    } catch (err) { say(err.message, true); }
    finally { passwords.forEach((p) => { p.value = ""; }); }
  });

  show(
    el("section", {}, el("h2", {}, `${kase.reference} — ${kase.title}`),
      el("p", { class: "muted" }, kase.description || ""),
      el("button", { type: "button", onclick: viewCases }, "← Investigations")),
    el("section", {}, el("h2", {}, "Preuves"), upload,
      table(["", "Nom d'origine", "Taille", "SHA-256", "Type détecté", "Mot de passe d'archive", "Déposée le", ""],
        evidence.items.map((e, i) => [
          checks[i], e.original_filename, String(e.size_bytes), el("span", { class: "mono" }, e.sha256),
          kindLabel(e), passwords[i], fmtDate(e.ingested_at),
          el("button", { type: "button", onclick: () => viewInventory(e.id, caseId) }, "Inventaire"),
        ])), jobForm),
    el("section", {}, el("h2", {}, "Jobs"),
      table(["Créé le", "Profil", "Statut", "Raison", ""], jobs.items.map((j) => [
        fmtDate(j.created_at), `${j.profile} v${j.profile_version}`, statusCell(j.status), j.status_reason,
        el("button", { type: "button", onclick: () => viewJob(j.id) }, "Détail"),
      ]))));
}

const KINDS = ["archive", "disk_image", "memory_image", "file", "directory_export"];

function passwordInput() {
  return el("input", { type: "password", autocomplete: "off", placeholder: "si chiffrée", size: "12" });
}

function collectPasswords(pairs) {
  const out = {};
  for (const [evidenceId, input] of pairs) {
    if (evidenceId && input.value) out[evidenceId] = input.value;
  }
  return out;
}

function kindLabel(e) {
  const parts = [e.kind];
  if (e.detected_format) parts.push(e.detected_format);
  if (e.declared_kind) parts.push(`déclaré : ${e.declared_kind}`);
  if (e.encrypted) parts.push("chiffrée");
  const text = parts.join(" · ");
  return e.format_mismatch ? el("span", { class: "warn", title: "Le contenu ne correspond pas à l'extension ou au type déclaré" }, text + " ⚠") : text;
}

async function download(artifact) {
  await saveDownload(`/artifacts/${artifact.id}/content`, artifact.storage_key.split("/").pop());
}

async function saveDownload(path, filename) {
  try {
    const response = await api(path);
    const blob = await response.blob();
    const url = URL.createObjectURL(blob);
    const link = el("a", { href: url, download: filename });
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
      const archivePasswords = collectPasswords(job.evidence_ids.map((id, i) => [id, retryPasswords[i]]));
      try { await postJSON(`/jobs/${jobId}/retry`, { archive_passwords: archivePasswords }); await viewJob(jobId); }
      catch (err) { say(err.message, true); }
      finally { retryPasswords.forEach((p) => { p.value = ""; }); }
    } }, "Relancer les tâches en échec"));
  const retryPasswords = job.evidence_ids.map(() => passwordInput());
  const retryBox = el("details", {}, el("summary", {}, "Mot de passe d'archive pour la relance (facultatif)"),
    table(["Preuve", "Mot de passe", ""], job.evidence_ids.map((id, i) => [
      el("span", { class: "mono" }, id), retryPasswords[i],
      el("button", { type: "button", onclick: () => viewInventory(id, job.case_id) }, "Inventaire"),
    ])));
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
    el("section", {}, el("h2", {}, "Job"), actions, retryBox,
      table(["Statut", "Raison", "Profil", "Créé", "Démarré", "Terminé"], [[
        statusCell(job.status), job.status_reason, `${job.profile} v${job.profile_version}`,
        fmtDate(job.created_at), fmtDate(job.started_at), fmtDate(job.finished_at),
      ]])),
    el("section", {}, el("h2", {}, "Plan d'exécution"),
      table(["Étape", "Moteur", "Preuve", "Décision", "Raison"], job.plan.map((p) => [
        p.stage === "pre_task" ? "pré-traitement" : "analyse", p.engine_id,
        el("span", { class: "mono" }, (p.evidence_id || "").slice(0, 8)), p.status, p.reason,
      ]))),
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

async function viewInventory(evidenceId, caseId, filters = {}) {
  stopPolling();
  const params = new URLSearchParams({ limit: "200", offset: String(filters.offset || 0) });
  if (filters.family) params.set("family", filters.family);
  if (filters.unrecognized) params.set("unrecognized", "true");
  const [evidence, inv] = await Promise.all([
    getJSON(`/evidence/${evidenceId}`), getJSON(`/evidence/${evidenceId}/inventory?${params}`),
  ]);
  const back = el("button", { type: "button", onclick: () => viewCase(caseId) }, "← Investigation");
  const header = el("section", {}, el("h2", {}, `Inventaire — ${evidence.original_filename}`), back,
    el("p", {}, kindLabel(evidence)));
  const x = inv.extraction;
  if (!x) {
    show(header, el("section", {}, el("p", { class: "muted" }, "Aucune extraction pour cette preuve (lancez un job).")));
    return;
  }
  const families = Object.entries(x.family_counts);
  const familySelect = el("select", {}, el("option", { value: "" }, "Toutes les familles"),
    families.map(([f, n]) => el("option", { value: f }, `${f} (${n})`)));
  familySelect.value = filters.family || "";
  const onlyUnknown = el("input", { type: "checkbox" });
  onlyUnknown.checked = Boolean(filters.unrecognized);
  const filterForm = el("form", { class: "inline" }, familySelect,
    el("label", {}, onlyUnknown, " Non reconnus uniquement"), el("button", { type: "submit" }, "Filtrer"));
  filterForm.addEventListener("submit", (event) => {
    event.preventDefault();
    viewInventory(evidenceId, caseId, { family: familySelect.value, unrecognized: onlyUnknown.checked })
      .catch((err) => say(err.message, true));
  });
  const offset = filters.offset || 0;
  const pager = el("div", { class: "inline" },
    offset > 0 ? el("button", { type: "button", onclick: () => viewInventory(evidenceId, caseId, { ...filters, offset: Math.max(0, offset - inv.limit) }) }, "← Précédents") : null,
    `${offset + 1}–${offset + inv.items.length} sur ${inv.total}`,
    offset + inv.items.length < inv.total ? el("button", { type: "button", onclick: () => viewInventory(evidenceId, caseId, { ...filters, offset: offset + inv.limit }) }, "Suivants →") : null);
  show(header,
    el("section", {}, el("h2", {}, "Extraction"),
      table(["Tentative", "Statut", "Format", "Entrées", "Fichiers", "Octets", "Non reconnus", "Problèmes", "Fichiers extraits"], [[
        String(x.attempt_number), statusCell(x.status), x.detected_format || "", String(x.entries),
        String(x.files_stored), String(x.bytes_stored), String(x.unrecognized_files), String(x.problems),
        x.content_available ? "disponibles" : (x.cleaned_at ? `supprimés le ${fmtDate(x.cleaned_at)} (rétention)` : "aucun"),
      ]]),
      el("p", { class: "muted" }, "Les fichiers non reconnus sont signalés et ne sont traités par aucun moteur.")),
    el("section", {}, el("h2", {}, "Entrées"), filterForm, pager,
      table(["Chemin", "Statut", "Familles", "Taille", "SHA-256", "Modifié", "Remarques", ""], inv.items.map((i) => [
        el("span", { class: "mono" }, i.path || i.original_name), statusCell(i.status),
        i.families.join(", ") || (i.unrecognized ? el("span", { class: "warn" }, "non reconnu") : ""),
        i.size_bytes === null ? "" : String(i.size_bytes), el("span", { class: "mono" }, i.sha256 || ""),
        i.mtime ? fmtDate(i.mtime) : (i.mtime_raw || ""),
        [i.reason, i.note, i.link_target ? `lien vers ${i.link_target}` : ""].filter(Boolean).join(" | "),
        i.content_available
          ? el("button", { type: "button", onclick: () => saveDownload(`/inventory/${i.id}/content`, (i.path || "file").split("/").pop()) }, "Télécharger")
          : "",
      ]))));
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
