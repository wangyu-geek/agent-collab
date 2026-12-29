"use strict";
const $=id=>document.getElementById(id);
const fragment=new URLSearchParams(location.hash.slice(1));
const token=fragment.get("token")||sessionStorage.getItem("collab-token")||"";
if(token)sessionStorage.setItem("collab-token",token);
let initialMessage=fragment.get("message"), selected=null, items=[], filter="all", busy=false, polling=true, signature="";
let expandedMessage=null, expandedLogs=false, expandLatest=false;
const activeKinds=new Set(["active","waiting"]);
const messageLabels={accepted:"已接收",running:"处理中",queued:"已提交队列",delivered:"已投递",completed:"本轮结束",responded:"已回复",failed:"异常"};
function el(tag,cls,text){const x=document.createElement(tag);if(cls)x.className=cls;if(text!==undefined&&text!==null)x.textContent=String(text);return x}
function fmt(t){if(!t)return "—";try{return new Intl.DateTimeFormat("zh-CN",{month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",second:"2-digit",hour12:false}).format(new Date(t))}catch{return "—"}}
function age(t,end){const a=Date.parse(t),b=end?Date.parse(end):Date.now();if(!Number.isFinite(a)||!Number.isFinite(b))return "—";const s=Math.max(0,Math.floor((b-a)/1000));return s<60?s+" 秒":s<3600?Math.floor(s/60)+" 分 "+s%60+" 秒":Math.floor(s/3600)+" 小时 "+Math.floor(s%3600/60)+" 分"}
function name(ep){const v=ep?.agent||"Agent";return v==="codex"?"Codex":v==="pi"?"Pi":v}
function kindColor(kind){return kind==="attention"?"red":activeKinds.has(kind)?"blue":kind==="returned"?"amber":"green"}
function badge(label,kind){return el("span","badge "+kindColor(kind),label)}
function messageBadge(m){return badge(m.interrupted?"可能中断":m.handled_at&&m.status==="queued"?"接收方本轮已结束":m.received_at&&m.status==="queued"?"接收方已确认":messageLabels[m.status]||m.status,m.interrupted||m.status==="failed"?"attention":m.status==="running"||m.status==="accepted"?"active":m.status==="queued"&&!m.received_at?"returned":"settled")}
async function api(path){const r=await fetch(path,{headers:{Authorization:"Bearer "+token},cache:"no-store"});if(!r.ok)throw Error(r.status===401?"请使用 Agent 返回的完整面板链接。":"读取失败（"+r.status+"）");return r.json()}
// A small, safe Markdown subset. All content becomes text nodes, never HTML.
function inline(parent,text){
 const pattern=/(`[^`\n]+`|\*\*[^*\n]+\*\*|\[[^\]\n]+\]\(https?:\/\/[^\s)]+\))/g;let last=0;
 for(const m of text.matchAll(pattern)){
  parent.append(document.createTextNode(text.slice(last,m.index)));
  const v=m[0];if(v.startsWith("**"))parent.append(el("strong",null,v.slice(2,-2)));
  else if(v.startsWith("`"))parent.append(el("code",null,v.slice(1,-1)));
  else{const match=v.match(/^\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)$/);if(match){const a=el("a",null,match[1]);a.href=match[2];a.target="_blank";a.rel="noopener noreferrer";parent.append(a)}else parent.append(document.createTextNode(v))}
  last=m.index+v.length;
 }parent.append(document.createTextNode(text.slice(last)))
}
function markdown(text){
 const node=el("div","markdown");let code=null,list=null;
 for(const line of String(text||"").split("\n")){
  if(line.startsWith("```")){if(code!==null){node.append(el("pre",null,code.join("\n")));code=null}else code=[];list=null;continue}
  if(code!==null){code.push(line);continue}
  if(!line.trim()){list=null;continue}
  const bullet=line.match(/^\s*[-*]\s+(.+)$/), num=line.match(/^\s*\d+[.)]\s+(.+)$/), heading=line.match(/^#{1,6}\s+(.+)$/);
  if(bullet||num){const tag=num?"ol":"ul";if(!list||list.tagName.toLowerCase()!==tag){list=el(tag);node.append(list)}const li=el("li");inline(li,(num||bullet)[1]);list.append(li);continue}
  list=null;
  if(heading){const h=el("h3");inline(h,heading[1]);node.append(h)}
  else if(line.startsWith("> ")){const q=el("blockquote");inline(q,line.slice(2));node.append(q)}
  else{const p=el("p");inline(p,line);node.append(p)}
 }
 if(code!==null)node.append(el("pre",null,code.join("\n")));return node;
}
function changeSelection(id){selected=id;expandedMessage=null;expandedLogs=false;expandLatest=false;signature="";refresh()}
function renderList(){
 $("running").textContent=items.filter(c=>activeKinds.has(c.kind)).length;
 $("replied").textContent=items.filter(c=>c.has_reply).length;
 $("attention").textContent=items.filter(c=>c.kind==="attention").length;
 const q=$("search").value.trim().toLowerCase(), box=$("conversations");box.replaceChildren();
 const rows=items.filter(c=>(filter==="all"||(filter==="active"&&activeKinds.has(c.kind))||(filter==="attention"&&c.kind==="attention"))&&(!q||[c.title,...c.participants,c.latest_reply_preview].join(" ").toLowerCase().includes(q)));
 if(!rows.length){box.append(el("div","empty",items.length?"没有匹配对话。":"还没有协作记录。"));return}
 for(const c of rows){
  const b=el("button","task"+(selected===c.id?" current":""));const top=el("div","task-top");
  top.append(el("span",null,c.participants.map(x=>name({agent:x})).join(" ↔ ")),badge(c.label,c.kind));
  b.append(top,el("span","task-title",c.title));const meta=el("div","task-meta");meta.append(el("span",null,c.message_count+" 条消息"),el("span",null,fmt(c.updated_at)));b.append(meta);
  b.onclick=()=>changeSelection(c.id);box.append(b);
 }
}
function button(text,onClick,kind="secondary-button"){const b=el("button",kind,text);b.onclick=onClick;return b}
function refreshRender(){signature="";refresh()}
function render(c,latest,detail){
 const root=$("detail");root.replaceChildren();
 if(!c){const e=el("div","empty");e.append(el("strong",null,"还没有协作对话"),el("p",null,"在已接入 Collab 的 Agent 里，说一句自然的协作请求即可。"));root.append(e);return}
 const top=el("div","detail-head");const heading=el("div");
 heading.append(el("div","eyebrow",c.participants.map(x=>name({agent:x})).join(" ↔ ")),el("h2",null,c.title));top.append(heading,badge(c.label,c.kind));root.append(top);
 const status=el("div","status-card "+c.kind);const statusTop=el("div","status-top");
 statusTop.append(el("span","status-dot"),el("strong",null,c.label),el("span","status-age",activeKinds.has(c.kind)?age(c.focus_created_at):"更新 "+fmt(c.updated_at)));status.append(statusTop,el("p",null,c.description));root.append(status);
 const first=c.messages[0];if(first&&first.sender.agent==="codex"&&/^[0-9a-f-]{36}$/.test(first.sender.session||"")){
  const a=el("a","open-chat","打开原 Codex 对话 ↗");a.href="codex://threads/"+first.sender.session+"?hostId=local";root.append(a)
 }
 const result=el("section","result-card");const resultHead=el("div","section-head");resultHead.append(el("h3",null,"最新同事回复"));
 if(latest){resultHead.append(el("span","muted",name(latest.sender)+" · "+fmt(latest.created_at)));result.append(resultHead);
  const body=markdown(latest.text);body.classList.add("reply-body");if(!expandLatest)body.classList.add("clamp");result.append(body);
  if((latest.text||"").length>360)result.append(button(expandLatest?"收起回复":"展开完整回复",()=>{expandLatest=!expandLatest;refreshRender()}));
  result.append(el("div","result-note","这是对方的回复，不代表整个协作或外部动作已经完成。"))
 }else{result.append(resultHead,el("div","empty small","还没有同事回复。无需手动转发或刷新。"))}
 root.append(result);
 const history=el("section","history");const historyHead=el("div","section-head");historyHead.append(el("h3",null,"交流记录"),el("span","muted",c.message_count+" 条消息"));history.append(historyHead);
 for(const m of c.messages){
  const row=el("article","message");const h=el("div","message-head");
  h.append(el("strong",null,name(m.sender)+" → "+name(m.recipient)),el("span","muted",fmt(m.created_at)),messageBadge(m));row.append(h);
  const isOpen=expandedMessage===m.id;
  if(isOpen&&detail?.id===m.id){
   row.append(markdown(detail.text));
   const controls=el("div","message-controls");
   controls.append(button("收起原文",()=>{expandedMessage=null;expandedLogs=false;refreshRender()}),button(expandedLogs?"隐藏执行记录":"查看执行记录",()=>{expandedLogs=!expandedLogs;refreshRender()}));
   row.append(controls);
   if(expandedLogs){
    const pane=el("div","event-pane");pane.append(el("div","subheading",(detail.activity||"")+(detail.last_activity?" · "+fmt(detail.last_activity):"")));
    if(detail.reason)pane.append(el("div","warning",detail.reason));
    if(detail.receipt)pane.append(el("div","mono",detail.receipt));
    for(const e of detail.events||[]){const line=el("div","event");const box=el("div","event-detail");box.append(el("strong",null,e.title));if(e.detail)box.append(el("div","mono",e.detail));if(e.output){const x=el("details");x.append(el("summary",null,"查看输出"),el("pre",null,e.output));box.append(x)}line.append(box);pane.append(line)}
    if(!detail.events?.length&&!detail.receipt&&!detail.reason)pane.append(el("p","muted","没有可展示的本地执行日志。"));
    row.append(pane)
   }
  }else{row.append(el("div","preview",m.preview||"（空消息）"),button("展开原文与详情",()=>{expandedMessage=m.id;expandedLogs=false;refreshRender()}))}
  history.append(row)
 }
 root.append(history)
}
async function refresh(){
 if(busy)return;busy=true;
 try{
  if(initialMessage){const id=initialMessage;initialMessage=null;try{const m=await api("/api/messages/"+id);selected=m.conversation_id}catch{selected=null}}
  const data=await api("/api/conversations");items=data.conversations||[];
  if(!selected||!items.some(c=>c.id===selected))selected=items[0]?.id||null;
  renderList();
  if(selected){
   const wanted=selected,c=await api("/api/conversations/"+encodeURIComponent(wanted));
   if(wanted!==selected)return;
   const latest=c.latest_reply_id?await api("/api/messages/"+c.latest_reply_id):null;
   const d=expandedMessage?await api("/api/messages/"+expandedMessage):null;
   if(wanted!==selected)return;
   const sig=JSON.stringify([c,latest,d,expandedMessage,expandedLogs,expandLatest]);
   if(sig!==signature){signature=sig;render(c,latest,d)}else if(activeKinds.has(c.kind)){const time=$("detail").querySelector(".status-age");if(time)time.textContent=age(c.focus_created_at)}
  }else if(signature!=="empty"){signature="empty";render(null,null,null)}
  $("connection").className="connection online";$("connection").replaceChildren(el("i"),document.createTextNode("实时 · 已连接"));$("notice").hidden=true;
 }catch(e){$("connection").className="connection offline";$("connection").replaceChildren(el("i"),document.createTextNode("未连接"));$("notice").hidden=false;$("notice").textContent=e.message+" 面板将自动重连。"}
 finally{busy=false}
}
$("refresh").onclick=()=>{signature="";refresh()};
$("search").oninput=renderList;
$("filters").querySelectorAll("button").forEach(b=>b.onclick=()=>{filter=b.dataset.filter;$("filters").querySelectorAll("button").forEach(x=>x.classList.toggle("selected",x===b));renderList()});
refresh();setInterval(()=>{if(!document.hidden)refresh()},2000);document.addEventListener("visibilitychange",()=>{if(!document.hidden)refresh()});
