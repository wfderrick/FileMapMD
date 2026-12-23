"use strict";

// The operator sees a path only while confirming a new folder. Reports are aggregates.
function pilotReport(report) {
  const {first:a,repeat:b}=report;
  const n=value=>value==null?"—":value.toLocaleString(undefined,{maximumFractionDigits:1});
  const elapsed=ms=>ms>=1000?(ms/1000).toFixed(2)+" s":n(ms)+" ms";
  const limits={file_limit:"file",entry_limit:"directory entry",folder_limit:"folder",
    depth_limit:"folder depth",time_limit:"time"};
  const notes=[];
  for(const [pass,label] of [[a,"First scan"],[b,"Rescan"]]){
    if(pass.truncated)notes.push(`${label} reached the ${limits[pass.reason]} limit.`);
  }
  if(a.errors+b.errors)notes.push("Check folder permissions, filenames and network access before retrying.");
  if(!report.complete)notes.push("Use a smaller project to compare missing files.");
  else if(!a.scanned&&!b.scanned)notes.push("No eligible files. Check the folder and file filters.");
  else if(b.created||b.updated||b.missing)notes.push("Files changed between scans. Check for project edits or moves.");
  else notes.push("The rescan found the same files and added no new records.");
  if(a.long_paths||b.long_paths)notes.push("Test the longest paths in Windows and Civil 3D.");
  const warn=!report.complete||!a.scanned||!b.scanned||a.long_paths||b.long_paths||b.created||b.updated||b.missing;
  const rows=[
    ["Files scanned","scanned"],["Elapsed time","elapsed_ms",elapsed],["Files per second","files_per_second"],
    ["New records","created"],["Updated","updated"],["Unchanged","unchanged"],["Missing","missing"],
    ["Skipped entries","skipped"],["Read errors","errors"]
  ];
  const categoryRows=Object.entries(a.categories).filter(([,count])=>count).sort((x,y)=>y[1]-x[1]);
  const median=report.search_ms==null?"—":(report.search_ms<0.1?"<0.1":n(report.search_ms))+" ms";
  const mode=report.mode==="sample"?"Simulated files":"Selected folder";
  const label=report.complete?"Full scan":"Partial scan";
  return `<div class="pilotHeading"><div>
      <h2>${mode}</h2><p>${esc(new Date(report.finished_at).toLocaleString())} · ${n(report.limit)} file limit${report.filtered?" · Filtered":""}</p>
      </div><span class="state ${warn?"error":"idle"}">${label}</span></div>
    <p class="${warn?"notice":"chosen"}">${esc(notes.join(" "))}</p>
    <dl class="pilotStats">
      <div><dt>First scan</dt><dd>${n(a.scanned)} <span>files</span></dd></div>
      <div><dt>Median search</dt><dd>${median}</dd></div>
      <div><dt>Temp. catalog</dt><dd>${fmtSize(report.catalog_bytes)}</dd></div>
    </dl>
    <table aria-label="Scan comparison">
      <thead><tr><th>Measurement</th><th>First scan</th><th>Rescan</th></tr></thead>
      <tbody>${rows.map(([label,key,format=n])=>`<tr><th scope="row">${label}</th><td>${format(a[key])}</td><td>${format(b[key])}</td></tr>`).join("")}</tbody>
    </table>
    <div class="pilotInventory"><h3>First scan inventory</h3>
      <p>${n(a.formats.CAD)} CAD · ${n(a.formats.PDF)} PDF · ${n(a.formats.Other)} other files</p>
      <p>${plural(a.folders,"folder")} · ${report.mode==="sample"?"Empty sample files":fmtSize(a.bytes)+" in source files"}</p>
      <p>${plural(a.duplicate_names,"repeated filename")} · ${n(a.long_paths)} paths of 260 characters or more</p>
      ${a.duplicate_names?"<small>Each full path is indexed separately, even when names repeat.</small>":""}
    </div>
    ${categoryRows.length?`<details class="pilotTypes"><summary>Document types inferred from filenames and folders</summary>
      ${categoryRows.map(([label,count])=>`<div><span>${esc(label)}</span><progress aria-hidden="true" value="${count}" max="${a.scanned}"></progress><strong>${n(count)}</strong></div>`).join("")}
    </details>`:""}
    <div class="pilotFooter">
      <small>Temporary SQLite · ${report.search_runs?n(report.search_runs)+" local searches":"No search timing"}.
        Measure the server and network separately.</small>
      <div><a class="text" download href="${apiBase}pilot/report?run=${encodeURIComponent(report.finished_at)}">${icon("download")}Save JSON</a>
        <button class="secondary" id="printPilot">Print report</button></div>
    </div>`;
}

function pilotSetup() {
  return `<div class="pilotPanel pilotIntro">
    <h2>What the pilot checks</h2>
    <ol>
      <li><span class="tile">${icon("folder")}</span><div><h3>Inventory the folder</h3>
        <p>Count CAD files, PDFs and other formats. Flag long paths and repeated filenames across projects.</p></div></li>
      <li><span class="tile">${icon("refresh")}</span><div><h3>Compare two scans</h3>
        <p>Measure indexing speed and check how many files were added, updated or unchanged on the second pass.</p></div></li>
      <li><span class="tile">${icon("search")}</span><div><h3>Time local searches</h3>
        <p>Search the temporary catalog and save a report with counts and timings. Filenames and folder paths stay out of the report.</p></div></li>
    </ol>
    <p class="pilotFootnote">FileMapMD removes the temporary catalog after the test. The last five reports are available until you stop the server.</p>
  </div>`;
}

function pilotForm() {
  return `<form id="pilotForm" class="pilotPanel">
    <h2>Run a pilot</h2>
    <p>Try two scans without adding files or sources to the library.</p>
    <fieldset id="pilotFields" disabled>
      ${demo?"":`<div class="pilotSwitch" role="group" aria-label="Pilot input">
        <button type="button" data-mode="sample" aria-pressed="true">${icon("sample")}Simulated files</button>
        <button type="button" data-mode="folder" aria-pressed="false">${icon("folder")}Project folder</button>
      </div>`}
      <p id="sampleHint">Generate temporary, empty files with fictional project names and several folder layouts.</p>
      <div id="folderOptions" hidden>
        <button type="button" class="secondary" id="pilotChoose">${icon("folder")}Choose folder</button>
        <p id="pilotPath">Select a small project on this computer or a network share.</p>
        <details><summary>File and folder filters</summary>
          <label>File extensions<input name="extensions" placeholder="All supported types" maxlength="4096"></label>
          <label>Skip folders named<input name="exclude" placeholder="Temp, Superseded" maxlength="4096"></label>
          <small>Separate entries with commas. Folder names apply at every level.</small>
        </details>
        ${recognitionFields()}
      </div>
      <label><span id="pilotLimitLabel">Sample files</span>
        <input name="limit" type="number" required min="100" max="10000" step="1" value="1000" aria-describedby="limitHint">
      </label>
      <small id="limitHint">Choose 100 to 10,000 files per scan.</small>
      <button class="primary" id="pilotRun" type="submit">${icon("play")}Run pilot</button>
    </fieldset>
    <div class="error" id="pilotError" role="alert" hidden></div>
    <p class="pilotFootnote">The pilot reads file metadata only. Original files and Civil 3D references stay in place.</p>
  </form>`;
}

async function pilotPage(page) {
  ++sourceRequest;
  $("#backend").textContent="Temporary SQLite";
  const body=$("#sourceBody");
  body.innerHTML=`<div class="pilotGrid">${pilotForm()}<div id="pilotResults">
    <p class="scanCaption">Loading reports…</p></div></div>`;
  const form=$("#pilotForm",body), fields=$("#pilotFields",form), results=$("#pilotResults",body);
  bindRecognition(form);
  const error=$("#pilotError",form), submit=$("#pilotRun",form), path=$("#pilotPath",form);
  const active=()=>body.isConnected&&location.hash==="#pilot";
  let mode="sample", selection=null, reports=[], selected=0, requestKey=0;

  function message(text="") {
    error.hidden=!text;
    error.textContent=text;
  }
  function setMode(next) {
    mode=next;
    const folder=mode==="folder";
    $$("[data-mode]",form).forEach(button=>button.setAttribute("aria-pressed",String(button.dataset.mode===mode)));
    $("#sampleHint",form).hidden=folder;
    $("#folderOptions",form).hidden=!folder;
    $("#pilotLimitLabel",form).textContent=folder?"Maximum files per scan":"Sample files";
    submit.disabled=folder&&!selection;
    message();
  }
  function showReports() {
    if(!reports.length){results.innerHTML=pilotSetup();return;}
    const report=reports[selected];
    results.innerHTML=`<section class="pilotPanel pilotReport">
      ${reports.length>1?`<select id="recentPilots" aria-label="Recent pilot reports">
        ${reports.map((r,i)=>`<option value="${i}" ${selected===i?"selected":""}>${i?"Earlier":"Latest"} · ${r.mode==="sample"?"Simulated":"Folder"} · ${plural(r.first.scanned,"file")} · ${esc(new Date(r.finished_at).toLocaleTimeString())}</option>`).join("")}
        </select>`:""}
      ${pilotReport(report)}</section>
      <small class="pilotRetention">Save a report to keep it. FileMapMD holds up to five reports until the server stops.</small>`;
    const recent=$("#recentPilots",results);
    if(recent)recent.onchange=()=>{
      selected=+recent.value;showReports();$("#recentPilots",results).focus();
    };
    $("#printPilot",results).onclick=()=>window.print();
  }
  function running(status) {
    const p=status.progress, stopping=status.state==="stopping";
    const showCount=p.stage!=="search"&&(p.stage!=="prepare"||status.mode==="sample");
    const title={prepare:status.mode==="sample"?"Preparing simulated files":"Checking folder access",
      first:"First scan",repeat:"Rescanning files",search:"Timing searches"};
    if(!$("#pilotProgress",results)){
      results.innerHTML=`<div class="pilotPanel pilotRunning">
        <span class="state running">${status.mode==="sample"?"Simulated files":"Project folder"}</span>
        <h2 id="pilotStage" role="status"></h2>
        <progress id="pilotProgress" aria-label="Files processed in current step"></progress>
        <p id="pilotCount"></p>
        <button class="secondary" id="pilotCancel">Cancel pilot</button></div>`;
    }
    $("#pilotStage",results).textContent=stopping?"Stopping pilot…":title[p.stage];
    const bar=$("#pilotProgress",results);
    bar.max=p.limit;
    if(showCount&&!stopping)bar.value=p.scanned;
    else bar.removeAttribute("value");
    $("#pilotCount",results).textContent=stopping?"Waiting for the current operation and cleanup to finish.":
      showCount?plural(p.scanned,"file")+" · "+p.limit.toLocaleString()+" file limit"+(p.errors?" · "+plural(p.errors,"error"):""):
      "This step may take a moment.";
    const cancel=$("#pilotCancel",results);
    cancel.disabled=stopping;
    cancel.onclick=async()=>{
      cancel.disabled=true;
      try {await request("pilot/cancel",{id:status.id});}
      catch(e){toast(e.message);}
      if(active())await poll();
    };
  }
  async function poll() {
    clearTimeout(sourceTimer);
    const key=++requestKey;
    try {
      const status=await request("pilot");
      if(!active()||key!==requestKey)return;
      const busy=["running","stopping"].includes(status.state);
      fields.disabled=busy;
      if(busy){
        running(status);
        sourceTimer=setTimeout(poll,600);
      }else{
        if(status.state==="failed")message(status.error);
        if(status.state==="cancelled")message("Pilot cancelled. No new report was saved.");
        reports=status.reports;selected=0;
        showReports();
      }
    }catch(e){
      if(!active()||key!==requestKey)return;
      fields.disabled=true;
      results.innerHTML=`<div class="empty"><p>${esc(e.message)}</p><button class="secondary" data-refresh>Retry</button></div>`;
    }
  }
  page.onclick=async event=>{
    const button=event.target.closest("button");
    if(!button||button.disabled)return;
    if(button.dataset.mode)setMode(button.dataset.mode);
    if("refresh" in button.dataset){message();return poll();}
    if(button.id==="pilotChoose"){
      message();
      selection=null;
      fields.disabled=true;
      path.textContent="Choose a folder on the computer running FileMapMD…";
      try{
        const chosen=await request("pilot/choose",{});
        if(!chosen.cancelled)selection=chosen;
      }catch(e){message(e.message);}
      finally{
        fields.disabled=false;
        path.textContent=selection?selection.root:"No folder selected.";
        submit.disabled=!selection;
      }
    }
  };
  form.onsubmit=async event=>{
    event.preventDefault();
    if(fields.disabled||submit.disabled)return;
    const data={mode,limit:Number(form.elements.limit.value)};
    if(mode==="folder"){
      data.token=selection.token;
      data.extensions=form.elements.extensions.value;
      data.exclude=form.elements.exclude.value;
      for(const key of ["layout","project_prefix","aliases"])data[key]=form.elements[key].value;
    }
    fields.disabled=true;
    message();
    try{
      await request("pilot/start",data);
      if(!active())return;
      selection=null;
      path.textContent="Choose a folder for each new pilot.";
      submit.disabled=mode==="folder";
      await poll();
    }catch(e){message(e.message);fields.disabled=false;}
  };
  await poll();
}
