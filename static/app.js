"use strict";
const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
const demo = location.pathname === "/demo/";
let selectedCounty = "calvert";
const apiBase = location.pathname + "api/";
const paths = {
  server:'<rect x="3" y="3" width="18" height="7" rx="2"/><rect x="3" y="14" width="18" height="7" rx="2"/><path d="M7 6.5h.1M7 17.5h.1"/>',
  refresh:'<path d="M20 11a8 8 0 1 0-1.1 5M20 4v7h-7"/>',
  play:'<path d="M6 4v16l13-8z"/>',
  pause:'<path d="M8 4v16M16 4v16"/>',
  folder:'<path d="M3 7V5a1 1 0 0 1 1-1h5l2 3h9a1 1 0 0 1 1 1v2M3 7v11a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-8H3"/>',
  map:'<path d="m3 5 6-2 6 2 6-2v16l-6 2-6-2-6 2zM9 3v16m6-14v16"/>',
  pin:'<path d="M20 10c0 5-8 12-8 12S4 15 4 10a8 8 0 1 1 16 0Z"/><circle cx="12" cy="10" r="2.6"/>',
  star:'<path d="m12 2 3 6.45L22 9.5l-5.05 4.96 1.2 7L12 18.12l-6.15 3.34 1.2-7L2 9.5l7-1.05Z"/>',
  help:'<circle cx="12" cy="12" r="9.4"/><path d="M9.5 9a2.6 2.6 0 1 1 4 2.25c-1 .6-1.5.85-1.5 2.25M12 17h.01"/>',
  plus:'<path d="M5 12h14M12 5v14"/>',
  x:'<path d="m6 6 12 12M18 6 6 18"/>',
  search:'<circle cx="10.5" cy="10.5" r="7.5"/><path d="m16 16 5 5"/>',
  down:'<path d="m6 9 6 6 6-6"/>',
  type:'<path d="M2.5 7.5 12 3l9.5 4.5L12 12zM2.5 12l9.5 4.5 9.5-4.5M2.5 16.5 12 21l9.5-4.5"/>',
  file:'<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8l-6-6Zm0 0v6h6M8 13h8m-8 4h5"/>',
  filter:'<path d="M3 7h3m4 0h11M3 17h11m4 0h3"/><circle cx="8" cy="7" r="2.3"/><circle cx="16" cy="17" r="2.3"/>',
  sort:'<path d="M7 4v16l-4-4m4 4 4-4M17 20V4l-4 4m4-4 4 4"/>',
  grid:'<rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/>',
  list:'<path d="M9 5h12M9 12h12M9 19h12M3.5 5h1m-1 7h1m-1 7h1"/>',
  download:'<path d="M12 3v12l-5-5m5 5 5-5M4 15v4a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-4"/>',
  upload:'<path d="M12 16V3L7 8m5-5 5 5M4 15v4a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-4"/>',
  link:'<path d="m10 13 4-4m-6 1-2 2a5 5 0 0 0 7 7l2-2m1-3 2-2a5 5 0 0 0-7-7L9 7"/>',
  edit:'<path d="m4 16 13-13 4 4-13 13-5 1zM14 6l4 4"/>',
  right:'<path d="M4 12h16m-6-6 6 6-6 6"/>', left:'<path d="M20 12H4m6-6-6 6 6 6"/>',
  open:'<path d="M10 5H5a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-5M14 3h7v7m0-7L10 14"/>',
  sample:'<path d="M3 17V7l9-5 9 5v10l-9 5-9-5ZM3 7l9 5 9-5m-9 5v10M8 4l9 5"/>',
  check:'<path d="m4 12 5 5L20 6"/>',
  copy:'<rect x="9" y="9" width="12" height="12" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/>',
  closeup:'<circle cx="10" cy="10" r="7"/><path d="m15 15 6 6m-11-14v6m-3-3h6"/>',
};
const icon = name => '<svg width="18" height="18" viewBox="0 0 24 24" stroke="currentColor" stroke-width="1.8" fill="none" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'+paths[name]+'</svg>';
const esc = value => String(value ?? "").replace(/[&<>"']/g, ch =>
  ({"&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;"})[ch]);
const fmtDate = value => value ? new Date(value.slice(0,10)+"T12:00:00").toLocaleDateString("en-US", {month:"short",day:"numeric",year:"numeric"}) : "—";
const fmtSize = value => {
  const unit = Math.min(Math.floor(Math.log(Math.max(value, 1))/Math.log(1024)), 3);
  return +(value / 1024**unit).toFixed(1)+" "+["B","KB","MB","GB"][unit];
};
const plural = (n, word) => n.toLocaleString()+" "+(n===1?word:word==="property"?"properties":word+"s");
const street = p => p.address || (p.parcel_id?"Parcel "+p.parcel_id:lotLabel(p));
const place = p => [p.city,p.state].filter(Boolean).join(", ");
const propLabel = p => [street(p),place(p)].filter(Boolean).join(", ");
const options = (items, first, selected) => '<option value="">'+first+'</option>'+items.map(item =>
  '<option '+(item===selected?"selected":"")+'>'+esc(item)+'</option>').join("");
function fileIcon(d) {
  const ext = (d.filename.includes(".") ? d.filename.split(".").pop() : "FILE").slice(0,4).toUpperCase();
  return '<span class="paper '+esc(d.format)+'"><svg width="34" height="40" viewBox="0 0 34 40" fill="none" aria-hidden="true">'+
    '<path d="M5 3a2 2 0 0 1 2-2h13l10 10v25a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2Z" fill="currentColor" fill-opacity=".08" stroke="currentColor" stroke-width="1.4"/>'+
    '<path d="M20 1v8q0 2 2 2h8L20 1Z" stroke="currentColor" fill="currentColor" fill-opacity=".2" stroke-width="1.3"/></svg><b>'+esc(ext)+'</b></span>';
}
let info, page=1, section, property, view="list", requestId=0, timer, toastTimer;
const fields=["category","format","storage","source_id","coverage","pdf_state","from","to","project_number","subdivision","lot","has_text","sort"];
const propMode = () => section==="properties"||section==="calvert";
function toast(message) {
  clearTimeout(toastTimer);
  $("#toast").textContent = message;
  $("#toast").hidden = false;
  toastTimer = setTimeout(()=>$("#toast").hidden=true, 3800);
}
async function request(path, obj, file) {
  let init;
  if (file) {
    init = {method:"POST", headers:{"X-Sitefile":"1","X-Filename":encodeURIComponent(file.name),
      "X-Metadata":encodeURIComponent(JSON.stringify(obj))},body:file};
  } else if (obj !== undefined) {
    init = {method:"POST",headers:{"X-Sitefile":"1","Content-Type":"application/json"},body:JSON.stringify(obj)};
  }
  let res;
  try { res=await fetch(apiBase+path, init); }
  catch { throw new Error("Cannot reach FileMapMD. Check the server and try again."); }
  const result = await res.json();
  if (!res.ok) throw new Error(result.error || "Unable to complete request.");
  return result;
}
function clearFilters(clearSearch=true) {
  if (clearSearch) $("#search").value="";
  fields.forEach(id=>$("#"+id).value="");
  $("#unassigned").checked=false;
  $("#extra").hidden=true;
  $("#more").setAttribute("aria-expanded","false");
  page=1;
}
function filters() {
  const params=new URLSearchParams({page, limit:propMode()?24:30});
  if ($("#search").value.trim()) params.set("q",$("#search").value.trim());
  if (!propMode()) {
    fields.forEach(id=>{if ($("#"+id).value) params.set(id,$("#"+id).value);});
    if (location.hash==="#cad")params.set("drawings","1");
    if (section==="starred") params.set("starred", "1");
    if (property) params.set("property_id",property.id);
    else if ($("#unassigned").checked) params.set("property_id","none");
  }
  return params;
}
async function refresh() {
  if(section==="sources"){
    if(healthRoutes.includes(location.hash))return healthPage($("#sourcesPage"));
    return loadSources();
  }
  if(section==="property"&&property&&!$("#propertyStats").hasChildNodes())loadPropertyHistory(property.id);
  const current=++requestId;
  const params=filters();
  $("#exportCsv").disabled=true;
  $("#results").classList.add("isLoading");
  $("#results").setAttribute("aria-busy","true");
  if(!$("#results").childElementCount) $("#results").innerHTML='<div class="loadingState" role="status"><span class="spinner" aria-hidden="true"></span>Loading library…</div>';
  if(section==="calvert")return refreshCounty(current,params);
  const active=fields.slice(0,-1).filter(k=>params.has(k));
  const extra=active.filter(k=>!["category","format"].includes(k)).length + Number(params.get("property_id")==="none");
  $("#reset").hidden=!active.length&&!extra;
  $("#more").innerHTML=icon("filter")+"Filters"+(extra?' ('+extra+')':'');
  $("#more").classList.toggle("set",!!extra);
  $("#clear").hidden=!$("#search").value;
  $("kbd").hidden=!$("#clear").hidden;
  $$("[data-view]").forEach(el=>el.setAttribute("aria-pressed",el.dataset.view===view));
  for (const key of ["category","format"]) $("#"+key).parentElement.classList.toggle("set",params.has(key));
  try {
    const data=await request((propMode()?"properties":"documents")+"?"+params);
    if(current!==requestId) return;
    if (page>1 && !data.items.length) {page=1;return refresh();}
    const filtered=!!(params.get("q")||active.length||extra);
    const empty = !data.total && !filtered && section==="documents" && location.hash!=="#cad";
    $("#controls").hidden=empty;
    $("#controls").classList.toggle("propertyTools",propMode());
    $("#exportCsv").textContent="Export CSV ("+data.total.toLocaleString()+")";
    $("#exportCsv").disabled=!data.total;
    if (!data.total) {
      $("#results").innerHTML=empty?welcome():location.hash==="#cad"&&!filtered?'<div class="empty"><h2>No DWG or DXF drawings yet</h2><p>Link a project folder or add a drawing to begin.</p><a class="secondary" href="#sources">View sources</a></div>':noResults(filtered);
    } else if(propMode()) {
      $("#results").innerHTML='<div class="table properties"><table><thead><tr><th>Property</th><th>Parcel</th><th>Lot</th><th>Owner</th><th>Files</th></tr></thead><tbody>'+
        data.items.map(propCard).join("")+"</tbody></table></div>";
    } else if(view==="grid") {
      $("#results").innerHTML='<div class="cards">'+data.items.map(docCard).join("")+'</div>';
    } else {
      $("#results").innerHTML='<div class="table'+(section==="property"?" propertyScoped":"")+'"><table><thead><tr><th>Document</th><th>Property</th><th>Document type</th><th>Project no.</th><th>Document date</th><th aria-label="Actions"></th></tr></thead><tbody>'+
        data.items.map(docRow).join("")+"</tbody></table></div>";
    }
    const start=(data.page-1)*data.limit;
    $("#count").textContent=data.total ? (data.total>data.limit?(start+1)+"–"+(start+data.items.length)+" of ":"")+plural(data.total,propMode()?"property":"document") : "";
    if(section==="properties"&&!demo)$("#count").innerHTML+=(data.total?" · ":"")+'<a class="text" href="#county/'+selectedCounty+'">County directory</a>';
    $("#pager").innerHTML=data.total<=data.limit?"":'<button class="secondary" data-page="-1" '+(page===1?"disabled":"")+'>'+icon("left")+'Previous</button><button class="secondary" data-page="1" '+(page*data.limit>=data.total?"disabled":"")+'>Next'+icon("right")+'</button>';
  } catch(e) {if(current===requestId) renderError(e);}
  finally {
    if(current===requestId){
      $("#results").classList.remove("isLoading");
      $("#results").removeAttribute("aria-busy");
    }
  }
}
function renderError(e) {
  $("#results").classList.remove("isLoading");
  $("#results").removeAttribute("aria-busy");
  $("#results").innerHTML='<div class="empty errorState"><span class="tile">'+icon("help")+'</span><h2>Unable to load library</h2><p>'+esc(e.message)+'</p><button class="secondary" data-retry>Retry</button></div>';
  $("#count").textContent="";
  $("#pager").innerHTML="";
}
function welcome() {
  const choices=[
    ["upload","Add files","Store copies of drawings and reports.",'data-upload'],
    ["link","Connect a folder","Index a project folder. Originals stay in place.",'data-sources'],
    ["sample","Sample library","Try the demo catalog.",'href="/demo/"']
  ];
  return '<div class="start"><h2>Get started</h2><div class="cards onboarding">'+choices.map(([ico,title,text,action])=>
    '<'+(ico==="sample"?"a":"button")+' class="card option" '+action+'><span class="tile">'+icon(ico)+'</span><strong>'+title+icon("right")+'</strong><span>'+text+'</span></'+(ico==="sample"?"a":"button")+'>').join("")+'</div></div>';
}
function noResults(filtered) {
  let title="No matching "+(propMode()?"properties":"documents");
  let text="Check the spelling or try fewer filters.";
  let button='<button class="secondary" data-clear>Clear search and filters</button>';
  if(!filtered) {
    title=section==="starred"?"No starred documents":propMode()?"No properties yet":"No documents for this property";
    text=section==="starred"?"Star a document to find it here.":propMode()?"Add an address, parcel ID, or lot.":"Add files for this property.";
    button=section==="starred"?'<a class="secondary" href="#documents">Browse all files</a>':
      '<button class="secondary" '+(propMode()?"data-create":"data-upload")+'>'+icon("plus")+(propMode()?"Add property":"Add files")+'</button>';
  }
  return '<div class="empty"><span class="tile">'+icon(filtered?"search":section==="starred"?"star":propMode()?"pin":"folder")+'</span><h2>'+title+'</h2><p>'+text+'</p>'+button+'</div>';
}
function tag(d) {return '<span class="tag t'+info.categories.indexOf(d.category)+'">'+esc(d.category)+'</span>';}
function star(d) {
  const text=d.starred?"Remove from starred":"Star document";
  return '<button data-star="'+d.id+'" class="icon star" aria-pressed="'+!!d.starred+'" aria-label="'+text+'" title="'+text+'">'+icon("star")+'</button>';
}
function download(d,button=false) {
  return '<a class="'+(button?"primary":"icon")+'" href="'+apiBase+'files/'+(d.version_id||d.id)+'" title="Download '+esc(d.filename)+'" aria-label="Download '+esc(d.filename)+'">'+icon("download")+(button?"Download":"")+'</a>';
}
function docLink(d) {
  const meta=[d.storage==="link"?"Linked":"Stored copy",d.size?fmtSize(d.size):"",d.revision&&"Rev "+d.revision].filter(Boolean).join(" · ");
  return '<button class="doclink" data-doc="'+d.id+'" data-hit="'+(d.pdf_hit?.number||"")+'" title="'+esc(d.title)+'">'+fileIcon(d)+
    '<span class="clip"><strong>'+esc(d.title)+'</strong><small>'+(d.storage==="link"?icon("link"):"")+(d.missing?'<b class="missing">Missing · </b>':"")+esc(d.filename)+'</small>'+(meta?'<small class="docMeta">'+esc(meta)+'</small>':"")+pdfSnippet(d.pdf_hit)+'</span></button>';
}
function propLink(d) {
  const extra=[place(d),d.parcel_id,d.county].filter(Boolean).join(" · ");
  return d.property_id?'<a class="address" href="#property/'+d.property_id+'"><span>'+esc(street(d))+'</span><small>'+esc(extra)+'</small></a>':'<span class="unassigned">Unassigned</span>';
}
function docRow(d) {
  return '<tr data-row="'+d.id+'"><td>'+docLink(d)+'</td><td>'+propLink(d)+'</td><td>'+tag(d)+'</td><td>'+
    esc(d.project_number||"—")+'</td><td>'+fmtDate(d.doc_date)+'</td><td><div class="rowActions">'+star(d)+download(d)+'</div></td></tr>';
}
function docCard(d) {
  return '<article class="card docCard" data-row="'+d.id+'">'+docLink(d)+'<div class="cardProp">'+icon("pin")+propLink(d)+
    '</div><div class="cardBottom">'+tag(d)+'<div class="rowActions">'+star(d)+download(d)+'</div></div></article>';
}
function propCard(p) {
  const loc=[place(p),p.county].filter(Boolean).join(" · ");
  return '<tr data-prop="'+p.id+'"><td><a class="address" href="#property/'+p.id+'"><span>'+esc(street(p))+'</span><small>'+esc(loc)+'</small></a></td>'+
    '<td>'+esc(p.parcel_id||"—")+'</td><td>'+esc(lotLabel(p)||"—")+'</td><td>'+esc(p.owner||"—")+'</td>'+
    '<td>'+plural(p.document_count,"file")+'</td></tr>';
}

function pairs(entries) {
  return '<dl>'+entries.filter(([,value])=>value).map(([label,value])=>
    '<div><dt>'+label+'</dt><dd>'+esc(value)+'</dd></div>').join("")+'</dl>';
}
async function route() {
  const ticket=++requestId;
  const restore=takeSavedView(location.hash);
  $("#savedBar").hidden=true;
  $("#controls").hidden=true;
  clearTimeout(timer);
  $$("dialog").reverse().forEach(el=>el.close());
  clearFilters();
  clearTimeout(sourceTimer);
  if(typeof countyTimer!=="undefined")clearTimeout(countyTimer);
  if(typeof mapDestroy==="function")mapDestroy();
  const directory=location.hash.match(/^#(?:calvert|county(?:\/([a-z-]{3,20}))?)(?:\/(\d{2}-[A-Za-z0-9]{4,18}))?$/);
  if(directory){
    selectedCounty = location.hash.startsWith("#calvert") ? "calvert" : (directory[1] || selectedCounty || "calvert");
  }
  const mapMatch=(location.hash===""||location.hash==="#")?["","",""]:location.hash.match(/^#map(?:\/(?:([a-z-]+)\/)?(\d{2}-[A-Za-z0-9]{4,18}))?$/);
  const showPropertyTabs=!!directory||location.hash==="#properties";
  $("#propertyTabs").hidden=!showPropertyTabs;
  $("#countyStatus").hidden=!directory;
  $("#mapContainer").hidden=!mapMatch;
  $("#results").hidden=!!mapMatch;
  $("footer").hidden=!!mapMatch;
  const countyTab=$("#propertyTabs a[href^='#county'], #propertyTabs a[href='#calvert']");
  if(countyTab) countyTab.hash="#county/"+selectedCounty;
  $$("#propertyTabs a").forEach(a=>a.hash===(directory?"#county/"+selectedCounty:"#properties")?
    a.setAttribute("aria-current","page"):a.removeAttribute("aria-current"));
  const onSources = ["#sources","#review","#pilot","#pdf","#server","#workflows",...healthRoutes].includes(location.hash);
  $("#sourcesPage").hidden=!onSources;
  $("#libraryPage").hidden=onSources;
  if (onSources) {
    section="sources"; property=null;
    $$("nav a").forEach(a=>a.hash==="#sources"?a.setAttribute("aria-current","page"):a.removeAttribute("aria-current"));
    $("#heading").textContent="Manage";
    $("#add").hidden=demo||["#pilot","#pdf","#server","#workflows"].includes(location.hash)||healthRoutes.includes(location.hash);
    $("#add").innerHTML=icon("plus")+"Add source";
    window.scrollTo(0,0);
    return sourcesPage();
  }
  $("#add").hidden=false;
  if(["#unassigned","#unclassified","#missing"].includes(location.hash)){
    $("#coverage").value=location.hash.slice(1);
    $("#extra").hidden=false;
    $("#more").setAttribute("aria-expanded","true");
  }
  const pdfFilter=location.hash.match(/^#pdf\/(unprocessed|queued|running|ready|partial|empty|failed)$/);
  if(pdfFilter) {
    $("#pdf_state").value=pdfFilter[1];
    $("#extra").hidden=false;
    $("#more").setAttribute("aria-expanded","true");
  }
  const match=location.hash.match(/^#property\/(\d+)$/);
  section=mapMatch?"map":directory?"calvert":match?"property":location.hash==="#starred"?"starred":location.hash==="#properties"?"properties":"documents";
  property=null;
  $("#property").innerHTML="";
  const cad=location.hash==="#cad";
  const showFileTabs=section==="starred"||(section==="documents"&&(cad||location.hash==="#documents"));
  $("#drawingTabs").hidden=!showFileTabs;
  $$("#drawingTabs a").forEach(a=>a.hash===(section==="starred"?"#starred":cad?"#cad":"#documents")?
    a.setAttribute("aria-current","page"):a.removeAttribute("aria-current"));
  $("#format").parentElement.hidden=cad;
  $("#pdf_state").parentElement.hidden=cad;
  $("#unassigned").parentElement.hidden=!!match;
  const navKey=mapMatch?"map":match||directory||section==="properties"?"properties":section==="starred"?"documents":section;
  $$("nav a").forEach(a=>{
    const active=a.hash==="#"+navKey;
    if(active) a.setAttribute("aria-current","page");
    else a.removeAttribute("aria-current");
  });
  $("#add").innerHTML=icon("plus")+(propMode()?"Add property":"Add files");
  if(mapMatch){
    document.title="Property map · FileMapMD"+(demo?" sample":"");
    $("#heading").textContent="Map";
    $("#add").hidden=true;
    $("#controls").hidden=true;
    window.scrollTo(0,0);
    if(typeof mapPage!=="function"){
      $("#mapContainer").innerHTML='<div class="empty"><h2>Restart FileMapMD to enable the property map.</h2></div>';
      return;
    }
    return mapPage($("#mapContainer"),mapMatch[2]||"",mapMatch[1]||(mapMatch[2]?"calvert":""));
  }
  if(directory){
    $("#heading").textContent="County directory";
    document.title="County directory · FileMapMD";
    $("#search").placeholder="Search address, tax account, lot, plat or legal description";
    $("#search").value=directory[2]||"";
    $("#add").hidden=true;
    $("#controls").hidden=true;
    $("#countyStatus").textContent="";
    $("#results").textContent="";
    window.scrollTo(0,0);
    if(typeof refreshCounty!=="function"){
      renderError(new Error("Restart FileMapMD to enable the county directory."));
      return;
    }
    return refresh();
  }
  $("#search").placeholder=window.innerWidth<700?(propMode()?"Search properties":"Search files, PDF text, or parcels"):propMode()?"Search by address, subdivision, lot, parcel ID, or owner":match?"Search documents at this property":
    section==="starred"?"Search starred documents":"Search address, parcel ID, project number, filename, or PDF text";
  $("#heading").textContent=propMode()?"Properties":section==="starred"?"Starred":"Files";
  if(cad){
    $("#heading").textContent="Drawings";
    $("#search").placeholder="Search drawings by project, address, layer or sheet";
    if(typeof cadHub==="function")cadHub($("#property"));
    else $("#property").textContent="Restart FileMapMD to enable Civil 3D tools.";
  }
  if (match) {
    try {
      const p=await request("properties/"+match[1]);
      if (location.hash!==match[0]) return;
      property=p;
      $("#heading").textContent=street(p);
      $("#property").innerHTML=propertyOverview(p);
    } catch(e) {renderError(e);return;}
  }
  $("#source_id").innerHTML='<option value="">All sources</option>';
  const routeId=ticket;
  try {
    const roots=await request("sources");
    if (routeId!==requestId) return;
    $("#source_id").innerHTML='<option value="">All sources</option>'+roots.items.map(r=>'<option value="'+r.id+'">'+esc(r.name)+'</option>').join("");
    const sourceMatch=location.hash.match(/^#source\/(\d+)$/);
    if (sourceMatch && roots.items.some(r=>r.id===Number(sourceMatch[1]))) {
      $("#source_id").value=sourceMatch[1];
      $("#extra").hidden=false;
      $("#more").setAttribute("aria-expanded","true");
    }
  } catch(err) {toast(err.message);}
  if(ticket!==requestId)return;
  if(restore && !restoreSavedView(restore)){
    $("#results").innerHTML='<div class="empty"><h2>Saved filter unavailable</h2><p>Review your source and filter settings before running this search.</p><a href="#workflows">Manage saved searches</a></div>';
    $("#count").textContent="";
    $("#pager").replaceChildren();
    return;
  }
  document.title=$("#heading").textContent+" · FileMapMD"+(demo?" sample":"");
  if(typeof loadSavedSearchBar==="function")loadSavedSearchBar($("#savedBar"),section);
  window.scrollTo(0,0);
  await refresh();
}

function modal(title, body, style="") {
  const el=document.createElement("dialog");
  el.className=style;
  el.setAttribute("aria-label",title);
  el.innerHTML='<div class="modalHead"><h2>'+esc(title)+'</h2><button class="icon" aria-label="Close" data-close>'+icon("x")+'</button></div>'+body;
  document.body.append(el);
  el.addEventListener("close",()=>el.remove(),{once:true});
  el.addEventListener("cancel",e=>{if(el.dataset.busy)e.preventDefault();});
  el.addEventListener("click",e=>{
    if (el.dataset.busy) return;
    if (e.target.closest("[data-close]")) el.close();
    if (e.target===el && (e.clientX<el.getBoundingClientRect().left || e.clientX>el.getBoundingClientRect().right) && !el.querySelector("form")) el.close();
  });
  el.showModal();
  return el;
}
const warning = () => demo?'<div class="notice">This is a temporary sample library. Use fictional data only. Changes disappear when the server stops.</div>':"";
function formDialog(title,body,saveLabel,onSubmit) {
  const el=modal(title,'<form>'+warning()+body+'<div class="error" role="alert" hidden></div><div class="buttons">'+
    '<button type="button" class="secondary" data-close>Cancel</button><button class="primary" type="submit">'+saveLabel+'</button></div></form>');
  const form=$("form",el);
  const submit=$('[type="submit"]',el);
  const error=$(".error",el);
  form.onsubmit=async e=>{
    e.preventDefault();
    if (el.dataset.busy) return;
    error.hidden=true;
    el.dataset.busy="1";
    const data=Object.fromEntries(new FormData(form));
    $$("button,input,select,textarea",el).forEach(c=>c.disabled=true);
    try {
      await onSubmit(data,submit);
      el.close();
    } catch(err) {
      error.hidden=false;
      error.textContent=err.message;
      error.scrollIntoView({block:"nearest"});
    } finally {
      delete el.dataset.busy;
      $$("button,input,select,textarea",el).forEach(c=>c.disabled=false);
      submit.textContent=saveLabel;
    }
  };
  return el;
}
function input(label,name,values={},placeholder="",max=120,type="text") {
  return '<label>'+label+'<input name="'+name+'" type="'+type+'" value="'+esc(values[name])+
    '" maxlength="'+max+'" placeholder="'+esc(placeholder)+'"></label>';
}
function notes(values) {
  return '<label>Notes<textarea name="notes" rows="2" maxlength="4000" placeholder="Optional details">'+esc(values.notes)+'</textarea></label>';
}
function propertyForm(p={},after=null) {
  const lookup=(demo||p.id)?"":'<button type="button" class="secondary" data-calvert>'+icon("search")+'Look up a Calvert County account</button>';
  const el=formDialog(p.id?"Edit property":"Add property",lookup+'<p>Enter an address, parcel ID, or subdivision and lot.</p>'+
    input("Street address","address",p,"1842 Willow Creek Ln",300)+'<div class="formgrid">'+
    input("City","city",p)+input("State / region","state",p,"",80)+input("ZIP / postal code","zip",p,"",24)+
    input("County","county",p)+input("Parcel ID","parcel_id",p)+input("Owner / client","owner",p,"",200)+
    input("Tax map","tax_map",p,"0021",40)+input("Grid","grid",p,"0014",40)+input("Parcel","parcel_no",p,"0123",40)+
    input("Subdivision","subdivision",p,"Pine Ridge",200)+input("Lot","lot",p,"14",40)+
    input("Block","block",p,"B",40)+input("Section","section",p,"3",40)+'</div>'+
    notes(p),p.id?"Save changes":"Add property",async data=>{
      const result=await request(p.id?"properties/"+p.id:"properties",data);
      if (after) after(result);
      else if(p.id) await route();
      else location.hash="#property/"+result.id;
      toast(p.id?"Property updated":"Property added");
    });
  if(lookup) $("[data-calvert]",el).onclick=()=>{
    const form=formDialog("Calvert County lookup",
      '<p>Enter the two-digit district and six-digit account number. Only these numbers and the county code go to Maryland Open Data.</p>'+
      input("Tax account","account",{},"DD-AAAAAA",16)+
      '<p>Review the returned address and parcel ID in the property form before saving. Any details you typed stay in place.</p>',
      "Look up account",async data=>{
        const record=await request("calvert/preview",data);
        for(const name of ["address","city","county","state","zip","parcel_id"]){
          const existing=el.querySelector('[name="'+name+'"]').value.trim().toLowerCase();
          if(existing && record[name] && existing!==record[name].toLowerCase()) {
            throw new Error("The returned "+name.replace("_"," ")+" differs from the form. Clear it before using this account.");
          }
        }
        for(const [name,value] of Object.entries(record)){
          const field=el.querySelector('[name="'+name+'"]');
          if(field&&!field.value.trim())field.value=value;
        }
      });
    $('[name="account"]',form).focus();
  };
  $('[name="address"]',el).focus();
}
function propertyPicker(el, initial) {
  const field=$(".picker input",el);
  const box=$(".suggestions",el);
  let selected=null, delay, lookup=0;
  const hide=()=>{box.hidden=true;lookup++;};
  function select(p) {
    selected=p;
    field.value=p?propLabel(p):"";
    $(".picker .icon",el).hidden=!p;
    hide();
  }
  select(initial);
  async function suggest() {
    const current=++lookup;
    const q=field.value.trim();
    try {
      const [propsRes, countyRes]=await Promise.all([
        request("properties?limit=8&q="+encodeURIComponent(q)),
        !demo && q.length>=2 ? request("counties/search?q="+encodeURIComponent(q)).catch(()=>({items:[]})) : Promise.resolve({items:[]})
      ]);
      if (lookup!==current) return;
      const items=propsRes.items||[];
      const existingKeys=new Set(items.map(p=>(p.county||"").toLowerCase()+"|"+(p.parcel_id||"").replace(/[\s.-]/g,"")));
      const countyItems=(countyRes.items||[]).filter(c=>!existingKeys.has((c.county||"").toLowerCase()+"|"+(c.parcel_id||"").replace(/[\s.-]/g,"")));
      box.hidden=false;
      const propHtml=items.map((p,index)=>'<button type="button" data-choice="'+index+'">'+esc(propLabel(p))+
        '<small>'+esc(p.parcel_id||"Property #"+p.id)+'</small></button>').join("");
      const countyHtml=countyItems.map((c,index)=>'<button type="button" data-county-choice="'+index+'">'+esc(c.address||"Parcel "+c.parcel_id)+
        '<small>'+esc([c.county,c.parcel_id,c.subdivision,c.lot&&"Lot "+c.lot,"adds automatically"].filter(Boolean).join(" · "))+'</small></button>').join("");
      box.innerHTML=(propHtml+countyHtml)||'<p>No properties or county parcels found. Use “New property” to create one.</p>';
      $$("[data-choice]",box).forEach(btn=>btn.onclick=()=>select(items[+btn.dataset.choice]));
      $$("[data-county-choice]",box).forEach(btn=>btn.onclick=async()=>{
        const c=countyItems[+btn.dataset.countyChoice];
        btn.disabled=true;
        try {
          const saved=await request("properties/ensure-county",{county:c.county_slug,account:c.parcel_id});
          select(saved);
        } catch(err) {
          btn.disabled=false;
          toast(err.message);
        }
      });
    } catch(e){if(current===lookup){box.hidden=false;box.textContent=e.message;}}
  }
  field.oninput=()=>{
    selected=null;
    $(".picker .icon",el).hidden=!field.value;
    hide(); clearTimeout(delay); delay=setTimeout(suggest,170);
  };
  field.onfocus=()=>{if(!selected)suggest();else field.select();};
  field.onkeydown=e=>{
    if (["ArrowDown","Enter"].includes(e.key)&&!box.hidden) {
      e.preventDefault();$("button",box)?.focus();
    }
  };
  $(".picker",el).onfocusout=e=>{
    if(!e.currentTarget.contains(e.relatedTarget)){clearTimeout(delay);hide();}
  };
  $(".picker .icon",el).onclick=()=>select(null);
  $("[data-newprop]",el).onclick=()=>propertyForm({},select);
  return ()=>{
    if (!selected && field.value.trim()) throw new Error("Choose a property from the list, create one, or clear the address.");
    return selected?.id||null;
  };
}
let pickerNumber=0;
function pickerMarkup() {
  const id="addressSearch"+(++pickerNumber);
  return '<div class="propLabel"><label for="'+id+'">Property</label><button type="button" class="text" data-newprop>'+
    icon("plus")+'New property</button></div><div class="picker"><input id="'+id+'" autocomplete="off" maxlength="300" placeholder="Search properties or county parcels…">'+
    '<button type="button" class="icon" aria-label="Unassign property">'+icon("x")+'</button><div class="suggestions" hidden></div></div>';
}
function metadata(d={}) {
  return pickerMarkup()+
    '<div class="titleInput">'+input("Document title","title",d,"Use filename",300)+'</div>'+
    '<div class="formgrid"><label>Document type<select name="category">'+options(info.categories,"Detect from filename",d.category)+'</select></label>'+
    input("Project number","project_number",d,"e.g. 26-0182")+input("Document date","doc_date",d,"",10,"date")+
    input("Revision","revision",d,"e.g. A or 02",80)+'</div>'+input("Tags","tags",d,"e.g. zoning, approved",600)+notes(d);
}
function editDoc(d,drawer) {
  const el=formDialog("Edit document",metadata(d),"Save changes",async data=>{
    data.property_id=getId();
    const updated=await request("documents/"+d.id,data);
    drawer.close(); showDocument(updated);
    if(section==="property")loadPropertyHistory(property.id);
    await refresh();
  });
  const getId=propertyPicker(el,d.property_id?{...d,id:d.property_id}:null);
}
function upload(revisionOf=null,drawer=null) {
  let files=[];
  const revision=!!revisionOf;
  const el=formDialog(revision?"Add revision":"Add files",
    (!revision&&!demo?'<div class="optionRow">Already have a project folder?<button type="button" class="text" data-help="link">'+icon("link")+'Link a folder</button></div>':"")+
    (revision?'<p>Keep all prior versions of <b>'+esc(revisionOf.title)+'</b> available for download.</p>':"")+
    '<label class="drop">'+icon("upload")+'<span><b>Choose '+(revision?'a file':'files')+'</b> or drag and drop here</span>'+
    '<small>CAD, PDF, images, and other files up to 4 GiB each</small><input type="file" '+(revision?"":"multiple")+'></label>'+
    '<div class="chosen" hidden></div>'+(revision?input("Revision","revision",{},"e.g. B or 03",80):metadata()),
    revision?"Save revision":"Add files",async (data,submit)=>{
      if (!files.length) throw new Error("Choose at least one file.");
      if (!revision) data.property_id=getId();
      if(files.some(file=>!file.size||file.size>4*1024**3)) throw new Error("Choose nonempty files up to 4 GiB each.");
      if(files.length>1) data.title="";
      const failures=[], retry=[];
      let result;
      for (const [i,file] of files.entries()) {
        submit.textContent="Saving "+(i+1)+" of "+files.length+"…";
        try {
          result=await request(revision?"documents/"+revisionOf.id+"/revisions":"documents",data,file);
        } catch(e) { failures.push(file.name+" — "+e.message);retry.push(file); }
      }
      if (failures.length) {
        const added=files.length-retry.length;
        choose(retry);
        await refresh();
        throw new Error((added?plural(added,"file")+" stored. ":"")+"Please check the remaining files.\n"+failures.join("\n"));
      }
      if(revision) {drawer.close();showDocument(result);}
      if(section==="property"&&property)loadPropertyHistory(property.id);
      if(!revision && section!=="documents" && (!property||property.id!==data.property_id)) location.hash="#documents";
      else if(!revision)clearFilters();
      await refresh();
      toast(revision?"Revision saved":plural(files.length,"file")+" added");
    });
  const getId=revision?null:propertyPicker(el,property);
  const drop=$(".drop",el), chosen=$(".chosen",el);
  function choose(selection) {
    files=Array.from(selection);
    if(revision&&files.length>1) {chosen.hidden=false; chosen.textContent="Select just one revision file.";files=[];return;}
    chosen.hidden=!files.length;
    chosen.textContent=files.length===1?files[0].name+" · "+fmtSize(files[0].size):
      plural(files.length,"file")+" · "+fmtSize(files.reduce((s,f)=>s+f.size,0))+" · Shared details apply to all files.";
    if(!revision) $(".titleInput",el).hidden=files.length>1;
  }
  $("input",drop).onchange=e=>choose(e.target.files);
  drop.ondragover=e=>{e.preventDefault();drop.classList.add("drag");};
  drop.ondragleave=()=>drop.classList.remove("drag");
  drop.ondrop=e=>{
    e.preventDefault();drop.classList.remove("drag");
    if(!el.dataset.busy) choose(e.dataTransfer.files);
  };
}

function showDocument(d, hit) {
  const preview=/\.(pdf|png|jpe?g|webp)$/i.test(d.filename);
  const linked=d.storage==="link";
  const drawer=modal("Document details",
    '<div class="detail"><div class="summary">'+fileIcon(d)+'<div><h2>'+esc(d.title)+'</h2><p>'+esc(d.filename)+'</p></div>'+star(d)+'</div>'+
    '<div class="detailButtons">'+download(d,true)+(preview?'<a class="secondary" target="_blank" rel="noopener" href="'+apiBase+'files/'+d.version_id+'?preview=1">'+icon("open")+'Preview</a>':"")+
    '<button class="secondary" data-edit>'+icon("edit")+'Edit</button></div>'+
    (/\.(dwg|dxf)$/i.test(d.filename)?'<section class="cadDetail" aria-label="Drawing inspection"><p>Checking drawing tools…</p></section>':
      d.format==="CAD"?'<p>Open the drawing in compatible CAD software. Keep its external references with it.</p>':"")+
    (d.format==="PDF"?'<section class="pdfDetail" aria-label="PDF text"><h3>PDF text</h3><p>Checking index…</p></section>':"")+
    '<h3>Property</h3><div class="cardProp">'+icon("pin")+propLink(d)+'</div>'+
    (d.property_id?'<button class="text" data-prior-property="'+d.property_id+'">Prior work</button>':"")+
    pairs([["Parcel ID",d.parcel_id],["Owner / client",d.owner],["Subdivision & lot",lotLabel(d)]])+
    (d.detected?.category?'<details class="detected"><summary>Detected from name and path</summary>'+
      pairs([["Subdivision",d.detected.subdivision],["Lot",d.detected.lot],["Block",d.detected.block],
        ["Section",d.detected.section],["Project number",d.detected.project_number],["Type",d.detected.category],
        ["Revision",d.detected.revision]])+'</details>':"")+
    '<h3>File information</h3>'+pairs([["Document type",d.category],["Project number",d.project_number||"—"],
    ["Document date",fmtDate(d.doc_date)],["Revision",d.revision||"—"],["File size",fmtSize(d.size)],
    ["Storage",linked?"Linked file":"Stored copy"],["Tags",d.tags],["Notes",d.notes]])+
    (linked?'<h3>Source path</h3><p class="path">'+esc(d.source_path)+'</p><button class="text" data-copy-path>Copy path for Civil 3D</button>'+
      (d.source_id?'<p>'+(d.missing?'Missing on the latest complete scan. ':'')+'<a class="text" href="#sources">'+esc(d.source_name)+'</a></p>':'<p>Run the folder import again to refresh changes to the original file.</p>'):
    '<div class="history"><h3>Revision history</h3><button class="text" data-revision>'+icon("plus")+'Add revision</button></div>'+
    d.versions.map((v,i)=>'<div class="version"><div><b>'+esc(v.revision?"Rev "+v.revision:"Version "+(d.versions.length-i))+
      (i===0?' · Current':'')+'</b><small>'+esc(v.filename)+' · '+new Date(v.added_at).toLocaleDateString("en-US",{month:"short",day:"numeric",year:"numeric"})+'</small></div>'+download(v)+'</div>').join(""))+
    '</div>',"drawer");
  if(d.format==="PDF")pdfDetail(drawer,d,hit);
  if($(".cadDetail",drawer)&&typeof cadDetail==="function")cadDetail(drawer,d);
  if(linked) $("[data-copy-path]",drawer).onclick=async e=>{
    try {await navigator.clipboard.writeText(d.source_path);e.target.textContent="Path copied";}
    catch {e.target.textContent="Select the source path above to copy it";}
  };
  $("[data-edit]",drawer).onclick=()=>editDoc(d,drawer);
  if(!linked) $("[data-revision]",drawer).onclick=()=>upload(d,drawer);
  const address=$(".address",drawer);
  if(address) address.onclick=()=>drawer.close();
}
function help() {
  const linkHelp='<h3>Link a project folder</h3><p>In the local library, choose <b>Add files</b>, then <b>Link a folder</b>. Preview the files, optionally assign a property, and confirm. The repository also includes a <b>Link Folder.cmd</b> shortcut.</p>'+
    '<p>Linked files stay in their original folders. Keep the source drive connected and repeat the scan after files change. The folder tool always works with your local library.</p>';
  modal("Library help",'<div class="detail helpText">'+'<h3>Scan shared folders</h3><p>Open <b>Manage → More → Pilot</b> to measure two trial scans in a temporary catalog. Use <b>Manage → Sources</b> to register folders, set recognition rules, and schedule repeat scans. Open <b>Health</b> to check coverage, possible duplicates and revision groups. In <b>Match review</b>, assign files to suggested properties or dismiss a suggestion. Use a UNC path for shared Civil 3D projects.</p><h3>Search Maryland counties</h3><p>Open <a href="#county/calvert" class="text">County directory</a> under Properties. Pick any of the 24 Maryland jurisdictions, download its public records, then find accounts by address, tax ID or legal description before adding them to company properties.</p><h3>Find a document</h3><p>Search by address, parcel ID, project number, filename, owner, or notes. Combine words like <b>Willow site</b>. Press <kbd>/</kbd> to search. Use <a class="text" href="#pdf">Manage → More → PDF text</a> to index approved PDFs, including scanned pages. Search results show the matching page. Check OCR against the original before using a value. Under <a class="text" href="#cad">Civil 3D drawings</a>, inspect a DWG or DXF to preview its linework and search its text, layers and block attributes.</p>'+
    '<h3>Prior work near this lot</h3><p>Open a property or select a parcel on the map, then choose <b>Prior work near this lot</b>. Compare projects on this property with nearby jobs. Open a project to review expected files, confirm issued revisions and link drawings to plan sets.</p>'+
    '<h3>Store a copy</h3><p>Choose <b>Add files</b> to upload one or more files. You can create a property as you go. Open a document to edit its details or add a revision. For CAD drawings with external references, link the project folder or upload a ZIP of the complete package.</p>'+
    linkHelp+'<h3>Local storage</h3><p>Back up the whole library data folder with the server stopped. Keep separate backups of linked originals.</p>'+
    '<a href="'+(demo?"/":"/demo/")+'" class="text">'+(demo?"Return to local library":"Explore sample library")+icon("right")+'</a></div>');
}
async function action(e) {
  const button=e.target.closest("button,a");
  const el=button||e.target.closest("[data-row],[data-prop]");
  if(!el||el.disabled) return;
  const a=el.dataset;
  try {
    if(a.page) {page+=+a.page;await refresh();$(section==="calvert"?"#propertyTabs":"#controls")?.scrollIntoView({block:"start"});}
    else if(a.view) {view=a.view;await refresh();}
    else if(a.priorProperty) openPriorWork({property_id:a.priorProperty});
    else if(a.prop) location.hash="#property/"+a.prop;
    else if(a.doc||a.row) showDocument(await request("documents/"+(a.doc||a.row)),a.hit||$("[data-hit]",el)?.dataset.hit);
    else if(a.star) {
      const starred=el.getAttribute("aria-pressed")!=="true";
      el.disabled=true;
      try {
        await request("documents/"+a.star,{starred});
        el.setAttribute("aria-pressed",String(starred));
        el.title=starred?"Remove from starred":"Star document";
        el.setAttribute("aria-label",el.title);
        await refresh();
      } finally {el.disabled=false;}
    } else if("upload" in a) upload();
    else if("clear" in a) {clearFilters();await refresh();}
    else if("sources" in a) location.hash="#sources";
    else if("help" in a) linkFolder(el.closest("dialog"));
    else if("retry" in a) await init();
    else if("create" in a) propertyForm();
    else if("editprop" in a) propertyForm(property);
  } catch(err) {toast(err.message);}
}
function bind() {
  $$("[data-icon]").forEach(el=>el.insertAdjacentHTML("afterbegin",icon(el.dataset.icon)));
  $("#mode").href=demo?"/":"/demo/";
  $("#mode").innerHTML=demo?icon("sample")+'Sample <span>Exit</span>':'<i></i>Local library';
  $("#mode").title=demo?"Return to local library":"Explore sample library";
  $("#mode").classList.toggle("sample",demo);
  $("#add").onclick=()=>section==="sources"?chooseSource():propMode()?propertyForm():upload();
  $("#search").oninput=()=>{
    clearTimeout(timer);
    $("#clear").hidden=!$("#search").value;
    $("kbd").hidden=!$("#clear").hidden;
    $("#exportCsv").disabled=true;
    ++requestId;
    page=1; timer=setTimeout(refresh,180);
  };
  $("#clear").onclick=()=>{$("#search").value="";$("#search").focus();page=1;refresh();};
  $("#reset").onclick=()=>{clearFilters(false);refresh();};
  $("#more").onclick=()=>{
    $("#extra").hidden=!$("#extra").hidden;
    $("#more").setAttribute("aria-expanded",String(!$("#extra").hidden));
  };
  if($("#saveSearch"))$("#saveSearch").onclick=()=>typeof openSaveSearchDialog==="function"&&openSaveSearchDialog();
  if($("#exportCsv"))$("#exportCsv").onclick=()=>typeof exportCurrentCsv==="function"&&exportCurrentCsv();
  for(const key of [...fields,"unassigned"]) $("#"+key).onchange=()=>{page=1;refresh();};
  document.addEventListener("click",action);
  document.addEventListener("keydown",e=>{
    if(section!=="sources"&&e.key==="/"&&!$("dialog[open]")&&!e.target.matches("input,select,textarea")&&!e.ctrlKey&&!e.altKey&&!e.metaKey) {
      e.preventDefault();
      (section==="map"?$("#mapQuery"):$("#search"))?.focus();
    }
  });
  window.addEventListener("hashchange",route);
}
async function init() {
  try {
    info=await request("info");
    $("#category").innerHTML=options(info.categories,"All types");
    $("#format").innerHTML=options(info.formats,"All formats");
    await route();
  } catch(e) {renderError(e);}
}
bind();
init();

function linkFolder(parent) {
  if (demo) return;
  formDialog("Link a project folder",
    '<p>Search existing drawings and documents without copying them. Choose a folder on this computer or a connected drive. You can review the scan before saving.</p>'+
    '<div class="notice">FileMapMD will include subfolders. Select only project folders that you want in this local library. Original files must stay accessible.</div>',
    "Choose folder",async (_,button)=>{
      button.textContent="Selecting and scanning…";
      const preview=await request("folders/preview",{});
      if (!preview.cancelled) reviewFolder(preview,parent);
    });
}

function reviewFolder(preview,parent) {
  const el=formDialog("Review folder",'<p class="path">'+esc(preview.folder)+'</p>'+
    '<div><h3>'+plural(preview.eligible,"eligible file")+'</h3>'+
    '<p>'+preview.skipped+' skipped · '+preview.other+' other formats · '+plural(preview.errors,"error")+'</p></div>'+
    (preview.sample.length?'<div class="samplePaths"><b>Sample paths</b>'+preview.sample.map(path=>'<small>'+esc(path)+'</small>').join("")+'</div>':"")+
    (preview.eligible?pickerMarkup()+'<p>This property applies to new files only. Existing links keep their assignments. Rescanning refreshes changed files without removing missing ones.</p>':
      '<p>Choose another project folder or check your access to this location.</p>'),
    preview.eligible?"Link files":"Done",async (_,button)=>{
      if (!preview.eligible) return;
      const data={token:preview.token,property_id:getId()};
      button.textContent="Linking files…";
      const result=await request("folders/apply",data);
      parent?.close();
      if (section!=="documents" && (!property||property.id!==data.property_id)) location.hash="#documents";
      else if(!revision)clearFilters();
      await refresh();
      const message=plural(result.created,"new link")+" · "+result.updated+" updated · "+result.unchanged+" unchanged";
      if (result.errors) {
        modal("Scan completed with errors",'<div class="detail"><h3>'+message+'</h3><p>'+plural(result.errors,"error")+
          '. Check the FileMapMD console for paths. Correct any access issues and repeat the scan.</p></div>');
      } else toast(message);
    });
  const getId=preview.eligible?propertyPicker(el,property):null;
}

