// Local UI regression test. Requires Node 22+ and jsdom 26. No HTTP server or user data required.
const {JSDOM} = require("jsdom");
const fs = require("node:fs");
const vm = require("node:vm");
const assert = require("node:assert/strict");

const dom = new JSDOM(fs.readFileSync("static/index.html", "utf8"),
    {runScripts:"outside-only", url:"https://sitefile.invalid/#property/5"});
const w = dom.window;
const get = (s, el=w.document) => el.querySelector(s);
const wait = () => new Promise(resolve=>setTimeout(resolve,20));
const requests = [], writes = [];
const submit = () => get('dialog:last-of-type form button[type="submit"]').click();
w.HTMLElement.prototype.scrollIntoView = w.scrollTo = ()=>{};
w.HTMLDialogElement.prototype.showModal = function(){ this.open=true; };
w.HTMLDialogElement.prototype.close = function(){ this.open=false;this.dispatchEvent(new w.Event("close")); };
const center = {id:5,county:"Calvert",county_slug:"calvert",parcel_id:"01-100005",address:"5 Test Road <img>",document_count:21};
const dwg = {id:7,version_id:71,title:"Boundary <script>",category:"Boundary survey",format:"CAD",
    filename:"Lot 5.dwg",project_number:"CE-100",revision:"B",doc_date:"2020-04-22",property_id:5,
    storage:"link",source_path:"P:\\survey\\Lot 5.dwg",available:true,issued:false,stale_issue:true,issue_token:"rev-key",
    evidence:"Verified lot",xref:"1 missing",issues:["Check Xrefs"],links:[],
    suggestions:[{id:8,title:"Boundary PDF",kind:"drawing_pdf",reason:"Filename"}]};
const pdf = {...dwg,id:8,version_id:81,filename:"Lot 5.pdf",title:"Sheet",xref:"",format:"PDF",suggestions:[],stale_issue:false};
const files = [dwg,pdf,...Array.from({length:19},(_,i)=>({...pdf,id:10+i,title:"Sheet "+(i+1)}))];
const group = {...center,property_id:5,project_number:"CE-100",total:files.length,expected:["permit","survey"],
    missing:["permit"],issues:[],documents:files.slice(0,20),issued_count:0,stale_count:1,distance_ft:0};
const sample = {center,scope:"selected",spatial:true,page:1,limit:6,total:1,selected_total:1,nearby_total:1,
    items:[group],deliverables:[{key:"permit",label:"Permit PDF"},{key:"survey",label:"Boundary survey"}]};
function response(url) {
  const args=url.searchParams;
  switch(url.pathname.slice(5)) {
    case "info": return {categories:["Boundary survey"], formats:["CAD","PDF"]};
    case "properties/5": return center;
    case "properties/5/history": return {items:[],total:0,stats:{documents:21,projects:1,cad:1,linked:21}};
    case "prior-work/files": {
      const page=Number(args.get("page"));
      return {items:files.slice(20*(page-1),20*page),page,total:files.length,limit:20};
    }
    case "prior-work": return args.get("scope")==="nearby" ?
      {...sample,scope:"nearby",items:[{...group,address:"3 Other Street",property_id:3,distance_ft:240,project_number:""}]} : sample;
    default:return {items:[],page:1,limit:30,total:0};
  }
}
let conflict = false;
w.fetch=async (path,opts)=>{
  const url=new URL(path,w.location.href);
  requests.push(url);
  if (opts?.body) {
    const props=JSON.parse(opts.body);
    writes.push([url.pathname,props]);
    if(conflict) return {ok:false,json:async ()=>({error:"Refresh to review a changed file."})};
    if(url.pathname.endsWith("/issue")){
      dwg.issued=props.issued;
      dwg.stale_issue=false;
    }
    if(url.pathname.endsWith("/link")){
      dwg.links=props.remove?[]:[{id:8,title:"Boundary PDF",kind:props.kind}];
      dwg.suggestions=[];
    }
    return {ok:true,json:async()=>({saved:true})};
  }
  return {ok:true,json:async()=>response(url)};
};

(async function(){
  for(const script of w.document.scripts) {
    const file="static"+script.getAttribute("src");
    new vm.Script(fs.readFileSync(file,"utf8"),{filename:file}).runInContext(dom.getInternalVMContext());
  }
  await wait();
  get("[data-prior-property]").click();
  await wait();
  assert.equal(requests.at(-1).searchParams.get("property_id"),"5");
  assert.equal(get(".priorWork img, .priorWork script"),null);
  assert.match(get(".pwGroup").textContent,/1 of 2 found/);
  assert.equal(w.document.querySelectorAll(".pwFile").length,20);
  assert.equal(get(".pwFile a").pathname,"/api/files/71");
  get("[data-edit-list]").click();
  get("[name=permit]").checked=false;
  submit();
  await wait();
  assert.deepEqual(writes.at(-1),["/api/prior-work/expected",{property_id:5,project_number:"CE-100",expected:["survey"]}]);
  get("[data-edit-list]").click();
  get("[name=defaults]").click();
  submit();
  await wait();
  assert.equal(writes.at(-1)[1].expected,null);
  conflict=true;
  get('[data-issue="1"]').click();
  submit();
  await wait();
  assert.match(get("dialog:last-of-type .error").textContent,/Refresh/);
  get("dialog:last-of-type").close();
  conflict=false;
  get('[data-issue="1"]').click();
  submit();
  await wait();
  assert.deepEqual(writes.at(-1),["/api/prior-work/issue",{document_id:7,version_id:71,issue_token:"rev-key",issued:true}]);
  assert.match(get(".pwFile").textContent,/Confirmed issued/);
  get("[data-confirm]").click();
  submit();
  await wait();
  assert.deepEqual(writes.at(-1),["/api/prior-work/link",{property_id:5,project_number:"CE-100",document_id:7,other_id:8,kind:"drawing_pdf",remove:false}]);
  get("[data-unlink]").click();
  submit();
  await wait();
  assert.equal(writes.at(-1)[1].remove,true);
  get("[data-link-file]").click();
  await wait();
  get(".pwPick [data-step='1']").click();
  await wait();
  get("[name=other]").value="28";
  submit();
  await wait();
  assert.equal(writes.at(-1)[1].other_id,28);
  get(".pwFiles [data-step='1']").click();
  await wait();
  assert.equal(w.document.querySelectorAll(".pwFile").length,1);
  assert.match(get(".pwTitle").textContent,/Sheet 19/);
  get("[data-scope=nearby]").click();
  await wait();
  assert.match(get(".pwGroup").textContent,/240 ft away/);
  assert.match(get(".pwGroup").textContent,/Files without a project number/);
  get("[data-distance]").value="500";
  get("[data-distance]").dispatchEvent(new w.Event("change"));
  await wait();
  assert.equal(requests.at(-1).searchParams.get("radius_ft"),"500");
  assert.equal(requests.at(-1).searchParams.get("scope"),"nearby");
  get(".priorWork").close();
  sample.spatial=false;
  w.openPriorWork({property_id:5});
  await wait();
  assert.equal(get("[data-scope=nearby]").disabled,true);
  assert.equal(get("[data-distance]"),null);
  get(".priorWork").close();
  const root=w.document.createElement("div");
  root.innerHTML='<div class="mapInspector"></div>';
  w.document.body.append(root);
  const st={root,counties:new Set(["calvert","charles"]),radiusFt:2640};
  w.mapRenderInspector(st,{parcel:{...center,county_slug:"charles",lat:38.5,lon:-76.5},status_label:"Work on file",
    radius_ft:2640,properties:[center],documents:[],neighbors:[]});
  get("[data-prior-map]",root).click();
  await wait();
  assert.deepEqual(Object.fromEntries(requests.at(-1).searchParams),{
    county:"charles",account:"01-100005",counties:"calvert,charles",radius_ft:"2640",scope:"selected",page:"1"
  });
  w.close();
  console.log("Prior work display, links, confirmations, error recovery, checklist, paging and nearby scope passed.");
})().catch(err=>{w.close();console.error(err);process.exitCode=1;});
