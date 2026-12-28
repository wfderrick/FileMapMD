"use strict";
// Operator-only controls. Shared icons, dialogs, and HTTP helpers live in app.js.
let sourceTimer, sourceRequest=0, reviewPage=1, currentSources=[], sourcesFetchedAt=0, reviewFilter={confidence:"",source_id:"",q:""}, historyFilter={q:"",operator:"",include_reversed:false,page:1}, historyTimer=null;
const scanDate = iso => iso ? new Date(iso).toLocaleString(undefined,
  {month:"short",day:"numeric",hour:"numeric",minute:"2-digit"}) : "—";
const statusText = {queued:"Queued",running:"Scanning",idle:"Scan complete",paused:"Paused",
  offline:"Offline",disabled:"Disabled",error:"Needs review"};

function sourceForm(source) {
  const editing=!!source.id;
  const el=formDialog(editing?"Edit source":"Connect a source",
    '<div class="chosen sourceRoot">'+icon("folder")+esc(source.root)+'</div>'+
    input("Source name","name",source,"Survey archive",160)+
    '<div class="formgrid">'+
    input("Rescan every (minutes)","interval_minutes",source,"0","5","number")+
    input("Delay per file (ms)","throttle_ms",source,"0","5","number")+'</div>'+
    '<p>Use 0 minutes for manual scans. A delay can reduce traffic on busy drives.</p>'+
    input("File extensions","extensions",source,"All supported types",4096)+
    input("Skip folders named","exclude",source,"e.g. Backups, Superseded",4096)+
    '<p>Separate entries with commas. Enter extensions such as dwg, dxf, pdf. Folder names apply at every level.</p>'+
    recognitionFields(source)+
    '<div class="notice">'+(editing?"Rule changes affect future scans. Previously indexed files stay in the catalog.":
      "FileMapMD will index filenames and paths in this folder and its subfolders. Originals stay in place.")+'</div>',
    editing?"Save settings":"Start indexing",async data=>{
      if(!editing) data.token=source.token;
      await request(editing?"sources/"+source.id+"/settings":"sources",data);
      toast(editing?"Settings saved":"Source connected");
      if(location.hash==="#sources") await loadSources(true);
      else location.hash="#sources";
    });
  bindRecognition(el);
  for(const [id,maximum] of [["interval_minutes",10080],["throttle_ms",10000]]) {
    const field=$('[name="'+id+'"]',el);
    field.min=0;field.max=maximum;field.step=1;
    if(!field.value)field.value=0;
    field.required=true;
  }
  $('[name="name"]',el).required=true;
}

async function chooseSource() {
  if(demo)return;
  const btn=$("#add");
  btn.disabled=true;
  try {
    const source=await request("sources/choose",{});
    if(!source.cancelled&&section==="sources")sourceForm(source);
  } catch(e){toast(e.message);}
  finally {btn.disabled=false;}
}

function scanPerformance(s) {
  if(!s.started_at||!s.finished_at)return "";
  const ms=Date.parse(s.finished_at)-Date.parse(s.started_at);
  if(!(ms>0))return "";
  const elapsed=ms<1000?ms+" ms":ms<60000?(ms/1000).toFixed(1)+" s":
    Math.floor(ms/60000)+" min "+Math.floor(ms%60000/1000)+" s";
  const speed=(s.scanned*1000/ms).toLocaleString(undefined,{maximumFractionDigits:1});
  return '<small>'+elapsed+' · '+speed+' files/s · '+s.unchanged.toLocaleString()+
    ' unchanged · '+s.skipped.toLocaleString()+' skipped</small>';
}

function sourceCard(s) {
  const scan=s.state==="running"||s.state==="queued";
  const action=s.state==="disabled"?"enable":s.state==="paused"?"resume":scan?"pause":"scan";
  const label={scan:"Scan now",resume:"Resume",pause:"Pause",enable:"Enable"}[action];
  const controls='<button class="secondary" data-command="'+action+'">'+icon(action==="pause"?"pause":action==="scan"?"refresh":"play")+label+'</button>'+
    '<button class="secondary" data-command="edit">'+icon("filter")+'Settings</button>'+
    (s.enabled?'<button class="text disable" data-command="disable">Disable</button>':"");
  const statistics=[["Cataloged",s.total],["Scanned",s.scanned],["New",s.created],["Updated",s.updated],
    ["Missing",s.missing],["Errors",s.errors]];
  const next=s.state==="disabled"||s.state==="paused"?"":s.next_scan_at?"Next scan "+scanDate(s.next_scan_at):
    s.interval_minutes?"Every "+s.interval_minutes+" min":"Manual scans";
  const path=demo?"Sample folders / "+s.root.split(/[\\/]/).pop():s.root;
  return '<article class="sourceCard" data-id="'+s.id+'"><div class="sourceTitle"><span class="tile">'+icon("server")+'</span>'+
    '<div class="sourceInfo"><h3>'+esc(s.name)+'</h3><p>'+esc(path)+'</p></div>'+
    '<span class="state '+esc(s.state)+'">'+esc(statusText[s.state]||s.state)+'</span></div>'+
    '<dl>'+statistics.map(([label,value])=>'<div class="'+(value?"":"zero")+(label==="Errors"&&value?" alert":"")+(label==="Missing"&&value?" warn":"")+'"><dt>'+label+'</dt><dd>'+value.toLocaleString()+'</dd></div>').join("")+'</dl>'+
    '<div class="scanInfo">'+(s.state==="running"?'<progress aria-label="Scanning"></progress><p>'+esc(s.current_path||"Reading folders…")+'</p>':
      '<p>'+(s.finished_at?"Last run "+scanDate(s.finished_at):"No completed scans")+(next?" · "+next:"")+'</p>')+
    scanPerformance(s)+'<small>'+esc(s.extensions.length?s.extensions.map(x=>x.toUpperCase()).join(", "):"All supported types")+
    (s.exclude.length?" · Skipping "+esc(s.exclude.join(", ")):"")+
    (s.throttle_ms?" · "+s.throttle_ms+" ms per file":"")+'</small>'+
    (s.error?'<p class="error">'+esc(s.error)+'</p>':"")+'</div>'+
    '<div class="sourceTools">'+controls+'<a href="#source/'+s.id+'" class="text">Files '+icon("right")+'</a></div></article>';
}

function reviewRow(row) {
  const path=demo?row.source_path.split(/[\\/]/).slice(-3).join(" / "):row.source_path;
  return '<article class="reviewRow" data-document="'+row.document_id+'" data-property="'+row.property_id+'" data-updated="'+esc(row.property_updated)+'" data-confidence="'+esc(row.confidence)+'" data-reason="'+esc(row.reason)+'">'+
    '<div class="reviewFile"><input type="checkbox" data-pick aria-label="Select '+esc(row.title+" for "+propLabel(row))+'"><div><button class="text" data-doc="'+row.document_id+'">'+icon("file")+esc(row.title)+'</button><small>'+esc(path)+'</small></div></div>'+
    '<div><a class="address" href="#property/'+row.property_id+'"><strong>'+esc(propLabel(row))+'</strong></a>'+
    '<small>'+esc(row.reason)+'</small></div>'+
    '<span class="tag '+(row.confidence==="High"?"t0":"t4")+'">'+esc(row.confidence)+'</span>'+
    '<div class="reviewTools"><button class="secondary" data-decision="dismiss">Dismiss</button>'+
    '<button class="primary" data-decision="accept">'+icon("check")+'Assign</button></div></article>';
}

let groupMode="folder";
function countyReviewRow(row) {
  const path=demo?row.source_path.split(/[\\/]/).slice(-3).join(" / "):row.source_path;
  const label=row.address||"Parcel "+row.parcel_id;
  const meta=[row.county,row.parcel_id,row.subdivision,row.lot&&"Lot "+row.lot].filter(Boolean).join(" · ");
  return '<article class="reviewRow countyReviewRow" data-county-doc="'+row.document_id+'" data-county-slug="'+esc(row.county_slug)+'" data-parcel-id="'+esc(row.parcel_id)+'">'+
    '<div class="reviewFile"><input type="checkbox" data-county-pick aria-label="Select '+esc(row.title+" for "+label)+'"><div><button class="text" data-doc="'+row.document_id+'">'+icon("file")+esc(row.title)+'</button><small>'+esc(path)+'</small></div></div>'+
    '<div><a class="address" href="#map/'+esc(row.county_slug)+'/'+esc(row.parcel_id)+'"><strong>'+esc(label)+'</strong></a>'+
    '<small>'+esc(meta)+' · '+esc(row.reason)+'</small></div>'+
    '<span class="tag '+(row.confidence==="High"?"t0":"t4")+'">'+esc(row.confidence)+' · County</span>'+
    '<div class="reviewTools"><button class="secondary" data-county-decision="dismiss">Dismiss</button>'+
    '<button class="primary" data-county-decision="accept">'+icon("check")+'Assign</button></div></article>';
}
function autoAssignPanel(settings={}) {
  if(demo) return "";
  return `<details class="autoAssignBox"${settings.auto_assign_exact||settings.auto_assign_project?" open":""}>
    <summary>Auto-assign rules (optional)</summary>
    <div class="autoAssignOpts">
      <label><input type="checkbox" data-auto-setting="auto_assign_exact"${settings.auto_assign_exact?" checked":""}>Auto-assign exact MD tax accounts (e.g. 05-01-100001)</label>
      <label><input type="checkbox" data-auto-setting="auto_assign_project"${settings.auto_assign_project?" checked":""}>Auto-assign files sharing a confirmed project number</label>
    </div>
  </details>`;
}
function countyBulkControls(total) {
  return `<div class="bulkTools">
    <label><input type="checkbox" data-county-page-all> Select page</label>
    <span role="status" id="countySelCount">0 selected</span>
    <button type="button" class="secondary" data-county-bulk="dismiss" disabled>Dismiss selected</button>
    <button type="button" class="primary" data-county-bulk="accept" disabled>${icon("check")}Assign selected</button>
    ${demo?"":`<button type="button" class="secondary" data-county-accept-high>${icon("check")}Review High matches</button>`}
  </div>`;
}
function updateCountySelection(body, target) {
  const all=$("[data-county-page-all]",body);
  if(!all) return;
  const boxes=$$("[data-county-pick]",body);
  if(target===all) boxes.forEach(b=>b.checked=all.checked);
  const selected=boxes.filter(b=>b.checked);
  all.checked=selected.length>0 && selected.length===boxes.length;
  all.indeterminate=selected.length>0 && !all.checked;
  const conflict=new Set(selected.map(b=>b.closest("[data-county-doc]").dataset.countyDoc)).size!==selected.length;
  const label=$("#countySelCount",body);
  if(label) label.textContent=conflict?"Choose one parcel per file":selected.length+" selected";
  $$("[data-county-bulk]",body).forEach(b=>b.disabled=!selected.length||(conflict&&b.dataset.countyBulk==="accept"));
}
function openGroupAssignDialog(mode, row) {
  const {groupKey, groupCount, totalCount, preview, allPreview}=row.dataset;
  const filters={q:reviewFilter.q.trim(),source_id:reviewFilter.source_id};
  const dlg=modal("Assign files",`<div class="detail"><p>${esc(groupKey)}</p>
    <label>Files to assign<select data-scope>
      <option value="matching">Matching files (${groupCount})</option>
      ${groupCount!==totalCount?`<option value="all">Entire ${mode}, including filtered files (${totalCount})</option>`:""}
    </select></label>
    <div class="mapAssignBar"><input type="search" data-grp-q placeholder="Find a property or county parcel" maxlength="160"></div>
    <div data-grp-list class="mapDocs"></div></div>`);
  async function assign(target,label) {
    const scope=$("[data-scope]",dlg).value, all=scope==="all";
    if (!confirm(`Assign ${all?totalCount:groupCount} files to ${label}?`)) return;
    const res=await request("matches/groups/assign",{...filters,mode,group_key:groupKey,...target,
      scope,preview:all?allPreview:preview});
    dlg.close(); toast(`Assigned ${res.count} files`); loadSources();
  }
  const inputEl=$("[data-grp-q]",dlg), list=$("[data-grp-list]",dlg);
  let timer, seq=0;
  async function search() {
    const cur=++seq, q=inputEl.value.trim();
    try {
      const [propsRes, countyRes]=await Promise.all([
        request("properties?limit=8&q="+encodeURIComponent(q)),
        !demo && q.length>=2 ? request("counties/search?q="+encodeURIComponent(q)).catch(()=>({items:[]})) : Promise.resolve({items:[]})
      ]);
      if(cur!==seq||!dlg.open) return;
      const props=propsRes.items||[], counties=countyRes.items||[];
      if(!props.length&&!counties.length){list.innerHTML='<p class="mapMuted">No matching properties or county parcels.</p>';return;}
      list.innerHTML=props.map((p,i)=>`<button type="button" class="mapDocRow" data-gp="${i}"><span class="mapDocBadge">PROP</span><span class="mapDocText"><strong>${esc(propLabel(p))}</strong><small>${esc(p.parcel_id||"Property #"+p.id)}</small></span>${icon("plus")}</button>`).join("")+
        counties.map((c,i)=>`<button type="button" class="mapDocRow" data-gc="${i}"><span class="mapDocBadge">MD</span><span class="mapDocText"><strong>${esc(c.address||"Parcel "+c.parcel_id)}</strong><small>${esc([c.county,c.parcel_id,c.subdivision,c.lot&&"Lot "+c.lot,"adds automatically"].filter(Boolean).join(" · "))}</small></span>${icon("plus")}</button>`).join("");
      $$("[data-gp]",list).forEach(b=>b.onclick=async()=>{
        b.disabled=true;
        try {
          const p=props[+b.dataset.gp]; await assign({property_id:p.id},propLabel(p)); b.disabled=false;
        } catch(err){b.disabled=false;toast(err.message);}
      });
      $$("[data-gc]",list).forEach(b=>b.onclick=async()=>{
        const c=counties[+b.dataset.gc];b.disabled=true;
        try {
          await assign({county:c.county_slug,account:c.parcel_id},[c.county,c.parcel_id].join(" ")); b.disabled=false;
        } catch(err){b.disabled=false;toast(err.message);}
      });
    } catch(err){if(cur===seq&&dlg.open)list.innerHTML=`<p class="error">${esc(err.message)}</p>`;}
  }
  inputEl.oninput=()=>{clearTimeout(timer);timer=setTimeout(search,170);};
  search();
  inputEl.focus();
}
function openFolderAssignDialog(candidateId, folderPath, count) {
  const dlg=modal("Assign folder",
    `<div class="detail">
      <p>Link every unassigned file in <b>${esc(folderPath)}</b> to one property. Billing addresses from Ajera are not used for this assignment.</p>
      <div class="mapAssignBar"><input type="search" data-grp-q placeholder="Search properties…" maxlength="160"></div>
      <div data-grp-list class="mapDocs"><p class="mapMuted">Type an address, subdivision, lot, or tax account…</p></div>
    </div>`);
  const inputEl=$("[data-grp-q]",dlg), list=$("[data-grp-list]",dlg);
  let timer, seq=0;
  async function search() {
    const cur=++seq, q=inputEl.value.trim();
    try {
      const propsRes=await request("properties?limit=8&q="+encodeURIComponent(q));
      if(cur!==seq||!dlg.open) return;
      const props=propsRes.items||[];
      if(!props.length){list.innerHTML='<p class="mapMuted">No matching properties.</p>';return;}
      list.innerHTML=props.map((p,i)=>`<button type="button" class="mapDocRow" data-fp="${i}"><span class="mapDocBadge">PROP</span><span class="mapDocText"><strong>${esc(propLabel(p))}</strong><small>${esc(p.parcel_id||"Property #"+p.id)}</small></span>${icon("plus")}</button>`).join("");
      $$("[data-fp]",list).forEach(b=>b.onclick=async()=>{
        b.disabled=true;
        try {
          const res=await request("matches/folders",{id:candidateId,action:"accept",property_id:props[+b.dataset.fp].id});
          dlg.close();toast(`Assigned ${res.count} files in this folder`);loadSources();
        } catch(err){b.disabled=false;toast(err.message);}
      });
    } catch(err){if(cur===seq&&dlg.open)list.innerHTML=`<p class="error">${esc(err.message)}</p>`;}
  }
  inputEl.oninput=()=>{clearTimeout(timer);timer=setTimeout(search,170);};
  search();
  inputEl.focus();
}

async function refreshSourceBadges() {
  try {
    const [status, queue, countyQueue, folderQueue] = await Promise.all([
      fetchSourcesCached(),
      request("matches?limit=1"),
      request("matches/county?limit=1").catch(()=>({total:0})),
      request("matches/folders?limit=1").catch(()=>({total:0}))
    ]);
    if($("#sourceCount")) $("#sourceCount").textContent=status.items.length.toLocaleString();
    if($("#matchCount")) $("#matchCount").textContent=(queue.total+(countyQueue.total||0)+(folderQueue.total||0)).toLocaleString();
  } catch { /* Tab badges are optional status, not a blocking error. */ }
}

async function fetchSourcesCached(force=false) {
  const now=Date.now();
  if(!force && sourcesFetchedAt && now-sourcesFetchedAt<5000) {
    return {items:currentSources, backend:window._filemapBackend||"sqlite", embedded:window._filemapEmbedded??true};
  }
  const status=await request("sources");
  currentSources=status.items;
  sourcesFetchedAt=now;
  window._filemapBackend=status.backend;
  window._filemapEmbedded=status.embedded;
  return status;
}

async function loadSources(force=false) {
  if(location.hash==="#server")return deploymentPage();
  if(["#pilot","#pdf","#workflows"].includes(location.hash)||healthRoutes.includes(location.hash))return;
  clearTimeout(sourceTimer);
  const key=++sourceRequest, review=location.hash==="#review", target=$("#sourceBody");
  try {
    const [status, queue, countyQueue, links, matchSettings, groups, folderQueue, opsJobs, holdsData, historyData] = await Promise.all([
      fetchSourcesCached(force), request("matches?limit="+(review?20:1)+"&page="+(review?reviewPage:1)+(review&&reviewFilter.confidence?"&confidence="+encodeURIComponent(reviewFilter.confidence):"")+(review&&reviewFilter.source_id?"&source_id="+encodeURIComponent(reviewFilter.source_id):"")+(review&&reviewFilter.q.trim()?"&q="+encodeURIComponent(reviewFilter.q.trim()):"")), request("matches/county?limit="+(review?20:1)+"&page=1"+(review&&reviewFilter.confidence?"&confidence="+encodeURIComponent(reviewFilter.confidence):"")+(review&&reviewFilter.source_id?"&source_id="+encodeURIComponent(reviewFilter.source_id):"")+(review&&reviewFilter.q.trim()?"&q="+encodeURIComponent(reviewFilter.q.trim()):"")).catch(()=>({total:0,items:[]})), review?request("matches/links"):Promise.resolve({}),review?request("matches/settings").catch(()=>({})):Promise.resolve({}), review?request("matches/groups?limit=15&mode="+groupMode+"&source_id="+encodeURIComponent(reviewFilter.source_id||"")+(reviewFilter.q.trim()?"&q="+encodeURIComponent(reviewFilter.q.trim()):"")).catch(()=>({total:0,items:[]})):Promise.resolve({total:0,items:[]}), request("matches/folders?limit="+(review?20:1)+(review&&reviewFilter.confidence?"&confidence="+encodeURIComponent(reviewFilter.confidence):"")+(review&&reviewFilter.source_id?"&source_id="+encodeURIComponent(reviewFilter.source_id):"")+(review&&reviewFilter.q.trim()?"&q="+encodeURIComponent(reviewFilter.q.trim()):"")).catch(()=>({total:0,items:[]})),
      review?request("ops/jobs?limit=10").catch(()=>({items:[],failed:0,running:0})):Promise.resolve({items:[],failed:0,running:0}),
      request("ajera/holds").catch(()=>({total:0,items:[]})),
      review?request("matches/history?"+historyQuery()).catch(()=>({page:1,limit:20,total:0,items:[],operators:[]})):Promise.resolve({page:1,limit:20,total:0,items:[],operators:[]})
    ]);
    if(section!=="sources"||key!==sourceRequest||!target.isConnected)return;
    currentSources=status.items;
    if(review&&reviewPage>1&&!queue.items.length){reviewPage--;return loadSources();}
    $("#matchCount").textContent=(queue.total+(countyQueue.total||0)+(folderQueue.total||0)+(links.reports?.length||0)+(opsJobs.failed||0)+(holdsData.total||0)).toLocaleString();
    $("#sourceCount").textContent=status.items.length.toLocaleString();
    $("#backend").textContent=(status.backend==="sqlite"?"SQLite":"PostgreSQL")+
      (status.embedded?" · Built-in worker":" · External worker mode");
    const markup=review?linkReview(links,opsJobs,holdsData,historyData)+renderReview(queue,countyQueue,matchSettings,groups,folderQueue):renderSources(status.items);
    if(target.innerHTML!==markup) {
      const focused=document.activeElement;
      const root=focused.closest("[data-id]")?.dataset.id, cmd=focused.dataset.command;
      target.innerHTML=markup;
      if(review) bindHistoryPanel(target);
      if(root&&cmd) $('[data-id="'+root+'"] [data-command="'+cmd+'"]',target)?.focus({preventScroll:true});
    }
    if(!review)sourceTimer=setTimeout(loadSources,status.items.some(s=>["running","queued"].includes(s.state))?1800:12000);
  } catch(e) {
    if(key===sourceRequest) target.innerHTML='<div class="empty"><p>'+esc(e.message)+'</p><button data-refresh class="secondary">Retry</button></div>';
  }
}
function historyQuery() {
  const params=new URLSearchParams({page:String(historyFilter.page),limit:"20"});
  if(historyFilter.q.trim())params.set("q",historyFilter.q.trim());
  if(historyFilter.operator)params.set("operator",historyFilter.operator);
  if(historyFilter.include_reversed)params.set("include_reversed","1");
  return params.toString();
}
function renderHistoryRows(hist) {
  if(!hist.items?.length)return `<p class="scanCaption">No matching assignment batches.</p>`;
  const maxPage=Math.max(1,Math.ceil((hist.total||0)/(hist.limit||20)));
  return hist.items.map(h=>`<div class="reviewRow">
      <div><strong>${esc(h.reason)} · ${plural(h.files,"file")}</strong>
      <small>${esc(h.operator_name)} · ${esc(new Date(h.changed_at).toLocaleString())}${h.reversed_at?" · Undone":""}</small></div>
      <small>${esc((h.batch||"").slice(0,10))}</small>
      ${h.reversed_at?`<span class="state paused">Undone</span>`:`<button type="button" class="secondary" data-undo-links="${esc(h.batch)}" data-files="${h.files}">Undo batch</button>`}
    </div>`).join("")+(hist.total>hist.limit?`<div class="buttons"><button type="button" class="secondary" data-hist-page="-1" ${hist.page<=1?"disabled":""}>Previous</button><span>Page ${hist.page} of ${maxPage} (${hist.total.toLocaleString()} batches)</span><button type="button" class="secondary" data-hist-page="1" ${hist.page>=maxPage?"disabled":""}>Next</button></div>`:"");
}
function bindHistoryPanel(root) {
  const panel=$("#matchHistoryPanel",root);
  if(!panel)return;
  const list=$("#matchHistoryRows",panel);
  async function reload() {
    try{
      const hist=await request("matches/history?"+historyQuery());
      if(!list.isConnected)return;
      const opSel=$("[data-hist-op]",panel);
      if(opSel){
        const opts='<option value="">All operators</option>'+(hist.operators||[]).map(o=>`<option value="${esc(o)}" ${o===historyFilter.operator?"selected":""}>${esc(o)}</option>`).join("");
        if(opSel.innerHTML!==opts)opSel.innerHTML=opts;
      }
      list.innerHTML=renderHistoryRows(hist);
    }catch(err){list.innerHTML=`<p class="error">${esc(err.message)}</p>`;}
  }
  const qEl=$("[data-hist-q]",panel);
  if(qEl)qEl.oninput=()=>{clearTimeout(historyTimer);historyFilter.q=qEl.value;historyFilter.page=1;historyTimer=setTimeout(reload,180);};
  const opEl=$("[data-hist-op]",panel);
  if(opEl)opEl.onchange=()=>{historyFilter.operator=opEl.value;historyFilter.page=1;reload();};
  const revEl=$("[data-hist-rev]",panel);
  if(revEl)revEl.onchange=()=>{historyFilter.include_reversed=revEl.checked;historyFilter.page=1;reload();};
  panel.addEventListener("click",e=>{
    const b=e.target.closest("[data-hist-page]");
    if(!b||b.disabled)return;
    historyFilter.page=Math.max(1,historyFilter.page+Number(b.dataset.histPage));
    reload();
  });
}
function renderHoldsBlock(holdsData={total:0,items:[]}) {
  const items=holdsData.items||[];
  if(!items.length)return "";
  return `<div class="countyReviewBlock"><h3>Suspended Ajera folder holds (${items.length})</h3>
    <p class="scanCaption">These folder links were paused when the Ajera job changed. Re-link to the current property, release the hold to allow re-matching, or dismiss.</p>
    <div class="reviewRows">${items.map(h=>{
      const path=demo?String(h.folder_path).split(/[\\/]/).slice(-3).join(" / "):h.folder_path;
      const oldLabel=h.previous_address||h.previous_parcel||(h.previous_property?"Property #"+h.previous_property:"None");
      const newLabel=h.current_address||h.current_parcel||(h.current_property?"Property #"+h.current_property:"Unmatched");
      return `<article class="reviewRow" data-hold-folder="${esc(h.folder_path)}" data-hold-files="${h.file_count||0}">
        <div class="reviewFile"><div><strong>${esc(h.job_number)}${h.project_name?" · "+esc(h.project_name):""}</strong>
        <small>${esc(path)}</small><small>${plural(h.file_count||0,"eligible file")} · ${esc(h.match_basis||"No basis")}</small></div></div>
        <div><small>Was: ${esc(oldLabel)}</small><br><strong>Now: ${esc(newLabel)}</strong></div>
        <span class="state paused">Hold</span>
        <div class="reviewTools">
          <button type="button" class="secondary" data-hold-action="dismiss">Dismiss</button>
          <button type="button" class="secondary" data-hold-action="release">Release</button>
          <button type="button" class="primary" data-hold-action="relink" ${h.current_property?"":"disabled"}>Re-link</button>
        </div></article>`;
    }).join("")}</div></div>`;
}
function linkReview({reports=[],history=[],remaining=0}, opsJobs={items:[]}, holdsData={total:0,items:[]}, historyData={page:1,limit:20,total:0,items:[],operators:[]}) {
  const failed=(opsJobs.items||[]).filter(j=>j.state==="failed");
  const jobAlerts=failed.length?`<div class="countyReviewBlock"><h3>Background matching warnings (${failed.length})</h3>
    ${failed.map(j=>`<div class="reviewRow"><div><strong>${esc(j.kind==="ajera_match"?"Ajera folder matching":"County record matching")}</strong>
      <small>${esc(j.error||"Failed")}</small></div>
      <small>${j.finished_at?esc(new Date(j.finished_at).toLocaleString()):""}</small>
      <button type="button" class="secondary" data-retry-job="${j.id}">Retry</button></div>`).join("")}</div>`:"";
  const holdsBlock=renderHoldsBlock(holdsData);
  const alerts = reports.map(r=>`<article class="reviewRow">
    <div><button class="text" data-doc="${r.document_id}">${esc(r.title)}</button>
      <small>${esc([r.address,r.parcel_id,r.reason].filter(Boolean).join(" · "))}</small></div>
    <div>${esc(r.note)}${r.current_property!==r.property_id?" (link has changed)":""}</div>
    <button class="secondary" data-resolve-report="${esc(r.report_id)}">Mark resolved</button></article>`).join("");
  const histCount=historyData.total||history.length;
  const histOpen=!!(historyFilter.q.trim()||historyFilter.operator||historyFilter.include_reversed||historyFilter.page>1);
  const histPanel=(histCount||histOpen)?`<details class="countyReviewBlock" id="matchHistoryPanel"${histOpen?" open":""}><summary>Assignment history (${histCount.toLocaleString()})</summary>
    <div class="reviewFilters">
      <input type="search" data-hist-q value="${esc(historyFilter.q)}" placeholder="Search reason, document, operator, or batch…" maxlength="160">
      <select data-hist-op aria-label="Filter by operator"><option value="">All operators</option>${(historyData.operators||[]).map(o=>`<option value="${esc(o)}" ${o===historyFilter.operator?"selected":""}>${esc(o)}</option>`).join("")}</select>
      <label class="check"><input type="checkbox" data-hist-rev ${historyFilter.include_reversed?"checked":""}>Include undone</label>
    </div>
    <div id="matchHistoryRows">${renderHistoryRows(historyData.items?.length||histOpen?historyData:{page:1,limit:20,total:history.length,items:history,operators:[]})}</div>
  </details>`:"";
  return jobAlerts+holdsBlock+(reports.length?`<h3>Reported property links</h3><p>Open the document to check or edit its property.</p>${alerts}`:"")+
    histPanel+(remaining?`<p role="status">County scan paused · about ${remaining.toLocaleString()} files left. Scan again to resume.</p>`:"");
}

async function previewHigh() {
  const filters={...reviewFilter,q:reviewFilter.q.trim()};
  const page=await request("matches/county/preview-high?"+new URLSearchParams(filters));
  if (!page.count) return toast("No eligible High matches for these filters.");
  const dlg=modal("Review High matches",`<div class="detail"><p>${page.count} of ${page.total} matching files</p>
    ${page.items.map(r=>`<p>${esc(r.filename)} → ${esc([r.county,r.parcel_id,r.address].join(" · "))}</p>`).join("")}
    <button class="primary" data-apply-high>Assign ${page.count} files</button></div>`);
  const apply=$("[data-apply-high]",dlg);
  apply.onclick=async()=>{
    apply.disabled=true;
    try {
      const res=await request("matches/county/accept-high",{...filters,preview:page.preview});
      toast(`Assigned ${res.count} files`);
    } catch(err){toast(err.message);}
    finally{dlg.close();loadSources();}
  };
}

function renderReview(queue, countyQueue={total:0,items:[]}, matchSettings={}, groups={total:0,items:[]}, folderQueue={total:0,items:[]}) {
  const gTotal=groups.total||0;
  const folderBlock=typeof folderReviewBlock==="function"?folderReviewBlock(folderQueue):"";
  const groupsBlock=`<div class="countyReviewBlock"><div class="groupHead"><h3>Assign unmatched by ${groupMode==="project"?"project":"folder"} (${gTotal.toLocaleString()})</h3><div class="groupSwitch"><button type="button" data-group-mode="folder" aria-pressed="${groupMode==="folder"}">Folders</button><button type="button" data-group-mode="project" aria-pressed="${groupMode==="project"}">Projects</button></div></div>${gTotal?`<div class="reviewRows">${groups.items.map(g=>{const label=demo?String(g.label).split(/[\\/]/).slice(-3).join(" / "):g.label;return `<article class="reviewRow" data-group-key="${esc(g.group_key)}" data-group-count="${g.count}" data-total-count="${g.total_count}" data-preview="${g.preview}" data-all-preview="${g.all_preview}"><div class="reviewFile"><div><strong>${esc(label)}</strong><small>${esc(g.sample_files.join(" · "))}</small></div></div><div><small>${plural(g.count,"unassigned file")}</small></div><span></span><div class="reviewTools"><button type="button" class="secondary" data-group-assign>Assign all…</button></div></article>`;}).join("")}</div>`:`<p class="scanCaption">No unassigned ${groupMode==="project"?"projects":"folders"} found.</p>`}</div>`;
  const cTotal=countyQueue.total||0;
  if (!queue.total && !cTotal && !gTotal && !(folderQueue.total||0)) return reviewFilterBar()+autoAssignPanel(matchSettings)+'<div class="empty"><span class="tile">'+icon("check")+'</span><h2>No pending matches</h2><p>Scan sources or county records to suggest property matches.</p><a class="secondary" href="#map">Open map</a></div>';


  return reviewFilterBar()+autoAssignPanel(matchSettings)+(queue.total?bulkControls()+'<div class="reviewRows">'+queue.items.map(reviewRow).join("")+'</div>':"")+

    (queue.total>queue.limit?'<div class="buttons"><button class="secondary" data-review-page="-1" '+(reviewPage===1?"disabled":"")+'>Previous</button>'+'<span>Page '+reviewPage+'</span><button class="secondary" data-review-page="1" '+(reviewPage*queue.limit>=queue.total?"disabled":"")+'>Next</button></div>':"")+(cTotal?`<div class="countyReviewBlock"><h3>County parcel suggestions (${cTotal.toLocaleString()})</h3>${countyBulkControls(cTotal)}<div class="reviewRows">${countyQueue.items.map(countyReviewRow).join("")}</div></div>`:"")+folderBlock+groupsBlock;
}
function renderSources(items) {
  if(!items.length)return '<div class="empty"><span class="tile">'+icon("server")+'</span><h2>Connect a project folder</h2>'+
    '<p>Index a local or network folder. Originals stay in place.</p>'+
    '<button class="primary" data-choose>'+icon("plus")+'Add source</button></div>';
  return '<div class="sourceGrid">'+items.map(sourceCard).join("")+'</div>';
}

async function sourcesPage() {
  const review=location.hash==="#review", pilot=location.hash==="#pilot";
  const health=healthRoutes.includes(location.hash), pdf=location.hash==="#pdf";
  reviewPage=1;
  const server=location.hash==="#server", wf=location.hash==="#workflows";
  document.title=(wf?"Workflows":server?"Server deployment":pdf?"PDF text":health?"Catalog health":pilot?"Pilot":review?"Match review":"Sources")+" · FileMapMD";
  const page=$("#sourcesPage");
  page.onchange=null;
  const more=pilot||health||pdf||server||wf;
  page.innerHTML='<div class="sourceHead"><div><span id="backend" hidden></span>'+
    '<button class="icon" aria-label="Refresh status" title="Refresh status" data-refresh>'+icon("refresh")+'</button></div></div>'+
    '<div class="sourceTabs"><a href="#sources" '+(!review&&!more?'aria-current="page"':'')+'>Sources <span id="sourceCount"></span></a>'+
    '<a href="#review" '+(review?'aria-current="page"':'')+'>Match review <span id="matchCount"></span></a>'+
    '<details class="manageMore"><summary'+(more?' aria-current="page"':'')+'>'+(pdf?"PDF text":health?"Health":wf?"Workflows":pilot?"Pilot":server?"Server":"More")+' '+icon("down")+'</summary>'+
    '<div class="manageMenu">'+
    '<a href="#pdf" '+(pdf?'aria-current="page"':'')+'>PDF text</a>'+
    '<a href="#health" '+(health?'aria-current="page"':'')+'>Health</a>'+
    '<a href="#workflows" '+(wf?'aria-current="page"':'')+'>Workflows</a>'+
    '<a href="#pilot" '+(pilot?'aria-current="page"':'')+'>Pilot</a>'+
    '<a href="#server" '+(server?'aria-current="page"':'')+'>Server</a></div></details></div>'+
    '<div id="sourceBody" aria-label="Indexing activity"><p class="scanCaption">Loading…</p></div>';
  refreshSourceBadges();
  if(wf)return workflowsPage(page);
  if(pdf)return pdfPage(page);
  if(pilot)return pilotPage(page);
  if(health)return healthPage(page);
  if(review)page.onchange=async e=>{
    if(e.target.dataset.rf){
      reviewFilter[e.target.dataset.rf]=e.target.value;
      reviewPage=1;
      return loadSources();
    }
    if(e.target.dataset.autoSetting){
      const key=e.target.dataset.autoSetting;
      try {
        await request("matches/settings",{[key]:e.target.checked});
        toast("Auto-assign setting saved");
      } catch(err){e.target.checked=!e.target.checked;toast(err.message);}
      return;
    }
    if(e.target.dataset.histOp!==undefined || e.target.dataset.histRev!==undefined || e.target.dataset.histQ!==undefined) return;
    if(e.target.dataset.countyPick!==undefined || e.target.dataset.countyPageAll!==undefined){
      return updateCountySelection(page,e.target);
    }
    updateSelection(page,e.target);
  };
  page.onclick=async e=>{
    const btn=e.target.closest("button");
    if(!btn||btn.disabled)return;
    const data=btn.dataset;
    if("doc" in data)return;
    if(data.undoLinks || data.resolveReport){
      if(data.undoLinks && !confirm(`Restore previous property links for ${data.files} files? Original files stay unchanged.`))return;
      btn.disabled=true;
      try {
        if(data.undoLinks)await request("matches/undo",{batch:data.undoLinks});
        else await request("matches/resolve",{report:data.resolveReport});
        toast(data.undoLinks?"Previous assignments restored":"Report resolved");
        return loadSources();
      }catch(err){toast(err.message);btn.disabled=false;}
      return;
    }
    if(data.bulk)return reviewBatch(data.bulk);
    if("choose" in data)return chooseSource();
    if("refresh" in data)return loadSources(true);
    if("reviewPage" in data){reviewPage+=Number(data.reviewPage);return loadSources();}
    if(data.command){
      const source=currentSources.find(s=>s.id===Number(btn.closest("[data-id]").dataset.id));
      if(data.command==="edit")return sourceForm(source);
      if(data.command==="disable"){
        return formDialog("Disable source","<p>Stop scanning "+esc(source.name)+" and hide it from staff search. The operator catalog keeps the existing records.</p>","Disable",async()=>{
          await request("sources/"+source.id+"/disable",{});sourcesFetchedAt=0;await loadSources(true);
        });
      }
      btn.disabled=true;
      try {await request("sources/"+source.id+"/"+data.command,{});sourcesFetchedAt=0;await loadSources(true);}
      catch(err){toast(err.message);}finally{btn.disabled=false;}
    }
    if(data.groupMode){groupMode=data.groupMode;return loadSources();}
    if("groupAssign" in data){
      const row=btn.closest("[data-group-key]");
      return openGroupAssignDialog(groupMode,row);
    }
    if(data.countyBulk){
      const rows=$$("[data-county-pick]:checked").map(b=>b.closest("[data-county-doc]"));
      const items=rows.map(r=>({document_id:Number(r.dataset.countyDoc),county_slug:r.dataset.countySlug,parcel_id:r.dataset.parcelId}));
      btn.disabled=true;
      try {
        const res=await request("matches/county/bulk",{items,action:data.countyBulk});
        toast(`${res.count} county suggestions ${data.countyBulk==="accept"?"assigned":"dismissed"}`);
      } catch(err){toast(err.message);}
      finally{btn.disabled=false;}
      return loadSources();
    }
    if("countyAcceptHigh" in data){
      btn.disabled=true;
      try {
        await previewHigh();
      } catch(err){toast(err.message);}
      finally{btn.disabled=false;}
      return loadSources();
    }
    if("scanCounties" in data){
      btn.disabled=true;
      try {
        const res=await request("matches/county/scan",{});
        const autoNote=` · ${res.auto_assigned} auto-assigned · ${res.skipped} skipped · ${res.remaining} remaining`;
        toast(res.counties||res.auto_assigned?`Scanned ${res.scanned} files · ${res.found} suggestions${autoNote}`:"Download a Maryland county on the Map first.");
      } catch(err){toast(err.message);}
      finally{btn.disabled=false;}
      return loadSources();
    }
    if(data.countyDecision){
      const row=btn.closest("[data-county-doc]");
      $$("button",row).forEach(b=>b.disabled=true);
      try {
        await request("matches/county",{
          document_id:Number(row.dataset.countyDoc),
          county_slug:row.dataset.countySlug,
          parcel_id:row.dataset.parcelId,
          action:data.countyDecision,
        });
        toast(data.countyDecision==="accept"?"Assigned (property ready)":"Suggestion dismissed");
      } catch(err){toast(err.message);}
      return loadSources();
    }
    if(data.folderDecision){
      const row=btn.closest("[data-folder-id]");
      $$("button",row).forEach(b=>b.disabled=true);
      try {
        const res=await request("matches/folders",{id:Number(row.dataset.folderId),action:data.folderDecision});
        toast(data.folderDecision==="accept"?`Assigned ${res.count} files in this folder`:"Folder suggestion dismissed");
      } catch(err){toast(err.message);}
      return loadSources();
    }
    if("folderAssign" in data){
      const row=btn.closest("[data-folder-id]");
      return openFolderAssignDialog(Number(row.dataset.folderId), row.dataset.folderPath, Number(row.dataset.folderCount));
    }
    if(data.holdAction){
      const row=btn.closest("[data-hold-folder]");
      const folder_path=row.dataset.holdFolder;
      const action=data.holdAction;
      const msg=action==="relink"?`Re-link this folder and assign eligible files (${row.dataset.holdFiles}) to the current Ajera property?`
        :action==="release"?"Release this hold so future scans can match this folder again?"
        :"Dismiss this hold and mark the pending suggestion dismissed?";
      if(!confirm(msg))return;
      $$("button",row).forEach(b=>b.disabled=true);
      try{
        const res=await request("ajera/holds/resolve",{folder_path,action});
        toast(action==="relink"?`Folder re-linked (${res.assigned||0} files assigned)`:action==="release"?"Hold released":"Hold dismissed");
      }catch(err){toast(err.message);}
      return loadSources(true);
    }
    if(data.retryJob){
      btn.disabled=true;
      try {
        await request("ops/jobs/retry",{job_id:Number(data.retryJob)});
        toast("Matching job re-run complete");
      } catch(err){toast(err.message);}
      return loadSources(true);
    }
    if(data.cancelJob){
      btn.disabled=true;
      try {
        await request("ops/jobs/cancel",{job_id:Number(data.cancelJob)});
        toast("Job cancelled");
      } catch(err){toast(err.message);}
      return loadSources(true);
    }
    if(data.decision){
      const row=btn.closest("[data-document]");
      $$("button",row).forEach(b=>b.disabled=true);
      try {
        await request("matches/bulk",{items:[displayedMatch(row)],action:data.decision});
        toast(data.decision==="accept"?"Document assigned":"Suggestion dismissed");
      } catch(err){toast(err.message);}
      await loadSources();
    }
  };
  await loadSources();
}

async function deploymentPage() {
  clearTimeout(sourceTimer);
  const key=++sourceRequest, body=$("#sourceBody");
  try {
    const [status, ops, groupIdx] = await Promise.all([
      request("deployment"),
      request("ops/dashboard").catch(()=>null),
      request("ops/groups/status").catch(()=>null),
    ]);
    if(key!==sourceRequest||!body?.isConnected)return;
    $("#backend").textContent=demo?"Sample library":status.postgres?"PostgreSQL":"SQLite";
    $("#sourceCount").textContent=status.sources;
    const rows=[
      ["PostgreSQL catalog",status.postgres,"Use an isolated database on the dedicated server."],
      ["Staff search and audit tables",status.views,"Apply the portal SQL scripts as the catalog owner."],
      ["Scheduled network folders",status.scheduled>0,status.scheduled+" of "+status.sources+" enabled sources use a UNC path and an active scan schedule."],
      ["External worker",!status.embedded&&status.worker,status.embedded?"This console uses the built-in worker.":
        status.worker_at?"Last report "+scanDate(status.worker_at):"No worker report received."],
      ["Verified backup",status.backup,status.backup_at?"Last attempt "+scanDate(status.backup_at):"No backup recorded. Restore a test copy before rollout."]
    ];
    const opsHtml=ops?`<div class="countyReviewBlock"><h3>Operations overview</h3>
      <div class="serverChecks">
        <div><div><h3>Catalog coverage</h3><p>${ops.coverage.assigned.toLocaleString()} of ${ops.coverage.total.toLocaleString()} active files assigned · ${ops.coverage.missing.toLocaleString()} missing</p></div><span class="state idle">${ops.coverage.total?Math.round(100*ops.coverage.assigned/ops.coverage.total)+"%":"—"}</span></div>
        <div><div><h3>Mapping &amp; Ajera</h3><p>${ops.mapping.geocoded.toLocaleString()} of ${ops.mapping.properties.toLocaleString()} properties geocoded · ${ops.mapping.ajera_links} linked folders · ${ops.mapping.ajera_holds} holds</p></div><span class="state ${ops.mapping.ajera_holds?"paused":"idle"}">${ops.mapping.ajera_holds?"Holds":"OK"}</span></div>
        <div><div><h3>Reviews &amp; dependencies</h3><p>${ops.reviews.open_reports} reports · ${ops.reviews.duplicate_properties} duplicate properties · ${ops.reviews.cad_warnings} CAD warnings (${ops.reviews.missing_xrefs} missing Xrefs)</p></div><span class="state ${(ops.reviews.open_reports||ops.reviews.cad_warnings||ops.reviews.duplicate_properties)?"paused":"idle"}">${ops.reviews.open_reports+ops.reviews.duplicate_properties+ops.reviews.cad_warnings}</span></div>
        <div><div><h3>Background matching jobs</h3><p>${ops.jobs.running} running · ${ops.jobs.failed} failed</p></div><span class="state ${ops.jobs.failed?"error":"idle"}">${ops.jobs.failed?"Warnings":"OK"}</span></div>
        ${groupIdx?`<div><div><h3>Group index</h3><p>${groupIdx.indexed_rows.toLocaleString()} of ${groupIdx.total_docs.toLocaleString()} documents indexed · ${groupIdx.folder_groups.toLocaleString()} folders · ${groupIdx.project_groups.toLocaleString()} projects${groupIdx.drift?` · ${groupIdx.drift.toLocaleString()} drift`:""}</p></div><div class="buttons"><span class="state ${groupIdx.drift?"paused":"idle"}">${groupIdx.drift?"Drift":"Synced"}</span><button type="button" class="secondary" data-rebuild-groups>Rebuild</button></div></div>`:""}
      </div>
      ${(ops.jobs.items||[]).filter(j=>j.state==="failed"||j.state==="running").map(j=>`<div class="reviewRow"><span><strong>${esc(j.kind)}</strong> · ${esc(j.error||j.message||j.state)}</span>${j.state==="failed"?`<button type="button" class="secondary" data-retry-job="${j.id}">Retry</button>`:`<button type="button" class="secondary" data-cancel-job="${j.id}">Cancel</button>`}</div>`).join("")}
    </div>`:"";
    body.innerHTML='<div class="serverIntro"><div><h2>Company deployment</h2><p>'+
      (demo?"This sample library is separate from your company catalog.":"Checks reflect the connected catalog. This console stays on the administrator’s machine.")+
      '</p></div><a class="secondary" download href="'+(demo?"/demo":"")+'/api/deployment/guide">Download IT guide</a></div>'+
      '<div class="serverChecks">'+rows.map(([name,ok,note])=>'<div><div><h3>'+name+'</h3><p>'+esc(note)+'</p></div>'+
      '<span class="state '+(ok?"idle":"paused")+'">'+(ok?"Passed":"Review")+'</span></div>').join("")+'</div>'+opsHtml+
      '<div class="serverNext"><h3>Before inviting employees</h3><p>Have IT verify HTTPS, Windows groups and file access from two workstations. Test an allowed drawing and a restricted drawing, then rehearse a server restart and restore.</p>'+
      '<a class="text" href="#pilot">Run a folder pilot '+icon("right")+'</a></div>';
    body.onclick=async e=>{
      const btn=e.target.closest("button");
      if(!btn)return;
      if(btn.dataset.retryJob){
        btn.disabled=true;
        try{await request("ops/jobs/retry",{job_id:Number(btn.dataset.retryJob)});toast("Matching job re-run complete");}
        catch(err){toast(err.message);}
        return deploymentPage();
      }
      if(btn.dataset.cancelJob){
        btn.disabled=true;
        try{await request("ops/jobs/cancel",{job_id:Number(btn.dataset.cancelJob)});toast("Job cancelled");}
        catch(err){toast(err.message);}
        return deploymentPage();
      }
      if("rebuildGroups" in btn.dataset){
        btn.disabled=true;
        try{
          const res=await request("ops/groups/rebuild",{});
          toast(`Group index rebuilt (${res.indexed_rows.toLocaleString()} rows, ${res.drift} drift)`);
        }catch(err){toast(err.message);}
        return deploymentPage();
      }
    };
  } catch(e) {
    if(key===sourceRequest&&body?.isConnected)body.innerHTML='<div class="empty"><p>'+esc(e.message)+'</p><button data-refresh class="secondary">Retry</button></div>';
  }
}

function reviewFilterBar() {
  return `<div class="reviewFilters">
    <select data-rf="confidence" aria-label="Filter by confidence">
      <option value="">All confidence</option>
      <option value="High" ${reviewFilter.confidence==="High"?"selected":""}>High confidence</option>
      <option value="Review" ${reviewFilter.confidence==="Review"?"selected":""}>Needs review</option>
    </select>
    <select data-rf="source_id" aria-label="Filter by source">
      <option value="">All sources</option>
      ${currentSources.map(s=>`<option value="${s.id}" ${String(reviewFilter.source_id)===String(s.id)?"selected":""}>${esc(s.name)}</option>`).join("")}
    </select>
    <input type="search" data-rf="q" value="${esc(reviewFilter.q)}" placeholder="Filter by filename, address, subdivision, or project…" maxlength="160">
    ${demo?"":`<button type="button" class="secondary" data-scan-counties>${icon("search")}Scan county records</button>`}
  </div>`;
}
