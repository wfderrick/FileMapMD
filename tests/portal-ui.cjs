// Optional DOM smoke test. Requires jsdom 26 and Node 22+.
const {JSDOM} = require("jsdom");
const fs = require("node:fs");
const vm = require("node:vm");
const assert = require("node:assert/strict");

function mount(root, fetch, hash="#server") {
  const dom = new JSDOM(fs.readFileSync(root + "/index.html", "utf8"),
                        {runScripts: "outside-only", url: "https://sitefile.invalid/" + hash});
  dom.window.fetch = async (...args) => ({ok: true, json: async () => fetch(...args)});
  dom.window.scrollTo = () => {};
  for (const script of dom.window.document.scripts) {
    const path = root + "/" + script.getAttribute("src").replace(/^\//, "");
    new vm.Script(fs.readFileSync(path, "utf8"), {filename:path}).runInContext(dom.getInternalVMContext());
  }
  return dom.window;
}
const settle = () => new Promise(resolve => setTimeout(resolve, 30));

(async function () {
  const local = mount("static", path => {
    if (path.endsWith("info")) return {categories: [], formats: []};
    if (path.endsWith("deployment")) return {postgres: false, embedded: true, scheduled: 0, sources: 2};
    throw Error("Unexpected endpoint " + path);
  });
  await settle();
  assert.equal(local.document.querySelector(".brand").textContent.trim(), "FileMapMD");
  assert.match(local.document.title, /FileMapMD/);
  assert.equal(local.document.querySelector(".brand img").getAttribute("src"), "/logo.svg");
  assert.equal(local.document.querySelectorAll(".serverChecks .state").length, 5);
  assert.equal(local.document.querySelector(".serverIntro a").pathname, "/api/deployment/guide");
  local.close();
  const api = path => {
    if(path.endsWith("/info")) return {categories:["Site plan"], formats:["CAD"]};
    if(path.endsWith("/sources")) return {items:[{id:3,name:"Survey"}]};
    if(path.endsWith("/saved-searches")) return {items:[]};
    if(path.endsWith("/cad")) return {};
    if(path.endsWith("/properties/7")) return {id:7,address:"Mock",document_count:0};
    if(path.includes("/history")) return {items:[],stats:{documents:0,projects:0,cad:0,linked:0}, total:0};
    return {items:[],page:1,limit:30,total:0};
  };
  const ui = mount("static",api,"#properties");
  await settle();
  for(const id of ["saveSearch","exportCsv"])
    assert.equal(ui.document.getElementById(id).closest("[hidden]"),null);
  ui.HTMLDialogElement.prototype.showModal = function(){this.open=true;};
  for(const [hash,key,value] of [["#cad","drawings","1"],["#starred","starred","1"],["#property/7","property_id","7"]]) {
    ui.location.hash=hash;
    await settle();
    ui.document.querySelector("#source_id").value="3";
    let saved;
    const original = ui.formDialog;
    ui.formDialog=(title,message,label,submit)=>submit({name:"Pilot"});
    const originalFetch=ui.fetch;
    ui.fetch=async (path,options)=>{
      if(path.endsWith("/saved-searches")&&options?.body) saved=JSON.parse(options.body);
      return originalFetch(path,options);
    };
    ui.document.querySelector("#saveSearch").click();
    await settle();
    ui.formDialog=original;
    assert.equal(saved.filters[key],value);
    ui.location.hash="#workflows";
    await settle();
    ui.fetch=async (path,options)=>{
      if(path.endsWith("/sources")) await new Promise(resolve=>setTimeout(resolve,80));
      return originalFetch(path,options);
    };
    ui.applySavedSearch(saved);
    await new Promise(resolve=>setTimeout(resolve,160));
    assert.equal(ui.location.hash,hash);
    assert.equal(ui.filters().get(key),value);
    assert.equal(ui.filters().get("source_id"),"3");
    ui.fetch=originalFetch;
  }
  ui.close();

  const parcel = {county_slug:"charles",county:"Charles",address:"20 Charles Test",parcel_id:"01-100001",
                  lat:38.54,lon:-76.58};
  const calls = [];
  const map = mount("static",path=>{
    const url = new URL(path,"https://sitefile.invalid/");
    calls.push(url);
    if(path.endsWith("/counties")) return {items:["calvert","charles"].map(slug=>({slug,downloaded:true}))};
    if(path.includes("map/summary?")) return {available:true,total:2,counts:{},active_days:90,
      counties:url.searchParams.get("counties").split(","),bounds:{minLat:38.3,maxLat:38.8,minLon:-76.9,maxLon:-76.3}};
    if(path.includes("map/viewport?")) return {items:[],public:[parcel]};
    if(path.includes("map/parcel?")) return {parcel,neighbors:[],status_label:"No work on file",radius_ft:1000};
    if(path.includes("map/parcel-shape?")) return {shape:null};
    return api(path);
  },"#map");
  map.localStorage.setItem("sitefile_map_counties","calvert,charles");
  map.localStorage.setItem("sitefile_map_layer","plain");
  map.requestAnimationFrame=()=>0;
  map.HTMLCanvasElement.prototype.getContext=()=>new Proxy({measureText:()=>({width:10})},
    {get:(obj,key)=>obj[key]||(()=>{})});
  await settle();
  const query = map.document.querySelector("#mapQuery");
  query.value="Charles";
  query.dispatchEvent(new map.Event("input"));
  await new Promise(resolve=>setTimeout(resolve,240));
  assert.equal(calls.find(url=>url.searchParams.has("q")).searchParams.get("counties"),"calvert,charles");
  map.document.querySelector("[data-jump]").click();
  await settle();
  assert.equal(map.location.hash,"#map/charles/01-100001");
  const radius = map.document.querySelector("[data-radius]");
  radius.value="500";
  radius.dispatchEvent(new map.Event("change"));
  await settle();
  const details = calls.filter(url=>url.pathname.endsWith("/parcel"));
  assert.deepEqual(details.map(url=>url.searchParams.get("county")),["charles","charles"]);
  assert.equal(details[1].searchParams.get("radius_ft"),"500");
  assert.equal(calls.find(url=>url.pathname.endsWith("/parcel-shape")).searchParams.get("offline"),"1");
  const canvas=map.document.querySelector(".mapCanvas");
  canvas.setPointerCapture=()=>{};
  for (const type of ["pointerdown","pointerup"])
    canvas.dispatchEvent(new map.MouseEvent(type,{clientX:150,clientY:180,button:0}));
  await settle();
  assert.equal(calls.filter(url=>url.pathname.endsWith("/parcel")).at(-1).searchParams.get("county"),"charles");
  assert.equal(calls.filter(url=>url.pathname.endsWith("/parcel")).length,3);
  const state = map.eval("mapState");
  state.publicPoints=[];
  state.company=[];
  const ring=[[-76.59,38.53],[-76.57,38.53],[-76.57,38.55],[-76.59,38.55],[-76.59,38.53]];
  state.parcelTiles.set("sample?offline=1",{items:[{id:parcel.parcel_id,county:"charles",g:[ring]}]});
  await map.mapClickAt(state,150,180);
  const polygonClick=calls.filter(url=>url.pathname.endsWith("/parcel")).at(-1);
  assert.equal(polygonClick.searchParams.get("county"),"charles");
  assert.equal(polygonClick.searchParams.get("account"),parcel.parcel_id);
  map.localStorage.setItem("sitefile_map_counties","calvert");
  await map.route();
  await settle();
  const reopened=calls.filter(url=>url.pathname.endsWith("/parcel")).at(-1);
  assert.notEqual(reopened,polygonClick);
  assert.equal(reopened.searchParams.get("county"),"charles");
  assert.equal(reopened.searchParams.get("counties"),"calvert,charles");
  const view = map.eval("MD_VIEW_BOUNDS");
  assert.ok(view.minLon <= -79.49, "camera must reach Garrett County");
  assert.ok(view.maxLon >= -75.04, "camera must reach the Eastern Shore");
  assert.ok(view.minLat <= 37.88, "camera must reach Southern Maryland");
  assert.ok(view.maxLat >= 39.73, "camera must reach the Mason-Dixon line");
  const western = map.eval("mapState");
  for (const [lat, lon] of [[39.508,-79.380],[39.641,-78.762],[39.641,-77.720],[38.360,-75.075],[37.980,-76.500]]) {
    western.centerLat = lat;
    western.centerLon = lon;
    western.zoom = 16.4;
    map.mapClampCenter(western);
    assert.equal(western.centerLat, lat);
    assert.equal(western.centerLon, lon);
  }
  const zoomCanvas = map.document.querySelector(".mapCanvas");
  zoomCanvas.getBoundingClientRect = () => ({left:0,top:0,width:800,height:600,right:800,bottom:600});
  western.width = 800;
  western.height = 600;
  western.minZoom = 8;
  western.maxZoom = 19;
  western.centerLat = 39.45;
  western.centerLon = -78.6;
  western.zoom = 9.2;
  const [garrettX, garrettY] = map.mapProject(western, -79.38, 39.508);
  zoomCanvas.dispatchEvent(new map.WheelEvent("wheel",{clientX:garrettX,clientY:garrettY,deltaY:-120,bubbles:true,cancelable:true}));
  assert.ok(western.zoom > 9.2, "wheel zoom toward Deep Creek must increase zoom");
  assert.ok(western.centerLon < -78.8, "zoom toward Western Maryland must keep the camera west of the old clamp");
  map.close();
  for (const role of ["Reader","Engineer","Administrator"]) {
    const queries = [];
    const site = mount("staff/wwwroot", (path, opts) => {
      if(path === "session") return {role, canMonitor: role === "Administrator", canProject: role !== "Reader"};
      if(path === "operations") return {health: {active:1,indexed:30}, activity: [{account:"<img>"}]};
      if(path === "search") {
        queries.push(JSON.parse(opts.body));
        return [{path:"\\\\example.invalid\\design\\site.dwg", project:"CE-100", title:"Site plan"}];
      }
      throw Error(path);
    });
    await settle();
    const find = sel => site.document.querySelector(sel);
    assert.equal(find(".brand").textContent.trim(), "FileMapMD");
    assert.match(site.document.title, /FileMapMD/);
    assert.equal(find("#operations").hidden, role !== "Administrator");
    if (role === "Administrator") {
      find("#operations").open = true;
      await settle();
      assert.equal(find("#activity td:nth-child(2)").textContent, "<img>");
      assert.equal(find("#activity img"), null);
    }
    find("#examples button").click();
    await settle();
    assert.equal(queries[0].project, false);
    assert.equal(!!find(".project"), role !== "Reader");
    if (role !== "Reader") {
      find(".project").click();
      await settle();
      find("#next").click();
      await settle();
      assert.equal(find("#batch").textContent, "Batch 2");
      assert.deepEqual(queries[2], {text:"CE-100", project:true, batch:1});
    }
    site.close();
  }
  console.log("Saved views, map selection, operator deployment, staff roles, project paging and activity display passed.");
})().catch(e => {console.error(e);process.exitCode=1;});
