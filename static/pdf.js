"use strict";

const pdfModes = {auto:"Automatic",text:"Embedded text only",ocr:"Force OCR"};
const pdfStates = {queued:"Queued",running:"Processing",ready:"Searchable",empty:"No text",partial:"Partial",failed:"Failed"};
const pdfMethods = {text:"Embedded text",ocr:"OCR",unread:"Unread",blank:"No text"};
const pdfBusy = job => ["queued","running"].includes(job?.state);
function pdfModeOptions(selected="auto") {
  return Object.entries(pdfModes).map(([k,v])=>`<option value="${k}" ${selected===k?"selected":""}>${v}</option>`).join("");
}
function pdfBadge(job) {
  const tone={ready:"idle",running:"running",queued:"queued",failed:"error",partial:"offline"};
  return `<span class="state ${tone[job.state]||""}">${pdfStates[job.state]}</span>`;
}
function pdfSnippet(hit) {
  if(!hit)return "";
  return `<span class="pdfSnippet"><b>Page ${hit.number} · ${hit.method==="ocr"?"OCR":"PDF"}</b> ${esc(hit.snippet)}</span>`;
}
function pdfSummary(job) {
  if(!job.pages_read)return "";
  const count=job.pages_read===job.total_pages?job.pages_read:job.pages_read+" of "+job.total_pages;
  return `${count} page${job.total_pages===1?"":"s"} · ${job.ocr_pages} OCR · ${job.chars.toLocaleString()} characters`;
}

function pdfDetail(drawer,doc,hit) {
  const area=$(".pdfDetail",drawer);
  let timer, sequence=0;
  drawer.addEventListener("close",()=>clearTimeout(timer),{once:true});
  async function render() {
    const requestNumber=++sequence;
    clearTimeout(timer);
    try {
      const data=await request("documents/"+doc.id+"/pdf");
      if(requestNumber!==sequence||!drawer.open)return;
      if(data.version_id!==doc.version_id)throw new Error("The file changed. Reopen this document.");
      const {job,pages,available}=data, busy=pdfBusy(job);
      const choice=$("[data-pdf-page]",area)?.value||hit;
      const selected=pages.find(p=>String(p.number)===choice)||pages.find(p=>p.text)||pages[0];
      area.innerHTML=`<div class="pdfBar"><h3>PDF text</h3>
          ${job?pdfBadge(job):'<a class="text" href="#pdf">Queue settings</a>'}</div>
        ${job?`<p>${pdfSummary(job)||(busy?"Waiting for the PDF worker.":"No pages indexed.")}</p>`:
          "<p>Make this version searchable. Automatic mode uses OCR on pages with little embedded text.</p>"}
        ${job?.note?`<p class="pdfWarn">${esc(job.note)}</p>`:""}
        ${pages.length?`<div class="pdfBar">
            <select data-pdf-page aria-label="Extracted page">${pages.map(p=>`<option value="${p.number}"
              ${p===selected?"selected":""}>Page ${p.number} · ${pdfMethods[p.method]}</option>`).join("")}</select>
            <a data-pdf-preview class="text" target="_blank" rel="noopener">View original ${icon("open")}</a></div>
          <pre tabindex="0" aria-label="Extracted page text"></pre>
          <p>Verify names, numbers and dimensions against the original.</p>`:""}
        ${available?"":'<p>Check the source and rescan to make this PDF available.</p>'}
        <div class="pdfBar">
          ${busy?'<a href="#pdf" class="text">View queue</a>':available?`<select aria-label="PDF reading mode" data-pdf-mode>
            ${pdfModeOptions(job?.mode)}</select><button class="secondary" data-extract>${job?"Reprocess":"Index PDF"}</button>`:""}
          ${job?`<button class="text" data-forget>${busy&&!pages.length?"Cancel job":"Forget"}</button>`:""}
        </div>`;
      if(pages.length) {
        const select=$("[data-pdf-page]",area);
        select.onchange=()=>{
          const page=pages[select.selectedIndex];
          $("pre",area).textContent=page.text||"No searchable text on this page.";
          $("pre",area).scrollTop=0;
          $("[data-pdf-preview]",area).href=apiBase+"files/"+doc.version_id+"?preview=1#page="+page.number;
        };
        select.onchange();
      }
      if(busy)timer=setTimeout(render,1800);
      else if(section!=="sources"&&area.dataset.queued) {
        delete area.dataset.queued;
        refresh();
      }
    } catch(e) {if(drawer.open)area.textContent=e.message;}
  }
  area.onclick=async e=>{
    const button=e.target.closest("[data-extract],[data-forget]");
    if(!button||button.disabled)return;
    const forget=button.hasAttribute("data-forget");
    if(forget&&!window.confirm("Remove this PDF’s saved text and cancel any pending job? The original file will stay in place."))return;
    clearTimeout(timer);
    ++sequence;
    $$("button",area).forEach(b=>b.disabled=true);
    try {
      const mode=$("[data-pdf-mode]",area)?.value;
      await request("pdf",{action:forget?"forget":"queue",document_id:doc.id,version_id:doc.version_id,mode});
      toast(forget?"PDF text removed":"PDF queued");
      area.dataset.queued="1";
      if(location.hash==="#pdf")$("#sourcesPage [data-refresh]").click();
    } catch(e) { toast(e.message); }
    await render();
  };
  render();
}

function pdfJobList(jobs) {
  if(!jobs.length)return `<div class="pdfEmpty">${icon("file")}<div><strong>No PDFs queued yet</strong>
    <p>Choose a batch above or open a PDF in the library to index it individually.</p></div></div>`;
  return jobs.map(j=>`<article class="pdfJob">
    ${fileIcon({filename:j.filename,format:"PDF"})}
    <div><button class="text" data-doc="${j.document_id}">${esc(j.title)}</button>
      <small>${esc(j.filename)} · ${pdfModes[j.mode]}${j.pages_read?" · "+pdfSummary(j):""}</small>
      ${j.note?`<small class="pdfWarn">${esc(j.note)}</small>`:""}</div>
    ${pdfBadge(j)}<small>${scanDate(j.updated_at)}</small>
  </article>`).join("");
}

function pdfControls(data) {
  const c=data.controls;
  const hours=selected=>Array.from({length:24},(_,i)=>`<option value="${i}" ${selected===i?"selected":""}>${String(i).padStart(2,"0")}:00</option>`).join("");
  return `<div class="pdfIntro">
    <div><h2>Search inside PDFs</h2><p>Read text and scanned pages locally. Originals stay in place.</p></div>
    ${demo?`<button class="primary" data-sample>${icon("file")}Try sample PDF</button>`:
      `<a class="secondary" href="/demo/#pdf" title="Open the separate sample library">${icon("file")}Try sample PDF ${icon("right")}</a>`}
    </div>
    ${demo?`<p class="pdfExample">The sample includes <button class="text" data-find="Seawall">Seawall</button> on a text page and
      <button class="text" data-find="Kingfisher">Kingfisher</button> on a scanned page. Select either word to search after indexing.</p>`:""}
    <div class="pdfGrid">
      <section class="sourceCard">
        <form id="pdfBatch">
          <h3>Index a batch</h3>
          <label>Source<select name="scope"><option value="0">Stored copies</option>
            ${data.sources.map(s=>`<option value="${s.id}">${esc(s.name)}${s.state==="disabled"?" (disabled)":""}</option>`).join("")}
          </select></label>
          <div class="pdfFields"><label>Reading mode<select name="mode">${pdfModeOptions()}</select></label>
            <label>PDFs per batch<input name="limit" type="number" min="1" max="500" required value="25"></label></div>
          <div class="pdfBar"><button class="primary">${icon("plus")}Queue batch</button>
            <p>Skips previously queued or processed PDFs.</p></div>
        </form>
        <div class="pdfWatch">
          <div><b>New and changed PDFs</b><p data-watch-summary></p></div>
          <button class="secondary" data-watch></button>
        </div>
      </section>
      <section class="sourceCard">
        <form id="pdfSchedule">
          <div class="pdfBar"><h3>Processing schedule</h3><span id="pdfState"></span></div>
          <div class="formgrid"><label>Start hour<select name="start_hour">${hours(c.start_hour)}</select></label>
            <label>End hour<select name="end_hour">${hours(c.end_hour)}</select></label></div>
          <p>Uses the worker’s local time. Matching hours allow processing all day.</p>
          <label>Delay between files (seconds)<input name="delay_seconds" type="number" min="0" max="600" value="${c.delay_seconds}" required></label>
          <div class="pdfBar"><button class="secondary">Save schedule</button><button type="button" class="text" data-pause></button></div>
        </form>
        <p class="pdfFoot">One PDF at a time. Pausing lets the current file finish.</p>
      </section>
    </div>
    <p class="pdfLimits">Up to 128 MiB, 100 pages and 120,000 characters per PDF. Only index material approved for catalog access.
      <a class="text" href="#pdf/unprocessed">View unprocessed PDFs</a></p>
    <section class="sourceCard pdfRecent"><div class="pdfBar"><h3>Recent PDFs</h3><span id="pdfCounts"></span></div>
      <div id="pdfJobs"></div></section>`;
}

async function pdfPage(page) {
  const body=$("#sourceBody",page), current=()=>location.hash==="#pdf"&&body.isConnected;
  let data, sending=false, lastCount=0;
  page.onchange=null;
  function updateWatch() {
    const scope=$("#pdfBatch",body).elements.scope.value, mode=data.watches[scope];
    $("[data-watch-summary]",body).textContent=mode?"Automatic queue on · "+pdfModes[mode]:"Automatic queue off for this source.";
    $("[data-watch]",body).textContent=mode?"Stop watching":"Watch source";
  }
  function showStatus() {
    const {controls,counts,tools,embedded}=data;
    $("#backend",page).textContent=!embedded?"External worker":!tools.pdf?"Run Setup PDF tools.cmd":
      "PDF text · "+(tools.ocr||"OCR unavailable");
    $("#pdfState",body).textContent=controls.paused?"Paused":data.recent.some(j=>j.state==="running")?"Processing":!data.allowed?"Waiting":"Enabled";
    const pause=$("[data-pause]",body);
    pause.innerHTML=controls.paused?icon("play")+"Resume queue":icon("pause")+"Pause queue";
    $("#pdfCounts",body).innerHTML=["queued","running","ready","partial","empty","failed"]
      .filter(s=>counts[s]).map(s=>'<a class="text" href="#pdf/'+s+'">'+counts[s].toLocaleString()+" "+pdfStates[s].toLowerCase()+"</a>").join(" · ");
    const markup=pdfJobList(data.recent), list=$("#pdfJobs",body);
    if(list.innerHTML!==markup)list.innerHTML=markup;
    updateWatch();
  }
  async function load(poll=false) {
    if(!current())return;
    clearTimeout(sourceTimer);
    const key=++sourceRequest;
    try {
      const light=poll&&data&&Date.now()-lastCount<30000;
      const result=await request(light?"pdf?recent=1":"pdf");
      if(key!==sourceRequest||!current())return;
      if(light&&result.pending!==data.pending)return load();
      if(light)result.counts=data.counts;
      else lastCount=Date.now();
      data=result;
      if(!$("#pdfBatch",body)) {
        body.innerHTML=pdfControls(data);
        $("#pdfBatch",body).elements.scope.onchange=updateWatch;
        for(const [id,action] of [["pdfBatch","queue"],["pdfSchedule","settings"]]) {
          const form=$("#"+id,body);
          form.onsubmit=e=>{
            e.preventDefault();
            send({action,...Object.fromEntries(new FormData(form))},$("button",form));
          };
        }
      }
      showStatus();
      sourceTimer=setTimeout(()=>load(true),data.pending&&!data.controls.paused?2000:12000);
    } catch(e) {
      if(!current()||key!==sourceRequest)return;
      if(!data)body.textContent=e.message;
      else toast(e.message);
      sourceTimer=setTimeout(load,12000);
    }
  }
  async function send(meta,button) {
    if(sending)return;
    sending=true;button.disabled=true;
    try {
      const result=await request(meta.action==="sample"?"pdf/sample":"pdf",meta);
      if(!current())return;
      if(meta.action==="queue")toast(result.queued?`Queued ${result.queued} PDF${result.queued===1?"":"s"}`:"No unprocessed PDFs found in this source.");
      else toast(({sample:"Sample PDF queued",watch:meta.mode==="off"?"Automatic queue off":"Automatic queue on",
                   pause:"Queue paused",resume:"Queue resumed",settings:"Schedule saved"})[meta.action]);
      await load();
    } catch(e) {toast(e.message);}
    finally {sending=false;button.disabled=false;}
  }
  page.onclick=e=>{
    const button=e.target.closest("button");
    if(!button||button.disabled)return;
    const a=button.dataset;
    if("refresh" in a)return load();
    if("find" in a) {
      window.addEventListener("hashchange",()=>{
        $("#search").value=a.find;
      },{once:true});
      location.hash="#documents";
      return;
    }
    if("sample" in a)return send({action:"sample"},button);
    if("pause" in a)return send({action:data.controls.paused?"resume":"pause"},button);
    if("watch" in a) {
      const {scope,mode}=$("#pdfBatch",body).elements;
      const next=data.watches[scope.value]?"off":mode.value;
      if(next!=="off"&&!window.confirm(`Automatically queue new, changed and restored PDFs in ${scope.selectedOptions[0].textContent} using ${pdfModes[next]}? This can queue more files than the batch size.`))return;
      send({action:"watch",scope:scope.value,mode:next},button);
    }
  };
  await load();
}
