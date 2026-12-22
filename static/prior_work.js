"use strict";

// Project history stays in a dialog so the caller keeps its map view or search filters.
function openPriorWork(origin) {
  const dlg = modal("Prior work near this lot", `
    <div class="pwTop"></div>
    <div class="pwScroll">
      <p class="pwMessage" role="status"></p>
      <div class="pwGroups"></div>
    </div>`, "priorWork");
  const top = $(".pwTop", dlg), body = $(".pwGroups", dlg), status = $(".pwMessage", dlg);
  const scope = {scope:"selected", radius_ft:origin.radius_ft || 1000, page:1};
  const filePages = new Map();
  let sequence = 0;
  const groupKey = g => JSON.stringify([g.property_id, g.project_number]);
  const project = g => g.project_number ? "Project " + g.project_number : "Files without a project number";
  const parcel = p => [p.address, p.county, p.parcel_id && "Tax account " + p.parcel_id].filter(Boolean).join(" · ");
  const docName = d => [d.filename, d.revision && "Rev " + d.revision, d.doc_date && fmtDate(d.doc_date)].filter(Boolean).join(" · ");
  const relation = {drawing_pdf:"Drawing and PDF", revision:"Related revisions", related:"Related documents"};
  const context = g => ({property_id:g.property_id, project_number:g.project_number});
  const projectFiles = (g, page) => request("prior-work/files?" + new URLSearchParams({...context(g), page}));
  const errorBox = err => `<p class="error" role="alert">${esc(err.message)}</p>`;
  const notes = items => (items || []).length ? `<ul class="pwNotes">${items.map(text => `<li>${esc(text)}</li>`).join("")}</ul>` : "";
  const pager = (n, size, count, label) => count > size ? `
    <div class="pwPager" role="group" aria-label="${label} pages">
      <button type="button" class="secondary" data-step="-1" ${n <= 1 ? "disabled" : ""}>${icon("left")}Previous</button>
      <span>${n.toLocaleString()} / ${Math.ceil(count / size).toLocaleString()}</span>
      <button type="button" class="secondary" data-step="1" ${n * size >= count ? "disabled" : ""}>Next${icon("right")}</button>
    </div>` : "";

  function renderTop(data) {
    const radii = [[250,"250 ft"], [500,"500 ft"], [1000,"1,000 ft"], [2640,"½ mile"],
                   [5280,"1 mile"], [10560,"2 miles"], [26400,"5 miles"]];
    top.innerHTML = `
      <div class="pwCenter">${icon("pin")}<strong>${esc(parcel(data.center) || "Property " + origin.property_id)}</strong>
        <button type="button" class="text" data-refresh>${icon("refresh")}Refresh</button>
      </div>
      <div class="pwControls">
        <div role="group" class="pwScopes" aria-label="Work location">
          <button type="button" data-scope="selected" aria-pressed="${scope.scope === "selected"}">This lot <b>${data.selected_total.toLocaleString()}</b></button>
          <button type="button" data-scope="nearby" aria-pressed="${scope.scope === "nearby"}" ${!data.spatial ? "disabled" : ""}>Nearby <b>${data.nearby_total.toLocaleString()}</b></button>
        </div>
        ${data.spatial ? `<label>Search radius <select data-distance>
          ${radii.map(([r, label]) => `<option value="${r}" ${Number(scope.radius_ft)===r ? "selected" : ""}>${label}</option>`).join("")}
        </select></label>` : ""}
      </div>
      <p>${!data.spatial
        ? "Nearby search needs a matching county account with coordinates in a downloaded directory."
        : scope.scope === "nearby"
          ? `Nearby work belongs to other properties. Approximate distances use parcel points in ${origin.counties ? "the enabled counties" : "downloaded counties"}.`
          : "Only files assigned to this lot are shown. Check the original and confirm its issue status with the project team."}</p>`;
    $$("[data-scope]", top).forEach(b => b.onclick = () => {
      if (scope.scope === b.dataset.scope) return;
      scope.scope = b.dataset.scope;
      scope.page = 1;
      load();
    });
    const radius = $("[data-distance]",top);
    if (radius) radius.onchange = () => {
      scope.radius_ft = Number(radius.value);
      scope.page = 1;
      load();
    };
    $("[data-refresh]",top).onclick = () => load(true);
  }

  function renderProject(g, deliverables) {
    const nearby = scope.scope === "nearby";
    const expected = deliverables.filter(item => g.expected.includes(item.key));
    const found = expected.length - g.missing.length;
    return `<summary>
      <div class="pwSummary">
        <div>
          <h3>${esc(project(g))}</h3>
          <small>${esc(parcel(g))}${nearby ? " · " + Math.round(g.distance_ft).toLocaleString() + " ft away" : ""}</small>
        </div>
        <div class="pwCounts">
          <span>${plural(g.total,"file")}</span>
          ${g.issued_count ? `<span class="pwGood">${g.issued_count} issued</span>` : ""}
          ${g.stale_count ? `<span class="pwWarn">${g.stale_count} to recheck</span>` : ""}
          ${expected.length ? `<span class="${g.missing.length ? "pwWarn" : "pwGood"}">${found} of ${expected.length} found</span>` : ""}
        </div>
        ${icon("down")}
      </div>
    </summary>
    <div class="pwChecks">
      <div class="pwLine">
        <strong>Expected files</strong>
        <button type="button" class="text" data-edit-list>${icon("edit")}Edit checklist</button>
        <a class="text" href="#property/${g.property_id}" data-property>View property ${icon("right")}</a>
      </div>
      ${!g.project_number ? "<p>Assign project numbers in document details to separate these files by job.</p>" : ""}
      ${expected.length ? `<div class="pwTags">${expected.map(item => {
        const gap = g.missing.includes(item.key);
        const issue = g.deliverable_issues?.[item.key];
        if (issue?.id) return `<button type="button" class="pwGood" data-doc="${issue.id}">
          ${icon("check")}${esc(item.label)} · Issued ${icon("right")}</button>`;
        const review = issue?.count > 1;
        const state = gap ? "Check" : review ? "Check revisions" : "Found";
        return `<span class="${gap || review ? "pwWarn" : "pwNeutral"}">${esc(item.label)} · ${state}</span>`;
      }).join("")}</div>
      <p>${g.missing.length ? "Check for missing or unclassified files in the project folders." : "The catalog contains each expected file type. Verify issuance separately."}</p>`
       : "<p>No file types are required by this checklist.</p>"}
      ${notes(g.issues)}
    </div>
    <div class="pwFiles"></div>`;
  }

  function renderLinks(d) {
    const list = (members, suggested) => members.map((item,i) => `
      <div class="pwLink">
        <div>
          <button type="button" class="text" data-doc="${item.id}">${esc(item.title || "Document " + item.id)}</button>
          <small>${esc([relation[item.kind] || item.kind, item.reason].filter(Boolean).join(" · "))}</small>
        </div>
        <button type="button" class="secondary" data-${suggested ? "confirm" : "unlink"}="${i}">${suggested ? "Confirm link" : "Unlink"}</button>
      </div>`).join("");
    return `<details class="pwRelations">
      <summary>${icon("link")}File relationships · ${d.links.length} confirmed${d.suggestions.length ? " · " + d.suggestions.length + " suggested" : ""}</summary>
      ${d.links.length ? "<strong>Confirmed</strong>" + list(d.links,false) : ""}
      ${d.suggestions.length ? "<strong>Suggested for review</strong>" + list(d.suggestions,true) : ""}
      <button class="text" data-link-file type="button">${icon("plus")}Link another file</button>
    </details>`;
  }

  function renderDocument(d) {
    const linked = d.storage === "link";
    const canConfirm = d.available && !d.issued;
    return `<article class="pwFile">
      ${fileIcon(d)}
      <div>
        <div class="pwLine">
          <button type="button" class="pwTitle text" data-doc="${d.id}">${esc(d.title || d.filename)}</button>
          ${d.stale_issue ? '<span class="pwWarn">Issue needs review</span>' : d.issued ? '<span class="pwGood">Confirmed issued</span>' : '<span class="pwNeutral">Issue unconfirmed</span>'}
          ${!d.available ? '<span class="pwWarn">Unavailable</span>' : ""}
        </div>
        <p>${esc([d.category, docName(d), !d.doc_date && "Date unknown"].filter(Boolean).join(" · "))}</p>
        ${d.xref ? `<small>Xrefs · ${esc(d.xref)}</small>` : ""}
        ${d.evidence ? `<small>Assignment · ${esc(d.evidence)}</small>` : ""}
        ${notes(d.issues)}
        <div class="pwPath">
          ${linked && d.source_name ? `<b>${esc(d.source_name)}</b>` : ""}
          <span>${esc(linked ? d.source_path || "Linked file" : "Stored copy")}</span>
          ${d.source_path && linked ? '<button class="text" type="button" data-copy>Copy path</button>' : ""}
        </div>
        ${renderLinks(d)}
      </div>
      <div class="pwActions">
        <button type="button" class="secondary" data-doc="${d.id}">${icon("open")}Details</button>
        ${d.available ? `<a class="secondary" href="${apiBase}files/${d.version_id}">${icon("download")}Download</a>` : ""}
        ${canConfirm ? `<button type="button" class="text" data-issue="1">${d.stale_issue ? "Reconfirm issue" : "Confirm issue"}</button>` : ""}
        ${d.issued || d.stale_issue ? '<button type="button" class="text" data-issue="0">Clear issue</button>' : ""}
      </div>
    </article>`;
  }

  async function save(endpoint, payload, message) {
    await request("prior-work/" + endpoint, payload);
    if (dlg.open) await load(true, message);
  }

  function editChecklist(g, deliverables) {
    const form = formDialog("Expected files", `
      <p>${esc(project(g))} · ${esc(parcel(g))}</p>
      <p>Select the file types to check for this property and project. Clear all to skip this check.</p>
      <div class="pwChoices">${deliverables.map(item => `
        <label class="check"><input type="checkbox" name="${esc(item.key)}" ${g.expected.includes(item.key) ? "checked" : ""}>${esc(item.label)}</label>`
      ).join("")}</div>
      <label class="check pwReset"><input type="checkbox" name="defaults">Use the default checklist</label>`,
      "Save checklist", values => save("expected", {
        ...context(g), expected:values.defaults ? null : deliverables.map(d => d.key).filter(key => values[key])
      }, "Checklist saved."));
    const reset = $("[name=defaults]",form);
    reset.onchange = () => { $(".pwChoices",form).hidden = reset.checked; };
  }

  function setIssue(g, d, issued) {
    formDialog(issued ? "Confirm issued version" : "Clear issue confirmation", `
      <p>${esc(project(g))} · ${esc(parcel(g))}</p>
      <div class="pwReview"><strong>${esc(d.title)}</strong>
        <p>${esc(docName(d))} · Version ID ${d.version_id}</p>
        ${d.source_path ? `<small>${esc(d.source_path)}</small>` : ""}
      </div>
      ${issued
        ? `<p>Check this exact revision against the approved issue record. Only confirm if the project team issued this version.</p>
           <p class="notice">Other confirmed issues will remain in place. This action does not approve a plan or modify its files.</p>`
        : "<p>This removes the catalog confirmation for this file. Its contents and revision history stay in place.</p>"}`,
      issued ? "Confirm issued" : "Clear confirmation", () => save("issue", {
        document_id:d.id, version_id:d.version_id, issue_token:d.issue_token, issued
      }, issued ? "Issue confirmed." : "Issue confirmation cleared."));
  }

  function saveLink(g, d, otherId, kind, remove) {
    return save("link", {
      ...context(g), document_id:d.id, other_id:otherId, kind, remove
    }, remove ? "Link removed." : "Document link saved.");
  }

  function reviewLink(g, d, other, remove) {
    formDialog(remove ? "Remove document link" : "Confirm document link", `
      <p>${esc(project(g))} · ${esc(parcel(g))}</p>
      <div class="pwReview"><strong>${esc(relation[other.kind] || other.kind)}</strong>
        <p>${esc(docName(d))}</p><p>${esc(other.title || "Document " + other.id)}</p>
      </div>
      ${other.reason ? `<p>${esc(other.reason)}</p>` : ""}
      <p>${remove ? "This removes only the catalog link. Both documents remain available." : "Verify both files before linking. The link does not establish an issue date or revision order."}</p>`,
      remove ? "Remove link" : "Confirm link", () => saveLink(g, d, other.id, other.kind, remove));
  }

  function chooseLink(g, d) {
    const choose = formDialog("Link another file", `
      <p>${esc(project(g))} · ${esc(parcel(g))}</p>
      <div class="pwReview"><strong>${esc(docName(d))}</strong></div>
      <label>Relationship<select name="kind">${Object.entries(relation).map(([key,label]) =>
        `<option value="${key}" ${key==="related" ? "selected" : ""}>${label}</option>`).join("")}</select></label>
      <div class="pwPick"></div>
      <p>Choose files with the same format for revisions, or a DWG or DXF and its matching PDF. A link does not establish issue order.</p>`,
      "Save link", values => {
        if (!values.other) throw new Error("Choose a file to link.");
        return saveLink(g, d, Number(values.other), values.kind, false);
      });
    const box = $(".pwPick",choose), submit = $("[type=submit]",choose);
    async function selectPage(page) {
      submit.disabled = true;
      box.innerHTML = '<p role="status">Loading project files…</p>';
      try {
        const res = await projectFiles(g,page);
        if (!choose.open) return;
        const choices = res.items.filter(other => other.id !== d.id && !d.links.some(link => link.id === other.id));
        box.innerHTML = (choices.length ? `
          <label>Other file<select name="other" required>
            <option value="">Select a file</option>
            ${choices.map(item => `<option value="${item.id}">${esc(docName(item))} · #${item.id}</option>`).join("")}
          </select></label><div class="pwPickDetails"></div>` :
          "<p>No unlinked files on this page.</p>") + pager(res.page,res.limit,res.total,"Files");
        $$("[data-step]",box).forEach(b => b.onclick = () => selectPage(res.page + Number(b.dataset.step)));
        const select = $("[name=other]",box);
        if (select) {
          submit.disabled = false;
          select.onchange = () => {
            const other = choices.find(item => item.id === Number(select.value));
            $(".pwPickDetails",box).innerHTML = other ? `<small>${esc(other.source_path || other.title)}</small>
              <button type="button" class="text" data-doc="${other.id}">Review file ${icon("open")}</button>` : "";
          };
        }
      } catch(err) {
        box.innerHTML = errorBox(err) + '<button type="button" class="text">Retry</button>';
        $("button",box).onclick = () => selectPage(page);
      }
    }
    selectPage(1);
  }

  function bindDocument(el, g, d) {
    $$("[data-issue]",el).forEach(b => b.onclick = () => setIssue(g,d,b.dataset.issue === "1"));
    $$("[data-confirm]",el).forEach(b => b.onclick = () => reviewLink(g,d,d.suggestions[Number(b.dataset.confirm)],false));
    $$("[data-unlink]",el).forEach(b => b.onclick = () => reviewLink(g,d,d.links[Number(b.dataset.unlink)],true));
    $("[data-link-file]",el).onclick = () => chooseLink(g,d);
    const copyPath = $("[data-copy]",el);
    if (copyPath) copyPath.onclick = async () => {
      try {
        await navigator.clipboard.writeText(d.source_path);
        copyPath.textContent = "Copied";
      } catch {
        const selection = window.getSelection();
        selection.selectAllChildren($(".pwPath span",el));
        copyPath.textContent = "Press Ctrl+C";
      }
    };
  }

  async function files(group, g, page, scroll=false) {
    const area = $(".pwFiles",group);
    const key = groupKey(g);
    area.innerHTML = '<p class="pwLoading" role="status">Loading files…</p>';
    try {
      const res = page > 1 ? await projectFiles(g,page)
        : {items:g.documents, page:1, limit:g.documents.length || 1, total:g.total};
      if (!area.isConnected || !dlg.open) return;
      if (!res.items.length && page > 1) return files(group, g, 1, true);
      filePages.set(key,page);
      area.innerHTML = res.items.map(renderDocument).join("") + pager(res.page,res.limit,res.total,"Files");
      $$(".pwFile",area).forEach((el,i) => bindDocument(el,g,res.items[i]));
      $$("[data-step]",area).forEach(b => b.onclick = () => files(group,g,res.page + Number(b.dataset.step),true));
    } catch(err) {
      area.innerHTML = errorBox(err) + '<button class="text" type="button" data-retry>Retry</button>';
      $("[data-retry]",area).onclick = () => files(group,g,page,true);
    }
    if (scroll && dlg.open && area.isConnected) {
      area.scrollIntoView({block:"start"});
      $(".pwTitle",area)?.focus({preventScroll:true});
    }
  }

  async function load(preserve=false, message="") {
    const ticket = ++sequence;
    const groups = $$(".pwGroup",body);
    const openKeys = new Set(groups.filter(g => g.open).map(g => g.dataset.key));
    const panel = $(".pwScroll",dlg);
    const offset = preserve ? panel.scrollTop : 0;
    if (!preserve) filePages.clear();
    status.textContent = "Finding project history…";
    body.replaceChildren();
    try {
      const data = await request("prior-work?" + new URLSearchParams({...origin,...scope}));
      if (!dlg.open || ticket !== sequence) return;
      if (data.page > 1 && !data.items.length) {
        scope.page = 1;
        return load(false,message);
      }
      renderTop(data);
      status.textContent = [message, data.total
        ? plural(data.total,"project group") + (scope.scope === "nearby" ? " on nearby properties" : " on this lot")
        : scope.scope === "nearby" ? "No assigned files in this radius. Try a larger area."
        : data.nearby_total ? "No assigned files on this lot. Select Nearby to see work on other properties."
        : "No assigned files on this lot."
      ].filter(Boolean).join(" ");
      const requests = [];
      data.items.forEach((g,index) => {
        const key = groupKey(g);
        const group = document.createElement("details");
        group.className = "pwGroup";
        group.dataset.key = key;
        group.innerHTML = renderProject(g,data.deliverables);
        $("summary",group).setAttribute("aria-label", project(g) + " · " + parcel(g) + " · " + plural(g.total,"file"));
        $("[data-edit-list]",group).onclick = () => editChecklist(g,data.deliverables);
        $("[data-property]",group).onclick = e => {
          if (e.currentTarget.hash === location.hash) $$("dialog[open]").reverse().forEach(el => el.close());
        };
        body.append(group);
        // Initial page data is embedded, so collapsed projects don't need an additional request.
        group.open = preserve && groups.length ? openKeys.has(key) : index === 0;
        if (group.open) requests.push(files(group,g,filePages.get(key) || 1));
        group.ontoggle = () => {
          if (group.open && !$(".pwFiles",group).hasChildNodes()) files(group,g,filePages.get(key) || 1);
        };
      });
      const paging = document.createElement("div");
      paging.innerHTML = pager(data.page,data.limit,data.total,"Project groups");
      $$("[data-step]",paging).forEach(b => b.onclick = () => {
        scope.page = data.page + Number(b.dataset.step);
        load();
      });
      body.append(paging);
      await Promise.all(requests);
      if (dlg.open && sequence === ticket) {
        panel.scrollTop = offset;
        if (!preserve) dlg.scrollTop = 0;
      }
    } catch(err) {
      if (!dlg.open || ticket !== sequence) return;
      status.textContent = message;
      body.innerHTML = errorBox(err) + '<button class="secondary" data-retry type="button">Try again</button>';
      $("[data-retry]",body).onclick = () => load();
    }
  }
  load();
}
