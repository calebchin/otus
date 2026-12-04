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
const pages = { jobs: $("jobs-page"), settings: $("settings-page") };
function go(page) {
  for (const [name, el] of Object.entries(pages)) el.hidden = name !== page;
  document.querySelectorAll("[data-page]").forEach((b) =>
    b.setAttribute("aria-pressed", String(b.dataset.page === page)));
  if (page === "jobs") loadJobs();
  if (page === "settings") loadSettings();
}
document.querySelectorAll("[data-page]").forEach((b) => b.addEventListener("click", () => go(b.dataset.page)));

// ---------- jobs ----------
const STATE = { pending: "pending", incomplete: "incomplete", done: "done", failed: "failed" };
const REVIEW = {
  not_started: "review not started", unreviewed: "unreviewed", in_progress: "review in progress",
  complete: "review complete", signed_off: "signed off",
};
const expanded = new Set();

function fileRow(file) {
  let state = STATE[file.state];
  if (file.state === "incomplete" && file.stage) state += ` · next ${file.stage}`;
  if (file.state === "failed") state += ` · ${file.stage} ${file.error_code || ""}`.trimEnd();
  return h("li", { class: "file" },
    h("span", { class: "fname" }, file.name),
    h("span", { class: `chip ${file.state}` }, state),
    h("span", { class: `chip ${file.review || "none"}` }, file.review ? REVIEW[file.review] : ""));
}

function jobCard(job) {
  const open = expanded.has(job.job_id);
  const counts = {};
  for (const f of job.files) counts[f.state] = (counts[f.state] || 0) + 1;
  const summary = job.problem
    ? `cannot be read (${job.problem})`
    : Object.entries(counts).map(([s, n]) => `${n} ${STATE[s]}`).join(" · ") || "no files";
  const when = job.started_at ? new Date(job.started_at).toLocaleString() : "";
  const status = job.problem ? "" : job.finished_at ? "finished" : "not finished";
  const head = h("button", {
    type: "button", class: "jobhead", "aria-expanded": String(open),
    onclick: () => { open ? expanded.delete(job.job_id) : expanded.add(job.job_id); loadJobs(); },
  },
    h("span", { class: "name" }, job.job_id),
    h("span", { class: "meta" }, status),
    h("span", { class: "meta" }, when),
    h("span", { class: "meta" }, summary));
  return h("div", { class: "job" }, head,
    open && !job.problem ? h("ul", { class: "files" }, job.files.map(fileRow)) : null);
}

async function loadJobs() {
  const reply = await call("jobs");
  const box = $("jobs");
  $("outdir").textContent = reply.output_dir || "";
  if (reply.error) return box.replaceChildren(h("p", { class: "error" }, reply.error));
  if (!reply.output_dir) {
    return box.replaceChildren(h("p", { class: "muted" }, "Choose an output folder in Settings to see jobs."));
  }
  if (!reply.jobs.length) return box.replaceChildren(h("p", { class: "muted" }, "No jobs in this folder yet."));
  box.replaceChildren(...reply.jobs.map(jobCard));
}
setInterval(() => { if (!pages.jobs.hidden) loadJobs(); }, 5000);

// ---------- settings ----------
// [key, label, picker]: keys under "host." edit the first GPU host.
const FIELDS = [
  ["output_dir", "Output folder (on the shared file system)", "folder"],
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
