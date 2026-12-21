// Optional DOM smoke test. Requires jsdom 26 and Node 22+.
const {JSDOM} = require("jsdom");
const fs = require("node:fs");
const vm = require("node:vm");
const assert = require("node:assert/strict");

function mount(root, fetch) {
  const dom = new JSDOM(fs.readFileSync(root + "/index.html", "utf8"),
                        {runScripts: "outside-only", url: "https://sitefile.invalid/#server"});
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
  assert.equal(local.document.querySelectorAll(".serverChecks .state").length, 5);
  assert.equal(local.document.querySelector(".serverIntro a").pathname, "/api/deployment/guide");
  local.close();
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
  console.log("Operator deployment, staff role UI, project paging and activity display passed.");
})().catch(e => {console.error(e);process.exitCode=1;});
