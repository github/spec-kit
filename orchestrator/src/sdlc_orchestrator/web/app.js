// SDLC dashboard. Reads only /api/v1; every value comes from the engine.
// Live updates: server-sent events read with fetch (so the token stays in a
// header, never in a URL), resumed with Last-Event-ID after a disconnect.
{
const SN={not_started:"Not started",pending:"Pending",ready:"Ready",in_progress:"In progress",awaiting_approval:"Awaiting approval",completed:"Completed",failed:"Failed",blocked:"Blocked",skipped:"Skipped",cancelled:"Cancelled"};
const SC={completed:"co",skipped:"co",in_progress:"ip",awaiting_approval:"aa",failed:"fa",blocked:"fa",ready:"wait",pending:"wait",not_started:"wait",cancelled:"wait"};
const COLS={backlog:"Backlog",ready:"Ready",in_progress:"In progress",review:"Review",blocked:"Blocked",completed:"Completed"};
const VIEWS=["overview","tasks","quality","deploy","agents","activity"];
const DS={succeeded:["co","Succeeded"],failed:["fa","Failed"],rolled_back:["aa","Rolled back"],awaiting_approval:["aa","Awaiting approval"],approved:["wait","Approved, waiting to run"],running:["ip","Running"],rejected:["fa","Rejected"],cancelled:["wait","Cancelled"]};
const dchip=s=>`<span class="chip c-${(DS[s]||["wait"])[0]}">${esc((DS[s]||[0,s])[1])}</span>`;
const RS={passed:"co",failed:"fa",error:"fa"};
const SEV={critical:"fa",high:"fa",medium:"aa",low:"wait",info:"wait"};
const rchip=s=>`<span class="chip c-${RS[s]||"wait"}">${esc(s?s[0].toUpperCase()+s.slice(1):"Never run")}</span>`;
const schip=s=>`<span class="chip c-${SEV[s]||"wait"}">${esc(s)}</span>`;
const esc=v=>String(v??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const $=id=>document.getElementById(id);
const V=$("view"),dlg=$("dlg"),login=$("login");
const chip=s=>`<span class="chip c-${SC[s]||"wait"}">${esc(SN[s]||s)}</span>`;
const when=t=>{if(!t)return"";const d=new Date(t);return isNaN(d)?esc(t):d.toLocaleTimeString([],{hour:"2-digit",minute:"2-digit"})};
const day=t=>{if(!t)return"";const d=new Date(t);return isNaN(d)?esc(t):d.toLocaleString([],{month:"short",day:"numeric",hour:"2-digit",minute:"2-digit"})};
let token=null;try{token=sessionStorage.getItem("sdlc_token")}catch(e){}
let stagesCache=[],openDrawer=null,DF={status:"open",severity:"",check:""},F={stage:"",state:"",priority:"",agent:"",skill:"",environment:""},actQ="",actType="";

function toast(m){const t=$("toast");t.textContent=m;t.classList.add("on");clearTimeout(toast.h);toast.h=setTimeout(()=>t.classList.remove("on"),2600)}

async function api(path,opts={}){
  const headers={...(opts.body?{"Content-Type":"application/json"}:{})};
  if(token)headers.Authorization="Bearer "+token;
  const r=await fetch("/api/v1/"+path,{...opts,headers});
  let body=null;try{body=await r.json()}catch(e){}
  if(r.status===401){askToken("Your token was not accepted.");throw new Error("unauthorized")}
  if(!r.ok)throw new Error(body?.error?.message||("HTTP "+r.status));
  return body;
}
function askToken(msg){$("loginErr").textContent=msg||"";if(!login.open)login.showModal();$("tok").focus()}
$("loginForm").addEventListener("submit",e=>{e.preventDefault();token=$("tok").value.trim();try{sessionStorage.setItem("sdlc_token",token)}catch(x){}login.close();boot()});

function stageName(k){return stagesCache.find(s=>s.stage===k)?.name||k}

// ---- views -------------------------------------------------------------
async function overview(){
  const [o,stages,impacts]=await Promise.all([api("overview"),api("stages"),api("impacts")]);
  stagesCache=stages;header(o,stages);
  const cur=stages.find(s=>s.current);
  const k=o.kpis;
  const kp=[[o.percent+"%","Overall complete",""],[k.total,"Tasks",""],[k.completed,"Completed",""],[k.running,"Running",""],[k.awaiting_approval,"Awaiting approval","amb"],[k.failed,"Failed","warn"],[k.blocked,"Blocked","warn"],[k.open_defects,"Open defects",k.open_defects?"warn":""],[k.failing_checks,"Failing quality checks",k.failing_checks?"warn":""],[k.active_agents,"Active agents",""]];
  const pipe=stages.map(s=>{const c=s.counts,n=s.total||1,g=a=>a.reduce((x,y)=>x+(c[y]||0),0);
    const segs=[["co",g(["completed","skipped"])],["ip",g(["in_progress"])],["aa",g(["awaiting_approval"])],["fa",g(["failed","blocked"])],["wait",g(["ready","pending","not_started"])]].filter(x=>x[1]);
    const fl=[g(["in_progress"])?`<span class="c-ip">${g(["in_progress"])} running</span>`:"",g(["awaiting_approval"])?`<span class="c-aa">${g(["awaiting_approval"])} approval</span>`:"",g(["failed","blocked"])?`<span class="c-fa">${g(["failed","blocked"])} failed or blocked</span>`:""].join("");
    const sub=s.total?`${g(["completed","skipped"])} of ${s.total} done`:(s.released?"No tasks":"Not released");
    return `<button type="button" class="stn${s.current?" cur":""}${g(["in_progress"])?" run":""}${s.released?"":" off"}" data-stage="${esc(s.stage)}" aria-label="${esc(s.name)}: ${s.percent}% complete"><span class="n">${s.ordinal}</span><span class="t">${esc(s.name)}</span><span class="pc">${s.total?s.percent+"%":"–"}</span><span class="stack">${segs.map(x=>`<i class="s-${x[0]}" data-w="${(x[1]/n*100).toFixed(2)}"></i>`).join("")}</span><span class="flags">${fl||`<span class="mute">${esc(sub)}</span>`}</span></button>`}).join("");
  const headline=cur?`${cur.name} is ${cur.percent}% done`+((cur.counts.failed+cur.counts.blocked)?`, ${cur.counts.failed+cur.counts.blocked} failed or blocked`:"")+(cur.counts.awaiting_approval?`, ${cur.counts.awaiting_approval} awaiting approval`:""):"No open work";
  V.innerHTML=`<div class="kpis">${kp.map(x=>`<div class="kpi ${x[2]}"><b>${esc(x[0])}</b><span>${x[1]}</span></div>`).join("")}</div>
  <h2>Pipeline: ${esc(headline)}</h2><div class="pipe">${pipe}</div>
  <div class="lg"><span><i class="s-co"></i>Completed or skipped</span><span><i class="s-ip"></i>Running</span><span><i class="s-aa"></i>Awaiting approval</span><span><i class="s-fa"></i>Failed or blocked</span><span><i class="s-wait"></i>Waiting</span><span>Select a stage for its tasks, gate and deliverables.</span></div>
  <div class="cols">
   <div class="panel"><h3>Approvals waiting (${o.approvals.length})</h3>${o.approvals.map(t=>`<div class="li"><div><button class="lnk" data-task="${esc(t.ref)}">${esc(t.ref)} ${esc(t.title)}</button><br><small class="mute">${esc(stageName(t.stage))}</small></div></div>`).join("")||`<p class="empty">Nothing waiting for approval.</p>`}</div>
   <div class="panel"><h3>Needs intervention (${o.intervention.length})</h3>${o.intervention.map(t=>`<div class="li">${chip(t.state)}<div><button class="lnk" data-task="${esc(t.ref)}">${esc(t.ref)} ${esc(t.title)}</button><br><small class="mute">${esc(t.reason)}</small></div></div>`).join("")||`<p class="empty">No failed or blocked tasks.</p>`}
     <h3 class="gap">Requirement changes (${impacts.length})</h3>${impacts.slice(0,3).map(i=>`<div class="li">${i.reapproval?chip(i.reapproval.state):""}<div>${esc(Object.keys(i.changed).join(", "))} changed in ${esc(i.feature)} after approval${i.reapproval?` · <button class="lnk" data-task="${esc(i.reapproval.ref)}">re-approve ${esc(i.reapproval.ref)}</button>`:""}<br><small class="mute">Affects ${i.affected.checkpoints.length} later approval(s), ${i.affected.tasks.length} task(s), ${i.affected.checks.length} quality check(s), ${i.affected.deployments.length} deployment(s)</small></div></div>`).join("")||`<p class="empty">No approved documents changed.</p>`}
     <h3 class="gap">Next stages</h3>${o.next_stages.map(s=>`<div class="li"><button class="lnk" data-stage="${esc(s.stage)}">${esc(s.name)}</button><small class="mute">${s.gate_unmet.length?esc(s.gate_unmet.join("; ")):"Gate passes"}</small></div>`).join("")||`<p class="empty">Every stage is released.</p>`}</div>
   <div class="panel"><h3>Latest activity</h3>${o.activity.map(actRow).join("")||`<p class="empty">No activity yet.</p>`}</div>
  </div>`;
  sizeBars(V);
  return o.event_seq;
}
function header(o,stages){
  const cur=stages.find(s=>s.current);
  $("pname").textContent=o.project.name;
  $("meta").textContent=`Overall ${o.percent}%`+(cur?` · stage ${cur.ordinal} of 13: ${cur.name}`:"")+(o.project.state!=="running"?` · ${o.project.state}`:"");
}
function sizeBars(root){root.querySelectorAll("[data-w]").forEach(el=>{el.style.width=el.dataset.w+"%"})}
function describe(e){const d=e.data||{};switch(e.type){
  case"task.state_changed":return`${d.ref} moved from ${SN[d.from]||d.from} to ${SN[d.to]||d.to}${d.reason?": "+d.reason:""}`;
  case"execution.started":return`${d.ref} started on ${d.executor} (attempt ${d.attempt})`;
  case"execution.finished":return`${d.ref} finished: ${d.problem||"all validators passed"}`;
  case"approval.decided":return`${d.ref}: ${String(d.decision).replace("_"," ")} by ${e.actor}${d.comment?" ("+d.comment+")":""}`;
  case"approval.requested":return`${d.ref} needs approval`;
  case"task.escalated":return`${d.ref} failed after ${d.attempts} attempts: ${d.problem}`;
  case"task.unassignable":return`${d.ref}: ${d.reason}`;
  case"stage.released":return`Stage ${d.stage} released by ${e.actor}`;
  case"stage.released_with_exception":return`Stage ${d.stage} released by ${e.actor} despite: ${(d.unmet||[]).join("; ")}. Reason: ${d.exception_reason}`;
  case"task.created":return`${d.ref} created: ${d.title}`;
  case"quality.run_recorded":return`${d.check} ${d.status}`+(d.executed!=null?`: ${d.passed} of ${d.executed} passed`:"")+(d.coverage!=null?`, coverage ${d.coverage}%`:"")+(d.problem?` (${d.problem})`:"");
  case"build.recorded":return`Build ${d.version} ${d.status}${d.problem?": "+d.problem:""}`;
  case"deployment.requested":return`Deployment of ${d.version} to ${d.environment} requested${d.pending_migrations?.length?` with ${d.pending_migrations.length} migration(s)`:""}`;
  case"deployment.approved":return`Deployment of ${d.version} to ${d.environment} approved by ${e.actor}`;
  case"deployment.rejected":return`Deployment of ${d.version} to ${d.environment} rejected by ${e.actor}: ${d.comment}`;
  case"deployment.started":return`${d.kind==="rollback"?"Rollback":"Deployment"} of ${d.version} to ${d.environment} started`;
  case"deployment.succeeded":return`${d.version} is live in ${d.environment}${d.migrations_applied?.length?` (${d.migrations_applied.length} migration(s) applied)`:""}`;
  case"deployment.failed":return`Deployment to ${d.environment} failed: ${d.problem}`;
  case"deployment.rolled_back":return`Deployment of ${d.version} to ${d.environment} failed and was rolled back to ${d.rolled_back_to}`;
  case"deployment.rollback_requested":return`Rollback of ${d.environment} to ${d.version} by ${e.actor}: ${d.reason}`;
  case"env.health_changed":return`${d.environment} is now ${d.healthy?"healthy":"unhealthy"}${d.healthy?"":": "+d.detail}`;
  case"env.config_changed":return`${d.environment} configuration v${d.config_version}: changed ${(d.changed||[]).join(", ")}`;
  case"defect.opened":return`Defect ${d.defect} opened (${d.severity}): ${d.title}`;
  case"defect.reopened":return`Defect ${d.defect} reopened${d.regression?" as a regression":""}: ${d.title}`;
  case"defect.resolved":return`Defect ${d.defect} resolved: ${d.title}`;
  case"defect.waived":return`Defect ${d.defect} waived by ${e.actor}: ${d.reason}`;
  case"intake.started":return`Planning started by ${e.actor}${d.feature?" for "+d.feature:""}`;
  case"intake.planned":return`${d.feature} planned: ${(d.checkpoints||[]).length} approval checkpoint(s), ${d.tasks} task(s)`;
  case"intake.failed":return`Planning failed: ${d.problem}`;
  case"impact.detected":return`Approved documents changed in ${d.feature} (${(d.changed||[]).join(", ")}): re-approval needed for ${(d.approvals_invalidated||[]).join(", ")}; affects ${d.affected_tasks} task(s), ${d.affected_checks} check(s), ${d.affected_deployments} deployment(s)`;
  case"quality.check_registered":return`Quality check ${d.check} (${d.kind}) guards ${d.stage}${d.required?"":" (optional)"}`;
  default:return Object.entries(d).filter(([k,v])=>typeof v!=="object").map(([k,v])=>`${k}: ${v}`).join(", ")}}
function actRow(e){const d=e.data||{};const target=d.ref?`<button class="lnk" data-task="${esc(d.ref)}">${esc(describe(e))}</button>`:esc(describe(e));
  return `<div class="li"><span class="tm">${when(e.occurred_at)}</span><div><span class="chip">${esc(e.type)}</span> ${target}</div></div>`}

async function tasks(){
  if(!stagesCache.length)stagesCache=await api("stages");
  const qs=new URLSearchParams(Object.entries(F).filter(([k,v])=>v)).toString();
  const [data,all]=await Promise.all([api("tasks"+(qs?"?"+qs:"")),api("tasks")]);
  const uniq=k=>[...new Set(all.tasks.map(t=>t[k]).filter(Boolean))].sort();
  const opt=(id,label,vals)=>`<label>${label}<select id="f-${id}"><option value="">All</option>${vals.map(v=>`<option value="${esc(v[0])}"${F[id]===String(v[0])?" selected":""}>${esc(v[1])}</option>`).join("")}</select></label>`;
  V.innerHTML=`<h2>Tasks</h2><div class="filters">${opt("stage","Stage",stagesCache.map(s=>[s.stage,s.ordinal+" "+s.name]))}${opt("state","Status",Object.keys(SN).map(k=>[k,SN[k]]))}${opt("priority","Priority",uniq("priority").map(p=>[p,p]))}${opt("agent","Agent",uniq("agent").map(a=>[a,a]))}${opt("skill","Skill",uniq("skill").map(s=>[s,s]))}${opt("environment","Environment",uniq("environment").map(e=>[e,e]))}<button class="btn" id="fclear" type="button">Clear filters</button></div>
  <div class="kan">${data.column_order.map(c=>{const ts=data.columns[c];return `<div class="kcol"><h3><span>${COLS[c]}</span><span>${ts.length}</span></h3>${ts.map(t=>`<button type="button" class="card" data-task="${esc(t.ref)}"><span class="id">${esc(t.ref)}${t.priority?" · "+esc(t.priority):""} · ${esc(stageName(t.stage))}</span><b>${esc(t.title)}</b>${chip(t.state)}<small>${esc(t.agent||"Unassigned")}${t.skill?" · "+esc(t.skill):""}${t.depends_on.length?" · needs "+esc(t.depends_on.join(", ")):""}${t.claimed_done_hint&&t.state!=="completed"?" · ticked in tasks.md, not verified":""}</small></button>`).join("")||`<p class="empty">No tasks.</p>`}</div>`}).join("")}</div>`;
  Object.keys(F).forEach(k=>$("f-"+k).addEventListener("change",e=>{F[k]=e.target.value;render()}));
  $("fclear").addEventListener("click",()=>{Object.keys(F).forEach(k=>F[k]="");render()});
}

function runCounts(r){if(!r)return"–";if(r.executed==null)return r.exit_code==null?"–":"exit "+r.exit_code;
  return `${r.passed} of ${r.executed} passed`+(r.failed+r.errors?`, ${r.failed+r.errors} failed`:"")+(r.skipped?`, ${r.skipped} skipped`:"")}
async function quality(){
  if(!stagesCache.length)stagesCache=await api("stages");
  const qs=new URLSearchParams(Object.entries(DF).filter(([k,v])=>v)).toString();
  const [rep,defs]=await Promise.all([api("quality"),api("defects"+(qs?"?"+qs:""))]);
  const gates=Object.entries(rep.gates).filter(([s,u])=>u.some(x=>x.startsWith("quality check")));
  const sevs=["critical","high","medium","low"];
  V.innerHTML=`<h2>Quality gates, test runs and defects</h2><p class="empty">Every number comes from a report the check wrote during that run. A defect closes only when a later run no longer reports it.</p>
  <div class="cols q2"><div class="panel"><h3>Gates blocked by quality (${gates.length})</h3>${gates.map(([s,u])=>`<div class="li"><button class="lnk" data-stage="${esc(s)}">${esc(stageName(s))}</button><small class="mute">${esc(u.filter(x=>x.startsWith("quality check")).join("; "))}</small></div>`).join("")||`<p class="empty">No unreleased stage is held back by a quality check.</p>`}</div>
  <div class="panel"><h3>Defects</h3><dl class="kv"><dt>Open</dt><dd>${rep.defects.open||0}</dd><dt>Waived</dt><dd>${rep.defects.waived||0}</dd><dt>Resolved</dt><dd>${rep.defects.resolved||0}</dd></dl></div></div>
  <h3 class="gap">Checks</h3><div class="scroll"><table class="st"><thead><tr><th>Check</th><th>Guards</th><th>Latest run</th><th>Tests</th><th>New cases</th><th>Coverage</th><th>Open defects</th><th>Gate</th></tr></thead><tbody>${rep.checks.map(c=>{const r=c.latest;
    return `<tr><td><button class="lnk" data-check="${esc(c.key)}">${esc(c.key)}</button><br><small class="mute">${esc(c.kind.replace("_"," "))}${c.required?"":" · optional"}${c.validates_tasks_in.length?" · validates "+esc(c.validates_tasks_in.map(stageName).join(", "))+" tasks":""}</small></td><td>${esc(stageName(c.stage))}</td><td>${rchip(r?.status)}${r?`<br><small class="mute">${day(r.started_at)} · ${esc(r.trigger==="task"?"task validation":"by "+r.actor)}</small>`:""}</td><td>${runCounts(r)}</td><td class="r">${r?.generated??"–"}</td><td class="r">${r?.coverage!=null?r.coverage+"%":"–"}${c.min_coverage!=null?`<br><small class="mute">min ${c.min_coverage}%</small>`:""}</td><td>${sevs.filter(s=>c.open_defects[s]).map(s=>`${schip(s)} ${c.open_defects[s]}`).join(" ")||"None"}</td><td>${c.passing?`<span class="chip c-co">Passing</span>`:`<span class="chip c-fa">Not passing</span><br><small class="mute">${esc(c.unmet.join("; "))}</small>`}</td></tr>`}).join("")||`<tr><td colspan="8" class="empty">No quality checks. Add them to <code>.specify/orchestrator/quality.toml</code> and run <code>sdlc quality sync</code>.</td></tr>`}</tbody></table></div>
  <h3 class="gap">Defect list</h3><div class="filters"><label>Status<select id="d-status"><option value="">All</option>${["open","waived","resolved"].map(v=>`<option${DF.status===v?" selected":""}>${v}</option>`).join("")}</select></label><label>Severity<select id="d-severity"><option value="">All</option>${[...sevs,"info"].map(v=>`<option${DF.severity===v?" selected":""}>${v}</option>`).join("")}</select></label><label>Check<select id="d-check"><option value="">All</option>${rep.checks.map(c=>`<option${DF.check===c.key?" selected":""}>${esc(c.key)}</option>`).join("")}</select></label></div>
  <div class="scroll"><table class="st"><thead><tr><th>Defect</th><th>Severity</th><th>Status</th><th>Check</th><th>Seen</th><th>Remediation</th></tr></thead><tbody>${defs.map(d=>`<tr><td><button class="lnk" data-defect="${d.id}">#${d.id} ${esc(d.title)}</button>${d.regression?` <span class="chip c-fa">regression</span>`:""}${d.location?`<br><small class="mute"><code>${esc(d.location)}</code></small>`:""}</td><td>${schip(d.severity)}${d.priority?` <small class="mute">${esc(d.priority)}</small>`:""}</td><td>${esc(d.status)}${d.status==="waived"?`<br><small class="mute">by ${esc(d.waived_by)}</small>`:""}</td><td>${esc(d.check_key)}</td><td class="r">${d.occurrences}×</td><td>${d.task_ref?`<button class="lnk" data-task="${esc(d.task_ref)}">${esc(d.task_ref)}</button> ${chip(d.task_state)}`:"None"}</td></tr>`).join("")||`<tr><td colspan="6" class="empty">No defects match.</td></tr>`}</tbody></table></div>`;
  labelCells();
  ["status","severity","check"].forEach(k=>$("d-"+k).addEventListener("change",e=>{DF[k]=e.target.value;render()}));
}
function labelCells(){V.querySelectorAll("table.st").forEach(t=>{const h=[...t.tHead.rows[0].cells].map(c=>c.textContent);t.querySelectorAll("tbody tr").forEach(r=>[...r.cells].forEach((c,i)=>c.dataset.l=h[i]||""))})}

async function deploy(){
  const [envs,builds,deps]=await Promise.all([api("environments"),api("builds"),api("deployments?limit=30")]);
  const good=builds.filter(b=>b.status==="passed");
  const card=e=>{const h=e.health,c=e.current,missing=e.secrets.filter(x=>!x.present).map(x=>x.name);
    return `<div class="panel env${e.protected?" prot":""}"><h3><span>${esc(e.environment)}</span>${e.protected?`<span class="chip c-fa">protected</span>`:""}</h3>
    <p class="ver">${c?esc(c.version):`<span class="mute">Nothing deployed</span>`}</p>
    ${c?`<p class="mute">since ${day(c.finished_at)}${c.kind==="rollback"?" (rollback)":""}</p>`:""}
    <dl class="kv"><dt>Health</dt><dd>${h?(h.healthy?`<span class="chip c-co">Healthy</span>`:`<span class="chip c-fa">Unhealthy</span>`)+`<br><small class="mute">${day(h.checked_at)}${h.healthy?"":" · "+esc(h.detail)}</small>`:`<span class="mute">Not checked</span>`}</dd>
    <dt>Promotion</dt><dd>${e.requires?`after ${esc(e.requires)}`:"first stop"}${e.approval?" · needs approval":""}</dd>
    <dt>Release gate</dt><dd>${e.stage_released?"Open":`<span class="c-fa">${esc(stageName(e.stage))} not released</span>`}</dd>
    <dt>Config</dt><dd>v${e.config_version}</dd>
    <dt>Secrets</dt><dd>${e.secrets.length?(missing.length?`<span class="c-fa">missing ${esc(missing.join(", "))}</span>`:`${e.secrets.length} set`):"None"}${e.secrets_problem?`<br><small class="c-fa">${esc(e.secrets_problem)}</small>`:""}</dd>
    ${e.url?`<dt>URL</dt><dd><code>${esc(e.url)}</code></dd>`:""}</dl>
    ${e.open.map(d=>`<div class="li">${dchip(d.status)}<div><button class="lnk" data-dep="${esc(d.id)}">${esc(d.version)}</button> <small class="mute">by ${esc(d.requested_by)}</small></div></div>`).join("")}</div>`};
  V.innerHTML=`<h2>Environments and deployments</h2><p class="empty">Approved deployments are run by <code>sdlc deploy execute</code>; rollbacks by <code>sdlc rollback ENV</code>. This page never runs environment commands.</p>
  <div class="envs">${envs.map(card).join("")||`<p class="empty">No environments. Add them to <code>.specify/orchestrator/environments.toml</code> and run <code>sdlc env sync</code>.</p>`}</div>
  ${envs.length?`<h3 class="gap">Request a deployment</h3><div class="act"><div class="filters"><label>Version<select id="rv">${good.map(b=>`<option>${esc(b.version)}</option>`).join("")||"<option value=''>No passing builds</option>"}</select></label><label>Environment<select id="re">${envs.map(e=>`<option>${esc(e.environment)}</option>`).join("")}</select></label><label>Confirm (protected only)<input id="rc" placeholder="type the environment name"></label></div><label for="rr">Reason</label><textarea id="rr"></textarea><div class="btns"><button class="btn pri" data-deploy-request="1" type="button">Request deployment</button></div></div>`:""}
  <h3 class="gap">Builds</h3><div class="scroll"><table class="st"><thead><tr><th>Version</th><th>Status</th><th>Commit</th><th>Quality checks</th><th>Built</th></tr></thead><tbody>${builds.map(b=>`<tr><td><b>${esc(b.version)}</b></td><td>${rchip(b.status)}${b.problem?`<br><small class="mute">${esc(b.problem)}</small>`:""}</td><td>${b.commit_sha?`<code>${esc(b.commit_sha.slice(0,10))}</code>${b.dirty?` <span class="chip c-aa">uncommitted changes</span>`:""}`:`<span class="mute">not a git checkout</span>`}</td><td>${b.checks.map(c=>`${rchip(c.status)} <button class="lnk" data-run="${esc(c.run_id)}">${esc(c.check)}</button>`).join(" ")||"None"}</td><td>${day(b.finished_at)} <small class="mute">by ${esc(b.actor)}</small></td></tr>`).join("")||`<tr><td colspan="5" class="empty">No builds. Run <code>sdlc build --version X</code>.</td></tr>`}</tbody></table></div>
  <h3 class="gap">Deployment history</h3><div class="scroll"><table class="st"><thead><tr><th>Environment</th><th>Version</th><th>Status</th><th>Requested</th><th>Approved</th><th>Finished</th></tr></thead><tbody>${deps.map(d=>`<tr><td>${esc(d.environment)}${d.kind==="rollback"?` <span class="chip c-aa">rollback</span>`:""}</td><td><button class="lnk" data-dep="${esc(d.id)}">${esc(d.version)}</button></td><td>${dchip(d.status)}${d.problem?`<br><small class="mute">${esc(d.problem)}</small>`:""}</td><td>${esc(d.requested_by)}<br><small class="mute">${day(d.requested_at)}</small></td><td>${esc(d.decided_by||"–")}</td><td>${d.finished_at?day(d.finished_at):"–"}</td></tr>`).join("")||`<tr><td colspan="6" class="empty">No deployments yet.</td></tr>`}</tbody></table></div>`;
  labelCells();
}
async function openDeployment(id){
  const d=await api("deployments/"+encodeURIComponent(id));openDrawer={kind:"deployment",key:id};
  const p=d.plan||{};
  $("dlgT").textContent=`${d.kind==="rollback"?"Rollback":"Deployment"}: ${d.version} to ${d.environment}`;
  $("dlgB").innerHTML=`<dl class="kv"><dt>Status</dt><dd>${dchip(d.status)}${d.problem?`<br><small>${esc(d.problem)}</small>`:""}</dd><dt>Requested</dt><dd>${esc(d.requested_by)} · ${day(d.requested_at)}${d.reason?`<br><small>${esc(d.reason)}</small>`:""}</dd><dt>Decision</dt><dd>${d.decided_by?`${esc(d.decided_by)} · ${day(d.decided_at)}${d.decision_comment?`<br><small>${esc(d.decision_comment)}</small>`:""}`:"–"}</dd><dt>Replaces</dt><dd>${esc(p.previous_version||"nothing")}</dd><dt>Build</dt><dd>${d.build?`${esc(d.build.version)} · ${d.build.commit_sha?`<code>${esc(d.build.commit_sha.slice(0,10))}</code>`:"no commit"}${d.build.artifact_sha256?` · artifact <code>${esc(d.build.artifact_sha256.slice(0,10))}</code>`:""}`:"–"}</dd><dt>Config</dt><dd>v${d.config_version}${d.infra_hash?` · infra <code>${esc(d.infra_hash.slice(0,10))}</code>`:""}</dd><dt>Migrations</dt><dd>${(p.pending_migrations||[]).length?esc(p.pending_migrations.join(", ")):"None pending"}${(p.migrations_not_reverted||[]).length?`<br><small class="c-aa">Not reverted by this rollback: ${esc(p.migrations_not_reverted.join(", "))}</small>`:""}</dd>${d.rolled_back_to?`<dt>Rolled back to</dt><dd>${esc(d.rolled_back_to)}</dd>`:""}</dl>
  ${["awaiting_approval","approved"].includes(d.status)?`<div class="act"><label for="dc">Comment or reason (required to reject or cancel)</label><textarea id="dc"></textarea><div class="btns">${d.status==="awaiting_approval"?`<button class="btn pri" data-dep-act="approve">Approve</button><button class="btn" data-dep-act="reject">Reject</button>`:""}<button class="btn" data-dep-act="cancel">Cancel deployment</button></div></div>`:""}
  ${d.log_tail?`<h3>Log</h3><pre>${esc(d.log_tail)}</pre>`:""}
  <h3>History</h3>${d.history.slice().reverse().map(actRow).join("")||`<p class="empty">No history.</p>`}`;
  if(!dlg.open)dlg.showModal();
}

async function agents(){
  const [ag,sk]=await Promise.all([api("agents"),api("skills")]);
  const pct=r=>r==null?"No runs yet":Math.round(r*100)+"%";
  const status={executing:["ip","Executing"],queued:["wait","Queued"],waiting_for_human:["aa","Waiting for a person"],idle:["wait","Idle"],disabled:["wait","Disabled"],unhealthy:["fa","Unhealthy"]};
  V.innerHTML=`<h2>Agents and skills</h2><p class="empty">Success rates come from recorded executions in the last 30 days, never from what agents report.</p>
  <div class="scroll"><table class="st"><thead><tr><th>Agent</th><th>Status</th><th>Current task</th><th>Runs</th><th>Succeeded</th><th>Failed</th><th>Success</th><th>Avg time</th></tr></thead><tbody>${ag.map(a=>{const s=status[a.status]||["wait",a.status];
    return `<tr><td><b>${esc(a.id)}</b><br><small class="mute">${a.registered===false?"not registered: runs tasks for <code>sdlc work</code>":`${esc(a.kind)}${a.integration?" · "+esc(a.integration):""} · ${esc(a.skills.map(x=>x.skill+(x.compatible?"":" (incompatible)")).join(", ")||"any task without a skill")}`}</small>${a.health_reason?`<br><small class="c-fa">${esc(a.health_reason)}</small>`:""}</td><td><span class="chip c-${s[0]}">${esc(s[1])}</span></td><td>${a.current.map(c=>`<button class="lnk" data-task="${esc(c.external_ref)}">${esc(c.external_ref)} ${esc(c.title)}</button>`).join("<br>")||"None"}</td><td class="r">${a.executions}</td><td class="r">${a.succeeded}</td><td class="r">${a.failed+a.lost}</td><td class="r">${pct(a.success_rate)}</td><td class="r">${a.avg_duration_seconds==null?"–":a.avg_duration_seconds+"s"}</td></tr>`}).join("")||`<tr><td colspan="8" class="empty">No agents registered. Run <code>sdlc registry-sync</code>.</td></tr>`}</tbody></table></div>
  <h3 class="gap">Skills</h3><div class="scroll"><table class="st"><thead><tr><th>Skill</th><th>Version</th><th>Agents</th><th>Executing</th><th>Waiting</th><th>Completed</th><th>Failed</th></tr></thead><tbody>${sk.map(s=>`<tr><td><b>${esc(s.key)}</b>${s.builtin?`<br><small class="mute">${esc(s.description)}</small>`:""}${s.validators.length?`<br><small class="mute">validators: ${esc(s.validators.join(", "))}</small>`:""}</td><td>${esc(s.version)}</td><td>${esc(s.agents.map(a=>a.id+(a.compatible?"":" (incompatible)")).join(", ")||"None")}</td><td>${s.executing?s.executing_tasks.map(t=>`<button class="lnk" data-task="${esc(t.ref)}">${esc(t.ref)}</button> <small class="mute">on ${esc(t.executor)}</small>`).join("<br>"):"0"}</td><td class="r">${s.waiting}</td><td class="r">${s.completed}</td><td class="r">${s.failed}</td></tr>`).join("")||`<tr><td colspan="7" class="empty">No skills registered.</td></tr>`}</tbody></table></div>`;
  labelCells();
}

async function activity(){
  const qs=new URLSearchParams({order:"desc",limit:"200",...(actQ?{q:actQ}:{}),...(actType?{type:actType}:{})});
  const data=await api("events?"+qs);
  const types=["task.state_changed","execution.started","execution.finished","approval.requested","approval.decided","task.escalated","task.unassignable","stage.released","stage.released_with_exception","task.created","quality.run_recorded","defect.opened","defect.reopened","defect.resolved","defect.waived","build.recorded","deployment.requested","deployment.approved","deployment.rejected","deployment.succeeded","deployment.failed","deployment.rolled_back","deployment.rollback_requested","env.health_changed","env.config_changed","tasks.imported","agent.registered","project.state_changed"];
  V.innerHTML=`<h2>Activity and audit timeline</h2><div class="filters"><label>Search<input id="q" type="search" value="${esc(actQ)}" placeholder="Task, person, reason"></label><label>Event type<select id="qt"><option value="">All</option>${types.map(t=>`<option${t===actType?" selected":""}>${esc(t)}</option>`).join("")}</select></label></div>
  <div class="panel">${data.events.map(e=>`<div class="li"><span class="tm">${day(e.occurred_at)}</span><div><span class="chip">${esc(e.type)}</span> ${e.data?.ref?`<button class="lnk" data-task="${esc(e.data.ref)}">${esc(describe(e))}</button>`:esc(describe(e))}<br><small class="mute">by ${esc(e.actor)}</small></div></div>`).join("")||`<p class="empty">No events match.</p>`}</div>`;
  let h;$("q").addEventListener("input",e=>{clearTimeout(h);h=setTimeout(()=>{actQ=e.target.value;render().then(()=>{const q=$("q");q.focus();q.setSelectionRange(q.value.length,q.value.length)})},250)});
  $("qt").addEventListener("change",e=>{actType=e.target.value;render()});
}

// ---- drawers -----------------------------------------------------------
async function openStage(key){
  const s=await api("stages/"+encodeURIComponent(key));openDrawer={kind:"stage",key};
  const c=s.counts,g=a=>a.reduce((x,y)=>x+(c[y]||0),0);
  $("dlgT").textContent=`${s.ordinal}. ${s.name}`;
  $("dlgB").innerHTML=`<dl class="kv"><dt>Released</dt><dd>${s.released?"Yes":"No"}</dd><dt>Complete</dt><dd>${s.percent}% (${g(["completed","skipped"])} of ${s.total})</dd><dt>Running</dt><dd>${g(["in_progress"])}</dd><dt>Waiting</dt><dd>${g(["not_started","pending","ready"])}</dd><dt>Failed or blocked</dt><dd>${g(["failed","blocked"])}</dd><dt>Environment</dt><dd>${esc(s.environment)}</dd><dt>Agents</dt><dd>${esc(s.agents.join(", ")||"None yet")}</dd><dt>Skills</dt><dd>${esc(s.skills.join(", ")||"None")}</dd><dt>Depends on</dt><dd>${esc(s.prerequisites.map(stageName).join(", ")||"Nothing")}</dd></dl>
  ${s.released?"":`<h3>Gate</h3>${s.gate_unmet.length?`<ul>${s.gate_unmet.map(u=>`<li>${esc(u)}</li>`).join("")}</ul>`:"<p>The gate passes.</p>"}<div class="act"><label for="exr">Exception reason (only needed if the gate fails)</label><textarea id="exr"></textarea><div class="btns"><button class="btn pri" data-release="${esc(s.stage)}">Release stage</button></div></div>`}
  <h3>Tasks</h3>${s.tasks.map(t=>`<div class="li">${chip(t.state)}<button class="lnk" data-task="${esc(t.ref)}">${esc(t.ref)} ${esc(t.title)}</button></div>`).join("")||`<p class="empty">No tasks in this stage.</p>`}
  ${s.quality.length?`<h3>Quality checks guarding this stage</h3>${s.quality.map(c=>`<div class="li">${c.passing?`<span class="chip c-co">Passing</span>`:`<span class="chip c-fa">Not passing</span>`}<div><button class="lnk" data-check="${esc(c.key)}">${esc(c.key)}</button> <small class="mute">${esc(c.kind.replace("_"," "))} · ${runCounts(c.latest)}${c.latest?.coverage!=null?" · coverage "+c.latest.coverage+"%":""}</small>${c.unmet.length?`<br><small class="c-fa">${esc(c.unmet.join("; "))}</small>`:""}</div></div>`).join("")}<p class="empty">Stages after this one cannot be released while a required check here is not passing, unless an exception is recorded.</p>`:""}
  <h3>Deliverables</h3>${s.deliverables.map(d=>`<div class="li"><code>${esc(d.path)}</code><span class="tm">${esc(d.sha256.slice(0,10))}</span></div>`).join("")||`<p class="empty">No documents recorded for this stage. Run <code>sdlc scan-artifacts</code>.</p>`}`;
  if(!dlg.open)dlg.showModal();
}
async function openTask(ref){
  const t=await api("tasks/"+encodeURIComponent(ref));openDrawer={kind:"task",key:t.ref};
  const ex=t.executions;
  $("dlgT").textContent=`${t.ref} ${t.title}`;
  const actions=[];
  if(t.state==="awaiting_approval")actions.push(`<button class="btn pri" data-cmd="decision" data-arg="approve">Approve</button><button class="btn" data-cmd="decision" data-arg="request_changes">Request changes</button><button class="btn" data-cmd="decision" data-arg="reject">Reject</button>`);
  if(["failed","skipped","cancelled"].includes(t.state))actions.push(`<button class="btn pri" data-cmd="retry">Restart</button>`);
  if(["not_started","pending","ready","failed","blocked"].includes(t.state))actions.push(`<button class="btn" data-cmd="skip">Skip</button>`);
  if(!["completed","skipped","cancelled"].includes(t.state))actions.push(`<button class="btn" data-cmd="cancel">Cancel</button>`);
  $("dlgB").innerHTML=`<dl class="kv"><dt>Status</dt><dd>${chip(t.state)}${t.reason?`<br><small>${esc(t.reason)}</small>`:""}</dd><dt>Stage</dt><dd><button class="lnk" data-stage="${esc(t.stage)}">${esc(stageName(t.stage))}</button></dd><dt>Agent</dt><dd>${esc(t.agent||"Not run yet")}</dd><dt>Eligible agents</dt><dd>${esc(t.eligible_agents.join(", ")||"None registered or eligible")}</dd><dt>Skill</dt><dd>${t.skill?`<code>${esc(t.skill)}</code>`:"None"}</dd><dt>Priority</dt><dd>${esc(t.priority||"None")}</dd><dt>Environment</dt><dd>${esc(t.environment)}</dd><dt>Attempts</dt><dd>${t.attempt} of ${t.max_attempts}</dd><dt>Depends on</dt><dd>${t.depends_on.map(d=>`<button class="lnk" data-task="${esc(d)}">${esc(d)}</button>`).join(", ")||"Nothing"}</dd><dt>Needed by</dt><dd>${t.dependents.map(d=>`<button class="lnk" data-task="${esc(d)}">${esc(d)}</button>`).join(", ")||"Nothing"}</dd>${t.claimed_done_hint?`<dt>tasks.md</dt><dd>Ticked as done there. Not used as status.</dd>`:""}</dl>
  ${actions.length?`<div class="act"><label for="cmt">Comment, reason or instructions (required to reject, skip or cancel; with Request changes or Restart it is passed to the agent on the next attempt)</label><textarea id="cmt"></textarea><div class="btns">${actions.join("")}</div></div>`:""}
  <h3>Executions</h3>${ex.length?ex.slice().reverse().map(e=>`<div class="li"><span class="tm">#${e.attempt}</span><div><b>${esc(e.status)}</b> on ${esc(e.executor)} · ${day(e.started_at)}${e.exit_code!=null?" · exit "+e.exit_code:""}${e.error?`<br><small class="c-fa">${esc(e.error)}</small>`:""}${e.validations.map(v=>`<br><small class="${v.passed?"c-co":"c-fa"}">${v.passed?"Passed":"Failed"}: ${esc(v.name)}</small>`).join("")}${(e.test_runs||[]).map(r=>`<br><small>${rchip(r.status)} <button class="lnk" data-run="${esc(r.id)}">${esc(r.check_key)}</button>: ${runCounts(r)}${r.coverage!=null?", coverage "+r.coverage+"%":""}</small>`).join("")}${e.log_path?`<br><small><code>${esc(e.log_path)}</code></small>`:""}</div></div>`).join(""):`<p class="empty">Not executed yet.</p>`}
  ${t.defects.length?`<h3>Defect this task fixes</h3>${t.defects.map(d=>`<div class="li">${schip(d.severity)}<button class="lnk" data-defect="${d.id}">#${d.id} ${esc(d.title)}</button><small class="mute">${esc(d.status)}</small></div>`).join("")}<p class="empty">The defect closes when a later run of ${esc(t.defects[0].check_key)} no longer reports it, not when this task completes.</p>`:""}
  ${t.log_tail?`<h3>Latest log</h3><pre>${esc(t.log_tail)}</pre>`:""}
  ${t.approvals.length?`<h3>Approvals</h3>${t.approvals.map(a=>`<div class="li"><span class="tm">${day(a.requested_at)}</span><div>${a.decision?`${esc(a.decision.replace("_"," "))} by ${esc(a.decided_by)}${a.comment?": "+esc(a.comment):""}`:"Waiting"}</div></div>`).join("")}`:""}
  <h3>History</h3>${t.history.slice().reverse().map(actRow).join("")||`<p class="empty">No history.</p>`}`;
  if(!dlg.open)dlg.showModal();
}
async function openCheck(key){
  const [rep,runs]=await Promise.all([api("quality"),api("quality/runs?check="+encodeURIComponent(key)+"&limit=20")]);
  const c=rep.checks.find(x=>x.key===key);if(!c)throw new Error("No such check");openDrawer={kind:"check",key};
  $("dlgT").textContent=`Quality check: ${c.key}`;
  $("dlgB").innerHTML=`<dl class="kv"><dt>Kind</dt><dd>${esc(c.kind.replace("_"," "))}</dd><dt>Guards</dt><dd><button class="lnk" data-stage="${esc(c.stage)}">${esc(stageName(c.stage))}</button>${c.required?"":" (optional)"}</dd><dt>Report</dt><dd>${esc(c.format)}</dd><dt>Thresholds</dt><dd>${c.min_tests?`at least ${c.min_tests} test(s)`:"no minimum tests"}${c.min_coverage!=null?`, ${c.min_coverage}% line coverage`:""}; blocks on ${esc(c.block_at)} or above</dd><dt>Validates tasks in</dt><dd>${esc(c.validates_tasks_in.map(stageName).join(", ")||"None")}</dd><dt>Gate</dt><dd>${c.passing?"Passing":esc(c.unmet.join("; "))}</dd></dl>
  <h3>Recent runs</h3>${runs.map(r=>`<div class="li"><span class="tm">${day(r.started_at)}</span><div>${rchip(r.status)} <button class="lnk" data-run="${esc(r.id)}">${runCounts(r)}</button>${r.coverage!=null?` · coverage ${r.coverage}%`:""}${r.generated?` · ${r.generated} new`:""}<br><small class="mute">${esc(r.trigger==="task"?"task validation":"by "+r.actor)}${r.problem?" · "+esc(r.problem):""}</small></div></div>`).join("")||`<p class="empty">Never run. Use <code>sdlc quality run ${esc(c.key)}</code>.</p>`}`;
  if(!dlg.open)dlg.showModal();
}
async function openRun(id){
  const r=await api("quality/runs/"+encodeURIComponent(id));openDrawer={kind:"run",key:id};
  $("dlgT").textContent=`${r.check_key} run, ${day(r.started_at)}`;
  const sev=Object.entries(r.by_severity||{});
  $("dlgB").innerHTML=`<dl class="kv"><dt>Status</dt><dd>${rchip(r.status)}${r.problem?`<br><small>${esc(r.problem)}</small>`:""}</dd><dt>Triggered</dt><dd>${esc(r.trigger==="task"?"validating a task":"by "+r.actor)}</dd><dt>Generated</dt><dd>${r.generated??"–"} new test case(s)</dd><dt>Executed</dt><dd>${r.executed??"–"}</dd><dt>Passed</dt><dd>${r.passed??"–"}</dd><dt>Failed</dt><dd>${r.executed==null?"–":r.failed+r.errors}</dd><dt>Skipped</dt><dd>${r.skipped??"–"}</dd><dt>Coverage</dt><dd>${r.coverage!=null?r.coverage+"%":"Not measured"}</dd><dt>By severity</dt><dd>${sev.map(([s,n])=>`${schip(s)} ${n}`).join(" ")||"None"}</dd><dt>Regressions</dt><dd>${r.regressions.length?esc(r.regressions.join(", ")):"None"}</dd><dt>Exit code</dt><dd>${r.exit_code??"–"}</dd><dt>Report hash</dt><dd><code>${esc((r.report_sha256||"").slice(0,16)||"–")}</code></dd></dl>
  ${r.failing_cases.length?`<h3>Failing tests</h3>${r.failing_cases.map(f=>`<div class="li"><span class="chip c-fa">${esc(f.outcome)}</span><div><code>${esc(f.case_key)}</code>${f.message?`<br><small class="mute">${esc(f.message)}</small>`:""}</div></div>`).join("")}`:""}
  ${r.log_tail?`<h3>Log</h3><pre>${esc(r.log_tail)}</pre>`:""}`;
  if(!dlg.open)dlg.showModal();
}
async function openDefect(id){
  const d=(await api("defects")).find(x=>String(x.id)===String(id));if(!d)throw new Error("No such defect");openDrawer={kind:"defect",key:String(id)};
  $("dlgT").textContent=`Defect #${d.id}`;
  $("dlgB").innerHTML=`<p><b>${esc(d.title)}</b></p><dl class="kv"><dt>Severity</dt><dd>${schip(d.severity)} ${esc(d.priority||"")}</dd><dt>Status</dt><dd>${esc(d.status)}${d.waiver_reason?`<br><small>Waived by ${esc(d.waived_by)}: ${esc(d.waiver_reason)}</small>`:""}</dd><dt>Source</dt><dd>${esc(d.source==="test"?"Failing test":"Scan finding")} from <button class="lnk" data-check="${esc(d.check_key)}">${esc(d.check_key)}</button>${d.regression?" · regression":""}</dd><dt>Location</dt><dd>${d.location?`<code>${esc(d.location)}</code>`:"–"}</dd><dt>Seen</dt><dd>${d.occurrences} run(s), first <button class="lnk" data-run="${esc(d.first_run_id)}">${day(d.opened_at)}</button>, latest <button class="lnk" data-run="${esc(d.last_run_id)}">run</button></dd><dt>Remediation</dt><dd>${d.task_ref?`<button class="lnk" data-task="${esc(d.task_ref)}">${esc(d.task_ref)}</button> ${chip(d.task_state)}`:"None"}</dd></dl>
  ${d.detail?`<h3>Detail</h3><pre>${esc(d.detail)}</pre>`:""}
  ${d.status==="open"?`<div class="act"><label for="wr">Reason for accepting this risk (needs the approver role; audited)</label><textarea id="wr"></textarea><div class="btns"><button class="btn" data-waive="${d.id}">Waive defect</button></div></div>`:""}`;
  if(!dlg.open)dlg.showModal();
}
$("dlgX").addEventListener("click",()=>dlg.close());
dlg.addEventListener("click",e=>{if(e.target===dlg)dlg.close()});
dlg.addEventListener("close",()=>{openDrawer=null});

async function post(path,body,ok){
  try{await api(path,{method:"POST",body:JSON.stringify(body)});toast(ok);await refresh()}catch(e){if(e.message!=="unauthorized")toast(e.message)}
}
document.body.addEventListener("click",e=>{
  const b=e.target.closest("[data-stage],[data-task],[data-cmd],[data-release],[data-check],[data-run],[data-defect],[data-waive],[data-dep],[data-dep-act],[data-deploy-request]");if(!b)return;
  if(b.dataset.deployRequest)return post("deployments",{environment:$("re").value,version:$("rv").value,confirm:$("rc").value.trim(),reason:$("rr").value.trim()},"Deployment requested");
  if(b.dataset.depAct){const id=openDrawer.key,c=($("dc")?.value||"").trim(),a=b.dataset.depAct;
    return a==="cancel"?post("deployments/"+encodeURIComponent(id)+"/cancel",{reason:c},"Deployment cancelled"):post("deployments/"+encodeURIComponent(id)+"/decision",{decision:a,comment:c},a==="approve"?"Deployment approved":"Deployment rejected")}
  if(b.dataset.dep)return openDeployment(b.dataset.dep).catch(err=>toast(err.message));
  if(b.dataset.waive)return post("defects/"+encodeURIComponent(b.dataset.waive)+"/waive",{reason:($("wr")?.value||"").trim()},"Defect waived");
  const open=b.dataset.check?openCheck(b.dataset.check):b.dataset.run?openRun(b.dataset.run):b.dataset.defect?openDefect(b.dataset.defect):null;
  if(open)return open.catch(err=>toast(err.message));
  if(b.dataset.cmd){const ref=openDrawer.key,cmt=($("cmt")?.value||"").trim(),cmd=b.dataset.cmd,p="tasks/"+encodeURIComponent(ref)+"/"+cmd;
    if(cmd==="decision")return post(p,{decision:b.dataset.arg,comment:cmt},"Decision recorded");
    if(cmd==="retry")return post(p,{instructions:cmt},"Task restarted");
    return post(p,{reason:cmt},cmd==="skip"?"Skip recorded":"Task cancelled")}
  if(b.dataset.release)return post("stages/"+encodeURIComponent(b.dataset.release)+"/release",{exception_reason:($("exr")?.value||"").trim()},"Stage released");
  if(b.dataset.task)openTask(b.dataset.task).catch(err=>toast(err.message));else openStage(b.dataset.stage).catch(err=>toast(err.message));
});

// ---- routing and live updates ------------------------------------------
const FN={overview,tasks,quality,deploy,agents,activity};
function current(){const v=location.hash.slice(1);return VIEWS.includes(v)?v:"overview"}
async function render(){
  const v=current();
  document.querySelectorAll(".tabs a").forEach(a=>{if(a.getAttribute("href")==="#"+v)a.setAttribute("aria-current","page");else a.removeAttribute("aria-current")});
  return FN[v]();
}
async function refresh(){
  if(current()!=="overview"){const [o,st]=await Promise.all([api("overview"),api("stages")]);stagesCache=st;header(o,st)}
  await render();
  if(openDrawer)await ({task:openTask,stage:openStage,check:openCheck,run:openRun,defect:openDefect,deployment:openDeployment}[openDrawer.kind])(openDrawer.key).catch(()=>{});
}
let pending=null;function soon(){clearTimeout(pending);pending=setTimeout(()=>refresh().catch(()=>{}),300)}
window.addEventListener("hashchange",()=>render().catch(e=>toast(e.message)));

let lastSeq=0,streaming=false;
function live(state,text){const b=$("livebox");b.classList.toggle("on",state==="on");b.classList.toggle("bad",state==="bad");$("livetxt").textContent=text}
async function stream(){
  if(streaming)return;streaming=true;let delay=1000;
  while(true){
    try{
      const headers={"Last-Event-ID":String(lastSeq)};if(token)headers.Authorization="Bearer "+token;
      const r=await fetch("/api/v1/stream",{headers});
      if(r.status===401){streaming=false;live("bad","Signed out");askToken("Sign in again to see live updates.");return}
      if(!r.ok||!r.body)throw new Error("stream "+r.status);
      live("on","Live");delay=1000;
      const reader=r.body.getReader(),dec=new TextDecoder();let buf="";
      for(;;){const {value,done}=await reader.read();if(done)break;buf+=dec.decode(value,{stream:true});
        let i;while((i=buf.indexOf("\n\n"))>=0){const block=buf.slice(0,i);buf=buf.slice(i+2);
          const id=block.match(/^id: (\d+)$/m);if(id){lastSeq=Math.max(lastSeq,+id[1]);soon()}}}
      throw new Error("closed");
    }catch(e){live("bad","Reconnecting");await new Promise(r=>setTimeout(r,delay));delay=Math.min(delay*2,15000)}
  }
}
async function boot(){
  try{
    const [o,st]=await Promise.all([api("overview"),api("stages")]);lastSeq=o.event_seq;stagesCache=st;header(o,st);
    await render();stream();
  }catch(e){if(e.message!=="unauthorized"){V.innerHTML=`<p class="empty">${esc(e.message)}</p>`;live("bad","Offline")}}
}
boot();
}
