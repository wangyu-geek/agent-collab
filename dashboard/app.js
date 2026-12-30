"use strict";
const $=id=>document.getElementById(id);
const fragment=new URLSearchParams(location.hash.slice(1));
const token=fragment.get("token")||sessionStorage.getItem("collab-token")||"";
if(token)sessionStorage.setItem("collab-token",token);
let initialMessage=fragment.get("message"), selected=null, items=[], filter="all", busy=false, polling=true, signature="";
let expandedMessage=null, expandedLogs=false, expandLatest=false;
let executionTarget=initialMessage, executionOpen=false;
const activeKinds=new Set(["active","waiting"]);
const translations = {
 en: {
  language:"Language", theme:"Theme", auto:"System", light:"Light", dark:"Dark",
  conversations:"Conversations", refresh:"Refresh", search:"Search conversations", all:"All",
  active:"Active", attention:"Attention", replied:"With replies", loading:"Loading conversations…",
  local:"Local, read-only", evidence:"Status from message records. No model calls.",
  connecting:"Connecting", online:"Connected", offline:"Disconnected",
  auth:"Open the full dashboard link provided by your agent.", error:"Could not load ({status}).", retry:" Reconnecting automatically.",
  accepted:"Accepted", running:"Working", queued:"Queued", delivered:"Delivered", completed:"Turn ended", responded:"Replied", failed:"Failed",
  interrupted:"Possibly interrupted", handled:"Receiving turn ended", received:"Receipt confirmed",
  noMatch:"No matching conversations.", noConversations:"No conversations yet.",
  getStarted:"Send a message to another connected agent to start a conversation.",
  count:"{n} messages", oneMessage:"1 message", updated:"Updated {time}", seconds:"{n}s", minutes:"{m}m {s}s", hours:"{h}h {m}m",
  original:"Open original Codex conversation", latest:"Latest reply", collapseReply:"Show less", expandReply:"Show full reply",
  noReply:"No reply yet. This page updates automatically.", history:"Message history", collapse:"Hide details",
  latestActivity:"Latest activity", logUpdated:"Log updated {time}", logOrder:"{n} records, oldest first", newestAtBottom:"Newest at bottom", latestEvent:"Latest recorded event", showAgentLogs:"View {agent} execution log", hideAgentLogs:"Hide {agent} execution log", showLogs:"Show execution log", hideLogs:"Hide execution log", output:"View output", noLogs:"No local execution logs available.",
  emptyMessage:"(Empty message)", expand:"Show message and details", details:"Conversation details"
 },
 "zh-CN": {
  language:"语言", theme:"主题", auto:"跟随系统", light:"浅色", dark:"深色",
  conversations:"协作对话", refresh:"刷新", search:"搜索对话或 Agent", all:"全部",
  active:"进行中", attention:"需关注", replied:"已有回复", loading:"正在加载对话…",
  local:"仅本机访问，只读", evidence:"状态来自消息记录，不消耗模型 Token",
  connecting:"连接中", online:"已连接", offline:"未连接",
  auth:"请使用 Agent 返回的完整面板链接。", error:"读取失败（{status}）。", retry:" 正在自动重连。",
  accepted:"已接收", running:"处理中", queued:"已入队", delivered:"已投递", completed:"本轮结束", responded:"已回复", failed:"异常",
  interrupted:"可能中断", handled:"接收方本轮已结束", received:"接收方已确认",
  noMatch:"没有匹配对话。", noConversations:"还没有协作对话",
  getStarted:"在已接入 Collab 的 Agent 中，向另一个 Agent 发送消息即可。",
  count:"{n} 条消息", oneMessage:"1 条消息", updated:"更新于 {time}", seconds:"{n} 秒", minutes:"{m} 分 {s} 秒", hours:"{h} 小时 {m} 分",
  original:"打开原 Codex 对话", latest:"最新回复", collapseReply:"收起回复", expandReply:"展开完整回复",
  noReply:"还没有回复，页面将自动更新。", history:"交流记录", collapse:"收起详情",
  latestActivity:"最近活动", logUpdated:"日志更新于 {time}", logOrder:"{n} 条记录，按时间正序", newestAtBottom:"最新在底部", latestEvent:"最新记录", showAgentLogs:"查看 {agent} 执行记录", hideAgentLogs:"收起 {agent} 执行记录", showLogs:"查看执行记录", hideLogs:"隐藏执行记录", output:"查看输出", noLogs:"没有可展示的本地执行日志。",
  emptyMessage:"（空消息）", expand:"展开原文与详情", details:"对话详情"
 }
};
function preference(key, allowed){
 try {const value=localStorage.getItem("collab-"+key);return allowed.includes(value)?value:"auto"} catch{return "auto"}
}
function savePreference(key, value){try{localStorage.setItem("collab-"+key,value)}catch{}}
let language=preference("language",["auto","en","zh-CN"]), theme=preference("theme",["auto","light","dark"]);
let locale="en", connectionState="connecting", listSignature="", lastError=null;
function tr(key, params={}){
 const value=translations[locale][key]??translations.en[key]??key;
 return value.replace(/\{(\w+)\}/g,(_,name)=>String(params[name]??""));
}
function count(n){return tr(n===1?"oneMessage":"count",{n})}
function localized(obj,key){return (locale==="en"&&obj[key+"_en"])||obj[key]||""}
function applyTheme(){
 if(theme==="auto")delete document.documentElement.dataset.mode;
 else document.documentElement.dataset.mode=theme;
 $("theme").value=theme;
}
function applyLanguage(){
 locale=language==="auto"?(/^zh(?:-|$)/i.test(navigator.language)?"zh-CN":"en"):language;
 document.documentElement.lang=locale;
 document.querySelectorAll("[data-i18n]").forEach(x=>x.textContent=tr(x.dataset.i18n));
 document.querySelectorAll("[data-i18n-placeholder]").forEach(x=>{
  x.placeholder=tr(x.dataset.i18nPlaceholder);x.setAttribute("aria-label",x.placeholder)
 });
 document.querySelectorAll("[data-i18n-title]").forEach(x=>{
  x.title=tr(x.dataset.i18nTitle);x.setAttribute("aria-label",x.title)
 });
 $("language").value=language;
 $("language").setAttribute("aria-label",tr("language"));$("theme").setAttribute("aria-label",tr("theme"));
 $("conversations").setAttribute("aria-label",tr("conversations"));$("detail").setAttribute("aria-label",tr("details"));
 showConnection();
 listSignature="";signature="";
}
function showConnection(){
 $("connection").className="connection "+connectionState;
 $("connection").textContent=tr(connectionState);
 $("notice").hidden=!lastError;
 if(lastError)$("notice").textContent=tr(lastError.key,lastError.params)+tr("retry");
}
function el(tag,cls,text){const x=document.createElement(tag);if(cls)x.className=cls;if(text!==undefined&&text!==null)x.textContent=String(text);return x}
function fmt(t){if(!t)return "—";try{return new Intl.DateTimeFormat(locale,{month:"short",day:"numeric",hour:"2-digit",minute:"2-digit",second:"2-digit",hourCycle:"h23"}).format(new Date(t))}catch{return "—"}}
function age(t,end){const a=Date.parse(t),b=end?Date.parse(end):Date.now();if(!Number.isFinite(a)||!Number.isFinite(b))return "—";const s=Math.max(0,Math.floor((b-a)/1000));return s<60?tr("seconds",{n:s}):s<3600?tr("minutes",{m:Math.floor(s/60),s:s%60}):tr("hours",{h:Math.floor(s/3600),m:Math.floor(s%3600/60)})}
function name(ep){const v=ep?.agent||"Agent";return v==="codex"?"Codex":v==="pi"?"Pi":v}
function kindColor(kind){return kind==="attention"?"red":activeKinds.has(kind)?"blue":kind==="returned"?"amber":"green"}
function badge(label,kind){return el("span","badge "+kindColor(kind),label)}
function messageBadge(m){return badge(tr(m.interrupted?"interrupted":m.handled_at&&m.status==="queued"?"handled":m.received_at&&m.status==="queued"?"received":m.status),m.interrupted||m.status==="failed"?"attention":m.status==="running"||m.status==="accepted"?"active":m.status==="queued"&&!m.received_at&&!m.handled_at?"returned":"settled")}
async function api(path){
 const r=await fetch(path,{headers:{Authorization:"Bearer "+token},cache:"no-store"});
 if(!r.ok){const e=Error("Request failed");e.info=r.status===401?{key:"auth"}:{key:"error",params:{status:r.status}};throw e}
 return r.json()
}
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
function changeSelection(id){selected=id;expandedMessage=null;expandedLogs=false;expandLatest=false;executionTarget=null;executionOpen=false;signature="";refresh()}
function renderList(){
 $("total").textContent=items.length;
 $("running").textContent=items.filter(c=>activeKinds.has(c.kind)).length;
 $("replied").textContent=items.filter(c=>c.has_reply).length;
 $("attention").textContent=items.filter(c=>c.kind==="attention").length;
 const q=$("search").value.trim().toLowerCase(), box=$("conversations");
 const rows=items.filter(c=>(filter==="all"||(filter==="active"&&activeKinds.has(c.kind))||(filter==="attention"&&c.kind==="attention"))&&(!q||[c.title,...c.participants,c.latest_reply_preview].join(" ").toLowerCase().includes(q)));
 const next=JSON.stringify([rows,selected,locale,filter,q]);
 if(listSignature===next)return;listSignature=next;
 const scroll=box.scrollTop;box.replaceChildren();
 if(!rows.length){box.append(el("div","empty",tr(items.length?"noMatch":"noConversations")));return}
 for(const c of rows){
  const b=el("button","task"+(selected===c.id?" current":""));const top=el("div","task-top");
  top.append(el("span",null,c.participants.map(x=>name({agent:x})).join(" ↔ ")),badge(localized(c,"label"),c.kind));
  b.append(top,el("span","task-title",c.title));const meta=el("div","task-meta");meta.append(el("span",null,count(c.message_count)),el("span",null,fmt(c.updated_at)));b.append(meta);
  b.setAttribute("aria-current",selected===c.id?"true":"false");b.onclick=()=>changeSelection(c.id);box.append(b);
 }
 box.scrollTop=scroll;
}
function button(text,onClick,kind="secondary-button"){const b=el("button",kind,text);b.onclick=onClick;return b}
function refreshRender(){signature="";refresh()}
function executionMessage(c){
 return c.messages.find(m=>m.id===executionTarget)
  || c.messages.find(m=>m.id===c.focus_message_id && ["accepted","running","failed"].includes(m.status))
  || [...c.messages].reverse().find(m=>["accepted","running","completed","responded","failed"].includes(m.status))
  || c.messages.find(m=>m.id===c.focus_message_id)
  || c.messages.at(-1)
}
function eventPane(detail){
 const pane=el("div","event-pane");
 const summary=el("div","log-summary"), activity=el("div");
 activity.append(el("span","muted",tr("latestActivity")+": "),el("strong",null,localized(detail,"activity")));
 summary.append(activity);
 if(detail.last_activity)summary.append(el("span","muted",tr("logUpdated",{time:fmt(detail.last_activity)})));
 pane.append(summary);
 if(detail.reason)pane.append(el("div","warning",detail.reason));
 if(detail.receipt)pane.append(el("div","mono",detail.receipt));
 const events=detail.events||[];
 if(events.length){
  const header=el("div","log-order");
  header.append(el("span",null,tr("logOrder",{n:events.length})),el("span",null,tr("newestAtBottom")));pane.append(header);
  const scroll=el("div","log-scroll");
  events.forEach((e,index)=>{
   const line=el("div","event"), box=el("div","event-detail"), title=el("div","event-title");
   title.append(el("strong",null,localized(e,"title")));
   if(index===events.length-1){line.classList.add("latest-event");title.append(el("span","event-latest-label",tr("latestEvent")))}
   box.append(title);
   if(e.detail)box.append(el("div","mono",e.detail));
   if(e.output){const x=el("details");x.append(el("summary",null,tr("output")),el("pre",null,e.output));box.append(x)}
   line.append(box);scroll.append(line)
  });
  pane.append(scroll);
 }else if(!detail.receipt&&!detail.reason)pane.append(el("p","muted",tr("noLogs")));
 return pane
}
function render(c,latest,detail,execution){
 const root=$("detail");
 const oldLog=root.querySelector(".execution-log .log-scroll"), wasFocused=root.querySelector(".execution-toggle")===document.activeElement;
 const oldTop=oldLog?.scrollTop||0, oldBottom=!!oldLog&&oldLog.scrollHeight-oldLog.clientHeight-oldTop<24;
 const openOutputs=new Set([...oldLog?.querySelectorAll("details[open]")||[]].map(x=>x.textContent));
 root.replaceChildren();
 if(!c){const e=el("div","empty");e.append(el("strong",null,tr("noConversations")),el("p",null,tr("getStarted")));root.append(e);return}
 const top=el("div","detail-head");const heading=el("div");
 heading.append(el("div","participants",c.participants.map(x=>name({agent:x})).join(" ↔ ")),el("h2",null,c.title));top.append(heading);root.append(top);
 const status=el("div","status-card "+c.kind);const statusTop=el("div","status-top");
 statusTop.append(el("strong",null,localized(c,"label")),el("span","status-age",activeKinds.has(c.kind)?age(c.focus_created_at):tr("updated",{time:fmt(c.updated_at)})));status.append(statusTop,el("p",null,localized(c,"description")));
 const target=executionMessage(c);
 if(target){
  const toggle=button(tr(executionOpen?"hideAgentLogs":"showAgentLogs",{agent:name(target.recipient)}),()=>{
   executionTarget=target.id;executionOpen=!executionOpen;refreshRender()
  },"secondary-button execution-toggle");
  toggle.setAttribute("aria-expanded",String(executionOpen));toggle.setAttribute("aria-controls","execution-log");
  status.append(toggle);
  if(executionOpen&&execution?.id===target.id){
   const pane=eventPane(execution);pane.id="execution-log";pane.classList.add("execution-log");
   pane.querySelectorAll("details").forEach(x=>{if(openOutputs.has(x.textContent))x.open=true});
   status.append(pane)
  }
 }
 root.append(status);
 const newLog=root.querySelector(".execution-log .log-scroll");
 if(newLog)newLog.scrollTop=!oldLog||oldBottom?newLog.scrollHeight:oldTop;
 if(wasFocused)root.querySelector(".execution-toggle")?.focus({preventScroll:true});
 const first=c.messages[0];if(first&&first.sender.agent==="codex"&&/^[0-9a-f-]{36}$/.test(first.sender.session||"")){
  const a=el("a","open-chat",tr("original"));a.href="codex://threads/"+first.sender.session+"?hostId=local";root.append(a)
 }
 const result=el("section","result-card");const resultHead=el("div","section-head");resultHead.append(el("h3",null,tr("latest")));
 if(latest){resultHead.append(el("span","muted",name(latest.sender)+" / "+fmt(latest.created_at)));result.append(resultHead);
  const body=markdown(latest.text);body.classList.add("reply-body");result.append(body);
  if((latest.text||"").length>360||(latest.text||"").split("\n").length>5){
   if(!expandLatest)body.classList.add("clamp");
   const toggle=button(tr(expandLatest?"collapseReply":"expandReply"),()=>{expandLatest=!expandLatest;refreshRender()});
   toggle.setAttribute("aria-expanded",String(expandLatest));result.append(toggle)
  }
 }else{result.append(resultHead,el("div","empty small",tr("noReply")))}
 root.append(result);
 const history=el("section","history");const historyHead=el("div","section-head");historyHead.append(el("h3",null,tr("history")),el("span","muted",count(c.message_count)));history.append(historyHead);
 for(const m of c.messages){
  const row=el("article","message");const h=el("div","message-head");
  h.append(el("strong",null,name(m.sender)+" → "+name(m.recipient)),el("span","muted",fmt(m.created_at)),messageBadge(m));row.append(h);
  const isOpen=expandedMessage===m.id;
  if(isOpen&&detail?.id===m.id){
   row.append(markdown(detail.text));
   const controls=el("div","message-controls");
   controls.append(button(tr("collapse"),()=>{expandedMessage=null;expandedLogs=false;refreshRender()}),button(tr(expandedLogs?"hideLogs":"showLogs"),()=>{expandedLogs=!expandedLogs;refreshRender()}));
   row.append(controls);
   if(expandedLogs){
    const pane=eventPane(detail);
    row.append(pane)
   }
  }else{row.append(el("div","preview",m.preview||tr("emptyMessage")),button(tr("expand"),()=>{expandedMessage=m.id;expandedLogs=false;refreshRender()}))}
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
   const focus=executionOpen?executionMessage(c):null;
   const execution=focus?(d?.id===focus.id?d:latest?.id===focus.id?latest:await api("/api/messages/"+focus.id)):null;
   if(wanted!==selected)return;
   const sig=JSON.stringify([locale,c,latest,d,expandedMessage,expandedLogs,expandLatest,executionOpen,execution]);
   if(sig!==signature){signature=sig;render(c,latest,d,execution)}else if(activeKinds.has(c.kind)){const time=$("detail").querySelector(".status-age");if(time)time.textContent=age(c.focus_created_at)}
  }else if(signature!=="empty"){signature="empty";render(null,null,null)}
  connectionState="online";lastError=null;showConnection();
 }catch(e){connectionState="offline";lastError=e.info||{key:"error",params:{status:"network"}};showConnection()}
 finally{busy=false}
}
$("refresh").onclick=()=>{signature="";refresh()};
$("search").oninput=renderList;
$("filters").querySelectorAll("button").forEach(b=>b.onclick=()=>{filter=b.dataset.filter;$("filters").querySelectorAll("button").forEach(x=>{x.classList.toggle("selected",x===b);x.setAttribute("aria-pressed",String(x===b))});renderList()});
$("language").onchange=()=>{language=$("language").value;savePreference("language",language);applyLanguage();renderList();refresh()};
$("theme").onchange=()=>{theme=$("theme").value;savePreference("theme",theme);applyTheme()};
window.addEventListener("languagechange",()=>{if(language==="auto"){applyLanguage();renderList();refresh()}});
applyTheme();applyLanguage();
refresh();setInterval(()=>{if(!document.hidden)refresh()},2000);document.addEventListener("visibilitychange",()=>{if(!document.hidden)refresh()});
