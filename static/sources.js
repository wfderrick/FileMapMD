"use strict";
// Operator-only controls. Shared icons, dialogs, and HTTP helpers live in app.js.
let sourceTimer, sourceRequest=0, reviewPage=1, currentSources=[], sourcesFetchedAt=0, reviewFilter={confidence:"",source_id:"",q:""};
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
      "Sitefile will index filenames and paths in this folder and its subfolders. Originals stay in place.")+'</div>',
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
    ${demo?"":`<button type="button" class="secondary" data-county-accept-high>${icon("check")}Assign all High</button>`}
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
function openGroupAssignDialog(mode, groupKey, count) {
  const dlg=modal("Assign "+count+(count===1?" file":" files"),
    `<div class="detail">
      <p>Link every unassigned file in <b>${esc(groupKey)}</b> to one property or county parcel. If you pick a county parcel not yet in Properties, Sitefile creates it automatically.</p>
      <div class="mapAssignBar"><input type="search" data-grp-q placeholder="Search properties or county parcels…" maxlength="160"></div>
      <div data-grp-list class="mapDocs"><p class="mapMuted">Type an address, subdivision, lot, or tax account…</p></div>
    </div>`);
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
          const res=await request("matches/groups/assign",{mode,group_key:groupKey,property_id:props[+b.dataset.gp].id});
          dlg.close();toast(`Assigned ${res.count} files`);loadSources();
        } catch(err){b.disabled=false;toast(err.message);}
      });
      $$("[data-gc]",list).forEach(b=>b.onclick=async()=>{
        const c=counties[+b.dataset.gc];b.disabled=true;
        try {
          const res=await request("matches/groups/assign",{mode,group_key:groupKey,county:c.county_slug,account:c.parcel_id});
          dlg.close();toast(`Assigned ${res.count} files`);loadSources();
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
    return {items:currentSources, backend:window._sitefileBackend||"sqlite", embedded:window._sitefileEmbedded??true};
  }
  const status=await request("sources");
  currentSources=status.items;
  sourcesFetchedAt=now;
  window._sitefileBackend=status.backend;
  window._sitefileEmbedded=status.embedded;
  return status;
}

async function loadSources(force=false) {
  if(location.hash==="#server")return deploymentPage();
  if(["#pilot","#pdf","#workflows"].includes(location.hash)||healthRoutes.includes(location.hash))return;
  clearTimeout(sourceTimer);
  const key=++sourceRequest, review=location.hash==="#review", target=$("#sourceBody");
  try {
    const [status, queue, countyQueue, matchSettings, groups, folderQueue] = await Promise.all([
      fetchSourcesCached(force), request("matches?limit="+(review?20:1)+"&page="+(review?reviewPage:1)+(review&&reviewFilter.confidence?"&confidence="+encodeURIComponent(reviewFilter.confidence):"")+(review&&reviewFilter.source_id?"&source_id="+encodeURIComponent(reviewFilter.source_id):"")+(review&&reviewFilter.q.trim()?"&q="+encodeURIComponent(reviewFilter.q.trim()):"")), request("matches/county?limit="+(review?20:1)+"&page=1"+(review&&reviewFilter.confidence?"&confidence="+encodeURIComponent(reviewFilter.confidence):"")+(review&&reviewFilter.source_id?"&source_id="+encodeURIComponent(reviewFilter.source_id):"")+(review&&reviewFilter.q.trim()?"&q="+encodeURIComponent(reviewFilter.q.trim()):"")).catch(()=>({total:0,items:[]})), review?request("matches/settings").catch(()=>({})):Promise.resolve({}), review?request("matches/groups?limit=15&mode="+groupMode+(reviewFilter.q.trim()?"&q="+encodeURIComponent(reviewFilter.q.trim()):"")).catch(()=>({total:0,items:[]})):Promise.resolve({total:0,items:[]}), request("matches/folders?limit="+(review?20:1)+(review&&reviewFilter.confidence?"&confidence="+encodeURIComponent(reviewFilter.confidence):"")+(review&&reviewFilter.source_id?"&source_id="+encodeURIComponent(reviewFilter.source_id):"")+(review&&reviewFilter.q.trim()?"&q="+encodeURIComponent(reviewFilter.q.trim()):"")).catch(()=>({total:0,items:[]}))
    ]);
    if(section!=="sources"||key!==sourceRequest||!target.isConnected)return;
    currentSources=status.items;
    if(review&&reviewPage>1&&!queue.items.length){reviewPage--;return loadSources();}
    $("#matchCount").textContent=(queue.total+(countyQueue.total||0)+(folderQueue.total||0)).toLocaleString();
    $("#sourceCount").textContent=status.items.length.toLocaleString();
    $("#backend").textContent=(status.backend==="sqlite"?"SQLite":"PostgreSQL")+
      (status.embedded?" · Built-in worker":" · External worker mode");
    const markup=review?renderReview(queue,countyQueue,matchSettings,groups,folderQueue):renderSources(status.items);
    if(target.innerHTML!==markup) {
      const focused=document.activeElement;
      const root=focused.closest("[data-id]")?.dataset.id, cmd=focused.dataset.command;
      target.innerHTML=markup;
      if(root&&cmd) $('[data-id="'+root+'"] [data-command="'+cmd+'"]',target)?.focus({preventScroll:true});
    }
    if(!review)sourceTimer=setTimeout(loadSources,status.items.some(s=>["running","queued"].includes(s.state))?1800:12000);
  } catch(e) {
    if(key===sourceRequest) target.innerHTML='<div class="empty"><p>'+esc(e.message)+'</p><button data-refresh class="secondary">Retry</button></div>';
  }
}
function renderReview(queue, countyQueue={total:0,items:[]}, matchSettings={}, groups={total:0,items:[]}, folderQueue={total:0,items:[]}) {
  const gTotal=groups.total||0;
  const folderBlock=typeof folderReviewBlock==="function"?folderReviewBlock(folderQueue):"";
  const groupsBlock=`<div class="countyReviewBlock"><div class="groupHead"><h3>Assign unmatched by ${groupMode==="project"?"project":"folder"} (${gTotal.toLocaleString()})</h3><div class="groupSwitch"><button type="button" data-group-mode="folder" aria-pressed="${groupMode==="folder"}">Folders</button><button type="button" data-group-mode="project" aria-pressed="${groupMode==="project"}">Projects</button></div></div>${gTotal?`<div class="reviewRows">${groups.items.map(g=>`<article class="reviewRow" data-group-key="${esc(g.group_key)}" data-group-count="${g.count}"><div class="reviewFile"><div><strong>${esc(g.label)}</strong><small>${esc(g.sample_files.join(" · "))}</small></div></div><div><small>${plural(g.count,"unassigned file")}</small></div><span></span><div class="reviewTools"><button type="button" class="primary" data-group-assign>${icon("plus")}Assign all…</button></div></article>`).join("")}</div>`:`<p class="scanCaption">No unassigned ${groupMode==="project"?"projects":"folders"} found.</p>`}</div>`;
  const cTotal=countyQueue.total||0;
  if (!queue.total && !cTotal && !gTotal && !(folderQueue.total||0)) return reviewFilterBar()+autoAssignPanel(matchSettings)+'<div class="empty"><span class="tile">'+icon("check")+'</span><h2>No pending matches</h2><p>Scan your sources or click <b>Scan county records</b> to match unassigned files directly against downloaded Maryland counties — assigning automatically creates the property.</p><a class="secondary" href="#map">Open map</a></div>';


  return '<p class="scanCaption">Review the evidence before assigning a file. Dismissing a suggestion keeps the document unassigned.</p>'+
    reviewFilterBar()+autoAssignPanel(matchSettings)+(queue.total?bulkControls()+'<div class="reviewRows">'+queue.items.map(reviewRow).join("")+'</div>':"")+

    (queue.total>queue.limit?'<div class="buttons"><button class="secondary" data-review-page="-1" '+(reviewPage===1?"disabled":"")+'>Previous</button>'+'<span>Page '+reviewPage+'</span><button class="secondary" data-review-page="1" '+(reviewPage*queue.limit>=queue.total?"disabled":"")+'>Next</button></div>':"")+(cTotal?`<div class="countyReviewBlock"><h3>County parcel suggestions (${cTotal.toLocaleString()})</h3><p class="scanCaption">Assigning creates the property record automatically if it isn’t already in Properties.</p>${countyBulkControls(cTotal)}<div class="reviewRows">${countyQueue.items.map(countyReviewRow).join("")}</div></div>`:"")+folderBlock+groupsBlock;
}
function renderSources(items) {
  if(!items.length)return '<div class="empty"><span class="tile">'+icon("server")+'</span><h2>Connect your first project folder</h2>'+
    '<p>Choose a local or network folder and set its file types, exclusions, and schedule. <a class="text" href="#pilot">Run a pilot first</a></p>'+
    '<button class="primary" data-choose>'+icon("plus")+'Add source</button></div>';
  return '<p class="scanCaption">'+(demo?"These two sample folders are temporary. Try scanning them or reviewing the suggested matches.":
    "Scans read file metadata and leave originals in place. Each source has its own schedule and rules.")+'</p>'+
    '<div class="sourceGrid">'+items.map(sourceCard).join("")+'</div>';
}

async function sourcesPage() {
  const review=location.hash==="#review", pilot=location.hash==="#pilot";
  const health=healthRoutes.includes(location.hash), pdf=location.hash==="#pdf";
  reviewPage=1;
  const server=location.hash==="#server", wf=location.hash==="#workflows";
  document.title=(wf?"Workflows":server?"Server deployment":pdf?"PDF text":health?"Catalog health":pilot?"Pilot":review?"Match review":"Sources")+" · Sitefile";
  const page=$("#sourcesPage");
  page.onchange=null;
  page.innerHTML='<div class="sourceHead"><h1>Indexing</h1><div><span id="backend"></span>'+
    '<button class="icon" aria-label="Refresh status" title="Refresh status" data-refresh>'+icon("refresh")+'</button></div></div>'+
    '<div class="sourceTabs"><a href="#sources" '+(!review&&!pilot&&!health&&!pdf&&!server&&!wf?'aria-current="page"':'')+'>Sources <span id="sourceCount"></span></a>'+
    '<a href="#review" '+(review?'aria-current="page"':'')+'>Match review <span id="matchCount"></span></a>'+
    '<a href="#pdf" '+(pdf?'aria-current="page"':'')+'>PDF text</a>'+
    '<a href="#health" '+(health?'aria-current="page"':'')+'>Health</a>'+
    '<a href="#workflows" '+(wf?'aria-current="page"':'')+'>Workflows</a>'+
    '<a href="#pilot" '+(pilot?'aria-current="page"':'')+'>Pilot</a>'+
    '<a href="#server" '+(server?'aria-current="page"':'')+'>Server</a></div>'+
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
      return openGroupAssignDialog(groupMode,row.dataset.groupKey,Number(row.dataset.groupCount));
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
        const res=await request("matches/county/accept-high",{});
        toast(res.count?`Assigned ${res.count} High-confidence matches`:"No unambiguous High-confidence county matches pending.");
      } catch(err){toast(err.message);}
      finally{btn.disabled=false;}
      return loadSources();
    }
    if("scanCounties" in data){
      btn.disabled=true;
      try {
        const res=await request("matches/county/scan",{});
        const autoNote=res.auto_assigned?` · ${res.auto_assigned} auto-assigned`:"";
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
    const status=await request("deployment");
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
    body.innerHTML='<div class="serverIntro"><div><h2>Company deployment</h2><p>'+
      (demo?"This sample library is separate from your company catalog.":"Checks reflect the connected catalog. This console stays on the administrator’s machine.")+
      '</p></div><a class="secondary" download href="'+(demo?"/demo":"")+'/api/deployment/guide">Download IT guide</a></div>'+
      '<div class="serverChecks">'+rows.map(([name,ok,note])=>'<div><div><h3>'+name+'</h3><p>'+esc(note)+'</p></div>'+
      '<span class="state '+(ok?"idle":"paused")+'">'+(ok?"Passed":"Review")+'</span></div>').join("")+'</div>'+
      '<div class="serverNext"><h3>Before inviting employees</h3><p>Have IT verify HTTPS, Windows groups and file access from two workstations. Test an allowed drawing and a restricted drawing, then rehearse a server restart and restore.</p>'+
      '<a class="text" href="#pilot">Run a folder pilot '+icon("right")+'</a></div>';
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
