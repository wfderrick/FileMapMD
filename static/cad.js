"use strict";

async function cadHub(container) {
  container.innerHTML=`<section class="cadHub">
    <div class="cadRow"><div><h3>Drawings</h3>
      <p>Open a drawing to inspect layers, text, and references.</p></div>
      ${demo?`<button class="primary" data-dwg>Try sample DWG</button>`:""}</div>
    <details class="cadDepsPanel"><summary>Drawing dependencies</summary>
      <label class="check"><input type="checkbox" data-deps-all>Show healthy inspected drawings</label>
      <div class="cadDepsBody"><p class="scanCaption">Checking inspected drawings…</p></div></details>
    <details><summary>Workstation setup</summary><div class="cadSetup">Checking local tools…</div></details>
    </section>`;
  const root=$(".cadHub",container);
  const depsPanel=$(".cadDepsPanel",root);
  const depsBody=$(".cadDepsBody",depsPanel);
  const depsToggle=$("[data-deps-all]",depsPanel);
  async function loadDeps() {
    if(!depsBody.isConnected)return;
    depsBody.innerHTML='<p class="scanCaption">Checking inspected drawings…</p>';
    try{
      const data=await request("cad/dependencies"+(depsToggle.checked?"":"?warnings_only=1"));
      if(!depsBody.isConnected)return;
      const summary=`<p class="scanCaption">${data.inspected.toLocaleString()} inspected · ${data.healthy.toLocaleString()} healthy · ${data.warnings.toLocaleString()} with warnings · ${data.missing_references.toLocaleString()} missing Xrefs</p>`;
      const labels={cataloged:"In catalog",missing:"Missing on scan",unavailable:"Source unavailable",unverified:"Unverified"};
      if(!data.items.length){
        depsBody.innerHTML=summary+`<p class="scanCaption">${depsToggle.checked?"No drawings have been inspected yet.":"No missing or unverified drawing references found."}</p>`;
        return;
      }
      depsBody.innerHTML=summary+data.items.map(item=>`<div class="cadRef">
        <div class="cadRow"><button type="button" class="text" data-doc="${item.document_id}"><strong>${esc(item.title||item.filename)}</strong></button>
          <span class="state ${item.warning_refs?"error":"idle"}">${item.warning_refs?plural(item.warning_refs,"warning"):"Healthy"}</span></div>
        <small>${esc([item.filename,item.project_number,plural(item.total_refs,"ref"),item.shortcut_count?plural(item.shortcut_count,"shortcut"):""].filter(Boolean).join(" · "))}</small>
        ${(item.references||[]).map(ref=>`<small>${esc(ref.kind)} · ${esc(ref.name)} · <b>${esc(labels[ref.state]||ref.state)}</b> — ${esc(ref.path)}</small>`).join("")}
      </div>`).join("");
    }catch(err){depsBody.innerHTML=`<p class="error">${esc(err.message)}</p>`;}
  }
  depsPanel.addEventListener("toggle",()=>{if(depsPanel.open)loadDeps();});
  depsToggle.onchange=()=>{if(depsPanel.open)loadDeps();};
  if(demo)$("[data-dwg]",root).onclick=async e=>{
    const button=e.currentTarget;
    button.disabled=true;button.textContent="Reading drawing…";
    try {
      const result=await request("cad/sample",{});
      const doc=await request("documents/"+result.document_id);
      if(!root.isConnected)return;
      clearFilters();await refresh();
      if(root.isConnected)showDocument(doc);
    }catch(err){toast(err.message);}
    finally {button.disabled=false;button.textContent="Try sample DWG";}
  };
  const panel=$(".cadSetup",root);
  try{
    const t=await request("cad");
    panel.innerHTML=`<p><b>Drawing reader</b> · ${t.reader?"Installed":"Run Setup CAD tools.cmd with the .NET 8 SDK"}</p>
      <p><b>Civil 3D</b> · ${esc(t.civil||"Not detected on this computer")}. Open original files from their linked project folders to keep references together.</p>
      <p><b>Optional palette for Civil 3D 2025</b> · ${t.palette?`Load this add-in with NETLOAD on a trusted operator workstation.</p><p class="path">${esc(t.palette)}`:"Build the add-in with Setup CAD tools.cmd."}</p>
      <p>Use <b>SITEFILE</b> to search and <b>SITEFILECHECK</b> to check active drawing references. See CAD.md for setup.</p>`;
  }catch(err){panel.textContent=err.message;}
}

async function drawCad(canvas,report) {
  const ctx=canvas.getContext("2d"), w=canvas.width, h=canvas.height;
  ctx.fillStyle="#102e37";ctx.fillRect(0,0,w,h);
  if(report.png){
    try {
      const bytes=Uint8Array.from(atob(report.png), c=>c.charCodeAt(0));
      const img=await createImageBitmap(new Blob([bytes],{type:"image/png"}));
      const s=Math.min(w/img.width,h/img.height);
      ctx.drawImage(img,(w-img.width*s)/2,(h-img.height*s)/2,img.width*s,img.height*s);
      img.close();return;
    }catch { /* use the linework below */ }
  }
  if(!report.segments.length){canvas.hidden=true;return;}
  let left=Infinity,right=-Infinity,bottom=Infinity,top=-Infinity;
  report.segments.forEach(([x,y,u,v])=>{
    left=Math.min(left,x,u);right=Math.max(right,x,u);
    top=Math.max(top,y,v);bottom=Math.min(bottom,y,v);
  });
  const s=Math.min((w-80)/Math.max(1e-9,right-left),(h-70)/Math.max(1e-9,top-bottom));
  const X=x=>w/2+(x-(left+right)/2)*s, Y=y=>h/2-(y-(bottom+top)/2)*s;
  ctx.strokeStyle="#1b3c47";ctx.lineWidth=1;
  for(let x=0;x<w;x+=32){ctx.beginPath();ctx.moveTo(x,0);ctx.lineTo(x,h);ctx.stroke();}
  for(let y=0;y<h;y+=32){ctx.beginPath();ctx.moveTo(0,y);ctx.lineTo(w,y);ctx.stroke();}
  const colors=["#f3f8f9","#ffe39b","#83d4fd","#61b9ac","#fcfcf5","#f3ab86"];
  ctx.lineWidth=report.segments.length>1500?1.3:2.6;
  report.segments.forEach(([x,y,u,v],i)=>{
    ctx.strokeStyle=colors[report.colors[i]]||colors[0];
    ctx.beginPath();ctx.moveTo(X(x),Y(y));ctx.lineTo(X(u),Y(v));ctx.stroke();
  });
}

function cadReport(r){
  const labels={cataloged:"In catalog",missing:"Missing on scan",unavailable:"Source unavailable",unverified:"Unverified"};
  const props=Object.entries(r.properties).filter(([,value])=>value).map(([k,v])=>[esc(k),v]);
  return `<div class="cadPreview">
      ${r.png||r.segments.length?'<canvas width="1000" height="600" aria-label="Drawing preview"></canvas>':"<p>No supported preview geometry.</p>"}
      <small>${r.png?"Embedded thumbnail":"Approximate model-space linework"} · ${esc(r.version)} · ${esc(r.units)} · ${r.entities.toLocaleString()} entities</small>
      <small>${r.limited?"Partial report. ":""}Preview may omit objects and curves. Verify the original before use.</small>
    </div>
    ${props.length?`<details open><summary>Drawing properties</summary>${pairs(props)}</details>`:""}
    ${r.attributes.length?`<details open><summary>Block attributes · ${r.attributes.length}</summary>
      ${pairs(r.attributes.map(a=>[esc(a.block+" / "+a.tag),a.value||"—"]))}</details>`:""}
    <details ${r.references.length?"open":""}><summary>External references · ${r.references.length}</summary>
      ${r.references.map(ref=>`<div class="cadRef"><div class="cadRow"><b>${esc(ref.kind)} · ${esc(ref.name)}</b>
         <span class="state ${ref.state==="cataloged"?"idle":ref.state==="unverified"?"":"error"}">${labels[ref.state]}</span></div>
         ${ref.document_id?`<button class="text" data-doc="${ref.document_id}">${esc(ref.path)}</button>`:`<small>${esc(ref.path)}</small>`}</div>`).join("")}
      <small>Compared with indexed paths only. Use SITEFILECHECK in Civil 3D for loaded Xrefs and data references.</small></details>
    <details><summary>Layers · ${r.layers.length}</summary><p>${r.layers.map(esc).join(" · ")}</p></details>
    ${r.text.length?`<details><summary>Drawing text · ${r.text.length}</summary><pre>${esc(r.text.join("\n"))}</pre></details>`:""}
    <small>Inspected ${esc(scanDate(r.checked_at))}</small>`;
}

async function cadDetail(drawer,doc) {
  const area=$(".cadDetail",drawer);
  const target={document_id:doc.id,version_id:doc.version_id};
  async function render(data){
    if(!drawer.open)return;
    const {tools,available,report,related}=data;
    if(data.version_id!==doc.version_id){area.textContent="The drawing changed. Reopen this document.";return;}
    const linked=doc.storage==="link";
    area.innerHTML=`<div class="cadRow">
      <h3>Drawing inspection</h3><a class="text" href="#cad" data-drawings>Civil 3D drawings ${icon("right")}</a></div>
      ${!available?"<p>Check the source and rescan before opening or inspecting.</p>":""}
      ${!tools.reader?"<p>Run Setup CAD tools.cmd to enable inspection.</p>":""}
      ${!report&&tools.reader?'<p>Save a preview, drawing text, block attributes and reference names in the catalog. Only inspect trusted drawings.</p>':""}
      <div class="cadActions">
        ${available&&tools.reader?`<button class="secondary" data-inspect>${icon("search")}${report?"Inspect again":"Inspect drawing"}</button>`:""}
        ${!demo&&available&&linked&&tools.civil?`<button class="primary" data-launch>${icon("open")}Open in Civil 3D</button>`:""}
        ${report?'<button class="text" data-remove-report>Forget</button>':""}
      </div>
      ${linked?(!tools.civil&&!demo?"<small>Civil 3D not detected. Use Copy path below on your CAD workstation.</small>":""):
        "<small>Stored copy. Link the project folder to open the original with its references.</small>"}
      <p class="cadError" role="alert" hidden></p>
      ${related.length?`<details open><summary>Related revisions</summary>
        ${related.map(d=>`<button class="text" data-doc="${d.id}">${esc(d.filename)}${d.later?" · Later label":""}</button>`).join("")}
        <small>Check the approved issue with the project team.</small></details>`:""}
      ${report?cadReport(report):""}`;
    $("[data-drawings]",area).onclick=()=>drawer.close();
    const canvas=$("canvas",area);
    if(canvas)drawCad(canvas,report);
    const launch=$("[data-launch]",area);
    if(launch)launch.onclick=()=>formDialog("Open original in Civil 3D",
      `<p>This opens the linked original on this workstation. Check the path and only open trusted drawings.</p><p class="path">${esc(doc.source_path)}</p>`,
      "Open original",async()=>{await request("cad/open",target);toast("Civil 3D launch requested");});
    const remove=$("[data-remove-report]",area);
    if(remove)remove.onclick=()=>formDialog("Forget drawing inspection",
      "<p>Remove the saved preview, report and searchable drawing text. The drawing and its catalog details stay in place.</p>",
      "Forget",async()=>{
        await request("cad/forget",target);
        await render({...data, report:null});refresh();
      });
    const inspect=$("[data-inspect]",area);
    if(inspect)inspect.onclick=async()=>{
      const old=inspect.textContent;
      inspect.disabled=true;inspect.textContent="Reading drawing…";
      if(remove)remove.disabled=true;
      try{
        const updated=await request("cad/inspect",target);
        await render(updated);toast("Drawing indexed");
      }catch(err){
        const message=$(".cadError",area);
        message.hidden=false;message.textContent=err.message;
        inspect.disabled=false;inspect.textContent=old;
        if(remove)remove.disabled=false;
      }
    };
  }
  try{await render(await request("documents/"+doc.id+"/cad"));}
  catch(err){area.textContent=err.message;}
}
