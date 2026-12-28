"use strict";

// Personal preferences stay on the staff server. File data lives only in the current view.
const staffDesk = (() => {
  let active = false;
  let prefs = [];
  let tray = "";
  let prefsError = "";
  let listRequest;
  let exportRequest;
  let currentHits = [];
  const node = (tag, css, text) => {
    const el = document.createElement(tag);
    if (css) el.className = css;
    if (text != null) el.textContent = text;
    return el;
  };
  const button = (title, click, css = "text") => {
    const el = node("button", css, title);
    el.type = "button";
    el.addEventListener("click", click);
    return el;
  };
  const count = (n, label) => n + " " + label + (n === 1 ? "" : "s");
  const error = err => node("p", "error", err.message);
  const locationName = file => [file.address, file.county, file.parcel && "Parcel " + file.parcel]
    .filter(Boolean).join(" · ") || "Linked property";
  const queryName = item => (item.project ? "Project " : "Search for ") + "“" + item.text + "”";
  const fileName = file => file.path.split("\\").pop();
  const selectedQuery = () => ({text:lastQuery, project:projectMode});

  async function post(path, data, signal) {
    let res;
    try {
      res = await fetch(path, {method:"POST", headers:{"X-Sitefile":"1","Content-Type":"application/json"},
        credentials:"same-origin", mode:"same-origin", body:JSON.stringify(data), signal});
    } catch {
      throw new Error("Connection lost. Try again.");
    }
    if ([401,403,404].includes(res.status)) throw new Error("Unavailable to this Windows account. Refresh the search or contact IT.");
    if (res.status === 409) throw new Error("Check for a duplicate name or remove an unused search or watch. You can keep up to 60 in total.");
    if (!res.ok || res.redirected) throw new Error("Could not complete this request. Refresh and try again.");
    if (res.status === 204) return;
    if (path === "export") return res;
    try { return await res.json(); }
    catch { throw new Error("Unexpected response. Refresh and sign in again."); }
  }

  function dialog(title, wide = false) {
    const dlg = node("dialog", wide ? "wideReport" : "");
    dlg.setAttribute("aria-label", title);
    const head = node("div", "modalHead");
    head.append(node("h2", "", title), button("Close", () => dlg.close()));
    const body = node("div", "reportBody");
    const notice = node("div", "feedback toast");
    notice.setAttribute("role", "status");
    notice.hidden = true;
    dlg.append(head, body, notice);
    document.body.append(dlg);
    let pending;
    dlg.addEventListener("close", () => {
      pending?.abort();
      dlg.remove();
    }, {once:true});
    dlg.showModal();
    async function load(path, data, render) {
      pending?.abort();
      const req = pending = new AbortController();
      const loading = node("p", "", "Checking file access…");
      loading.setAttribute("role", "status");
      body.replaceChildren(loading);
      dlg.scrollTop = 0;
      try {
        const report = await post(path, data, req.signal);
        if (pending !== req || !dlg.open) return;
        body.replaceChildren();
        render(report);
      } catch (err) {
        if (pending === req && dlg.open) body.replaceChildren(error(err),
          button("Retry", () => load(path, data, render)));
      }
    }
    return {dlg, body, load};
  }

  function confirmAction(title, description, action, request, done, initialName) {
    const {dlg, body} = dialog(title);
    const form = node("form");
    form.append(node("p", "", description));
    let field;
    if (initialName) {
      const label = node("label", "", "Name");
      field = node("input");
      field.maxLength = 100;
      field.autocomplete = "off";
      field.required = true;
      field.value = initialName.slice(0,100);
      field.oninput = () => field.setCustomValidity("");
      label.append(field);
      form.append(label);
    }
    const submit = node("button", "primary", action);
    submit.type = "submit";
    const buttons = node("div", "buttons");
    buttons.append(button("Cancel", () => dlg.close(), "secondary"), submit);
    const problem = node("div");
    problem.setAttribute("role", "alert");
    form.append(problem, buttons);
    body.append(form);
    field?.select();
    form.onsubmit = async e => {
      e.preventDefault();
      if (submit.disabled) return;
      if (field && !field.value.trim()) {
        field.setCustomValidity("Enter a name.");
        field.reportValidity();
        return;
      }
      submit.disabled = true;
      problem.replaceChildren();
      try {
        await request(field?.value.trim());
        dlg.close();
        done();
      } catch (err) {
        problem.replaceChildren(error(err));
        submit.disabled = false;
      }
    };
  }

  function save(kind) {
    const query = selectedQuery();
    const watch = kind === "watch";
    const label = watch ? "Watch" : "Save";
    const description = queryName(query) + (watch ?
      ". Check My watches for changes to matching files from now on." : ". Reopen this search from Saved searches.");
    confirmAction(label + (query.project ? " project" : " search"), description, label,
      name => post("preferences/save", {kind, name, ...query}), () => {
        notify(watch ? "Watch added" : "Search saved");
        refreshPreferences();
      }, query.text);
  }

  function remove(item) {
    const label = item.kind === "saved" ? "saved search" : "watch";
    confirmAction("Remove " + label, "Remove “" + item.name + "” from your Windows account?", "Remove",
      () => post("preferences/delete", {id:item.id}), () => {
        notify("Removed from your account");
        refreshPreferences();
      });
  }

  async function refreshPreferences() {
    listRequest?.abort();
    const req = listRequest = new AbortController();
    prefsError = "";
    showTray(tray);
    try {
      const data = await post("preferences", {}, req.signal);
      if (listRequest === req) prefs = data;
    } catch (err) {
      if (listRequest === req) {
        prefs = [];
        prefsError = err.message;
      }
    } finally {
      if (listRequest === req) {
        listRequest = null;
        showTray(tray);
      }
    }
  }

  function showTray(kind) {
    tray = kind;
    const panel = byId("mine");
    panel.hidden = !kind;
    panel.replaceChildren();
    for (const key of ["watch","saved"]) {
      byId(key + "Menu").setAttribute("aria-expanded", String(kind === key));
      byId(key + "Count").textContent = prefsError || listRequest ? "" : prefs.filter(p => p.kind === key).length;
    }
    if (!kind) return;
    if (listRequest) return panel.append(node("p", "", "Loading…"));
    if (prefsError) return panel.append(node("p", "error", prefsError), button("Retry", refreshPreferences));
    const records = prefs.filter(p => p.kind === kind);
    const intro = node("div","trayHead");
    const help = kind === "saved" ? "Run a saved search with your current file access." :
      "Check for document changes since your last acknowledgment.";
    const hint = kind === "saved" ? "Choose Save search after a search to keep it here." :
      "Choose Watch search after a search to track file updates.";
    intro.append(node("p", "", records.length ? help : hint), button("Refresh", refreshPreferences));
    panel.append(intro);
    for (const item of records) {
      const line = node("div", "savedRow");
      const summary = node("div");
      summary.append(node("strong","",item.name), node("small","",queryName(item)));
      const actions = node("div", "fileActions");
      const allowed = !item.project || canProject;
      if (allowed) {
        if (kind === "watch") actions.append(button("Check updates", () => alerts(item), "secondary"));
        actions.append(button("Run " + (item.project ? "project" : "search"), () => {
          input.value = item.text;
          input.setCustomValidity("");
          search(item.text, 0, item.project);
        }, kind === "saved" ? "secondary" : "text"));
      } else actions.append(node("small", "", "Engineer access required"));
      actions.append(button("Remove", () => remove(item)));
      line.append(summary, actions);
      panel.append(line);
    }
  }

  function paging(n, select) {
    const bar = node("div", "paging");
    const back = button("Previous batch", () => select(n-1), "secondary");
    const more = button("Next batch", () => select(n+1), "secondary");
    back.disabled = n === 0;
    more.disabled = n === 999;
    bar.append(back, node("span", "", "Batch " + (n+1)), more);
    const footer = node("div", "reportFooter");
    footer.append(bar, node("p","", "Each batch checks up to 60 matches. Later batches may contain accessible files even if this one is empty."));
    return footer;
  }

  function alerts(pref) {
    const {body, dlg, load} = dialog("Watch updates", true);
    const read = (n, asOf) => load("alerts", {id:pref.id, batch:n, asOf}, report => {
      const {items} = report;
      const title = node("div", "reportHead");
      const summary = node("div");
      summary.append(node("h3","",pref.name), node("p","",queryName(pref)),
        node("small","",count(items.length,"unread file") + " in this batch · Through " + localTime(report.asOf)));
      const seen = button("Mark all seen", () => {
        confirmAction("Mark all changes seen",
          "Acknowledge all batches for “" + pref.name + "” through " + localTime(report.asOf) +
          ", including files you have not viewed?", "Mark all seen",
          () => post("alerts/ack", {id:pref.id, asOf:report.asOf}), () => {
            dlg.close();
            notify("Watch marked seen");
          });
      }, "secondary");
      title.append(summary, seen);
      body.append(title, ...items.map(file => row(file,"alerts")), paging(n, next => read(next, report.asOf)));
    });
    read(0);
  }

  function preview(file) {
    const {body, load} = dialog("File details");
    load("preview", {id:file.id}, record => {
      body.append(node("h3", "", record.title || fileName(record)), node("p", "", fileName(record)));
      const fields = node("dl");
      for (const [key,value] of [
        ["Project",record.project], ["Type",record.category], ["Document date",record.date || "Unknown"],
        ["Revision",record.revision || "Unknown"], ["Current issue",record.issued ? "Confirmed" : "Unconfirmed"],
        ["Drawing references",record.xref], ["Address",record.address], ["County",record.county],
        ["Parcel",record.parcel], ["Subdivision",record.subdivision], ["Lot",record.lot],
        ["Property match",record.evidence], ["County snapshot",record.refreshed?.slice(0,10)]
      ]) {
        if (!value) continue;
        const pair = node("div");
        pair.append(node("dt","",key),node("dd","",value));
        fields.append(pair);
      }
      const path = node("code","",record.path);
      path.tabIndex = 0;
      body.append(fields, path, button("Copy path", () => copyPath(path), "secondary"));
      if (record.propertyId) {
        const panel = node("details","related");
        const note = node("textarea");
        note.setAttribute("aria-label","Reason for reporting this property link");
        note.placeholder = "Which lot should this file belong to?";
        note.maxLength = 400;
        const feedback = node("p");
        feedback.setAttribute("role","status");
        const send = button("Send to Match review", async () => {
          const text = note.value.trim();
          if (!text) { feedback.textContent = "Add a reason first."; note.focus(); return; }
          send.disabled = true;
          try {
            await post("report",{id:record.id,propertyId:record.propertyId,text});
            feedback.textContent = "Sent for review. The file link is unchanged.";
            note.disabled = true;
          } catch (e) { feedback.textContent = e.message; send.disabled = false; }
        }, "secondary");
        panel.append(node("summary","","Report wrong property"),note,send,feedback);
        body.append(panel);
      }
      if (record.links?.length) {
        const related = node("section","related");
        related.append(node("h3","","Related files"));
        for (const {kind, file} of record.links) {
          const label = kind === "drawing_pdf" ? "Drawing and PDF" : kind === "revision" ? "Revision" : "Related";
          const code = node("code", "", file.path);
          code.tabIndex = 0;
          related.append(node("strong","",file.title || fileName(file)),
            node("small","",[label, file.revision && "Rev "+file.revision, file.date,
              file.issued && "Confirmed issue"].filter(Boolean).join(" · ")),
            code, button("Copy path", () => copyPath(code), "secondary"));
        }
        body.append(related);
      }
    });
  }

  async function exportBatch() {
    const req = exportRequest = new AbortController();
    const exportButton = byId("exportCsv");
    exportButton.disabled = true;
    try {
      const res = await post("export", { ...selectedQuery(), batch }, req.signal);
      if (!res.headers.get("Content-Type")?.toLowerCase().startsWith("text/csv")) {
        throw new Error("CSV unavailable. Refresh and try again.");
      }
      const blob = await res.blob();
      if (exportRequest !== req) return;
      const url = URL.createObjectURL(blob);
      const link = node("a");
      const name = res.headers.get("Content-Disposition")?.match(/(?:filemapmd|filemap|sitefile)-window-\d+-\d+-rows\.csv/i);
      link.download = name?.[0] || "FileMapMD-batch-" + (batch + 1) + ".csv";
      link.href = url;
      document.body.append(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 30000);
      notify("CSV prepared for this batch");
    } catch (err) {
      if (exportRequest === req) notify(err.message);
    } finally {
      if (exportRequest === req) {
        exportRequest = null;
        exportButton.disabled = false;
      }
    }
  }

  const located = f => Number.isFinite(f.lat) && Number.isFinite(f.lon);
  const keyOf = f => f.propertyId || [f.county, f.parcel, f.lat, f.lon].join("|");

  function grouped(list, key) {
    const groups = new Map();
    for (const item of list) {
      const id = key(item);
      if (!groups.has(id)) groups.set(id, []);
      groups.get(id).push(item);
    }
    return groups;
  }

  // A local, north-up plot with east/west distances corrected at the center latitude.
  // Draw only the returned, access-checked points. No requests go to map providers.
  function plot(hits, anchor = null) {
    const mapped = hits.filter(located);
    const groups = grouped(mapped, keyOf);
    if (anchor && located(anchor) && !groups.has(keyOf(anchor))) groups.set(keyOf(anchor), []);
    const panel = node("section", "pointPlot");
    panel.setAttribute("aria-label", "Property locations");
    if (!groups.size) {
      panel.append(node("p","", "No coordinates available in this batch."));
      return panel;
    }
    const points = [...groups].map(([key, list]) => ({
      file:list[0] || anchor, list, selected:anchor && keyOf(anchor) === key
    }));
    const svg = (tag, attrs) => {
      const el = document.createElementNS("http://www.w3.org/2000/svg", tag);
      for (const [k, value] of Object.entries(attrs)) el.setAttribute(k, value);
      return el;
    };
    const graphic = svg("svg", {viewBox:"0 0 560 260", "aria-hidden":"true"});
    const max = field => Math.max(...points.map(p => p.file[field]));
    const min = field => Math.min(...points.map(p => p.file[field]));
    const lat = (min("lat") + max("lat")) / 2;
    const lon = (min("lon") + max("lon")) / 2;
    const cos = Math.cos(lat * Math.PI / 180);
    const scale = Math.min(480 / Math.max((max("lon") - min("lon")) * cos, .001),
      176 / Math.max(max("lat") - min("lat"), .001));
    for (let x = 0; x < 560; x += 32) graphic.append(svg("line",{x1:x,x2:x,y1:0,y2:260}));
    for (let y = 0; y < 260; y += 32) graphic.append(svg("line",{x1:0,x2:560,y1:y,y2:y}));
    const scaleFt = scale / 364800;
    const unit = 10 ** Math.floor(Math.log10(110 / scaleFt));
    const length = unit * [5,2,1].find(n => n * unit * scaleFt <= 110);
    const legend = svg("text", {x:16,y:238});
    legend.textContent = "≈ " + length.toLocaleString() + " ft";
    const north = svg("text", {x:530,y:24});
    north.textContent = "↑ N";
    graphic.append(legend,north,svg("path",{d:"M16 242v5h"+length*scaleFt+"v-5"}));

    const side = node("div", "pointList");
    side.append(node("strong", "", count(groups.size,"lot") + (anchor ? " including selected lot" : " in this batch")),
      node("small","",count(mapped.length, "file") + " located · County points for reference only"));
    const choices = node("div", "points");
    const tools = node("div", "pointActions");
    const choose = i => {
      for (const [index, p] of points.entries()) {
        p.btn.setAttribute("aria-pressed", String(index === i));
        p.pin.classList.toggle("marked", index === i);
      }
      graphic.append(points[i].pin);
      points[i].btn.focus({preventScroll:true});
      choices.scrollTop = points[i].btn.offsetTop;
      if (anchor) return;
      const point = points[i];
      tools.replaceChildren(button("Go to first file", () => {
        const target = files.children[hits.indexOf(point.file)];
        if (!target) return;
        target.tabIndex = -1;
        target.focus();
        target.scrollIntoView({block:"center"});
      }));
      if (canProject && point.file.propertyId)
        tools.append(button("Prior work", () => nearby(point.file), "secondary"));
    };
    points.forEach((p, i) => {
      const x = 280 + (p.file.lon - lon) * cos * scale;
      const y = 130 - (p.file.lat - lat) * scale;
      const name = (p.selected ? "Selected lot · " : "") + locationName(p.file);
      const pin = p.pin = svg("g",{transform:"translate("+x+" "+y+")"});
      const title = svg("title",{});
      title.textContent = name;
      const number = svg("text", {x:0, y:4, "text-anchor":"middle"});
      number.textContent = i+1;
      pin.append(title,svg("circle",{cx:0,cy:0,r:12}),number);
      pin.addEventListener("click", () => choose(i));
      graphic.append(pin);
      const btn = p.btn = button("", () => choose(i), "place");
      btn.setAttribute("aria-pressed", "false");
      const desc = node("span", "", name);
      const jobs = [...new Set(p.list.map(f => f.project).filter(Boolean))];
      desc.append(node("small", "", [count(p.list.length,"file"),...jobs].join(" · ")));
      btn.append(node("b","",i+1), desc);
      choices.append(btn);
    });
    side.append(choices, tools);
    const selected = points.find(p => p.selected);
    if (selected) {
      graphic.append(selected.pin);
      selected.pin.classList.add("marked");
      selected.btn.setAttribute("aria-pressed","true");
    }
    panel.append(graphic,side);
    return panel;
  }

  function checklist(list) {
    const result = node("div", "checklist");
    const spec = list[0].expected;
    const categories = [
      ["survey","Survey or plat", f => ["Boundary survey","Subdivision plat"].includes(f.category)],
      ["house","House location", f => f.category === "House location"],
      ["site","Site plan", f => f.category === "Site plan"],
      ["permit","Permit PDF", f => f.category === "Permit" && f.format === "PDF"],
      ["drawing","Drawing", f => /\.(dwg|dxf)$/i.test(f.path)]
    ];
    for (const [key, name, match] of categories) {
      if (spec && !spec.includes(key)) continue;
      const found = list.filter(match);
      const confirmed = found.filter(f => f.issued).length;
      const label = confirmed > 1 ? "Check revisions" : confirmed ? "Issued" :
        found.length ? "Unconfirmed" : "Not in batch";
      result.append(node("span",confirmed === 1 ? "issued" : "",name + " · " + label));
    }
    return result;
  }

  function projects(items, selected) {
    const region = node("section", "workGroup");
    const title = selected ? "Selected lot" : "Nearby lots";
    region.append(node("h3", "", title + " · " + count(items.length, "file") + " in this batch"));
    for (const records of grouped(items, keyOf).values()) {
      const f = records[0];
      const distance = !selected && f.distanceFt != null ? " · " + f.distanceFt.toLocaleString() + " ft" : "";
      region.append(node("h4", "", locationName(f) + distance));
      for (const list of grouped(records, r => r.project.trim().toLowerCase()).values()) {
        const box = node("details","job");
        box.open = selected;
        const project = list[0].project;
        const heading = node("summary");
        heading.append(node("strong","", (project ? "Project " + project : "No assigned project") +
          " · " + count(list.length,"file")));
        if (project) heading.append(checklist(list));
        box.append(heading,...list.map(item => row(item,"nearby")));
        region.append(box);
      }
    }
    return region;
  }

  function nearby(file) {
    const {body, load} = dialog("Prior work near this lot", true);
    let radiusFt = 1000;
    const read = n => load("nearby", {id:file.id,radiusFt,batch:n}, ({anchor,items}) => {
      const header = node("div","reportHead");
      const summary = node("div");
      summary.append(node("h3","",locationName(anchor)),
        node("p","",[anchor.subdivision,anchor.lot && "Lot "+anchor.lot].filter(Boolean).join(" · ")));
      header.append(summary);
      if (located(anchor)) {
        const radius = node("select", "secondary");
        radius.setAttribute("aria-label","Nearby radius");
        for (const ft of [250,500,1000,2640,5280,13200,26400]) {
          const label = ft >= 2640 ? ft/5280+" mi" : ft.toLocaleString()+" ft";
          radius.append(new Option(label, ft, false, ft === radiusFt));
        }
        radius.onchange = () => {radiusFt = Number(radius.value);read(0);};
        header.append(radius);
      } else summary.append(node("small", "", "No coordinates available. Only this property can be checked."));
      body.append(header);
      if (located(anchor)) body.append(plot(items, anchor));
      body.append(node("p", "coverageHint",
        "Checks cover files you can read in this batch. Review other batches and the original documents before deciding a deliverable is missing."),
        projects(items.filter(f => f.selected), true));
      if (located(anchor)) body.append(projects(items.filter(f => !f.selected), false));
      body.append(paging(n, read));
    });
    read(0);
  }

  function decorate(entry, file, context) {
    if (!active || !file.id) return;
    const details = node("div","fileFacts");
    if (file.issued) details.append(node("span","issued","Confirmed issue"));
    details.append(node("small", "", [
      file.revision ? "Rev "+file.revision : "Revision unknown", file.date || "Date unknown",
      file.xref, context === "nearby" && file.evidence
    ].filter(Boolean).join(" · ")));
    entry.querySelector("small").after(details);
    const copy = entry.querySelector(".copy");
    const actions = node("div","fileActions");
    copy.before(actions);
    if (canProject && file.propertyId && context !== "nearby")
      actions.append(button("Prior work", () => nearby(file), "text workLink"));
    actions.append(button("Details", () => preview(file), "text preview"), copy);
  }

  function prepare(project) {
    if (!active) return;
    byId("exactProject").checked = project;
    exportRequest?.abort();
    exportRequest = null;
    currentHits = [];
    byId("recordMap").replaceChildren();
    byId("recordMap").hidden = true;
    byId("showMap").setAttribute("aria-expanded", "false");
    byId("resultTools").hidden = true;
    showTray("");
    for (const dlg of [...document.querySelectorAll("dialog[open]")].reverse()) dlg.close();
  }

  function render(hits) {
    if (!active) return;
    currentHits = hits;
    byId("resultTools").hidden = false;
    byId("saveSearch").textContent = projectMode ? "Save project" : "Save search";
    byId("watchSearch").textContent = projectMode ? "Watch project" : "Watch search";
    byId("showMap").disabled = !hits.some(located);
    byId("showMap").title = hits.some(located) ? "Plot accessible properties" :
      "This batch has no properties with county coordinates.";
    byId("exportCsv").disabled = !hits.length;
  }

  function init() {
    active = true;
    byId("exact").hidden = !canProject;
    byId("desk").hidden = false;
    byId("saveSearch").onclick = () => save("saved");
    byId("watchSearch").onclick = () => save("watch");
    byId("exportCsv").onclick = exportBatch;
    byId("showMap").onclick = () => {
      const host = byId("recordMap");
      host.hidden = !host.hidden;
      byId("showMap").setAttribute("aria-expanded", String(!host.hidden));
      if (!host.hidden) host.replaceChildren(plot(currentHits));
    };
    for (const kind of ["watch","saved"]) {
      byId(kind + "Menu").onclick = () => showTray(tray === kind ? "" : kind);
    }
    refreshPreferences();
  }

  return {init, render, prepare, decorate};
})();
