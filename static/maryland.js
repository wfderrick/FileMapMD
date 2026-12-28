"use strict";

let countyTimer;
let countyCatalog = [];
const countyPlat = p=>[["Lot",p.lot],["Block",p.block],["Section",p.section]]
  .filter(([,v])=>v).map(([label,v])=>label+" "+v).join(" · ");
const countyDate = iso=>new Date(iso).toLocaleDateString(undefined,{month:"short",day:"numeric",year:"numeric"});
const countyStreet = p => [p.address||"No street address",p.unit].filter(Boolean).join(" · ");
const countyCounts = p => plural(p.documents,"document")+" · "+plural(p.projects,"project");
const countySlug = () => (typeof selectedCounty==="string" && selectedCounty) || "calvert";

async function loadCountyCatalog(force = false) {
  if (!force && countyCatalog.length) return countyCatalog;
  try {
    const res = await request("counties");
    countyCatalog = res.items || [];
  } catch {
    countyCatalog = [{slug:"calvert", name:"Calvert County", short:"Calvert", downloaded:false, total:0}];
  }
  return countyCatalog;
}

function countyPickerMarkup(items, current) {
  return `<label class="countyPick">County
    <select id="countyPick" aria-label="Maryland county">
      ${items.map(c=>`<option value="${esc(c.slug)}" ${c.slug===current?"selected":""}>${esc(c.short)}${c.downloaded?" · downloaded":""}</option>`).join("")}
    </select>
  </label>`;
}

function countyStatus(status) {
  clearTimeout(countyTimer);
  const box=$("#countyStatus");
  const sample="Fictional accounts for testing. The sample library never contacts Maryland.";
  const updated=status.total?`${status.total.toLocaleString()} accounts · Refreshed ${countyDate(status.refreshed)}
    · Source updated ${countyDate(status.source_stamp*1000)}`:`Download the ${status.short||"county"} directory to search locally, even without an internet connection.`;
  const progress=status.running?`<p role="status">Updating · ${status.loaded.toLocaleString()} of ${status.expected.toLocaleString()||"…"} accounts</p>`:"";
  const downloaded = countyCatalog.filter(c=>c.downloaded).length;
  box.innerHTML=`<div class="countyStatusMain">${countyPickerMarkup(countyCatalog, status.slug||countySlug())}
    <strong>${demo?"Sample directory":"Maryland Open Data"} · ${esc(status.name||"Maryland")}</strong>
    <p>${demo?sample:updated}</p>${progress}
    ${!demo?`<p class="countySaved">${downloaded} of ${countyCatalog.length||24} Maryland jurisdictions downloaded locally.</p>`:""}
    ${status.error?`<p role="alert">${esc(status.error)} ${status.failed_at ? esc(new Date(status.failed_at).toLocaleString()) : ""}</p>`:""}
    ${status.skipped_features ? `<p>Skipped ${Number(status.skipped_features)} invalid boundary features.</p>`:""}</div>
    ${demo?"":`<button class="secondary" type="button">${icon(status.running?"x":"refresh")}
        ${status.running?"Cancel refresh":status.total?"Refresh directory":"Download directory"}</button>`}`;
  const pick=$("#countyPick", box);
  if(pick) pick.onchange=()=>{
    selectedCounty=pick.value;
    location.hash="#county/"+selectedCounty;
  };
  if(!demo)$("button.secondary",box).onclick=async e=>{
    if(status.running){
      e.currentTarget.disabled=true;
      try{await request("calvert/cancel",{county:status.slug||countySlug()});}
      catch(err){toast(err.message);}
    }else{
      const label=status.name||"this county";
      formDialog(status.total?`Refresh ${label}`:`Download ${label}`,
        `<p>Fetch public tax accounts, addresses, legal descriptions, land areas and coordinates for <b>${esc(label)}</b> from Maryland Open Data.</p>`+
        "<p>Search stays local. FileMapMD sends no company data. A successful refresh replaces only the public directory. Company properties and files stay unchanged.</p>",
        status.total?"Start refresh":"Download directory",async ()=>{
          const result=await request("calvert/refresh",{county:status.slug||countySlug()});
          if(section==="calvert")countyStatus(result);
        });
    }
  };
  if(status.running)countyTimer=setTimeout(async()=>{
    const current=requestId;
    try{
      const next=await request("calvert/status?county="+encodeURIComponent(status.slug||countySlug()));
      if(section!=="calvert"||requestId!==current)return;
      if(next.running)countyStatus(next);
      else {toast(next.error||"Directory refreshed"); countyCatalog=[]; await refresh();}
    }catch(err){if(section==="calvert")renderError(err);}
  },1800);
}

function countyRow(p,i) {
  const history=p.company.length===1?countyCounts(p.company[0]):
    p.company.length?plural(p.company.length,"property"):"";
  return `<button type="button" class="countyRow" data-county="${i}">
    <span class="countyAddress"><strong>${esc(countyStreet(p))}</strong>
      <small>${esc([place(p),p.zip].filter(Boolean).join(" "))}</small></span>
    <span class="countyPan">${esc(p.parcel_id)}</span>
    <span class="countyLegal">${esc(countyPlat(p)||p.subdivision_name||"—")}<small>${esc([p.subdivision_name&&countyPlat(p)?p.subdivision_name:"",p.legal].filter(Boolean).join(" · "))}</small></span>
    <span class="countyArea">${p.acres?esc(p.acres)+" ac":"—"}</span>
    <span class="countyWork">${history?`<b>${history}</b>`:"Not in library"}</span>${icon("right")}
    </button>`;
}

function showCounty(p,status) {
  const linked=p.company.map(item=>`<a class="countyCompany" href="#property/${item.id}"><span>
    <strong>${esc(item.address||item.parcel_id)}</strong><small>${countyCounts(item)}</small></span>${icon("right")}</a>`).join("");
  const countyName=status.name||p.county||"Maryland";
  const plats=status.plats_cid||"CA";
  const drawer=modal("County record",`<div class="detail">
    <div class="summary"><span class="tile">${icon("pin")}</span><div><h2>${esc(countyStreet(p))}</h2>
      <p>${esc([place(p),p.zip].filter(Boolean).join(" "))}</p></div></div>
    <h3>${esc(countyName)} · Maryland</h3>
    ${pairs([["Tax account",p.parcel_id],["Full account",(status.code||"")+(status.code?"-":"")+p.parcel_id],
      ["Tax map",p.tax_map||"—"],["Grid",p.grid||"—"],["Parcel",p.parcel_no||"—"],
      ["Plat ref",(p.plat_liber||p.plat_folio)?`Liber ${p.plat_liber||"—"} / Folio ${p.plat_folio||"—"}`:"—"],
      ["Deed ref",(p.deed_liber||p.deed_folio)?[p.deed_clerk,`${p.deed_liber||"—"} / ${p.deed_folio||"—"}`].filter(Boolean).join(" "):"—"],
      ["Lot",p.lot||"—"],["Block",p.block||"—"],["Section",p.section||"—"],
      ["Plat number",p.plat||"—"],["Subdivision",p.subdivision_name||p.subdivision_code||"—"],
      ["Land area",p.acres?p.acres+" acres":"—"],
      ["Latitude",p.latitude],["Longitude",p.longitude]])}
    ${demo?"":`<a class="text countyLink" target="_blank" rel="noopener" href="https://plats.msa.maryland.gov/pages/plats.aspx?cid=${encodeURIComponent(plats)}">${icon("open")}Look up on Plats.net ${icon("right")}</a>`}
    <h3>Legal description</h3><p class="countyDescription">${esc(p.legal||"Unavailable")}</p>
    <small>${demo?"Fictional demonstration record.":`Maryland Open Data · ed4q-f8tm · Retrieved ${countyDate(status.refreshed)}.
      Land area and coordinates are for reference only.`}</small>
    ${p.latitude&&p.longitude?`<a class="text countyLink" href="#map/${status.slug||countySlug()}/${p.parcel_id}" data-close>${icon("map")}View on property map ${icon("right")}</a>`:""}
    <h3>Company property</h3>
    ${p.company.length>1?"<p>Several properties use this tax account. Review each record before assigning documents.</p>":""}
    ${linked||`<p>No company property has this ${esc(status.short||"Maryland")} tax account. Check for an existing record with a missing or different ID before adding.</p>
       <button type="button" class="primary" data-county-add>${icon("plus")}Add to properties</button>`}
    </div>`,"drawer");
  const add=$("[data-county-add]",drawer);
  if(add)add.onclick=()=>{
    const dialog=formDialog("Add to company properties",
      `<p>Save the address and available lot, block and section under tax account <b>${esc(p.parcel_id)}</b>.</p>
       <div class="notice">${esc(countyStreet(p))}<br>${esc(countyPlat(p))}<br>${esc(p.legal)}</div>`+
      input("Confirmed subdivision (optional)","subdivision",{},"Enter a verified name",200)+
      "<p>Public directory refreshes will leave these details unchanged. Rescan registered folders to generate match suggestions.</p>",
      "Add property",async data=>{
        const saved=await request("calvert/add",{account:p.parcel_id,refreshed:status.refreshed,subdivision:data.subdivision,county:status.slug||countySlug()});
        drawer.close();
        location.hash="#property/"+saved.id;
        toast("Property added");
      });
    $("input",dialog).focus();
  };
}

async function refreshCounty(current,params) {
  clearTimeout(countyTimer);
  $("#clear").hidden=!$("#search").value;
  $("kbd").hidden=!$("#clear").hidden;
  $("#results").classList.add("isLoading");
  $("#results").setAttribute("aria-busy","true");
  if(!$("#results").childElementCount) $("#results").innerHTML='<div class="loadingState" role="status"><span class="spinner" aria-hidden="true"></span>Loading county directory…</div>';
  await loadCountyCatalog(true);
  const slug=countySlug();
  params.set("county", slug);
  if(/^(?:\d{2}[- ]?)?\d{2}[- ]?\d{4,16}$/.test(params.get("q")||"")){
    params.set("account",params.get("q"));
    params.delete("q");
  }
  try{
    const data=await request("calvert/directory?"+params);
    if(current!==requestId)return;
    if(page>1&&!data.items.length){page--;return refresh();}
    countyStatus(data.status);
    const results=$("#results");
    if(data.items.length){
      results.innerHTML=`<div class="countyTable">
        <div class="countyHead"><span>Property address</span><span>Tax account</span>
        <span>Lot and legal description</span><span>Area</span><span>Company records</span></div>
        ${data.items.map(countyRow).join("")}</div>`;
      $$("[data-county]",results).forEach(button=>{
        button.onclick=()=>showCounty(data.items[Number(button.dataset.county)],data.status);
      });
    }else if(data.status.total){
      results.innerHTML='<div class="empty"><h2>No matching accounts</h2><p>Try a shorter street name, lot number or full tax account.</p><button class="secondary" data-clear>Clear search</button></div>';
    }else{
      results.innerHTML=`<div class="empty"><span class="tile">${icon("map")}</span>
        <h2>${data.status.running?"Preparing directory":"Download a Maryland county to search locally"}</h2>
        <p>Pick any of the 24 Maryland jurisdictions. Public records stay separate from company files.</p>
        <a class="text" href="/demo/#county/calvert">Explore the sample directory ${icon("right")}</a></div>`;
    }
    const start=(page-1)*data.limit;
    $("#count").textContent=data.total?(start+1).toLocaleString()+"–"+(start+data.items.length).toLocaleString()+" of "+plural(data.total,"account"):"";
    $("#pager").innerHTML=data.total<=data.limit?"":`<button class="secondary" data-page="-1" ${page===1?"disabled":""}>${icon("left")}Previous</button>
      <button class="secondary" data-page="1" ${start+data.limit>=data.total?"disabled":""}>Next${icon("right")}</button>`;
  }catch(err){if(current===requestId)renderError(err);}
  finally {
    if(current===requestId){
      $("#results").classList.remove("isLoading");
      $("#results").removeAttribute("aria-busy");
    }
  }
}
