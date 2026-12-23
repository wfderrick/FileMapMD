"use strict";
// Phase 10: Saved searches, watchlists/alerts, subdivision aliases, and safe CSV export.

let savedSearchCache = [];
let savedSearchAt = 0;

function invalidateSavedSearches() {
  savedSearchAt = 0;
}

async function fetchSavedSearches(force = false) {
  const now = Date.now();
  if (!force && savedSearchAt && now - savedSearchAt < 5000) return savedSearchCache;
  const res = await request("saved-searches");
  savedSearchCache = res.items || [];
  savedSearchAt = now;
  return savedSearchCache;
}

async function loadSavedSearchBar(target, scope) {
  if (!target || !["documents", "properties"].includes(scope)) {
    if (target) target.hidden = true;
    return;
  }
  try {
    await fetchSavedSearches();
    if (scope !== section) return;
  } catch {
    target.hidden = true;
    return;
  }
  const visible = savedSearchCache.filter(s => s.scope === scope);
  if (!visible.length) {
    target.hidden = true;
    target.innerHTML = "";
    return;
  }
  target.hidden = false;
  target.innerHTML = `<span class="savedLabel">${icon("star")}Saved</span>` +
    visible.slice(0, 10).map(s =>
      `<button type="button" class="savedChip ${s.pinned ? "pinned" : ""}" data-run-saved="${s.id}" title="${esc(s.query || "Filtered view")}">
        ${esc(s.name)}
      </button>`
    ).join("") +
    `<a class="text savedManage" href="#workflows">Manage</a>`;
  $$("[data-run-saved]", target).forEach(btn => {
    btn.onclick = () => applySavedSearch(savedSearchCache.find(s => s.id === Number(btn.dataset.runSaved)));
  });
}

let pendingSavedView;

function applySavedSearch(item) {
  if (!item) return;
  const f = item.filters || {};
  const hash = item.scope === "map" ? "#map" : item.scope === "properties" ? "#properties" :
    f.drawings ? "#cad" : f.starred ? "#starred" :
    /^[1-9][0-9]*$/.test(f.property_id) ? "#property/" + f.property_id : "#documents";
  pendingSavedView = {hash, item};
  if (location.hash !== hash) location.hash = hash;
  else route();
}

function takeSavedView(hash) {
  const pending = pendingSavedView;
  pendingSavedView = null;
  return pending?.hash === hash ? pending.item : null;
}

function restoreSavedView(item) {
  const f = item.filters || {};
  $("#search").value = item.query || "";
  if (item.scope === "properties") return true;
  for (const key of fields) {
    if (f[key] === undefined) continue;
    const field = $("#" + key);
    field.value = String(f[key]);
    if (field.value !== String(f[key])) return false;
  }
  $("#unassigned").checked = f.property_id === "none" || !!f.unassigned;
  if (Object.keys(f).some(k => !["category","format","sort","drawings","starred"].includes(k))) {
    $("#extra").hidden = false;
    $("#more").setAttribute("aria-expanded", "true");
  }
  return true;
}

function openSaveSearchDialog() {
  const scope = section === "properties" ? "properties" : "documents";
  const {q = "", page: ignoredPage, limit: ignoredLimit, ...f} = Object.fromEntries(filters());
  const summary = [q && `Search: "${q}"`, ...Object.entries(f).map(([k, v]) => `${k}=${v}`)].filter(Boolean).join(" · ") || "All records";
  formDialog("Save current search",
    `<p>Pin this filter combination for quick one-click access.</p>
     <div class="notice">${esc(summary)}</div>` +
    input("Search name", "name", {}, "e.g. Active Solomons permits", 120) +
    `<label class="check"><input type="checkbox" name="pinned" checked>Pin to top bar</label>`,
    "Save search", async data => {
      invalidateSavedSearches();
      await request("saved-searches", {
        name: data.name, scope, query: q, filters: f, pinned: !!data.pinned,
      });
      toast("Search saved");
      loadSavedSearchBar($("#savedBar"), scope);
    });
}

function exportCurrentCsv() {
  const params = filters();
  params.delete("page");
  params.delete("limit");
  const endpoint = propMode() ? "export/properties.csv" : "export/documents.csv";
  window.location.href = apiBase + endpoint + "?" + params;
}

async function watchCurrentProperty(p, button) {
  button.disabled = true;
  try {
    await request("watchlists", {
      kind: "property", target_key: String(p.id),
      label: p.address || p.parcel_id || `Property #${p.id}`,
    });
    button.textContent = "Watching";
    toast("Added to watchlist");
  } catch (err) {
    toast(err.message);
  } finally {
    button.disabled = false;
  }
}

async function workflowsPage(page) {
  const body = $("#sourceBody", page);
  page.onclick = e => {
    if (e.target.closest("[data-refresh]")) workflowsPage(page);
  };
  const key = ++sourceRequest;
  body.innerHTML = `<p class="scanCaption">Loading workflows…</p>`;
  try {
    const [saved, watches, aliases, sources, ajeraPanel] = await Promise.all([
      fetchSavedSearches(),
      request("watchlists"),
      request("subdivision-aliases"),
      request("sources"),
      typeof loadAjeraPanel === "function" ? loadAjeraPanel() : Promise.resolve(""),
    ]);
    if (key !== sourceRequest || !body.isConnected) return;
    const savedItems = Array.isArray(saved) ? saved : (saved.items || []);
    const totals = watches.total_alerts + " unread · " + watches.total_unresolved + " open issues";
    $("#backend").textContent = totals;
    body.innerHTML = `<div class="wfGrid">
      ${ajeraPanel}
      <section class="sourceCard wfCard">
        <div class="wfHead"><h2>Watchlists</h2></div>
        <p class="wfSub">Mark seen clears document updates. Missing files, failed PDFs and pending matches stay open until resolved. Set a watched project's map status here.</p>
        <form id="watchForm" class="wfForm">
          <select name="kind" aria-label="Watch type">
            <option value="project">Project number</option>
            <option value="property">Property ID</option>
            <option value="source">Source</option>
          </select>
          <select aria-label="Source folder" data-source-choice hidden disabled>
            <option value="">Choose source</option>
            ${sources.items.map(s => `<option value="${s.id}">${esc(s.name)}</option>`).join("")}
          </select>
          <input name="target_key" placeholder="e.g. CE-102 or 26-0182" maxlength="120" required>
          <input name="label" placeholder="Label (optional)" maxlength="160">
          <button class="secondary" type="submit">${icon("plus")}Watch</button>
        </form>
        <div class="wfList">${watches.items.length ? watches.items.map(w => `
          <div class="wfRow">
            <div>
              <strong>${esc(w.label)}</strong>
              ${w.kind === "project" ? `<select data-project-state="${esc(w.target_key)}" aria-label="Project status">
                ${[["auto","Use issue dates"],["active","Active project"],["closed","Closed project"]].map(([key,label]) =>
                   `<option value="${key}" ${key === w.project_state ? "selected":""}>${label}</option>`).join("")}
              </select>` : ""}
              <small>${esc(w.kind)} · ${esc(w.target_key)} · ${w.new_docs} unread · ${w.missing} missing · ${w.failed_pdf} PDF fail${w.pending ? " · " + w.pending + " pending" : ""}</small>
            </div>
            <div class="wfActions">
              ${w.alerts || w.unresolved ? `<button type="button" class="text" data-watch-details="${w.id}">View files</button>` : ""}
              ${w.alerts ? `<button type="button" class="text" data-watch-ack="${w.id}">Mark seen</button>` : ""}
              <button type="button" class="text disable" data-watch-del="${w.id}">Remove</button>
            </div>
          </div>`).join("") : `<p class="wfEmpty">No watched projects, properties, or sources yet.</p>`}
        </div>
      </section>

      <section class="sourceCard wfCard">
        <div class="wfHead"><h2>Saved searches</h2><span>${savedItems.length}</span></div>
        <p class="wfSub">Pin common queries to the top bar of Documents and Properties.</p>
        <div class="wfList">${savedItems.length ? savedItems.map(s => `
          <div class="wfRow">
            <div>
              <button type="button" class="text" data-wf-run="${s.id}"><strong>${esc(s.name)}</strong></button>
              <small>${esc(s.scope)} · ${esc(s.query || "Filtered view")}${s.pinned ? " · Pinned" : ""}</small>
            </div>
            <div class="wfActions">
              <button type="button" class="text" data-saved-pin="${s.id}">${s.pinned ? "Unpin" : "Pin"}</button>
              <button type="button" class="text disable" data-saved-del="${s.id}">Delete</button>
            </div>
          </div>`).join("") : `<p class="wfEmpty">Use “Save search” on the Documents or Properties toolbar to add shortcuts here.</p>`}
        </div>
      </section>

      <section class="sourceCard wfCard wfWide">
        <div class="wfHead"><h2>Subdivision alias dictionary</h2><span>${aliases.items.length}</span></div>
        <p class="wfSub">Map shorthand folder names (like <b>CRE</b>) to full subdivision names (like <b>Chesapeake Ranch Estates</b>). Applied automatically during future scans and property matching.</p>
        <form id="aliasForm" class="wfForm">
          <input name="alias" placeholder="Shorthand (e.g. CRE)" maxlength="120" required>
          <input name="canonical" placeholder="Full subdivision name (e.g. Chesapeake Ranch Estates)" maxlength="200" required>
          <select name="county_slug" aria-label="Limit alias to county">
            <option value="">All counties</option>
            ${[["allegany","Allegany"],["anne-arundel","Anne Arundel"],["baltimore-county","Baltimore County"],["baltimore-city","Baltimore City"],["calvert","Calvert"],["caroline","Caroline"],["carroll","Carroll"],["cecil","Cecil"],["charles","Charles"],["dorchester","Dorchester"],["frederick","Frederick"],["garrett","Garrett"],["harford","Harford"],["howard","Howard"],["kent","Kent"],["montgomery","Montgomery"],["prince-georges","Prince George's"],["queen-annes","Queen Anne's"],["st-marys","St. Mary's"],["somerset","Somerset"],["talbot","Talbot"],["washington","Washington"],["wicomico","Wicomico"],["worcester","Worcester"]].map(([slug,name])=>`<option value="${slug}">${name}</option>`).join("")}
          </select>
          <button class="secondary" type="submit">Preview alias</button>
        </form>
        <div class="wfList">${aliases.items.length ? aliases.items.map(a => `
          <div class="wfRow">
            <div><strong>${esc(a.alias)}</strong> <small>→ ${esc(a.canonical)} · ${esc(a.county_slug || "all counties")}</small></div>
            <button type="button" class="text disable" data-alias-del="${a.id}">Delete</button>
          </div>`).join("") : `<p class="wfEmpty">No subdivision aliases configured yet.</p>`}
        </div>
      </section>
    </div>`;

    const watchForm = $("#watchForm", body);
    const kindSel = watchForm.elements.kind;
    const keyInput = watchForm.elements.target_key;
    const sourceSelect = $("[data-source-choice]", watchForm);
    kindSel.onchange = () => {
      const source = kindSel.value === "source";
      sourceSelect.hidden = sourceSelect.disabled = !source;
      sourceSelect.required = source;
      sourceSelect.name = source ? "target_key" : "";
      keyInput.hidden = keyInput.disabled = source;
      keyInput.value = "";
      keyInput.placeholder = kindSel.value === "property" ? "Property Library ID" : "Project number";
    };
    $$("[data-project-state]", body).forEach(field => {
      field.onchange = async () => {
        try {
          await request("project-state", {project: field.dataset.projectState, state:field.value});
          toast("Project status saved for the map");
        } catch (err) { toast(err.message); }
        workflowsPage(page);
      };
    });
    watchForm.onsubmit = async e => {
      e.preventDefault();
      try {
        await request("watchlists", Object.fromEntries(new FormData(watchForm)));
        toast("Added to watchlist");
        workflowsPage(page);
      } catch (err) { toast(err.message); }
    };
    $("#aliasForm", body).onsubmit = async e => {
      e.preventDefault();
      try {
        const rule = Object.fromEntries(new FormData(e.target));
        const preview = await request("subdivision-aliases/preview",rule);
        const sample = preview.samples.map(p => `<li>${esc(p.county)} · ${esc(p.address || "Lot " + p.lot)}</li>`).join("");
        formDialog("Review subdivision alias",
          `<p>${esc(rule.alias)} → ${esc(rule.canonical)} · ${esc(rule.county_slug || "all counties")}</p>
           ${preview.prior ? `<p class="notice">Replaces the existing rule for ${esc(preview.prior.canonical)} (${esc(preview.prior.county_slug||"all counties")}).</p>` : ""}
           <p>${plural(preview.total,"property")} with this subdivision. Search updates immediately. Run a scan for new suggestions.</p>
           <ul>${sample}</ul>`, "Save alias", async () => {
             await request("subdivision-aliases",rule);
             toast("Subdivision alias saved");
             workflowsPage(page);
           });
      } catch (err) { toast(err.message); }
    };
    body.onchange = e => {
      if (e.target.id === "ajeraFile") ajeraFile = e.target.files[0] || null;
      if (e.target.dataset.ajeraField && ajeraPreview) {
        ajeraPreview.mapping = currentAjeraMapping(body);
        const mapped = ajeraPreview.fields.filter(field => ajeraPreview.mapping[field.id] != null);
        ajeraPreview.sample = (ajeraPreview.preview_rows || []).map(row => {
          const item = {};
          for (const field of mapped) item[field.id] = row[ajeraPreview.mapping[field.id]] || "";
          return item;
        });
        const preview = $(".ajeraPreview", body);
        if (preview) {
          const table = preview.querySelector(".ajeraTableWrap, .scanCaption + .notice, .ajeraMap + *");
          const wrap = preview.querySelector(".ajeraTableWrap");
          if (wrap) wrap.outerHTML = ajeraSampleTable(ajeraPreview);
          else preview.insertAdjacentHTML("beforeend", ajeraSampleTable(ajeraPreview));
        }
      }
    };
    body.onclick = async e => {
      const btn = e.target.closest("button");
      if (!btn) return;
      try {
        if ("ajeraPreview" in btn.dataset) {
          await previewAjeraSheet(body);
          return workflowsPage(page);
        }
        if ("ajeraImport" in btn.dataset) {
          if (!ajeraPreview) throw new Error("Preview the job sheet first.");
          const result = await request("ajera/import", {token: ajeraPreview.token, mapping: currentAjeraMapping(body)});
          ajeraPreview = null;
          ajeraFile = null;
          toast(`Imported ${result.jobs} jobs · ${result.auto_linked || 0} folders linked`);
          if (typeof refreshSourceBadges === "function") refreshSourceBadges();
          return workflowsPage(page);
        }
        if ("ajeraMatch" in btn.dataset) {
          const result = await request("ajera/match", {});
          toast(`Matched ${result.folders || 0} folders · ${result.inherited || 0} files inherited`);
          return workflowsPage(page);
        }
        if (btn.dataset.wfRun) return applySavedSearch(savedItems.find(s => s.id === Number(btn.dataset.wfRun)));
        if (btn.dataset.watchDetails) return showWatchFiles(btn.dataset.watchDetails);
        if (btn.dataset.watchAck) { await request(`watchlists/${btn.dataset.watchAck}/ack`, {}); return workflowsPage(page); }
        if (btn.dataset.watchDel) { await request(`watchlists/${btn.dataset.watchDel}/delete`, {}); return workflowsPage(page); }
        if (btn.dataset.savedPin) { invalidateSavedSearches(); await request(`saved-searches/${btn.dataset.savedPin}/pin`, {}); return workflowsPage(page); }
        if (btn.dataset.savedDel) { invalidateSavedSearches(); await request(`saved-searches/${btn.dataset.savedDel}/delete`, {}); return workflowsPage(page); }
        if (btn.dataset.aliasDel) { await request(`subdivision-aliases/${btn.dataset.aliasDel}/delete`, {}); return workflowsPage(page); }
      } catch (err) { toast(err.message); }
    };
  } catch (err) {
    if (key === sourceRequest) body.innerHTML = `<div class="empty"><p>${esc(err.message)}</p></div>`;
  }
}

async function showWatchFiles(id, num=1) {
  try {
    const data = await request("watchlists/" + id + "?page=" + num);
    const rows = data.items.map(file => {
      const flags = [file.changed && "Unread",file.missing && "Missing",file.failed && "Failed PDF",
                     file.pending && "Pending match"].filter(Boolean);
      return `<div class="wfRow"><button class="text" data-doc="${file.id}">${esc(file.title || file.filename)}</button>
        <small>${flags.join(" · ")}</small></div>`;
    }).join("");
    const dlg = modal("Updates and open issues", `<div class="detail">${rows || "No changes to review."}
      <div class="buttons"><button class="secondary" data-step="-1" ${num===1?"disabled":""}>Previous</button>
      <span>${num} / ${Math.max(1,Math.ceil(data.total/data.limit))}</span>
      <button class="secondary" data-step="1" ${num*data.limit>=data.total?"disabled":""}>Next</button></div></div>`);
    $$("[data-step]",dlg).forEach(btn => btn.onclick=()=>{dlg.close();showWatchFiles(id,num+Number(btn.dataset.step));});
  } catch (err) { toast(err.message); }
}
