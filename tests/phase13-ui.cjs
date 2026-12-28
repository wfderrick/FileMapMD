// Offline requests and polygon grouping can be tested independently of WebGL.
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const context = vm.createContext({apiBase:"/api/",window:{},document:{}});
vm.runInContext(fs.readFileSync("static/map.js","utf8"),context);
const urls = [];
const state = {basemap:"satellite",offline:false,_glLoaded:true,
  map:{getSource:()=>({setTiles:([url])=>urls.push(url)})}};
for (const mode of ["satellite","plain","road"]) {
  state.basemap = mode;
  urls.length = 0;
  context.mapLibreRefreshRasterSources(state);
  assert.equal(urls.length,9);
  assert(urls.every(url=>url.includes("offline="+(mode==="plain"?1:0))));
}
state.offline = true;
assert.match(context.mapLibreParcelMvtUrl(state),/offline=1/);
const box = n=>[[-n,-n],[n,-n],[n,n],[-n,n],[-n,-n]];
const g = [box(2),box(1),box(4).map(([x,y])=>[x+10,y])];
const geom = context.mapRingsToGeometry(g,[1]);
assert.equal(geom.coordinates.length,2);
assert.equal(geom.coordinates[0].length,2);
const parcel = {g,h:[1],county:"calvert"};
const canvas = {showLots:true,zoom:16,counties:new Set(["calvert"]),basemap:"plain",
  parcelTiles:new Map([["test?offline=1",{items:[parcel]}]])};
assert.equal(context.mapFindPolygonAt(canvas,0,0),null);
assert.equal(context.mapFindPolygonAt(canvas,1.5,0),parcel);
assert.equal(context.mapFindPolygonAt(canvas,10,0),parcel);
assert.equal(context.mapParcelContains(parcel,1.5,0),true);
assert.equal(context.mapParcelContains(parcel,0,0),false);
assert.equal(context.mapParcelContains(parcel,10,0),true);
assert.equal(typeof context.mapScheduleHoverLookup, "function");
assert.equal(typeof context.mapHoverTarget, "function");
assert.equal(typeof context.mapScheduleMvtPrefetch, "function");
assert.match(fs.readFileSync("static/map.js","utf8"), /mapScheduleHoverLookup\(st, hit, px, py\)/);
assert.match(fs.readFileSync("static/map.js","utf8"), /MVT_PREFETCH_MS = 200/);
assert.match(fs.readFileSync("static/map.js","utf8"), /MVT_PREFETCH_MAX = 2/);
console.log("Passed offline source transitions and multipart parcel checks.");
