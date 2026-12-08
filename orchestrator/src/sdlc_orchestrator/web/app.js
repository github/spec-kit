// SDLC dashboard. Reads only /api/v1; every value comes from the engine.
// Live updates: server-sent events read with fetch (so the token stays in a
// header, never in a URL), resumed with Last-Event-ID after a disconnect.
{
const SN={not_started:"Not started",pending:"Pending",ready:"Ready",in_progress:"In progress",awaiting_approval:"Awaiting approval",completed:"Completed",failed:"Failed",blocked:"Blocked",skipped:"Skipped",cancelled:"Cancelled"};
const SC={completed:"co",skipped:"co",in_progress:"ip",awaiting_approval:"aa",failed:"fa",blocked:"fa",ready:"wait",pending:"wait",not_started:"wait",cancelled:"wait"};
const COLS={backlog:"Backlog",ready:"Ready",in_progress:"In progress",review:"Review",blocked:"Blocked",completed:"Completed"};
const VIEWS=["overview","tasks","agents","activity"];
const esc=v=>String(v??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const $=id=>document.getElementById(id);
const V=$("view"),dlg=$("dlg"),login=$("login");
const chip=s=>`<span class="chip c-${SC[s]||"wait"}">${esc(SN[s]||s)}</span>`;
const when=t=>{if(!t)return"";const d=new Date(t);return isNaN(d)?esc(t):d.toLocaleTimeString([],{hour:"2-digit",minute:"2-digit"})};
const day=t=>{if(!t)return"";const d=new Date(t);return isNaN(d)?esc(t):d.toLocaleString([],{month:"short",day:"numeric",hour:"2-digit",minute:"2-digit"})};
let token=null;try{token=sessionStorage.getItem("sdlc_token")}catch(e){}
let stagesCache=[],openDrawer=null,F={stage:"",state:"",priority:"",agent:"",skill:"",environment:""},actQ="",actType="";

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
  const [o,stages]=await Promise.all([api("overview"),api("stages")]);
  stagesCache=stages;header(o,stages);
  const cur=stages.find(s=>s.current);
  const k=o.kpis;
  const kp=[[o.percent+"%","Overall complete",""],[k.total,"Tasks",""],[k.completed,"Completed",""],[k.running,"Running",""],[k.waiting,"Waiting",""],[k.awaiting_approval,"Awaiting approval","amb"],[k.failed,"Failed","warn"],[k.blocked,"Blocked","warn"],[k.active_agents,"Active agents",""]];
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

async function agents(){
  const [ag,sk]=await Promise.all([api("agents"),api("skills")]);
  const pct=r=>r==null?"No runs yet":Math.round(r*100)+"%";
  const status={executing:["ip","Executing"],queued:["wait","Queued"],waiting_for_human:["aa","Waiting for a person"],idle:["wait","Idle"],disabled:["wait","Disabled"],unhealthy:["fa","Unhealthy"]};
  V.innerHTML=`<h2>Agents and skills</h2><p class="empty">Success rates come from recorded executions in the last 30 days, never from what agents report.</p>
  <div class="scroll"><table class="st"><thead><tr><th>Agent</th><th>Status</th><th>Current task</th><th>Runs</th><th>Succeeded</th><th>Failed</th><th>Success</th><th>Avg time</th></tr></thead><tbody>${ag.map(a=>{const s=status[a.status]||["wait",a.status];
    return `<tr><td><b>${esc(a.id)}</b><br><small class="mute">${esc(a.kind)}${a.integration?" · "+esc(a.integration):""} · ${esc(a.skills.map(x=>x.skill+(x.compatible?"":" (incompatible)")).join(", ")||"any task without a skill")}</small>${a.health_reason?`<br><small class="c-fa">${esc(a.health_reason)}</small>`:""}</td><td><span class="chip c-${s[0]}">${esc(s[1])}</span></td><td>${a.current.map(c=>`<button class="lnk" data-task="${esc(c.external_ref)}">${esc(c.external_ref)} ${esc(c.title)}</button>`).join("<br>")||"None"}</td><td class="r">${a.executions}</td><td class="r">${a.succeeded}</td><td class="r">${a.failed+a.lost}</td><td class="r">${pct(a.success_rate)}</td><td class="r">${a.avg_duration_seconds==null?"–":a.avg_duration_seconds+"s"}</td></tr>`}).join("")||`<tr><td colspan="8" class="empty">No agents registered. Run <code>sdlc registry-sync</code>.</td></tr>`}</tbody></table></div>
  <h3 class="gap">Skills</h3><div class="scroll"><table class="st"><thead><tr><th>Skill</th><th>Version</th><th>Agents</th><th>Executing</th><th>Waiting</th><th>Completed</th><th>Failed</th></tr></thead><tbody>${sk.map(s=>`<tr><td><b>${esc(s.key)}</b>${s.validators.length?`<br><small class="mute">validators: ${esc(s.validators.join(", "))}</small>`:""}</td><td>${esc(s.version)}</td><td>${esc(s.agents.map(a=>a.id+(a.compatible?"":" (incompatible)")).join(", ")||"None")}</td><td class="r">${s.executing}</td><td class="r">${s.waiting}</td><td class="r">${s.completed}</td><td class="r">${s.failed}</td></tr>`).join("")||`<tr><td colspan="7" class="empty">No skills registered.</td></tr>`}</tbody></table></div>`;
  V.querySelectorAll("table.st").forEach(t=>{const h=[...t.tHead.rows[0].cells].map(c=>c.textContent);t.querySelectorAll("tbody tr").forEach(r=>[...r.cells].forEach((c,i)=>c.dataset.l=h[i]||""))});
}

async function activity(){
  const qs=new URLSearchParams({order:"desc",limit:"200",...(actQ?{q:actQ}:{}),...(actType?{type:actType}:{})});
  const data=await api("events?"+qs);
  const types=["task.state_changed","execution.started","execution.finished","approval.requested","approval.decided","task.escalated","task.unassignable","stage.released","stage.released_with_exception","task.created","tasks.imported","agent.registered","project.state_changed"];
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
  ${actions.length?`<div class="act"><label for="cmt">Comment or reason (required to reject, request changes, skip or cancel)</label><textarea id="cmt"></textarea><div class="btns">${actions.join("")}</div></div>`:""}
  <h3>Executions</h3>${ex.length?ex.slice().reverse().map(e=>`<div class="li"><span class="tm">#${e.attempt}</span><div><b>${esc(e.status)}</b> on ${esc(e.executor)} · ${day(e.started_at)}${e.exit_code!=null?" · exit "+e.exit_code:""}${e.error?`<br><small class="c-fa">${esc(e.error)}</small>`:""}${e.validations.map(v=>`<br><small class="${v.passed?"c-co":"c-fa"}">${v.passed?"Passed":"Failed"}: ${esc(v.name)}</small>`).join("")}${e.log_path?`<br><small><code>${esc(e.log_path)}</code></small>`:""}</div></div>`).join(""):`<p class="empty">Not executed yet.</p>`}
  ${t.log_tail?`<h3>Latest log</h3><pre>${esc(t.log_tail)}</pre>`:""}
  ${t.approvals.length?`<h3>Approvals</h3>${t.approvals.map(a=>`<div class="li"><span class="tm">${day(a.requested_at)}</span><div>${a.decision?`${esc(a.decision.replace("_"," "))} by ${esc(a.decided_by)}${a.comment?": "+esc(a.comment):""}`:"Waiting"}</div></div>`).join("")}`:""}
  <h3>History</h3>${t.history.slice().reverse().map(actRow).join("")||`<p class="empty">No history.</p>`}`;
  if(!dlg.open)dlg.showModal();
}
$("dlgX").addEventListener("click",()=>dlg.close());
dlg.addEventListener("click",e=>{if(e.target===dlg)dlg.close()});
dlg.addEventListener("close",()=>{openDrawer=null});

async function post(path,body,ok){
  try{await api(path,{method:"POST",body:JSON.stringify(body)});toast(ok);await refresh()}catch(e){if(e.message!=="unauthorized")toast(e.message)}
}
document.body.addEventListener("click",e=>{
  const b=e.target.closest("[data-stage],[data-task],[data-cmd],[data-release]");if(!b)return;
  if(b.dataset.cmd){const ref=openDrawer.key,cmt=($("cmt")?.value||"").trim(),cmd=b.dataset.cmd,p="tasks/"+encodeURIComponent(ref)+"/"+cmd;
    if(cmd==="decision")return post(p,{decision:b.dataset.arg,comment:cmt},"Decision recorded");
    if(cmd==="retry")return post(p,{},"Task restarted");
    return post(p,{reason:cmt},cmd==="skip"?"Skip recorded":"Task cancelled")}
  if(b.dataset.release)return post("stages/"+encodeURIComponent(b.dataset.release)+"/release",{exception_reason:($("exr")?.value||"").trim()},"Stage released");
  if(b.dataset.task)openTask(b.dataset.task).catch(err=>toast(err.message));else openStage(b.dataset.stage).catch(err=>toast(err.message));
});

// ---- routing and live updates ------------------------------------------
const FN={overview,tasks,agents,activity};
function current(){const v=location.hash.slice(1);return VIEWS.includes(v)?v:"overview"}
async function render(){
  const v=current();
  document.querySelectorAll(".tabs a").forEach(a=>{if(a.getAttribute("href")==="#"+v)a.setAttribute("aria-current","page");else a.removeAttribute("aria-current")});
  return FN[v]();
}
async function refresh(){
  if(current()!=="overview"){const [o,st]=await Promise.all([api("overview"),api("stages")]);stagesCache=st;header(o,st)}
  await render();
  if(openDrawer)await (openDrawer.kind==="task"?openTask(openDrawer.key):openStage(openDrawer.key)).catch(()=>{});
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
