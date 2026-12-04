"use strict";
const icons={
  search:'<circle cx="10.5" cy="10.5" r="6.5"/><path d="m16 16 5 5"/>',
  layers:'<path d="m3 7 9-4 9 4-9 4-9-4Z"/><path d="m3 12 9 4 9-4M3 17l9 4 9-4"/>',
  settings:'<path d="m9 3-.7 2.1-2 .9-2.1-.4L2.7 8l1.4 1.7-.2 2.3-1.4 1.7L4 16.3l2.2-.4 1.8 1.3.8 2.1h3l.8-2.1 2-1 2.1.4 1.5-2.6-1.4-1.7.1-2.3 1.4-1.7L19 5.7l-2.2.4-1.8-1.3L14.2 3H9Z" transform="translate(1 1)"/><circle cx="11.5" cy="12" r="3"/>',
  activity:'<path d="M3 12h4l3-8 4 16 3-8h4"/>', monitor:'<rect x="3" y="4" width="18" height="13" rx="2"/><path d="M8 21h8m-4-4v4"/>',
  folder:'<path d="M3 7a2 2 0 0 1 2-2h5l2 2h7a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7Z"/>',
  pause:'<path d="M8 5v14M16 5v14"/>',play:'<path d="m8 4 12 8-12 8V4Z"/>',link:'<path d="m10 13 4-4m-6 7-1 1a4 4 0 0 1-6-6l4-4a4 4 0 0 1 6 0m2 1 1-1a4 4 0 0 1 6 6l-4 4a4 4 0 0 1-6 0" transform="translate(1 0)"/>',
  video:'<rect x="3" y="5" width="14" height="14" rx="2"/><path d="m17 10 4-3v10l-4-3"/>', music:'<path d="M9 18V5l12-2v13M9 9l12-2"/><ellipse cx="6" cy="18" rx="3" ry="2"/><ellipse cx="18" cy="16" rx="3" ry="2"/>',
  chevron:'<path d="m7 10 5 5 5-5"/>',plus:'<path d="M12 5v14M5 12h14"/>',shield:'<path d="m12 3 8 3v6c0 5-8 9-8 9s-8-4-8-9V6l8-3Z"/><path d="m8 12 3 3 5-6"/>',
  alert:'<path d="m10 4-8 14a2 2 0 0 0 2 3h16a2 2 0 0 0 2-3L14 4a2 2 0 0 0-4 0Z"/><path d="M12 9v4m0 4h.01"/>',
  download:'<path d="M12 3v12m-5-5 5 5 5-5M4 15v5a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-5"/>', info:'<circle cx="12" cy="12" r="9"/><path d="M12 11v6m0-10h.01"/>',
  close:'<path d="m6 6 12 12M6 18 18 6"/>',refresh:'<path d="M20 7v5h-5M4 17v-5h5"/><path d="M5.5 7a7.5 7.5 0 0 1 12-2L20 8M4 16l2.5 3a7.5 7.5 0 0 0 12-2"/>',
  copy:'<rect x="8" y="8" width="13" height="13" rx="2"/><path d="M16 8V5a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2h3"/>',check:'<path d="m5 12 4 4L19 6"/>',file:'<path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9l-6-6Z"/><path d="M14 3v6h6M8 14h8M8 17h5"/>',log:'<path d="M4 5h16M4 10h16M4 15h10M4 20h13"/>',
};
const $=id=>document.getElementById(id);
const icon=name=>`<span class="icon" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round">${icons[name]||icons.file}</svg></span>`;
document.querySelectorAll("[data-icon]").forEach(el=>{el.outerHTML=icon(el.dataset.icon);});
const esc=value=>String(value??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
let token=location.hash.slice(1)||sessionStorage.getItem("ytdlp-gui-token")||"";
if(token){sessionStorage.setItem("ytdlp-gui-token",token);if(location.hash)history.replaceState(null,"",location.pathname+location.search);}
let state=null,mode="video",filter="all",renderStamp="",polling=false,toastTimer,logText="";
let entryMode="search",searchKind="videos",resultKind="videos",results=[],selection=new Set(),searching=false,adding=false,closed=false,clearing=false;
let appUpdate=null,appUpdatePolling=false,appUpdateTimer=null,appUpdateAction="",appUpdateRequestError="";
let authTesting=false,authRetrying=false,authOpening=false,authFeedback="",authIssueKey="";
const activeStatuses=new Set(["queued","preparing","downloading","processing","retrying"]);
const workingStatuses=new Set(["preparing","downloading","processing","retrying"]);
const statusNames={queued:"Queued",preparing:"Preparing",downloading:"Downloading",processing:"Finishing",retrying:"Retrying",paused:"Paused",failed:"Needs attention",completed:"Completed",cancelled:"Cancelled"};
async function api(path,body){
  const controller=new AbortController();
  const timeout=setTimeout(()=>controller.abort(),path==="/state"?60000:path==="/folder-picker"?130000:path==="/jobs"?600000:130000);
  try{
    const response=await fetch(`/api${path}`,{method:body===undefined?"GET":"POST",signal:controller.signal,headers:{"X-Harbor-Token":token,...(body===undefined?{}:{"Content-Type":"application/json"})},...(body===undefined?{}:{body:JSON.stringify(body)})});
    let data;try{data=await response.json();}catch{throw new Error("Unreadable response. Reopen the app and try again.");}
    if(!response.ok)throw new Error(typeof data.error==="string"?data.error:typeof data.message==="string"?data.message:`Request failed (${response.status}).`);
    return data;
  }catch(error){if(error.name==="AbortError")throw new Error("The request timed out. Check your connection and the queue before trying again.");throw error;}
  finally{clearTimeout(timeout);}
}

function toast(message,error=false){clearTimeout(toastTimer);$("toast").textContent=message;$("toast").className=`toast${error?" error":""}`;toastTimer=setTimeout(()=>$("toast").classList.add("hidden"),error?7000:3500);}
function bytes(n){if(!Number.isFinite(Number(n))||n===null||n==="")return "";n=Number(n);if(n<1024)return `${Math.round(n)} B`;const units=["KB","MB","GB","TB"];let i=-1;do{n/=1024;i++;}while(n>=1024&&i<3);return `${n<10?n.toFixed(1):Math.round(n)} ${units[i]}`;}
function duration(n){n=Number(n);if(!Number.isFinite(n)||n<=0)return "";if(n<60)return `${Math.ceil(n)}s left`;if(n<3600)return `${Math.ceil(n/60)}m left`;return `${Math.floor(n/3600)}h ${Math.ceil((n%3600)/60)}m left`;}
function source(url){try{return new URL(url).hostname.replace(/^www\./,"");}catch{return url;}}
function basename(path){return String(path||"").replace(/[\\/]+$/,"").split(/[\\/]/).pop()||path;}
function jobAction(id,action,label,name,danger=false){return `<button class="job-action${danger?" danger":""}" data-action="${esc(action)}" data-id="${esc(id)}" aria-label="${esc(label)}">${icon(name)}<span>${esc(label)}</span></button>`;}
function compactMessage(value,fallback="",limit=220){
  const message=String(value||fallback).replace(/https?:\/\/[^\s<>]+/g,"").replace(/\s+/g," ").replace(/^ERROR:\s*/i,"").trim();
  return message.length>limit?message.slice(0,limit-1).trimEnd()+"…":message||fallback;
}
function isAuthBlocked(job){return job.status==="failed"&&job.auth_blocked===true;}
function authBlockedCount(){return (state?.jobs||[]).filter(isAuthBlocked).length;}
function authJobMessage(){
  const kind=state?.auth_issue?.kind;
  if(kind==="rate_limit")return "YouTube is limiting requests. The queue is paused.";
  if(kind==="browser_cookies")return "The selected browser login could not be read. Check Preferences and test access.";
  return "YouTube requires sign-in or verification. The queue is paused.";
}
function renderJob(job){
  const status=job.status,id=job.id,progress=Number.isFinite(Number(job.progress))&&job.progress!==null?Math.max(0,Math.min(100,Number(job.progress))):null;
  let parts=[job.mode==="audio"?"MP3 audio":job.quality==="2160-h264"?"4K UHD · H.264 MP4":job.quality==="best"?"Best available":`Up to ${job.quality}p`];
  if(status==="completed")parts.push(job.files?.length?`${job.files.length} saved file${job.files.length===1?"":"s"}`:"Saved");
  else if(status==="downloading"){
    if(job.total_bytes)parts.push(`${bytes(job.downloaded_bytes||0)} / ${bytes(job.total_bytes)}`);else if(job.downloaded_bytes)parts.push(bytes(job.downloaded_bytes));
    if(job.speed)parts.push(`${bytes(job.speed)}/s`);if(job.eta)parts.push(duration(job.eta));
  }else if(status==="processing")parts.push("Merging or converting your file");
  else if(status==="retrying")parts.push(`Attempt ${job.attempt||1} · waiting to retry`);
  else if(status==="preparing")parts.push("Finding a downloadable format");
  else if(status==="paused")parts.push("Partial files kept");
  else if(status==="queued")parts.push("Waiting its turn");
  const authBlocked=isAuthBlocked(job);
  let actions="";
  if(["queued","preparing","downloading","retrying"].includes(status))actions+=jobAction(id,"pause","Pause","pause");
  if(status==="paused")actions+=jobAction(id,"retry","Resume","play");
  if(authBlocked)actions+=jobAction(id,"auth-settings","Use browser login","settings");
  else if(status==="failed"||status==="cancelled")actions+=jobAction(id,"retry","Retry","refresh");
  if(status==="completed")actions+=jobAction(id,"reveal","Show file","folder");
  actions+=jobAction(id,"log","Details","log");
  if(activeStatuses.has(status)||status==="paused")actions+=jobAction(id,"cancel","Cancel","close",true);
  const showProgress=workingStatuses.has(status)||status==="paused"||status==="completed";
  let fallback=source(job.url);try{fallback=basename(new URL(job.url).pathname)||fallback;}catch{}
  const fileTitle=job.title||fallback;
  const statusLabel=authBlocked?(state?.auth_issue?.kind==="rate_limit"?"Rate limited":state?.auth_issue?.kind==="browser_cookies"?"Browser login needed":"Sign-in needed"):statusNames[status]||status;
  const error=authBlocked?authJobMessage():compactMessage(job.error,"This download could not be completed.");
  const recovery=authBlocked?"Use the recovery controls above the queue, then retry the affected downloads.":compactMessage(job.recovery,"",180);
  return `<article class="job-card ${esc(status)}" data-job="${esc(id)}"><div class="job-icon">${icon(status==="completed"?"check":job.mode==="audio"?"music":"video")}</div><div class="job-content"><div class="job-head"><div style="min-width:0"><h3 class="job-title">${esc(fileTitle)}</h3><p class="job-source" title="${esc(job.url)}">${esc(source(job.url))}${job.title?` &nbsp;·&nbsp; ${esc(job.url)}`:""}</p></div><span class="status-badge ${esc(status)}">${status==="downloading"&&progress!==null?`${Math.floor(progress)}%`:esc(statusLabel)}</span></div>${showProgress?`<div class="progress-track" role="progressbar" aria-label="Download progress"${progress!==null?` aria-valuenow="${Math.floor(progress)}" aria-valuemin="0" aria-valuemax="100"`:""}><div class="progress-fill${progress===null&&workingStatuses.has(status)?" indeterminate":""}" style="width:${status==="completed"?100:progress??0}%"></div></div>`:""}${status==="failed"?`<div class="job-error">${esc(error)}${recovery?`<span class="job-recovery">${esc(recovery)}</span>`:""}<span class="error-details-hint">Full error in Details.</span></div>`:""}<div class="job-bottom"><div class="job-meta">${parts.filter(Boolean).map(esc).join('<span class="sep">·</span>')}</div><div class="job-actions">${actions}</div></div></div></article>`;
}
function render(){
  if(!state)return;
  $("state-warning").classList.toggle("hidden",!state.warning);$("state-warning").textContent=state.warning||"";
  const jobs=state.jobs||[],counts={all:jobs.length,active:jobs.filter(j=>activeStatuses.has(j.status)).length,completed:jobs.filter(j=>j.status==="completed").length,attention:jobs.filter(j=>j.status==="failed"||j.status==="paused").length};
  Object.keys(counts).forEach(key=>$("count-"+key).textContent=counts[key]);
  $("total-count").textContent=`${jobs.length} item${jobs.length===1?"":"s"}`;
  $("clear-queue").disabled=clearing||adding||jobs.length===0;$("clear-queue").textContent=clearing?"Clearing…":"Clear queue";$("pause-queue").disabled=clearing||!!(state.paused&&state.auth_issue);
  $("pause-label").textContent=state.paused?"Resume queue":"Pause queue";
  $("pause-queue").innerHTML=`<span id="pause-label">${state.paused?"Resume queue":"Pause queue"}</span>`;
  $("pause-queue").title=state.paused&&state.auth_issue?"Resolve YouTube access, then use Retry affected downloads.":state.paused?"Resume the queue":"Pause the queue";
  $("queue-state").className=`queue-state${state.paused?" paused":""}`;
  $("queue-state").textContent=state.paused?"Queue paused":jobs.some(j=>workingStatuses.has(j.status))?"Downloading…":"Queue ready";
  const folder=state.settings?.output_dir||"";$("destination-label").textContent=folder?`Saving to ${basename(folder)}`:"Choose download folder";$("destination").title=folder;
  const filtered=jobs.filter(j=>filter==="all"||filter==="active"&&activeStatuses.has(j.status)||filter==="completed"&&j.status==="completed"||filter==="attention"&&(j.status==="failed"||j.status==="paused"));
  const stamp=JSON.stringify([filtered,filter]);
  if(stamp!==renderStamp){$("job-list").innerHTML=filtered.map(renderJob).join("");renderStamp=stamp;}
  $("empty-state").classList.toggle("hidden",filtered.length>0);
  const empty={all:["No downloads yet","Search or paste links to add videos."],active:["No active downloads","Queued and running downloads appear here."],completed:["No completed downloads","Saved files appear here."],attention:["Nothing needs attention","Paused or failed downloads appear here."]}[filter];
  $("empty-title").textContent=empty[0];$("empty-description").textContent=empty[1];
  renderHealth();
  renderAuth();
  if(state.app_update){appUpdate=state.app_update;renderAppUpdate();}
}
function renderHealth(){
  const h=state?.health;if(!h)return;
  const missing=[];if(!h.yt_dlp?.ok)missing.push("download engine");if(!h.ffmpeg?.ok)missing.push("FFmpeg");if(!h.javascript?.ok)missing.push("JavaScript runtime");if(h.ejs?.ok===false)missing.push("YouTube support");
  const good=missing.length===0;
  $("nav-health").className=`health-dot ${good?"good":"warning"}`;$("nav-health").title=good?"All dependencies ready":"Some dependencies need attention";
  $("health-notice").classList.toggle("hidden",good);
  $("health-notice-text").textContent=`${missing.join(", ").replace(/^./,c=>c.toUpperCase())} ${missing.length===1?"needs":"need"} attention. Some downloads may be unavailable.`;
  const deps=[["yt-dlp",h.yt_dlp?.ok,h.yt_dlp?.version||"Not installed",h.yt_dlp?.path],["FFmpeg",h.ffmpeg?.ok,h.ffmpeg?.ok?"Ready":"Not found",h.ffmpeg?.path],["JavaScript runtime",h.javascript?.ok,h.javascript?.name||"Not found",h.javascript?.path],["YouTube EJS support",h.ejs?.ok,h.ejs?.ok===null?"Not verified":h.ejs?.ok?"Ready":"Not installed",""]];
  $("dependency-list").innerHTML=deps.map(([name,ok,result,path])=>`<div class="dependency-row"><div class="dependency-name">${esc(name)}${path?`<div class="dependency-path">${esc(path)}</div>`:""}</div><span class="dependency-result${ok?"":" missing"}">${icon(ok?"check":"alert")}${esc(result)}</span></div>`).join("");
  $("install-runtime").disabled=!!h.installing_runtime;$("runtime-label").textContent=h.installing_runtime?"Installing…":h.javascript?.ok?"Refresh Deno runtime":"Install Deno runtime";
  $("runtime-status").textContent=h.installing_runtime?"Downloading and verifying Deno. This can take a few minutes.":h.runtime_error||"";
  $("ffmpeg-help").classList.toggle("hidden",!!h.ffmpeg?.ok);
  $("update-engine").disabled=!!h.updating;$("update-label").textContent=h.updating?"Updating…":"Update engine";
  $("update-status").textContent=h.updating?"Updating in the background. This can take a few minutes.":h.update_error||"";
}
async function refresh(){if(polling||closed)return;polling=true;try{state=await api("/state");if(closed)return;$("connection-banner").classList.add("hidden");render();}catch(error){$("connection-banner").classList.remove("hidden");if(!token)$("connection-banner").textContent="This tab is missing its local access key. Reopen youtube download gui using its launcher.";}finally{polling=false;}}
async function poll(){if(closed)return;await refresh();if(!closed)setTimeout(poll,1200);}
function openSettings(focusBrowser=false){if(!state){toast("Waiting for the app to connect.",true);return;}$("output-dir").value=state.settings.output_dir;$("browser-login").value=state.settings.browser||"none";$("browser-profile").value=state.settings.browser_profile||"";syncBrowserProfile();$("max-attempts").value=state.settings.max_attempts||3;$("settings-error").classList.add("hidden");$("settings-dialog").showModal();if(focusBrowser===true)$("browser-login").focus();}
function syncBrowserProfile(){$("browser-profile").disabled=$("browser-login").value==="none";}
$("browser-login").addEventListener("change",syncBrowserProfile);
function openHealth(){renderHealth();$("health-dialog").showModal();}
$("nav-settings").addEventListener("click",openSettings);$("destination").addEventListener("click",openSettings);
["nav-diagnostics","check-health"].forEach(id=>$(id).addEventListener("click",openHealth));
document.querySelectorAll(".close-dialog").forEach(button=>button.addEventListener("click",()=>button.closest("dialog").close()));
document.querySelectorAll("dialog").forEach(dialog=>dialog.addEventListener("click",e=>{if(e.target===dialog){if((dialog.id==="clear-queue-dialog"&&clearing)||(dialog.id==="auth-retry-dialog"&&authRetrying))return;const r=dialog.getBoundingClientRect();if(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom)dialog.close();}}));
document.querySelectorAll("[data-mode]").forEach(button=>button.addEventListener("click",()=>{mode=button.dataset.mode;document.querySelectorAll("[data-mode]").forEach(el=>{el.classList.toggle("active",el===button);el.setAttribute("aria-pressed",String(el===button));});$("quality").disabled=mode==="audio";syncQualityHelp();}));
document.querySelectorAll("[data-filter]").forEach(button=>button.addEventListener("click",()=>{filter=button.dataset.filter;document.querySelectorAll("[data-filter]").forEach(el=>{el.classList.toggle("active",el===button);el.setAttribute("aria-pressed",String(el===button));});render();}));
function syncAddButton(){
  $("add-button").disabled=adding||clearing||(entryMode==="search"&&selection.size===0);
  $("clear-queue").disabled=clearing||adding||!state?.jobs?.length;
  $("add-button").innerHTML=(adding?(entryMode==="search"&&resultKind==="playlists"?"Loading playlists…":"Adding to queue…"):entryMode==="search"?`Download selected${selection.size?` (${selection.size})`:""}`:"Add to queue");
}
function videoTime(value){let seconds=Number(value);if(!Number.isFinite(seconds)||seconds<=0)return "";seconds=Math.floor(seconds);return seconds>=3600?`${Math.floor(seconds/3600)}:${String(Math.floor(seconds%3600/60)).padStart(2,"0")}:${String(seconds%60).padStart(2,"0")}`:`${Math.floor(seconds/60)}:${String(seconds%60).padStart(2,"0")}`;}
function safeWebUrl(value){try{const url=new URL(value);return ["https:","http:"].includes(url.protocol)?url.href:"";}catch{return "";}}
function renderResults(){
  $("search-results-wrap").classList.toggle("hidden",results.length===0);
  $("search-results").innerHTML=results.map((result,index)=>{
    const thumb=safeWebUrl(result.thumbnail),url=safeWebUrl(result.url),selected=selection.has(index),isPlaylist=result.kind==="playlist"||resultKind==="playlists";
    const badge=isPlaylist?(result.count?`${Number(result.count)} videos`:"Playlist"):videoTime(result.duration);
    return `<article class="search-result${selected?" selected":""}" data-result="${index}"><input class="result-checkbox" type="checkbox" data-select="${index}" ${selected?"checked":""} aria-label="Select ${esc(result.title||"result")}"><div class="result-thumb">${icon(isPlaylist?"layers":"video")}${thumb?`<img src="${esc(thumb)}" alt="" loading="lazy" referrerpolicy="no-referrer">`:""}${badge?`<span class="result-duration">${esc(badge)}</span>`:""}</div><div class="result-content"><a class="result-title" href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(result.title||"Untitled video")}</a><p class="result-channel">${esc(result.channel||"YouTube")}</p></div></article>`;
  }).join("");
  $("search-results").querySelectorAll("img").forEach(img=>img.addEventListener("error",()=>img.remove(),{once:true}));
  syncSelection();
}
function syncSelection(){
  $("selection-count").textContent=`${selection.size} selected`;
  $("select-all").checked=results.length>0&&selection.size===results.length;
  $("select-all").indeterminate=selection.size>0&&selection.size<results.length;
  $("search-results").querySelectorAll("[data-select]").forEach(input=>{input.checked=selection.has(Number(input.dataset.select));input.closest(".search-result").classList.toggle("selected",input.checked);});
  syncAddButton();
}
async function search(){
  if(searching)return;
  const query=$("search-query").value.trim();if(!query){$("search-query").focus();return;}
  searching=true;const kind=searchKind;$("search-button").disabled=true;$("search-button").textContent="Searching…";
  document.querySelectorAll("[data-kind]").forEach(button=>button.disabled=true);
  $("search-status").className="search-status";$("search-status").textContent=`Searching YouTube for ${kind}. This may take up to a minute…`;
  $("search-login-notice").classList.add("hidden");$("search-login-message").textContent="";$("search-login-help").classList.add("hidden");
  $("form-error").classList.add("hidden");results=[];selection.clear();renderResults();
  try{const response=await api("/search",{query,kind});results=response.results||[];resultKind=response.kind||kind;renderResults();$("search-status").textContent=results.length?`${results.length} result${results.length===1?"":"s"} for “${query}”. Select the ones you want to download.`:`No ${kind} found. Try a different search or paste a direct link.`;if(response.warning){$("search-login-message").textContent=compactMessage(response.warning,"",420);$("search-login-notice").classList.remove("hidden");$("search-login-help").classList.toggle("hidden",response.cookie_fallback!==true);}}
  catch(error){$("search-status").className="search-status error";$("search-status").textContent=compactMessage(error.message,"Search could not be completed.",420);}
  finally{searching=false;$("search-button").disabled=false;$("search-button").textContent="Search";document.querySelectorAll("[data-kind]").forEach(button=>button.disabled=false);}
}
$("search-button").addEventListener("click",search);
$("search-login-help").addEventListener("click",()=>openSettings(true));
$("search-query").addEventListener("keydown",e=>{if(e.key==="Enter"){e.preventDefault();search();}});
$("search-results").addEventListener("change",e=>{if(e.target.matches("[data-select]")){const index=Number(e.target.dataset.select);e.target.checked?selection.add(index):selection.delete(index);syncSelection();}});
$("select-all").addEventListener("change",e=>{selection=e.target.checked?new Set(results.map((_,i)=>i)):new Set();syncSelection();});
$("search-results").addEventListener("click",e=>{if(e.target.closest("a,input"))return;const article=e.target.closest("[data-result]");if(!article)return;const index=Number(article.dataset.result);selection.has(index)?selection.delete(index):selection.add(index);syncSelection();});
 document.querySelectorAll("[data-entry]").forEach(button=>button.addEventListener("click",()=>{if(adding)return;entryMode=button.dataset.entry;document.querySelectorAll("[data-entry]").forEach(el=>{el.classList.toggle("active",el===button);el.setAttribute("aria-pressed",String(el===button));});$("search-panel").classList.toggle("hidden",entryMode!=="search");$("links-panel").classList.toggle("hidden",entryMode!=="links");$("form-error").classList.add("hidden");syncAddButton();}));
document.querySelectorAll("[data-kind]").forEach(button=>button.addEventListener("click",()=>{searchKind=button.dataset.kind;document.querySelectorAll("[data-kind]").forEach(el=>{el.classList.toggle("active",el===button);el.setAttribute("aria-pressed",String(el===button));});results=[];selection.clear();renderResults();$("search-status").classList.add("hidden");$("search-login-notice").classList.add("hidden");}));
$("playlist-cancel").addEventListener("click",()=>$("playlist-dialog").close("cancel"));
$("playlist-confirm").addEventListener("click",()=>$("playlist-dialog").close("confirm"));
async function confirmPlaylists(count){$("playlist-confirm-text").textContent=`Every available video from ${count===1?"the selected playlist":`${count} selected playlists`} will be added to your queue. Each playlist is saved in a folder named after it.`;$("playlist-dialog").returnValue="";$("playlist-dialog").showModal();return new Promise(resolve=>$("playlist-dialog").addEventListener("close",()=>resolve($("playlist-dialog").returnValue==="confirm"),{once:true}));}
$("download-form").addEventListener("submit",async e=>{
  e.preventDefault();if(adding||clearing)return;$("form-error").classList.add("hidden");
  try{
    const urls=entryMode==="search"?[...selection].map(index=>results[index].url):$("urls").value.split(/\r?\n/).map(s=>s.trim()).filter(Boolean);
    if(!urls.length)throw new Error(entryMode==="search"?"Select at least one result first.":"Paste a link first.");
    for(const url of urls){if(!safeWebUrl(url))throw new Error(`Use a valid link beginning with https:// or http://: ${url}`);}
    const playlists=entryMode==="search"?resultKind==="playlists":$("include-playlists").checked;
    adding=true;syncAddButton();
    if(playlists&&!await confirmPlaylists(urls.length))return;
    const titles=entryMode==="search"?Object.fromEntries([...selection].map(index=>[results[index].url,results[index].title])):{};
    const result=await api("/jobs",{urls,mode,quality:$("quality").value,playlists,titles});
    if(entryMode==="links")$("urls").value="";else{selection.clear();syncSelection();}
    const count=result.jobs?.length||0;
    toast(`${count} item${count===1?"":"s"} added to the queue.${result.notices?.length?` ${result.notices.join(" ")}`:""}`);
    await refresh();
  }catch(error){$("form-error").textContent=error.message;$("form-error").classList.remove("hidden");}
  finally{adding=false;syncAddButton();}
});
$("settings-form").addEventListener("submit",async e=>{e.preventDefault();$("settings-error").classList.add("hidden");$("save-settings").disabled=true;try{await api("/settings",{output_dir:$("output-dir").value.trim(),browser:$("browser-login").value,browser_profile:$("browser-profile").value.trim(),max_attempts:Number($("max-attempts").value)});$("settings-dialog").close();toast("Preferences saved.");await refresh();}catch(error){$("settings-error").textContent=error.message;$("settings-error").classList.remove("hidden");}finally{$("save-settings").disabled=false;}});
$("browse-folder").addEventListener("click",async()=>{$("browse-folder").disabled=true;try{const result=await api("/folder-picker",{});if(result.path)$("output-dir").value=result.path;}catch(error){toast(error.message,true);}finally{$("browse-folder").disabled=false;}});
$("open-folder").addEventListener("click",async()=>{try{await api("/open-folder",{});}catch(error){toast(error.message,true);}});
$("pause-queue").addEventListener("click",async()=>{if(!state)return;if(state.paused&&state.auth_issue){toast("Resolve YouTube access, then use Retry affected downloads.",true);return;}try{await api(`/queue/${state.paused?"resume":"pause"}`,{});await refresh();}catch(error){toast(error.message,true);}});
$("job-list").addEventListener("click",async e=>{const button=e.target.closest("[data-action]");if(!button||clearing)return;const {id,action}=button.dataset;if(action==="auth-settings"){openSettings(true);return;}if(action==="log"){const job=state.jobs.find(j=>j.id===id);$("log-title").textContent=job?.title||"Download log";$("log-content").textContent="Loading log…";$("log-recovery").textContent=job?.recovery||"";$("log-recovery").classList.toggle("hidden",!job?.recovery);$("log-dialog").showModal();try{const result=await api(`/jobs/${encodeURIComponent(id)}/log`);logText=result.log||"No log output yet. The job may still be waiting in the queue.";$("log-content").textContent=logText;}catch(error){logText=error.message;$("log-content").textContent=logText;}return;}button.disabled=true;try{await api(`/jobs/${encodeURIComponent(id)}/${action}`,{});await refresh();}catch(error){toast(error.message,true);button.disabled=false;}});
$("install-runtime").addEventListener("click",async()=>{$("install-runtime").disabled=true;try{await api("/runtime-install",{});toast("Deno runtime installation started.");await refresh();}catch(error){toast(error.message,true);$("install-runtime").disabled=false;}});
$("update-engine").addEventListener("click",async()=>{$("update-engine").disabled=true;try{await api("/update",{});toast("Engine update started.");await refresh();}catch(error){toast(error.message,true);$("update-engine").disabled=false;}});
async function copy(text,done){try{await navigator.clipboard.writeText(text);toast(done);}catch{toast("Clipboard access was denied. Select the text to copy it manually.",true);}}
$("copy-log").addEventListener("click",()=>copy(logText,"Download log copied."));
$("copy-diagnostics").addEventListener("click",async()=>{try{const result=await api("/diagnostics");await copy(result.text,"Diagnostics copied.");}catch(error){toast(error.message,true);}});
$("quit-app").addEventListener("click",async()=>{try{await api("/shutdown",{});closed=true;document.querySelectorAll("dialog[open]").forEach(dialog=>dialog.close());document.body.classList.add("app-closed");const cover=document.createElement("div");cover.className="closed-cover";cover.innerHTML='<h1>youtube download gui is closed</h1><p>Your queue is saved. Reopen the app to continue.</p>';document.body.append(cover);}catch(error){toast(error.message,true);}});

function syncQualityHelp(){$("quality-help").classList.toggle("hidden",mode!=="video"||$("quality").value!=="2160-h264");}
$("quality").addEventListener("change",syncQualityHelp);
$("clear-queue").addEventListener("click",()=>{if(clearing||adding||!state?.jobs?.length)return;$("clear-queue-error").classList.add("hidden");$("clear-queue-status").classList.add("hidden");$("clear-queue-dialog").showModal();});
$("clear-queue-cancel").addEventListener("click",()=>{if(!clearing)$("clear-queue-dialog").close();});
$("clear-queue-dialog").addEventListener("cancel",e=>{if(clearing)e.preventDefault();});
$("clear-queue-confirm").addEventListener("click",async()=>{
  if(clearing)return;clearing=true;
  $("clear-queue-confirm").disabled=true;$("clear-queue-cancel").disabled=true;$("clear-queue-close").disabled=true;
  $("clear-queue-status").classList.remove("hidden");$("clear-queue-error").classList.add("hidden");syncAddButton();if(state)render();
  try{const result=await api("/queue/clear",{});$("clear-queue-dialog").close();toast(`Queue cleared. ${Number(result.cleared)||0} item${Number(result.cleared)===1?"":"s"} removed; files kept on disk.`);await refresh();}
  catch(error){$("clear-queue-error").textContent=error.message;$("clear-queue-error").classList.remove("hidden");}
  finally{clearing=false;$("clear-queue-confirm").disabled=false;$("clear-queue-cancel").disabled=false;$("clear-queue-close").disabled=false;$("clear-queue-status").classList.add("hidden");syncAddButton();if(state)render();}
});
function githubLink(value,repository=false){
  let raw=typeof value==="string"?value.trim():"";
  if(repository&&/^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/.test(raw))raw="https://github.com/"+raw;
  try{const url=new URL(raw);return url.protocol==="https:"&&url.hostname==="github.com"?url.href:"";}catch{return "";}
}
function setUpdateLink(id,url){const link=$(id);link.classList.toggle("hidden",!url);if(url)link.href=url;else link.removeAttribute("href");}
function renderAppUpdate(){
  const info=appUpdate||{};const busy=!!(info.checking||info.installing||appUpdateAction);
  $("app-current-version").textContent=info.current_version||"Unknown";$("app-latest-version").textContent=info.latest_version||(info.checking?"Checking…":"Not checked");
  $("check-app-update").disabled=busy||!!info.restart_required;$("check-app-update").textContent=(info.checking||appUpdateAction==="check")?"Checking…":"Check for updates";
  $("install-app-update").disabled=!info.available||busy||!!info.restart_required;$("install-app-update").textContent=(info.installing||appUpdateAction==="install")?"Installing…":"Install update";
  $("install-app-update").classList.toggle("hidden",!!info.restart_required);$("finish-app-update").classList.toggle("hidden",!info.restart_required);$("finish-app-update").disabled=!!info.installing||!!appUpdateAction;
  const fallback=info.installing?"Downloading and installing the update…":info.checking?"Checking GitHub for a new release…":info.restart_required?"The update is ready. Quit the app to finish installing.":info.available?`Version ${info.latest_version||"update"} is available.`:info.latest_version?"You have the latest version.":"Check GitHub for a new app release.";
  $("app-update-message").textContent=info.message||fallback;
  const error=appUpdateRequestError||info.error;$("app-update-error").textContent=error?String(error):"";$("app-update-error").classList.toggle("hidden",!error);
  setUpdateLink("app-repository-link",githubLink(info.repository,true));setUpdateLink("app-release-link",githubLink(info.release_url));
  $("app-release-notes").textContent=info.notes?String(info.notes):"";$("app-release-notes-wrap").classList.toggle("hidden",!info.notes);
}
async function fetchAppUpdate(){
  if(appUpdatePolling||closed)return;appUpdatePolling=true;
  try{appUpdate=await api("/app-update");renderAppUpdate();}
  catch(error){appUpdateRequestError=error.message;renderAppUpdate();}
  finally{appUpdatePolling=false;}
}
function pollAppUpdate(){
  clearTimeout(appUpdateTimer);if(closed||!$("app-update-dialog").open)return;
  appUpdateTimer=setTimeout(async()=>{if(!state?.app_update)await fetchAppUpdate();pollAppUpdate();},1600);
}
$("nav-updates").addEventListener("click",async()=>{appUpdateRequestError="";$("app-update-dialog").showModal();if(appUpdate)renderAppUpdate();await fetchAppUpdate();pollAppUpdate();});
$("app-update-dialog").addEventListener("close",()=>clearTimeout(appUpdateTimer));
$("check-app-update").addEventListener("click",async()=>{
  if(appUpdateAction)return;appUpdateAction="check";appUpdateRequestError="";$("check-app-update").disabled=true;appUpdate={...(appUpdate||{}),checking:true,error:null,message:"Checking GitHub for a new release…"};renderAppUpdate();
  try{await api("/app-update/check",{});await fetchAppUpdate();}
  catch(error){appUpdateRequestError=error.message;appUpdate={...(appUpdate||{}),checking:false,message:""};}
  finally{appUpdateAction="";renderAppUpdate();}
});
$("install-app-update").addEventListener("click",async()=>{
  if(appUpdateAction||!appUpdate?.available||appUpdate.installing||appUpdate.checking)return;
  appUpdateAction="install";appUpdateRequestError="";appUpdate={...appUpdate,installing:true,error:null,message:"Starting the app update…"};renderAppUpdate();
  try{await api("/app-update/install",{});await fetchAppUpdate();}
  catch(error){appUpdateRequestError=error.message;appUpdate={...(appUpdate||{}),installing:false,message:""};}
  finally{appUpdateAction="";renderAppUpdate();}
});
$("finish-app-update").addEventListener("click",()=>$("quit-app").click());
syncQualityHelp();


function renderAuth(){
  const issue=state?.auth_issue;$("auth-banner").classList.toggle("hidden",!issue);
  if(!issue){authFeedback="";authIssueKey="";return;}
  const key=String(issue.kind||"")+":"+String(issue.url||"");if(key!==authIssueKey){authFeedback="";authIssueKey=key;}
  $("auth-title").textContent=issue.title||"YouTube access needs attention";
  $("auth-message").textContent=compactMessage(issue.message,"The queue is paused so more downloads do not fail.",420);
  $("auth-instructions").textContent=issue.kind==="rate_limit"?"Wait for YouTube’s request limit to clear, then test access. You can also choose a signed-in browser in Preferences if YouTube asks you to sign in.":issue.kind==="browser_cookies"?"Check the selected browser profile and any system permission prompt. For a Windows decryption error, sign in to YouTube in Firefox, choose Firefox in Preferences, then test access.":"Choose the browser you use for YouTube in Preferences and sign in there. Open the video, complete any checks, then test access before retrying.";
  const busy=authTesting||authRetrying||clearing;
  $("auth-test").disabled=busy;$("auth-test").textContent=authTesting?"Testing access…":"Test YouTube access";
  $("auth-open-video").disabled=authOpening||authRetrying||clearing||!issue.url;
  $("auth-settings").disabled=authRetrying||clearing;
  const count=authBlockedCount();$("auth-retry").textContent=authRetrying?"Retrying…":`Retry affected downloads${count?` (${count})`:""}`;
  $("auth-retry").disabled=busy||issue.can_retry===false;
  $("auth-feedback").textContent=authFeedback;$("auth-feedback").classList.toggle("hidden",!authFeedback);
}
$("auth-settings").addEventListener("click",()=>openSettings(true));
$("auth-open-video").addEventListener("click",async()=>{if(authOpening||!state?.auth_issue?.url)return;authOpening=true;renderAuth();try{await api("/auth/open-video",{});}catch(error){authFeedback=compactMessage(error.message,"The video could not be opened.");}finally{authOpening=false;renderAuth();}});
$("auth-test").addEventListener("click",async()=>{
  if(authTesting||authRetrying||!state?.auth_issue)return;authTesting=true;authFeedback="Testing YouTube access without downloading a file…";renderAuth();
  try{const result=await api("/auth/test",{});authFeedback=compactMessage(result.message,result.ok?"YouTube access passed. Retry the affected downloads when you are ready.":"YouTube access is still blocked. Sign in and complete any verification in your selected browser, then test again.",420);await refresh();}
  catch(error){authFeedback=compactMessage(error.message,"The access test could not be completed.",420);}
  finally{authTesting=false;renderAuth();}
});
$("auth-retry").addEventListener("click",()=>{
  if(authRetrying||authTesting||!state?.auth_issue||state.auth_issue.can_retry===false)return;
  $("auth-retry-description").textContent=state.auth_issue.kind==="rate_limit"?"Wait for YouTube’s request limit to clear and test access before retrying. YouTube may still limit requests.":"Sign into YouTube in the browser selected in Preferences, open the video, and complete any verification first. Test access before retrying.";
  const count=authBlockedCount();$("auth-retry-count").textContent=`${count?`${count} affected download${count===1?"":"s"} will be retried.`:"Only downloads blocked by YouTube access will be retried."} The queue will resume. Completed downloads and partial files are kept.`;
  $("auth-retry-error").classList.add("hidden");$("auth-retry-dialog").showModal();
});
$("auth-retry-cancel").addEventListener("click",()=>{if(!authRetrying)$("auth-retry-dialog").close();});
$("auth-retry-dialog").addEventListener("cancel",e=>{if(authRetrying)e.preventDefault();});
$("auth-retry-confirm").addEventListener("click",async()=>{
  if(authRetrying)return;authRetrying=true;$("auth-retry-confirm").disabled=true;$("auth-retry-cancel").disabled=true;$("auth-retry-close").disabled=true;$("auth-retry-error").classList.add("hidden");renderAuth();
  try{const result=await api("/auth/retry",{resume:true});$("auth-retry-dialog").close();const count=Number(result.requeued)||0;toast(`${count} affected download${count===1?"":"s"} queued again. The queue has resumed.`);authFeedback="";await refresh();}
  catch(error){$("auth-retry-error").textContent=compactMessage(error.message,"The affected downloads could not be retried.",420);$("auth-retry-error").classList.remove("hidden");}
  finally{authRetrying=false;$("auth-retry-confirm").disabled=false;$("auth-retry-cancel").disabled=false;$("auth-retry-close").disabled=false;renderAuth();}
});

poll();
