"use strict";
// Shared organization controls in the local operator console.
function lotLabel(p) {
  return [p.subdivision,p.lot&&"Lot "+p.lot,p.block&&"Block "+p.block,p.section&&"Section "+p.section]
    .filter(Boolean).join(" · ");
}

function recognitionFields(source={}) {
  return `<details class="recognition" ${source.layout||source.project_prefix||source.aliases?"open":""}>
    <summary>Recognition rules</summary>
    <p>Map folders from the selected root down. Use a field for each named level or * to skip one.</p>
    ${input("Folder layout","layout",source,"{subdivision}/{section}/{lot}",512)}
    <small>Use {subdivision}, {lot}, {block}, {section} and {project_number}. Extra folders below the layout are allowed.</small>
    ${input("Project prefix","project_prefix",source,"CE",16)}
    ${input("Document type codes","aliases",source,"SP=Site plan,HL=House location",2048)}
    <small>Available types include ${esc(info.categories.join(", "))}.</small>
    <div class="ruleCheck">
      <label>Example path from this source<input maxlength="1024" data-example placeholder="Pine Ridge/3/14/CE-102 HL Rev B.dwg"></label>
      <button class="secondary" type="button" data-test-rule>${icon("search")}Preview rules</button>
      <p data-rule-result role="status">This example uses text only. No file is opened.</p>
    </div></details>`;
}

function bindRecognition(form) {
  const button=$("[data-test-rule]",form);
  const message=$("[data-rule-result]",form);
  const example=$("[data-example]",form);
  button.onclick=async ()=>{
    const rules={};
    for(const k of ["layout","project_prefix","aliases"])rules[k]=$('[name="'+k+'"]',form).value;
    button.disabled=true;
    try {
      const f=await request("recognize",{rules,example:example.value.trim()||example.placeholder});
      message.textContent=[lotLabel(f),f.project_number&&"Project "+f.project_number,f.category,
        f.revision&&"Rev "+f.revision].filter(Boolean).join(" · ");
    }catch(e){message.textContent=e.message;}
    finally{button.disabled=false;}
  };
}

function bulkControls() {
  return `<div class="bulkTools"><label><input type="checkbox" data-page-all> Select page</label>
    <span role="status" id="selectionCount">0 selected</span>
    <button class="secondary" data-bulk="dismiss" disabled>Dismiss selected</button>
    <button class="primary" data-bulk="accept" disabled>${icon("check")}Assign selected</button></div>`;
}

function updateSelection(body, target) {
  const all=$("[data-page-all]",body);
  if(!all)return;
  const boxes=$$("[data-pick]",body);
  if(target===all)boxes.forEach(b=>b.checked=all.checked);
  const selected=boxes.filter(b=>b.checked);
  all.checked=selected.length===boxes.length;
  all.indeterminate=!!selected.length&&!all.checked;
  const conflict=new Set(selected.map(b=>b.closest("[data-document]").dataset.document)).size!==selected.length;
  $("#selectionCount",body).textContent=conflict?"Choose one property per file to assign":selected.length+" selected";
  $$("[data-bulk]",body).forEach(b=>b.disabled=!selected.length||(conflict&&b.dataset.bulk==="accept"));
}

function displayedMatch(row) {
  const d=row.dataset;
  return {document_id:+d.document,property_id:+d.property,reason:d.reason,confidence:d.confidence,property_updated:d.updated};
}

function reviewBatch(action) {
  const selected=$$("[data-pick]:checked").map(b=>b.closest("[data-document]"));
  const items=selected.map(displayedMatch);
  const accept=action==="accept";
  const label=accept?"Assign":"Dismiss";
  const summary=selected.map(row=>`<li><strong>${esc($("[data-doc]",row).textContent)}</strong>
    <small>${esc($(".address",row).textContent)}</small></li>`).join("");
  formDialog(label+" "+items.length+(items.length===1?" match?":" matches?"),
    `<p>${accept?"Each file will be linked to the property shown below.":"These suggestions will stay dismissed on future scans."}</p>
    <ul class="batchList">${summary}</ul>`, label+" selected",async()=>{
      const result=await request("matches/bulk",{action,items});
      toast(result.count+" suggestions "+(accept?"assigned":"dismissed"));
      if(location.hash==="#review")await loadSources();
    });
}

function propertyOverview(p) {
  return `<section class="propDetails propertyHub">
    <div class="cardTop"><a class="text" href="#properties">${icon("left")}All properties</a>
      <div class="buttons">
        <button type="button" class="secondary" data-prior-property="${p.id}">${icon("folder")}Prior work near this lot</button>
        <a class="secondary" href="${apiBase}export/property/${p.id}.csv" download>${icon("download")}CSV</a>
        <button type="button" class="secondary" data-watch-prop>${icon("star")}Watch</button>
        <button class="secondary" data-editprop>${icon("edit")}Edit property</button>
      </div></div>
    <div class="propertyOverview">
      <div><h2>${esc(lotLabel(p)||p.address||"Parcel "+p.parcel_id)}</h2>
        ${pairs([["Location",[place(p),p.zip].filter(Boolean).join(" ")],["Parcel ID",p.parcel_id],
        ["Tax map",p.tax_map],["Grid",p.grid],["Parcel",p.parcel_no],
        ["County",p.county],["Owner / client",p.owner],["Library ID",String(p.id)],["Notes",p.notes]])}
      </div><div id="propertyStats"></div>
    </div>
    ${p.map_account ? `<div class="buttons">
      ${p.calvert_account ? `<a class="text countyLink" href="#calvert/${esc(p.calvert_account)}">View Calvert County record ${icon("right")}</a>` : ""}
      <a class="text countyLink" href="#map/${esc(p.map_county)}/${esc(p.map_account)}">${icon("map")}View on map ${icon("right")}</a></div>` : ""}
    <details id="historyPanel"><summary>Document history</summary>
      <div id="historyBody"></div></details>
    </section>`;
}

async function loadPropertyHistory(id,num=1) {
  const box=$("#historyBody"), stats=$("#propertyStats");
  if(!box||property?.id!==id)return;
  box.innerHTML='<p class="scanCaption">Loading history…</p>';
  try{
    const h=await request("properties/"+id+"/history?page="+num+"&limit=8");
    if(!box.isConnected||property?.id!==id)return;
    const s=h.stats;
    const watchBtn=$("[data-watch-prop]");
    if(watchBtn&&typeof watchCurrentProperty==="function")watchBtn.onclick=()=>watchCurrentProperty(property,watchBtn);
    stats.innerHTML=[["Documents",s.documents],["Projects",s.projects],["CAD files",s.cad],["Linked",s.linked]]
      .map(([k,v])=>`<div><strong>${v.toLocaleString()}</strong><small>${k}</small></div>`).join("");
    box.innerHTML=h.total?`<p>Versions in the catalog, newest additions first. Download a specific stored version using its arrow. Linked files open their current version.</p>
      <ol class="timeline">${h.items.map(v=>`<li><time>${esc(new Date(v.added_at).toLocaleString())}</time>
        <div><button class="text" data-doc="${v.id}">${esc(v.filename)}</button>
        <small>${esc([v.category,v.project_number,v.revision&&"Rev "+v.revision,
          v.source_name||(v.storage==="link"?"Linked file":"Stored copy")].filter(Boolean).join(" · "))}</small></div>
        ${v.missing?'<span class="missing">Missing</span>':download(v)}</li>`).join("")}</ol>
      ${groupPager(h)}`:"<p>No documents recorded for this property yet.</p>";
    box.onclick=e=>{
      const target=e.target.closest("[data-group-page]");
      if(target)loadPropertyHistory(id,+target.dataset.groupPage);
    };
  }catch(e){box.textContent=e.message;}
}

function groupPager(data) {
  if(data.total<=data.limit)return "";
  const max=Math.ceil(data.total/data.limit);
  return `<div class="buttons groupPager"><button class="secondary" data-group-page="${data.page-1}" ${data.page===1?"disabled":""}>Previous</button>
    Page ${data.page} of ${max}<button class="secondary" data-group-page="${data.page+1}" ${data.page>=max?"disabled":""}>Next</button></div>`;
}

const healthRoutes=["#health","#duplicates","#revisions"];

function coverageReport(data) {
  function rate(count,total) {
    return total?(100*count/total).toLocaleString(undefined,{maximumFractionDigits:1})+"%":"—";
  }
  function coverage(label,key) {
    return `<div><div class="cardTop"><h3>${label}</h3><strong>${rate(data[key],data.total)}</strong></div>
      <progress aria-label="${label}" value="${data[key]}" max="${data.total||1}"></progress>
      <small>${data[key].toLocaleString()} of ${plural(data.total,"document")}</small></div>`;
  }
  const checks=[["Unassigned","unassigned","unassigned"],["Awaiting review","pending","review"],
    ["Unclassified","other","unclassified"],["Missing","missing","missing"]];
  const names=["Documents","Classified","Assigned","Unassigned","Awaiting review","Missing"];
  return `${data.unprocessed?`<p class="notice">${plural(data.unprocessed,"document")} still need recognition. For an upgraded library, run <code>python worker.py enrich</code> on the server and rescan registered sources.</p>`:""}<div class="coverageBox">
    <div class="coverageRates">${coverage("Document types identified","classified")}${coverage("Assigned to properties","assigned")}</div>
    <div class="coverageChecks">${checks.map(([label,key,hash])=>`<a href="#${hash}"><span>${label}${icon("right")}</span>
      <strong>${data[key].toLocaleString()}</strong></a>`).join("")}</div>
    </div>
    <div class="healthCaption"><h2>Coverage by source</h2>
      <p>Counts include current catalog entries. Disabled sources are excluded and missing files are counted separately.</p></div>
    <div class="coverageTable"><table><thead><tr><th>Source</th>${names.map(n=>"<th>"+n+"</th>").join("")}</tr></thead>
    <tbody>${data.sources.map(s=>`<tr><th scope="row">${s.source_id?`<a class="text" href="#source/${s.source_id}">${esc(s.source_name)}</a>`:"Stored copies & one-time links"}</th>
      <td>${s.total.toLocaleString()}</td><td>${rate(s.classified,s.total)}</td><td>${rate(s.assigned,s.total)}</td>
      <td>${s.unassigned.toLocaleString()}</td><td>${s.pending.toLocaleString()}</td><td>${s.missing.toLocaleString()}</td></tr>`).join("")||
      '<tr><td colspan="7">No sources or documents yet.</td></tr>'}</tbody></table></div>
    <p class="scanCaption">A document with several suggestions counts once under Awaiting review. Unclassified files have the type Other.</p>`;
}

function fileGroup(group) {
  return `<article class="fileGroup">
    <div class="groupHeader"><div><h3>${esc(group.label)}</h3><small>${esc(group.evidence)}</small></div>
    <span class="tag ${group.verified?"t0":"t4"}">${plural(group.count,"file")}</span></div>
    ${group.documents.map(d=>{
      const path=demo&&d.source_path?d.source_path.split(/[\\/]/).slice(-3).join(" / "):d.source_path;
      return `<div class="groupFile"><span class="tile">${icon(d.storage==="copy"?"file":"link")}</span>
        <div><button class="text" data-doc="${d.id}">${esc(d.filename)}</button>
          <small>${esc([d.source_name,path||d.title,d.project_number,fmtSize(d.size)].filter(Boolean).join(" · "))}</small></div>
        ${d.property_id?`<a class="text" href="#property/${d.property_id}">Property #${d.property_id}</a>`:'<small>Unassigned</small>'}
        ${d.revision?`<span class="tag t0">Rev ${esc(d.revision)}</span>`:""}</div>`;
    }).join("")}
    ${group.truncated?`<small>Showing the first ${group.documents.length} files in this group.</small>`:""}
    </article>`;
}

function relatedReport(data) {
  const revision=data.kind==="revision";
  const text=revision?
    "These files share a name and project, property or folder, with different revision labels. Verify the current issue with the project team.":
    "Stored copies are compared by SHA-256. Linked files with the same filename and size are possible duplicates. Compare the originals before deciding.";
  return `<div class="healthCaption"><h2>${plural(data.total,"group")}</h2>
    <p>${text} Sitefile keeps every record and original in place.</p></div>
    ${data.total?data.items.map(fileGroup).join("")+groupPager(data):
    `<div class="empty"><span class="tile">${icon("check")}</span><h2>No ${revision?"revision series":"duplicate groups"} found</h2>
    <p>Scan your sources to refresh file information.</p><a class="secondary" href="#sources">View sources</a></div>`}`;
}

async function healthPage(page) {
  const tab=location.hash, area=$("#sourceBody",page);
  const kind=tab==="#duplicates"?"duplicate":"revision";
  const link=(hash,name)=>`<a href="${hash}" ${hash===tab?'aria-current="page"':""}>${name}</a>`;
  area.innerHTML=`<div class="healthNav">${link("#health","Overview")}${link("#duplicates","Duplicates")}${link("#revisions","Revisions")}</div>
    <div id="healthResults"></div>`;
  const target=$("#healthResults",area);
  $("#backend").textContent="Catalog reports";
  let num=1;
  async function load() {
    const key=++sourceRequest;
    target.innerHTML='<p class="scanCaption">Checking catalog records…</p>';
    try{
      const data=await request(tab==="#health"?"health":"relationships?kind="+kind+"&limit=8&page="+num);
      if(!area.isConnected||tab!==location.hash||key!==sourceRequest)return;
      if(num>1&&!data.items.length){num=1;return load();}
      target.innerHTML=tab==="#health"?coverageReport(data):relatedReport(data);
    }catch(e){
      if(key===sourceRequest)target.innerHTML=`<div class="empty"><p>${esc(e.message)}</p><button class="secondary" data-refresh>Retry</button></div>`;
    }
  }
  page.onclick=e=>{
    const button=e.target.closest("button");
    if(!button||button.disabled)return;
    if(button.hasAttribute("data-refresh"))load();
    if(button.dataset.groupPage){
      num=+button.dataset.groupPage;
      area.scrollIntoView();
      load();
    }
  };
  await load();
}
