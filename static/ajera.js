"use strict";
// Ajera job-sheet import, column mapping, and folder-level match review.

let ajeraPreview = null;
let ajeraFile = null;

function ajeraMappingSelect(field, headers, mapping) {
  const current = mapping[field.id];
  return `<label class="ajeraMapRow"><span>${esc(field.label)}</span>
    <select data-ajera-field="${esc(field.id)}" aria-label="${esc(field.label)}">
      <option value="">Not in this sheet</option>
      ${headers.map((header, index) =>
        `<option value="${index}" ${String(current) === String(index) ? "selected" : ""}>${esc(header || "Column " + (index + 1))}</option>`
      ).join("")}
    </select></label>`;
}

function ajeraSampleTable(preview) {
  const mapped = preview.fields.filter(field => preview.mapping[field.id] != null);
  if (!mapped.length) return `<p class="scanCaption">Map at least the job number to preview rows.</p>`;
  return `<div class="ajeraTableWrap"><table class="ajeraTable"><thead><tr>${
    mapped.map(field => `<th>${esc(field.label)}</th>`).join("")
  }</tr></thead><tbody>${preview.sample.map(row => `<tr>${
    mapped.map(field => `<td>${esc(row[field.id] || "—")}</td>`).join("")
  }</tr>`).join("")}</tbody></table></div>`;
}

function renderAjeraImport(status = {}, jobs = {items: []}) {
  const preview = ajeraPreview;
  return `<section class="sourceCard wfCard wfWide ajeraCard">
    <div class="wfHead"><h2>Ajera job sheet</h2><span>${(status.jobs || 0).toLocaleString()} jobs</span></div>
    <p class="wfSub">Import a Deltek Ajera project or billing export. Sitefile detects common column names, then lets you confirm the mapping. Re-importing the same job number updates the existing record. Site or parcel details can match properties; billing addresses stay labeled clues and never auto-assign a parcel.</p>
    <div class="ajeraUpload">
      <input type="file" id="ajeraFile" accept=".csv,.txt,.tsv,.xlsx,text/csv,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" ${demo ? "disabled" : ""}>
      <button type="button" class="secondary" data-ajera-preview ${demo ? "disabled" : ""}>${icon("upload")}Preview sheet</button>
      <button type="button" class="secondary" data-ajera-match>${icon("refresh")}Match folders</button>
    </div>
    ${demo ? `<p class="notice">Open your local library to import a company job sheet. The sample catalog stays separate.</p>` : ""}
    ${preview ? `<div class="ajeraPreview">
      <p class="scanCaption">${esc(preview.filename)} · ${preview.row_count.toLocaleString()} rows. Adjust any column that was detected incorrectly.</p>
      ${preview.warnings.length ? `<div class="notice">${preview.warnings.map(esc).join("<br>")}</div>` : ""}
      <div class="ajeraMap">${preview.fields.map(field => ajeraMappingSelect(field, preview.headers, preview.mapping)).join("")}</div>
      ${ajeraSampleTable(preview)}
      <div class="buttons"><button type="button" class="primary" data-ajera-import>${icon("check")}Import jobs</button></div>
    </div>` : ""}
    <div class="wfList">${jobs.items.length ? jobs.items.slice(0, 8).map(job => `
      <div class="wfRow">
        <div>
          <strong>${esc(job.job_number)}</strong>
          <small>${esc([job.project_name, job.client, job.site_address || (job.billing_address ? "Billing clue: " + job.billing_address : ""), job.match_basis].filter(Boolean).join(" · "))}</small>
        </div>
        <small>${job.property_id ? "Property linked" : "No property yet"}</small>
      </div>`).join("") : `<p class="wfEmpty">No Ajera jobs imported yet.</p>`}
    </div>
  </section>`;
}

async function loadAjeraPanel() {
  const [status, jobs] = await Promise.all([
    request("ajera").catch(() => ({jobs: 0})),
    request("ajera/jobs?limit=8").catch(() => ({items: []})),
  ]);
  return renderAjeraImport(status, jobs);
}

function currentAjeraMapping(root) {
  const mapping = {};
  $$("[data-ajera-field]", root).forEach(select => {
    mapping[select.dataset.ajeraField] = select.value === "" ? null : Number(select.value);
  });
  return mapping;
}

async function previewAjeraSheet(root) {
  const input = $("#ajeraFile", root);
  const file = input?.files?.[0] || ajeraFile;
  if (!file) throw new Error("Choose a CSV or Excel job sheet.");
  ajeraFile = file;
  ajeraPreview = await request("ajera/preview", {}, file);
}

function folderReviewRow(row) {
  const path = demo ? row.folder_path.split(/[\\/]/).slice(-3).join(" / ") : row.folder_path;
  const property = row.property_id
    ? `<a class="address" href="#property/${row.property_id}"><strong>${esc(row.property_address || row.site_address || "Property " + row.property_id)}</strong></a>`
    : `<strong>Choose a property</strong>`;
  const billing = row.match_basis === "billing_clue" || (!row.site_address && row.billing_address)
    ? `<small>Billing clue only: ${esc(row.billing_address || "no site address")}</small>` : "";
  return `<article class="reviewRow folderReviewRow" data-folder-id="${row.id}" data-folder-property="${row.property_id || ""}" data-folder-path="${esc(row.folder_path)}" data-folder-count="${row.file_count}">
    <div class="reviewFile"><div><strong>${esc(row.job_number)} · ${esc(row.project_name || "Project folder")}</strong><small>${esc(path)}</small><small>${esc(row.sample_files)}</small></div></div>
    <div>${property}<small>${esc(row.reason)}</small>${billing}</div>
    <span class="tag ${row.confidence === "High" ? "t0" : "t4"}">${esc(row.confidence)} · Folder</span>
    <div class="reviewTools"><button class="secondary" data-folder-decision="dismiss">Dismiss</button>
    ${row.property_id
      ? `<button class="primary" data-folder-decision="accept">${icon("check")}Assign folder</button>`
      : `<button class="primary" data-folder-assign>${icon("plus")}Assign folder…</button>`}</div></article>`;
}

function folderReviewBlock(queue) {
  const total = queue.total || 0;
  if (!total) return "";
  return `<div class="countyReviewBlock"><h3>Ajera folder suggestions (${total.toLocaleString()})</h3>
    <p class="scanCaption">Confirm a project folder once. Unassigned files inside it inherit the property and job number. Billing-only Ajera rows stay in review until you pick the engineered parcel.</p>
    <div class="reviewRows">${queue.items.map(folderReviewRow).join("")}</div></div>`;
}
