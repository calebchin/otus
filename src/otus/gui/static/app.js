"use strict";
// The otus GUI page. Python answers through the Qt bridge object `otus`; every call
// takes and returns JSON text. Elements are built from text nodes, never HTML strings.

let api = null;
const call = (name, ...args) =>
  new Promise((resolve) => api[name](...args, (reply) => resolve(JSON.parse(reply))));
const $ = (id) => document.getElementById(id);

function h(tag, props = {}, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") el.className = value;
    else if (key.startsWith("on")) el.addEventListener(key.slice(2), value);
    else el.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children.flat()) {
    if (child !== null && child !== undefined && child !== false) el.append(child);
  }
  return el;
}

// ---------- pages ----------
const pages = { jobs: $("jobs-page"), new: $("new-page"), settings: $("settings-page") };
function go(page, job = null) {
  for (const [name, el] of Object.entries(pages)) el.hidden = name !== page;
  document.querySelectorAll("[data-page]").forEach((b) =>
    b.setAttribute("aria-pressed", String(b.dataset.page === page)));
  if (page === "jobs") loadJobs();
  if (page === "settings") loadSettings();
  // The form keeps what was entered until it is saved or discarded; Edit on another
  // job replaces it.
  if (page === "new" && (!draftLoaded || (job !== null && job !== editing))) loadDraft(job);
}
document.querySelectorAll("[data-page]").forEach((b) => b.addEventListener("click", () => go(b.dataset.page)));
const showError = (reply) => { $("jobs-status").textContent = reply.error || ""; return reply; };

// ---------- jobs ----------
const STATE = { pending: "pending", incomplete: "incomplete", done: "done", failed: "failed" };
const REVIEW = {
  not_started: "review not started", unreviewed: "unreviewed", in_progress: "review in progress",
  complete: "review complete", signed_off: "signed off",
};
const expanded = new Set();

function fileRow(file, running) {
  let state = STATE[file.state];
  if (running && file.in_flight) state = `running ${file.in_flight}`;
  else if (file.state === "incomplete" && file.stage) state += ` · next ${file.stage}`;
  if (file.state === "failed") state += ` · ${file.stage} ${file.error_code || ""}`.trimEnd();
  return h("li", { class: "file" },
    h("span", { class: "fname" }, file.name),
    h("span", { class: `chip ${file.state}` }, state),
    h("span", { class: `chip ${file.review || "none"}` }, file.review ? REVIEW[file.review] : ""));
}

function jobCard(job) {
  const open = expanded.has(job.job_dir);
  const counts = {};
  for (const f of job.files) counts[f.state] = (counts[f.state] || 0) + 1;
  const summary = job.problem
    ? `cannot be read (${job.problem})`
    : Object.entries(counts).map(([s, n]) => `${n} ${STATE[s]}`).join(" · ") || "no files";
  const when = job.started_at ? new Date(job.started_at).toLocaleString() : "";
  const status = job.running ? "running" : job.problem ? "" : !job.started_at ? "not started"
    : job.finished_at ? "finished" : "not finished";
  const head = h("button", {
    type: "button", class: "jobhead", "aria-expanded": String(open),
    onclick: () => { open ? expanded.delete(job.job_dir) : expanded.add(job.job_dir); loadJobs(); },
  },
    h("span", { class: "name" }, job.job_id),
    h("span", { class: "meta" }, [status, when].filter(Boolean).join(" · ")),
    h("span", { class: "meta" }, `in ${job.output_dir}`),
    h("span", { class: "meta" }, summary));
  return h("div", { class: "job" }, head,
    open && job.has_config ? jobActions(job) : null,
    open && !job.problem ? h("ul", { class: "files" }, job.files.map((f) => fileRow(f, job.running))) : null);
}

// Check models, then Run (D42); Cancel while running; Rerun deidentification after a run.
const MODELS = {
  checking: "checking models…", downloading: "downloading models…", ready: "models ready",
  missing: "models missing", download_failed: "download failed: it needs an internet connection",
};
const EXITS = { 0: "last run finished", 1: "last run finished; some files failed",
  130: "last run was cancelled; Run resumes it", 2: "last run could not start" };

function jobActions(job) {
  const id = job.job_dir;  // jobs are named by their folder: IDs repeat across output folders
  const act = (name, ...args) => async () => { showError(await call(name, id, ...args)); loadJobs(); };
  const models = job.models ? job.models.state : null;
  const busy = models === "checking" || models === "downloading";
  const ready = models === "ready";
  const btn = (label, onclick, enabled = true, ghost = true) =>
    h("button", { type: "button", class: ghost ? "btn ghost" : "btn", disabled: !enabled, onclick }, label);
  const buttons = job.running
    ? [btn("Cancel", act("cancelJob"))]
    : [
      btn("Check models", act("checkModels"), !busy),
      models === "missing" || models === "download_failed" ? btn("Download models", act("downloadModels"), !busy) : null,
      btn(job.started_at ? "Run (resume)" : "Run", act("runJob", false), ready, false),
      job.started_at ? btn("Rerun deidentification", act("runJob", true), ready) : null,
      btn("Edit", () => go("new", id)),
    ];
  const notes = [models && MODELS[models], job.exit_code !== null && !job.running && EXITS[job.exit_code]]
    .filter(Boolean).join(" · ");
  const lines = [...(job.models && !busy ? job.models.lines : []), ...job.console];
  return h("div", {},
    h("div", { class: "actions" }, buttons, h("span", { class: "meta" }, notes)),
    lines.length ? h("pre", { class: "meta lines" }, lines.join("\n")) : null);
}

async function loadJobs() {
  const reply = await call("jobs");
  if (reply.jobs.some((j) => j.running || (j.models && ["checking", "downloading"].includes(j.models.state)))) {
    pollSoon();
  }
  const box = $("jobs");
  if (reply.error) return box.replaceChildren(h("p", { class: "error" }, reply.error));
  if (!reply.jobs.length) {
    return box.replaceChildren(h("p", { class: "muted" }, reply.output_dirs.length
      ? "No jobs yet. Create one under New job." : "No jobs yet. Create one under New job, or set a default output folder in Settings."));
  }
  box.replaceChildren(...reply.jobs.map(jobCard));
}
setInterval(() => { if (!pages.jobs.hidden) loadJobs(); }, 5000);
let pollTimer = null;
function pollSoon() {  // faster refresh while something runs
  if (pollTimer) return;
  pollTimer = setTimeout(() => { pollTimer = null; if (!pages.jobs.hidden) loadJobs(); }, 1500);
}

// ---------- new job / edit (D41) ----------
let picked = null;  // {folder} or {files}
let editing = null;  // the job's folder when editing an existing job
let draftLoaded = false;
const ACTIONS = ["redact", "flag", "ignore"];
const today = () => new Date().toISOString().slice(0, 10);
const safeName = (name) => name.replace(/[^A-Za-z0-9_.-]/g, "_").replace(/^\.+/, "") || "job";
const baseName = (path) => path.split("/").filter(Boolean).pop() || "";

function showPicked() {
  if (!picked) return ($("inputs").textContent = "nothing chosen");
  $("inputs").textContent = picked.folder ? picked.folder
    : picked.files.length === 1 ? picked.files[0] : `${picked.files.length} files in ${picked.files[0].replace(/\/[^/]*$/, "")}`;
}

function setPicked(value, name) {
  picked = value;
  showPicked();
  $("job-id").value = `${safeName(name.replace(/\.[^.]*$/, ""))}-${today()}`;
}

$("pick-folder").addEventListener("click", async () => {
  const { path } = await call("pickFolder", "Choose a folder of interview audio");
  if (path) setPicked({ folder: path }, baseName(path));
});
$("pick-output").addEventListener("click", async () => {
  const { path } = await call("pickFolder", "Choose the output folder for this job");
  if (path) $("job-output").value = path;
});
$("pick-files").addEventListener("click", async () => {
  const { paths } = await call("pickFiles", "Choose interview audio files");
  if (paths.length) setPicked({ files: paths }, baseName(paths[0]));
});

function entityRow(entity = { name: "", tag: "", description: "", action: "redact", ner_labels: [] }) {
  const input = (cls, value, label) => h("input", { class: cls, type: "text", value: value || "", "aria-label": label, placeholder: label, spellcheck: "false" });
  const select = h("select", { class: "action", "aria-label": "Action" },
    ACTIONS.map((a) => h("option", { value: a, selected: a === (entity.action || "redact") }, a)));
  const row = h("div", { class: "entity" },
    input("name", entity.name, "Name, e.g. PERSON"),
    input("tag", entity.tag, "Tag, e.g. [PERSON_{n}]"),
    select,
    h("button", { type: "button", class: "btn ghost", onclick: () => row.remove() }, "Remove"),
    h("textarea", { class: "description wide", rows: "2", "aria-label": "Description", placeholder: "Description (what the LLM is told to find)" }, entity.description || ""),
    h("details", { class: "wide" }, h("summary", {}, "Advanced: NER labels"),
      input("ner", (entity.ner_labels || []).join(", "), "NER labels, comma separated")));
  return row;
}
$("add-entity").addEventListener("click", () => $("entities").append(entityRow()));

function readEntities() {
  return [...document.querySelectorAll("#entities .entity")].map((row) => {
    const v = (cls) => row.querySelector(`.${cls}`).value.trim();
    return {
      name: v("name"), tag: v("tag"), description: v("description"), action: v("action"),
      ner_labels: v("ner").split(",").map((s) => s.trim()).filter(Boolean),
    };
  });
}

async function loadDraft(jobDir) {
  editing = jobDir;
  draftLoaded = true;
  const draft = await call("jobDraft", jobDir || "");
  $("job-status").textContent = draft.error || "";
  if (draft.error) return (draftLoaded = false);
  $("job-form-title").textContent = jobDir ? `Edit job ${draft.job_id}` : "New job";
  $("job-save").textContent = jobDir ? "Save" : "Create job";
  $("inputs-field").hidden = Boolean(jobDir);
  $("job-id").value = draft.job_id || "";
  $("job-id").disabled = Boolean(jobDir);
  $("job-output").value = draft.output_dir || "";
  $("job-output").disabled = Boolean(jobDir);
  $("pick-output").hidden = Boolean(jobDir);
  if (!jobDir) { picked = null; showPicked(); }
  for (const [id, value] of [["stage-start", draft.start], ["stage-end", draft.end]]) {
    $(id).replaceChildren(...draft.all_stages.map((s) => h("option", { value: s, selected: s === value }, s)));
  }
  $("modes").replaceChildren(...draft.all_modes.map((m) => h("label", {},
    h("input", { type: "checkbox", value: m, checked: draft.modes.includes(m) }), ` ${m}`)));
  $("entities").replaceChildren(...draft.entity_types.map(entityRow));
  $("advanced").value = draft.advanced;
}

$("job-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = {
    edit: editing,
    job_id: $("job-id").value.trim(),
    output_dir: $("job-output").value.trim(),
    inputs: picked,
    start: $("stage-start").value,
    end: $("stage-end").value,
    modes: [...document.querySelectorAll("#modes input:checked")].map((c) => c.value),
    entity_types: readEntities(),
    advanced: $("advanced").value,
  };
  const reply = await call("saveJob", JSON.stringify(form));
  $("job-status").textContent = reply.error || "";
  if (reply.error) return;
  draftLoaded = false;
  expanded.add(reply.job);
  go("jobs");
});
$("job-cancel").addEventListener("click", () => { draftLoaded = false; go("jobs"); });

// ---------- settings ----------
// [key, label, picker]: keys under "host." edit the first GPU host.
const FIELDS = [
  ["output_dir", "Default output folder for new jobs (on the shared file system)", "folder"],
  ["base_config", "Base job config", "file"],
  ["local.cache_dir", "Model cache on this workstation", "folder"],
  ["host.name", "GPU host: name", null],
  ["host.ssh", "GPU host: SSH host", null],
  ["host.otus_command", "GPU host: otus command", null],
  ["host.cache_dir", "GPU host: model cache", null],
];

function getPath(raw, key) {
  const [first, rest] = key.split(".");
  if (first === "host") return ((raw.hosts || [])[0] || {})[rest];
  return rest ? (raw[first] || {})[rest] : raw[first];
}

function buildForm() {
  $("fields").replaceChildren(...FIELDS.map(([key, label, picker]) => {
    const id = `f-${key}`;
    const input = h("input", { id, name: key, type: "text", spellcheck: "false" });
    const browse = picker && h("button", {
      type: "button", class: "btn ghost",
      onclick: async () => {
        const { path } = await call(picker === "folder" ? "pickFolder" : "pickFile", label);
        if (path) input.value = path;
      },
    }, "Browse…");
    return h("div", { class: "field" }, h("label", { for: id }, label), h("div", { class: "row" }, input, browse));
  }));
}

async function loadSettings() {
  const reply = await call("settings");
  $("settings-files").textContent = `Site file: ${reply.site_path} · Your file: ${reply.user_path}`;
  $("settings-status").textContent = reply.error || "";
  $("settings-status").className = reply.error ? "error" : "muted";
  for (const [key] of FIELDS) {
    const input = $(`f-${key}`);
    input.value = getPath(reply.user || {}, key) ?? "";
    // Grey hint: the site file's value as written, else the effective default.
    const hint = getPath(reply.site || {}, key) ?? getPath(reply.effective || {}, key);
    input.placeholder = hint === undefined || hint === null ? "" : String(hint);
  }
}

$("settings-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const v = (key) => $(`f-${key}`).value.trim();
  const user = {
    output_dir: v("output_dir"),
    base_config: v("base_config"),
    local: { cache_dir: v("local.cache_dir") },
    hosts: [{
      name: v("host.name"), ssh: v("host.ssh"),
      otus_command: v("host.otus_command"), cache_dir: v("host.cache_dir"),
    }],
  };
  const reply = await call("saveSettings", JSON.stringify(user));
  $("settings-status").textContent = reply.error || "Saved.";
  $("settings-status").className = reply.error ? "error" : "muted";
});

// ---------- start ----------
buildForm();
new QWebChannel(qt.webChannelTransport, (channel) => {
  api = channel.objects.otus;
  go("jobs");
});
