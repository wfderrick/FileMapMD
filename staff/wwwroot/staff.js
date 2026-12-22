"use strict";

const byId = id => document.getElementById(id);
const input = byId("query");
const form = byId("find");
const results = byId("results");
const files = byId("files");
const next = byId("next");
const previous = byId("prev");
const message = byId("message");
let lastQuery = "";
let batch = 0;
let projectMode = false;
let canProject = false;
let pending;
let toastTimer;

function notify(text) {
  const notice = [...document.querySelectorAll("dialog[open] .feedback")].at(-1) || byId("notice");
  for (const banner of document.querySelectorAll(".toast")) banner.hidden = true;
  notice.textContent = text;
  notice.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { notice.hidden = true; }, 4000);
}

async function copyPath(code) {
  try {
    await navigator.clipboard.writeText(code.textContent);
    notify("File path copied");
  } catch {
    code.focus();
    const range = document.createRange();
    range.selectNodeContents(code);
    const selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
    notify("Press Ctrl+C to copy the selected path.");
  }
}

function row(file, context = "search") {
  const entry = byId("hit").content.firstElementChild.cloneNode(true);
  const name = file.path.split("\\").pop();
  const ext = (name.match(/\.([a-z0-9]{1,5})$/i)?.[1] || "file").toUpperCase();
  const badge = entry.querySelector(".extension");
  badge.textContent = ext;
  if (["DWG","DXF","DGN","DWT","DWF"].includes(ext)) badge.classList.add("cad");
  if (ext === "PDF") badge.classList.add("pdf");
  entry.querySelector("h3").textContent = file.title || name;
  entry.querySelector("small").textContent = [
    file.category, file.address, file.county, file.parcel && "Parcel " + file.parcel, file.project && "Project " + file.project
  ].filter(Boolean).join("  ·  ");
  const code = entry.querySelector("code");
  code.textContent = file.path;
  const button = entry.querySelector("button");
  button.setAttribute("aria-label", "Copy path for " + name);
  button.addEventListener("click", () => copyPath(code));
  if (canProject && file.project && (context !== "search" || !projectMode)) {
    const project = document.createElement("button");
    project.className = "text project";
    project.textContent = "Show project " + file.project;
    project.addEventListener("click", () => {
      input.value = file.project;
      input.setCustomValidity("");
      search(file.project, 0, true);
    });
    entry.querySelector("small").after(project);
  }
  staffDesk.decorate(entry, file, context);
  return entry;
}

function reset() {
  pending?.abort();
  pending = null;
  staffDesk.prepare(false);
  input.value = lastQuery = "";
  input.setCustomValidity("");
  files.replaceChildren();
  message.textContent = "";
  results.hidden = true;
  byId("guide").hidden = false;
  input.focus();
}

async function search(text, target, project = false) {
  if (!/[\p{L}\p{Nd}]/u.test(text)) {
    input.setCustomValidity("Enter at least one letter or digit.");
    input.reportValidity();
    return;
  }
  pending?.abort();
  const request = new AbortController();
  pending = request;
  staffDesk.prepare(project);
  results.hidden = true;
  byId("guide").hidden = true;
  files.replaceChildren();
  message.textContent = "Searching shared folders and checking access…";
  try {
    await sessionReady;
    if (pending !== request) return;
    const response = await fetch("search", {
      method: "POST", credentials: "same-origin", mode: "same-origin",
      headers: {"Content-Type": "application/json", "X-Sitefile": "1"},
      body: JSON.stringify({text, batch: target, project}), signal: request.signal
    });
    if (pending !== request) return;
    if (!response.ok) {
      message.textContent = response.status === 401 || response.status === 403
        ? "Windows access to staff search was denied. Contact your administrator."
        : "Search is unavailable. Check your connection and try again.";
      return;
    }
    const hits = await response.json();
    if (pending !== request) return;
    lastQuery = text;
    batch = target;
    projectMode = project;
    files.replaceChildren(...hits.map(file => row(file)));
    staffDesk.render(hits);
    if (!hits.length) {
      const empty = document.createElement("p");
      empty.textContent = "No accessible files in this batch. Try fewer search terms or another batch.";
      files.append(empty);
    }
    byId("heading").textContent = (project ? "Project “" : "Results for “") + text + "”";
    byId("batch").textContent = "Batch " + (batch + 1);
    previous.disabled = batch === 0;
    next.disabled = batch === 999;
    message.textContent = "";
    results.hidden = false;
    byId("heading").focus();
  } catch {
    if (!request.signal.aborted) message.textContent = "Could not load search results. Please try again.";
  } finally {
    if (pending === request) pending = null;
  }
}

input.addEventListener("input", () => {
  input.setCustomValidity("");
  if (!input.value) reset();
});
form.addEventListener("submit", event => {
  event.preventDefault();
  search(input.value.trim(), 0, canProject && byId("exactProject").checked);
});
byId("examples").addEventListener("click", event => {
  if (!event.target.matches("button")) return;
  input.setCustomValidity("");
  input.value = event.target.textContent;
  byId("exactProject").checked = false;
  form.requestSubmit();
});
previous.addEventListener("click", () => search(lastQuery, batch - 1, projectMode));
next.addEventListener("click", () => search(lastQuery, batch + 1, projectMode));
byId("reset").addEventListener("click", reset);
document.addEventListener("keydown", event => {
  if (event.key === "/" && event.target !== input && !document.querySelector("dialog[open]") &&
      !event.ctrlKey && !event.altKey && !event.metaKey) {
    event.preventDefault();
    input.focus();
    input.select();
  }
});

async function getReport(path) {
  const response = await fetch(path, {credentials: "same-origin", mode: "same-origin"});
  if (!response.ok) throw new Error("Unavailable");
  return response.json();
}

const localTime = value => value ? new Date(value).toLocaleString() : "No record";
async function refreshHealth() {
  const status = byId("check");
  status.textContent = "Checking services…";
  byId("refresh").disabled = true;
  byId("health").replaceChildren();
  byId("activity").replaceChildren();
  try {
    const {health: h, activity, worker_ok, backup_ok} = await getReport("operations");
    const warning = !worker_ok || !backup_ok || h.issues > 0 || h.failed_pdf > 0 || !h.active;
    status.className = warning ? "warning" : "";
    status.textContent = (warning ? "Review needed" : "Services healthy") + " · " + new Date().toLocaleTimeString();
    for (const [name, value, alert] of [
      ["Worker", (h.worker || "Unknown") + " · " + localTime(h.heartbeat), !worker_ok],
      ["Last backup attempt", (h.backup || "Unknown") + " · " + localTime(h.backup_at), !backup_ok],
      ["Indexed links", h.indexed.toLocaleString()],
      ["Sources", h.active + " enabled · " + h.running + " scanning · " + h.paused + " paused", !h.active],
      ["Source issues", h.issues, h.issues],
      ["Change monitor", (h.watched ?? 0) + " watched · " + (h.pending ?? 0) + " pending"],
      ["PDF jobs", h.queued_pdf + " queued · " + h.failed_pdf + " failed", h.failed_pdf]
    ]) {
      const card = document.createElement("div");
      const label = document.createElement("dt");
      const detail = document.createElement("dd");
      label.textContent = name;
      detail.textContent = value;
      if (alert) detail.className = "warning";
      card.append(label, detail);
      byId("health").append(card);
    }
    for (const event of activity) {
      const row = byId("activity").insertRow();
      for (const value of [localTime(event.at_time), event.account, event.access_role, event.action,
          event.outcome, ["search","project","alerts","nearby","export","preview"].includes(event.action) ? event.returned : "—"])
        row.insertCell().textContent = value;
    }
  } catch {
    status.textContent = "Server health unavailable. Check Windows access and database connectivity.";
  } finally {
    byId("refresh").disabled = false;
  }
}
byId("refresh").addEventListener("click", refreshHealth);
byId("operations").addEventListener("toggle", event => {
  if (event.target.open) refreshHealth();
});
const sessionReady = getReport("session").then(session => {
  canProject = session.canProject;
  byId("role").textContent = session.role === "Reader" ? "Read only" : session.role;
  byId("operations").hidden = !session.canMonitor;
  if (session.phase12) staffDesk.init();
}).catch(() => notify("Cannot load your staff role. Check Windows sign-in or contact IT."));
