// Standalone jsdom test. Run from the repository root with Node 22+ and jsdom 26.
const {JSDOM} = require("jsdom");
const fs = require("node:fs");
const vm = require("node:vm");
const assert = require("node:assert/strict");
const root = "staff/wwwroot/";
const settle = () => new Promise(done => setTimeout(done,15));

async function exercise(role) {
  const dom = new JSDOM(fs.readFileSync(root+"index.html", "utf8"),
    {runScripts:"outside-only",url:"https://sitefile.invalid/archives/"});
  const win = dom.window;
  const one = selector => win.document.querySelector(selector);
  const all = selector => [...win.document.querySelectorAll(selector)];
  const click = async selector => { one(selector).click(); await settle(); };
  const requests = [];
  const canProject = role !== "Reader";
  const testId = "9007199254740993";
  const plan = {id:testId, path:"\\\\example.invalid\\design\\site.dwg", project:"CE-100", title:"<img> Plan",
    address:"100 Coast Rd",parcel:"01-100001",county:"Charles",propertyId:"17",
    lat:38.54,lon:-76.5,format:"CAD",category:"Site plan",issued:true,xref:"No references reported",
    evidence:"Reviewed match",expected:["drawing","permit"],revision:"B",date:"2020-03-14"};
  const pdf = {...plan, title:"Print", format:"PDF", id:"15", path:"\\\\example.invalid\\plans\\1.pdf"};
  const neighbor = {...pdf, title:"Neighbor", propertyId:"18", county:"Calvert",lat:38.541,issued:false};
  const asOf = "2026-12-20T03:05:08.1234560Z";
  let prefs = [], revoked = false, download = "";
  win.HTMLDialogElement.prototype.showModal = function () { this.open = true; };
  win.HTMLDialogElement.prototype.close = function () {
    this.open = false;
    this.dispatchEvent(new win.Event("close"));
  };
  win.URL.createObjectURL = () => "blob:test";
  win.HTMLAnchorElement.prototype.click = function () { download = this.download; };
  win.fetch = async (path, opts) => {
    const body = opts.body && JSON.parse(opts.body);
    requests.push({path, body, opts});
    const data = result => ({ok:true, status:200, json:async () => result});
    if (path === "session") return data({phase12:true, role, canProject, canMonitor:false});
    if (path === "preferences") return data(prefs.slice());
    if (path === "preferences/save") prefs.push({...body,id:String(prefs.length+1)});
    if (path === "preferences/delete") prefs = prefs.filter(item => item.id !== body.id);
    if (path === "search") return data([plan, pdf, neighbor]);
    if (path === "alerts") return data({items:[plan],asOf});
    if (path === "report") return {ok:true,status:204};
    if (path === "preview") return revoked ? {ok:false,status:404} :
      data({...plan, links:[{kind:"drawing_pdf",file:pdf}]});
    if (path === "nearby") return data({anchor:plan, items:[
      {...plan,selected:true}, {...pdf,selected:true}, {...neighbor,selected:false,distanceFt:360}
    ]});
    if (path === "export") return {ok:true, status:200, headers:{get:key => key==="Content-Type"?
      "text/csv; charset=utf-8":"attachment; filename=filemapmd-window-1-3-rows.csv"},blob:async ()=>new win.Blob()};
    return {ok:true, status:204};
  };
  try {
    for (const script of win.document.scripts) {
      const file = root + script.getAttribute("src");
      new vm.Script(fs.readFileSync(file,"utf8"),{filename:file}).runInContext(dom.getInternalVMContext());
    }
    await settle();
    assert.equal(one("#exact").hidden,!canProject);
    one("#exactProject").checked = true;
    one("#query").value="CE-100";
    await click("#find button");
    assert.equal(requests.at(-1).body.project,canProject);
    assert.equal(!!one(".workLink"),canProject);
    assert.equal(one("#files img"),null);
    await click("#showMap");
    assert.equal(all("#recordMap .place").length,2);
    await click("#recordMap .place:last-child");
    assert.equal(one("#recordMap .place:last-child").getAttribute("aria-pressed"),"true");
    await click("#exportCsv");
    assert.equal(download,"filemapmd-window-1-3-rows.csv");
    assert.equal(requests.at(-1).body.project,canProject);
    await click(".preview");
    assert.deepEqual(requests.at(-1).body,{id:testId});
    assert.equal(one(".related code").textContent,pdf.path);
    one("dialog textarea").value="Check this lot";
    await click("dialog details button");
    assert.equal(requests.at(-1).path,"report");
    assert.deepEqual(requests.at(-1).body,{id:testId,propertyId:"17",text:"Check this lot"});
    assert.equal(one("dialog img"),null);
    await click("dialog .modalHead button");
    revoked=true;
    await click(".preview");
    assert.ok(one("dialog .error"));
    assert.equal(one("dialog code"),null);
    await click("dialog .modalHead button");
    if (canProject) {
      await click(".workLink");
      assert.equal(all(".workGroup").length,2);
      assert.equal(all(".workGroup:nth-last-of-type(2) article").length,2);
      assert.match(one(".workGroup .checklist").textContent,/Permit PDF · Not in batch/);
      assert.doesNotMatch(one(".workGroup .checklist").textContent,/Survey/);
      assert.match(all(".workGroup")[1].textContent,/360 ft/);
      const radius=one("dialog select");
      radius.value="5280";
      radius.dispatchEvent(new win.Event("change"));
      await settle();
      assert.deepEqual(requests.at(-1).body,{id:testId, radiusFt:5280, batch:0});
      await click("dialog .modalHead button");
    }
    for (const key of ["saveSearch","watchSearch"]) {
      await click("#"+key);
      one("dialog input").value = key + "<img>";
      await click("dialog form button[type=submit]");
    }
    assert.equal(prefs.length,2);
    await click("#reset");
    await click("#savedMenu");
    assert.equal(one("#mine img"),null);
    await click("#mine .secondary");
    assert.equal(requests.at(-1).path,"search");
    assert.deepEqual(requests.at(-1).body,{text:"CE-100",project:canProject,batch:0});
    await click("#watchMenu");
    await click("#mine .secondary");
    assert.match(one("dialog .reportHead").textContent,/1 unread file/);
    await click(".reportFooter .paging button:last-child");
    assert.deepEqual(requests.at(-1).body,{id:"2",batch:1,asOf});
    await click(".reportHead button");
    await click("dialog form button[type=submit]");
    assert.deepEqual(requests.at(-1).body,{id:"2",asOf});
    await click(".savedRow .fileActions button:last-child");
    await click("dialog form button[type=submit]");
    assert.equal(prefs.length,1);
    assert.equal(one("#watchCount").textContent,"0");
    for (const {path, body, opts} of requests.slice(1)) {
      assert.equal(opts.method,"POST",path);
      assert.equal(opts.headers["X-Sitefile"],"1",path);
      assert.equal(opts.mode,"same-origin",path);
      assert.equal(body.sid,undefined);
      assert.equal(body.path,undefined);
    }
  } finally {
    win.close();
  }
}

(async () => {
  await exercise("Reader");
  await exercise("Engineer");
  console.log("Staff saved searches, watches, details, lot history, map and CSV actions passed.");
})().catch(err => { console.error(err); process.exitCode = 1; });
