"use strict";
// Phase 10: Saved searches, watchlists/alerts, subdivision aliases, and safe CSV export.

let savedSearchCache = [];

async function loadSavedSearchBar(target, scope) {
  if (!target || !["documents", "properties"].includes(scope)) {
    if (target) target.hidden = true;
    return;
  }
  try {
    const res = await request("saved-searches");
    savedSearchCache = res.items || [];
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

function applySavedSearch(item) {
  if (!item) return;
  if (item.scope === "map") {
    location.hash = "#map";
    return;
  }
  const targetHash = item.scope === "properties" ? "#properties" : "#documents";
  if (location.hash !== targetHash) location.hash = targetHash;
  setTimeout(() => {
    clearFilters(true);
    $("#search").value = item.query || "";
    const f = item.filters || {};
    if (item.scope === "documents") {
      for (const k of fields) {
        if (f[k] !== undefined && $("#" + k)) $("#" + k).value = String(f[k]);
      }
      if (f.unassigned) $("#unassigned").checked = true;
      const hasExtra = Object.keys(f).some(k => !["category", "format", "sort"].includes(k));
      if (hasExtra) {
        $("#extra").hidden = false;
        $("#more").setAttribute("aria-expanded", "true");
      }
    }
    page = 1;
    refresh();
  }, 40);
}

function openSaveSearchDialog() {
  const scope = section === "properties" ? "properties" : "documents";
  const q = $("#search").value.trim();
  const f = {};
  if (scope === "documents") {
    for (const k of fields) {
      const v = $("#" + k)?.value;
      if (v) f[k] = v;
    }
    if ($("#unassigned")?.checked) f.unassigned = true;
  }
  const summary = [q && `Search: "${q}"`, ...Object.entries(f).map(([k, v]) => `${k}=${v}`)].filter(Boolean).join(" · ") || "All records";
  formDialog("Save current search",
    `<p>Pin this filter combination for quick one-click access.</p>
     <div class="notice">${esc(summary)}</div>` +
    input("Search name", "name", {}, "e.g. Active Solomons permits", 120) +
    `<label class="check"><input type="checkbox" name="pinned" checked>Pin to top bar</label>`,
    "Save search", async data => {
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
  const key = ++sourceRequest;
  body.innerHTML = `<p class="scanCaption">Loading workflows…</p>`;
  try {
    const [saved, watches, aliases, sources] = await Promise.all([
      request("saved-searches"),
      request("watchlists"),
      request("subdivision-aliases"),
      request("sources"),
    ]);
    if (key !== sourceRequest || !body.isConnected) return;
    $("#backend").textContent = `Phase 10 · ${watches.total_alerts} alert${watches.total_alerts === 1 ? "" : "s"}`;
    body.innerHTML = `<div class="wfGrid">
      <section class="sourceCard wfCard">
        <div class="wfHead"><h2>Watchlists &amp; alerts</h2><span class="state ${watches.total_alerts ? "offline" : "idle"}">${watches.total_alerts} alert${watches.total_alerts === 1 ? "" : "s"}</span></div>
        <p class="wfSub">Track changes on active jobs, properties, or drives. Alerts flag new files, missing links, failed PDFs, and pending matches.</p>
        <form id="watchForm" class="wfForm">
          <select name="kind" aria-label="Watch type">
            <option value="project">Project number</option>
            <option value="property">Property ID</option>
            <option value="source">Source</option>
          </select>
          <input name="target_key" placeholder="e.g. CE-102 or 26-0182" maxlength="120" required>
          <input name="label" placeholder="Label (optional)" maxlength="160">
          <button class="secondary" type="submit">${icon("plus")}Watch</button>
        </form>
        <div class="wfList">${watches.items.length ? watches.items.map(w => `
          <div class="wfRow">
            <div>
              <strong>${esc(w.label)}</strong>
              <small>${esc(w.kind)} · ${esc(w.target_key)} · ${w.new_docs} new · ${w.missing} missing · ${w.failed_pdf} PDF fail${w.pending ? " · " + w.pending + " pending" : ""}</small>
            </div>
            <div class="wfActions">
              ${w.alerts ? `<button type="button" class="text" data-watch-ack="${w.id}">Mark seen</button>` : ""}
              <button type="button" class="text disable" data-watch-del="${w.id}">Remove</button>
            </div>
          </div>`).join("") : `<p class="wfEmpty">No watched projects, properties, or sources yet.</p>`}
        </div>
      </section>

      <section class="sourceCard wfCard">
        <div class="wfHead"><h2>Saved searches</h2><span>${saved.items.length}</span></div>
        <p class="wfSub">Pin common queries to the top bar of Documents and Properties.</p>
        <div class="wfList">${saved.items.length ? saved.items.map(s => `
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
          <button class="secondary" type="submit">${icon("plus")}Add alias</button>
        </form>
        <div class="wfList">${aliases.items.length ? aliases.items.map(a => `
          <div class="wfRow">
            <div><strong>${esc(a.alias)}</strong> <small>→ ${esc(a.canonical)}</small></div>
            <button type="button" class="text disable" data-alias-del="${a.id}">Delete</button>
          </div>`).join("") : `<p class="wfEmpty">No subdivision aliases configured yet.</p>`}
        </div>
      </section>
    </div>`;

    const watchForm = $("#watchForm", body);
    const kindSel = watchForm.elements.kind;
    const keyInput = watchForm.elements.target_key;
    kindSel.onchange = () => {
      keyInput.placeholder = kindSel.value === "source"
        ? `Source ID (${sources.items.map(s => s.id + "=" + s.name).join(", ") || "none"})`
        : kindSel.value === "property" ? "Property Library ID (e.g. 1)" : "e.g. CE-102 or 26-0182";
    };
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
        await request("subdivision-aliases", Object.fromEntries(new FormData(e.target)));
        toast("Subdivision alias saved");
        workflowsPage(page);
      } catch (err) { toast(err.message); }
    };
    body.onclick = async e => {
      const btn = e.target.closest("button");
      if (!btn) return;
      try {
        if (btn.dataset.wfRun) return applySavedSearch(saved.items.find(s => s.id === Number(btn.dataset.wfRun)));
        if (btn.dataset.watchAck) { await request(`watchlists/${btn.dataset.watchAck}/ack`, {}); return workflowsPage(page); }
        if (btn.dataset.watchDel) { await request(`watchlists/${btn.dataset.watchDel}/delete`, {}); return workflowsPage(page); }
        if (btn.dataset.savedPin) { await request(`saved-searches/${btn.dataset.savedPin}/pin`, {}); return workflowsPage(page); }
        if (btn.dataset.savedDel) { await request(`saved-searches/${btn.dataset.savedDel}/delete`, {}); return workflowsPage(page); }
        if (btn.dataset.aliasDel) { await request(`subdivision-aliases/${btn.dataset.aliasDel}/delete`, {}); return workflowsPage(page); }
      } catch (err) { toast(err.message); }
    };
  } catch (err) {
    if (key === sourceRequest) body.innerHTML = `<div class="empty"><p>${esc(err.message)}</p></div>`;
  }
}
