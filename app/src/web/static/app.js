import {createImportWorkspace} from '/import-workspace.js';
import {askConfirmation,readResponse} from '/dialog.js';
import {startTagReview} from '/tag-review.js';
import {explain, installButtonFeedback, setTagWriteLock} from '/button-feedback.js';
import {tagMark,publishedText,observeCategoryColors,helpTip,HELP} from '/media-meta.js';
import {createEditor} from "/editor.js";
import {linkList} from "/links.js";
import {createAuthorBrowser} from "/authors.js";
import {observeControls, enhanceControls, categoryInput, closeControls,observeHelpTips, bindDetailDismiss, pagination} from "/controls.js";
import {createTagManager} from "/management.js";
import {createGroupBrowser} from "/groups.js";
import {observeRoaming,upgradeRoamingPosters} from "/roaming.js";
import {createRoamHome} from "/roam-home.js";
import {createRoamReader} from "/roam-reader.js";
import {addPlaybackOptions,playbackKind,previewMarkup} from "/playback.js";
import {createImageViewer} from "/image-viewer.js";
import {renderSettings} from "/settings-page.js";
"use strict";
const $ = (s, root = document) => root.querySelector(s);
const $$ = (s, root = document) => [...root.querySelectorAll(s)];
const esc = value => String(value ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const hint=(label,topic,text)=>helpTip(label,topic,esc,text);
const icons = {
  library:'<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>',
  browse:'<circle cx="12" cy="12" r="9"/><path d="m16 8-2.5 5.5L8 16l2.5-5.5Z"/>',
  authors:'<circle cx="9" cy="8" r="3"/><path d="M3 21v-3a6 6 0 0 1 12 0v3M17 5a3 3 0 0 1 0 6M18 15a5 5 0 0 1 3 4v2"/>',
  tags:'<path d="M3 4v7l10 10 8-8L11 3H4Z"/><circle cx="7.5" cy="7.5" r="1"/>',
  tasks:'<rect x="5" y="4" width="15" height="17" rx="2"/><path d="M9 3h7v4H9zM9 12l2 2 5-5M9 18h7"/>',
  archives:'<path d="M3 7h18M5 7v14h14V7M8 7V3h8v4M10 11v6M14 11v6"/>',
  settings:'<circle cx="12" cy="12" r="3"/><path d="m9 3-1 3-3 1-2 3 2 2-1 3 2 3 3-1 2 3h4l1-3 3-1 2-3-2-2 1-3-2-3-3 1-2-3Z"/>',
  favorite:'<path d="m12 3 2.8 5.8 6.4.9-4.6 4.5 1 6.4-5.6-3-5.7 3 1.1-6.4L3 9.7l6.3-.9Z"/>',
  recent:'<circle cx="12" cy="12" r="9"/><path d="M12 6v6l4 2"/>',
  image:'<rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="8" cy="8" r="1.5"/><path d="m3 17 5-5 4 4 4-6 5 7"/>',
  animation:'<rect x="3" y="5" width="18" height="14" rx="2"/><path d="m10 9 5 3-5 3Z"/>',
  other:'<path d="M14 3H6a1 1 0 0 0-1 1v16a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1V8Z"/><path d="M14 3v5h5"/>',
  video:'<rect x="3" y="5" width="14" height="14" rx="2"/><path d="m17 10 4-3v10l-4-3"/>',
  audio:'<path d="M9 18V5l11-2v13M9 8l11-2"/><ellipse cx="6" cy="18" rx="3" ry="3"/><ellipse cx="17" cy="16" rx="3" ry="3"/>',
  group:'<rect x="3" y="7" width="14" height="14" rx="2"/><path d="M7 3h14v14M8 12h4M10 10v4"/>',
  search:'<circle cx="10" cy="10" r="7"/><path d="m15 15 6 6"/>',
  list:'<path d="M9 5h12M9 12h12M9 19h12M3 5h1M3 12h1M3 19h1"/>',
  moon:'<path d="M20 15A9 9 0 0 1 9 4a9 9 0 1 0 11 11Z"/>',
  sun:'<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M2 12h2M20 12h2M5 5l1 1M18 18l1 1M5 19l1-1M18 6l1-1"/>'
};
const icon = key => `<svg viewBox="0 0 24 24" aria-hidden="true">${Object.hasOwn(icons, key) ? icons[key] : icons.other}</svg>`;
const labels = {library:"媒体库",roam:"漫游",browse:"漫游",authors:"发布者",manage:"标签","tag-review":"AI 标签整理",tasks:"任务",archives:"恢复",settings:"设置"};
const types = {image:"图片",animation:"动图",video:"视频",audio:"音频",group:"组"};
const S = {meta:null, items:[], total:0, selected:new Set(), spec:{}, page:0, sort:"newest", view:"grid", route:"library", key:"", detail:null, dirty:false, modalDirty:false, tasks:[], taskSignature:"", load:0, management:"tag", authorPage:0, archivePage:0};
const authorOrigins = [];
let replayingEdit = false;
let toastTimer, searchTimer, lastHash = location.hash, modalCleanup = null, modalSave = null, pollTimer, pollSettings;
function toast(message,error=false){
  const node=$('#toast');
  const parent=document.querySelector('#action-confirm[open]')||document.querySelector('#modal[open]')||[...document.querySelectorAll('dialog[open]')].at(-1)||document.body;
  if(node.parentElement!==parent)parent.append(node);
  clearTimeout(toastTimer);
  node.textContent=message;node.classList.toggle('error',error);node.hidden=false;
  toastTimer=setTimeout(()=>node.hidden=true,error?12000:4500);
}
document.addEventListener('close',e=>{
  const node=$('#toast');
  if(node && e.target.contains(node))document.body.append(node);
},true);
const pageId=(performance.getEntriesByType('navigation')[0]?.type==='reload'&&sessionStorage.getItem('mfm-page'))||crypto.randomUUID();
sessionStorage.setItem('mfm-page',pageId);
let reviewSession=null,remoteReviewBusy=false;
const reviewBusy=()=>Boolean(reviewSession?.locked||remoteReviewBusy);
const lockReason='标签整理正在使用标签库，请先保存或结束整理，再进行此操作。';
installButtonFeedback();
function updateReviewLink(){
  const link=$('#review-link');
  link.hidden=!reviewSession;
  if(reviewSession&&link.textContent!=='标签整理 · '+reviewSession.message)link.textContent='标签整理 · '+reviewSession.message;
  setTagWriteLock(reviewBusy()?lockReason:'',remoteReviewBusy&&!reviewSession?.locked);
}
function showTagReview(visible){
  $('#tag-review-root').hidden=!visible;
  reviewSession?.view.setVisible(visible);
}
function openTagReview(launch){
  if(reviewSession){navigate('tag-review');return;}
  if(remoteReviewBusy){explain(lockReason);return;}
  const session={id:crypto.randomUUID(),message:'生成中',locked:true};
  reviewSession=session;
  const root=$('#tag-review-root');
  updateReviewLink();
  navigate('tag-review');
  session.view=startTagReview(root,launch,{id:session.id,pageId,close(){
    reviewSession=null;root.replaceChildren();
    updateReviewLink();
    if(location.hash.startsWith('#tag-review'))navigate('manage');
  },notice(message,locked){
    if(reviewSession!==session)return;
    session.message=message;session.locked=locked;session.reviewing=locked;remoteReviewBusy=false;
    updateReviewLink();explain('AI 标签整理 · '+message);
  },onSaved(result){
    tagManager.remapSelection(result);
    api('/api/bootstrap').then(meta=>{
      S.meta=meta;
      if(S.route==='manage'&&!editor.active&&!S.dirty&&!S.modalDirty)tagManager.render();
    }).catch(e=>toast('标签已保存，刷新列表失败：'+e.message,true));
  }});
}
$('#review-link').onclick=()=>navigate('tag-review');
async function api(path, body, options={}) {
  const headers={"X-Library-Page":pageId,...(body===undefined?{}:{"Content-Type":"application/json","X-Library-Token":S.meta.token}),...options.headers};
  const response=await fetch(path,{cache:"no-store",...(body===undefined?{}:{method:"POST",body:JSON.stringify(body)}),...options,headers});
  return readResponse(response);
}
function size(value) { if (!value) return "—"; const u=["B","KB","MB","GB","TB"]; let i=0; while(value>=1024 && i<u.length-1){value/=1024;i++;} return `${value.toFixed(i>1?1:0)} ${u[i]}`; }
const lastRoamFailure = new Map();
function reportRoamFailure(phase,error) {
  if(error)toast(error.message||String(error),true);
  if (!S.meta?.token) return;
  const now=Date.now();
  if (now-(lastRoamFailure.get(phase)||0)<15000) return;
  lastRoamFailure.set(phase,now);
  api('/api/logs/event',{phase}).catch(()=>{});
}
const time = value => !value ? "—" : `${Math.floor(value/60)}:${String(Math.floor(value%60)).padStart(2,"0")}`;
const title = row => row.alias || row.original_name || '';
function navigationBusy(){return editor===importEditor?!importEditor.canSuspend:editor.busy;}
function clean() {
  if(navigationBusy())return false;
  return !(S.modalDirty || (S.dirty && editor!==importEditor)) || askConfirmation("还有未保存的修改，确定放弃吗？","放弃修改","未保存的修改");
}
function pageState() {return {hash:location.hash||'#library',scroll:window.scrollY,selected:[...S.selected],group:groupBrowser.id};}
async function navigate(route, spec={}, page=0, item=null, {themes=false, sort=S.sort}={}) {
  if(navigationBusy()){toast("请等待当前操作完成");return;}
  if (!await clean()) return false;
  if(route==='authors' && (S.route!=='authors' || (spec.author_id && spec.author_id!==S.spec.author_id))){
    if(S.route!=='authors')authorOrigins.length=0;
    const origin=pageState();
    if(authorOrigins.at(-1)?.hash!==origin.hash)authorOrigins.push(origin);
    if(authorOrigins.length>30)authorOrigins.shift();
  }
  S.dirty=false;S.modalDirty=false;
  const query=new URLSearchParams();
  if(Object.keys(spec).length) query.set("spec",JSON.stringify(spec));
  if(page) query.set("page",page);
  if(sort!=="newest") query.set("sort",sort);
  if(themes) query.set("themes","1");
  if(item) query.set("item",item);
  const hash=`#${route}${query.size?"?"+query:""}`;
  if(location.hash===hash) routePage(); else location.hash=hash;
}
async function backFromAuthor(){
  if(!await clean())return;
  S.dirty=false;S.modalDirty=false;
  let origin;
  do{origin=authorOrigins.pop();}while(origin?.hash===location.hash);
  S.authorReturn=origin||{hash:S.spec.author_id?'#authors':'#library',scroll:0,selected:[],group:null};
  location.hash=S.authorReturn.hash;
}
function collection(value) { navigate("library",value ? {collection:value} : {}); }
function empty(symbol,heading,body,action="") { return `<div class="empty-state"><span class="empty-symbol">${icon(symbol)}</span><h2>${esc(heading)}</h2><p>${esc(body)}</p>${action}</div>`; }
const buttonHelp={'export-config':'backupConfig','export-media':'exportMedia','export-json':'exportJSON',scan:'pathScan',similar:'similar','rebuild-thumbs':'thumbnails','config-import':'restoreConfig'};
function button(text,action,extra='') {const control=`<button type="button" class="button" data-action="${action}" ${extra}>${text}</button>`;return buttonHelp[action]?`<span class="feature-help">${control}${hint(text,buttonHelp[action])}</span>`:control;}
function staticHelp(){
  for(const [selector,label,key] of [['#filter-tags','包含标签','includeTags'],['#filter-exclude','排除标签','excludeTags'],['#filter-mode','匹配方式','tagMode'],['.collection-label','智能集合','smartCollection']]){
    const node=$(selector),container=node.closest('label')||node,first=container.firstChild;
    const text=document.createElement('span');text.className='help-label';text.textContent=first.textContent;
    text.insertAdjacentHTML('beforeend',hint(label,key));first.replaceWith(text);
  }
}
function applyTheme(theme) {
  try { localStorage.setItem("mfm-theme",theme); } catch {}
  $("#theme-toggle").setAttribute("aria-label",theme==="dark"?"切换浅色外观":"切换深色外观"); document.body.classList.toggle("dark",theme==="dark"); $("#theme-toggle").innerHTML=icon(theme==="dark"?"sun":"moon")+`<span class="nav-text">${theme==="dark"?"切换浅色外观":"切换深色外观"}</span>`; }
function renderNavigation() {
  $("#demo-badge").hidden = !S.meta.demo;
  $("#navigation").innerHTML=Object.entries(labels).filter(([key])=>key!=='browse'&&key!=='tag-review').map(([key,label])=>{
    const active=S.route===key||(key==='roam'&&S.route==='browse');
    return `<button class="nav-item ${active?"active":""}" data-route="${key}" title="${label}" ${active?'aria-current="page"':""}>${icon(key==="manage"?"tags":key==="roam"?"browse":key)}<span class="nav-text">${label}</span>${key==="library"?`<span class="nav-count">${Object.values(S.meta.stats).reduce((total,entry)=>total+entry.count,0)}</span>`:""}</button>`;
  }).join("");
  const builtins=[["favorites","我的收藏","favorite"],["recent","最近导入","recent"],["untagged","尚未分类","tags"],["unauthored","未标记发布者","authors"],["missing","文件待检索","archives"]];
  $("#collections").innerHTML=builtins.map(([key,label,symbol])=>`<button class="nav-item ${S.spec.collection===key?'active':''}" data-collection="${key}" title="${label}">${icon(symbol)}<span class="nav-text">${label}</span></button>`).join("")+S.meta.collections.map(row=>`<div class="nav-item"><button class="icon-button" data-saved="${row.id}" title="${esc(row.name)}">${icon("group")}</button><button class="nav-text collection-open" data-saved="${row.id}">${esc(row.name)}</button><button class="icon-button collection-delete" data-delete-collection="${row.id}" title="删除集合" aria-label="删除${esc(row.name)}">×</button></div>`).join("");
  const stats=Object.values(S.meta.stats);$("#storage-info").textContent=`${stats.reduce((n,v)=>n+v.count,0)} 份媒体 · 原始大小 ${size(stats.reduce((n,v)=>n+v.size,0))}`;
  renderDiskUsage(S.meta.disk_usage);
}
function renderDiskUsage(usage) {
  let label = '正在统计磁盘占用…';
  if (usage) {
    if (usage.bytes == null) label = '磁盘占用暂不可用';
    else {
      const amount = usage.bytes === 0 ? '0 B' : size(usage.bytes);
      label = usage.unknown
        ? `已统计占用 ${amount} · ${usage.unknown} 项${usage.scanning ? '待统计' : '未知'}`
        : `磁盘占用 ${amount}`;
    }
  }
  const node = $('#disk-usage');
  if (node.textContent !== label) node.textContent = label;
}
function options(rows,first="不限") {return `<option value="">${first}</option>`+rows.map(r=>`<option value="${r.id}">${esc(r.name)}</option>`).join("");}
function syncFilters() {
  const searchInput=$("#search"), nextKeyword=S.spec.keyword||"";
  if(searchInput.value!==nextKeyword)searchInput.value=nextKeyword;
  $("#filter-tags").innerHTML=$("#filter-exclude").innerHTML=S.meta.tags.map(t=>`<option value="${t.id}">${esc(t.category_name?`${t.category_name} / ${t.name}`:t.name)}</option>`).join("");
  $("#filter-author").innerHTML=options(S.meta.authors,"所有发布者");$("#filter-platform").innerHTML=options(S.meta.platforms,"所有平台");
  const fields={"filter-mode":"tag_mode","filter-author":"author_id","filter-platform":"platform_id","filter-orientation":"orientation","filter-width":"min_width","filter-height":"min_height","filter-min-size":"min_size","filter-max-size":"max_size","filter-min-duration":"min_duration","filter-max-duration":"max_duration"};
  for(const [id,key] of Object.entries(fields)) $("#"+id).value=(S.spec[key] && key.endsWith("size")?S.spec[key]/1048576:S.spec[key]) || (key==="tag_mode"?"all":"");
  for(const [id,key] of [["filter-tags","tag_ids"],["filter-exclude","exclude_tag_ids"]]) for(const option of $("#"+id).options) option.selected=(S.spec[key]||[]).includes(Number(option.value));
  $("#sort").value=S.sort;
  const count=Object.entries(S.spec).filter(([k,v])=>k!=="keyword" && k!=="media_type" && v && (!Array.isArray(v)||v.length)).length;
  $("#filter-count").textContent=count?`(${count})`:"";
  syncRoamGridActions();
  enhanceControls();
}
function syncRoamGridActions() {
  const browsing=S.route==='browse';
  $('#roam-grid-actions').hidden=!browsing;
  for(const control of $$('[data-browse-only]')) control.hidden=!browsing;

}
function filterChanged() {
  const input=$("#search");
  if(document.activeElement===input)S.searchFocus={start:input.selectionStart,end:input.selectionEnd};
  const spec={...S.spec, keyword:input.value.trim()};
  const fields={"filter-mode":"tag_mode","filter-author":"author_id","filter-platform":"platform_id","filter-orientation":"orientation","filter-width":"min_width","filter-height":"min_height","filter-min-size":"min_size","filter-max-size":"max_size","filter-min-duration":"min_duration","filter-max-duration":"max_duration"};
  for(const [id,key] of Object.entries(fields)) { let value=$("#"+id).value; if(!["tag_mode","orientation"].includes(key)) value=value ? Number(value)*(key.endsWith("size")?1048576:1):null; if(value!==null && value!=="" && value!=="all")spec[key]=value;else delete spec[key]; }
  for(const [id,key] of [["filter-tags","tag_ids"],["filter-exclude","exclude_tag_ids"]]) {const v=[...$("#"+id).selectedOptions].map(o=>Number(o.value));if(v.length)spec[key]=v;else delete spec[key];}
  if(!spec.keyword)delete spec.keyword;
  navigate(S.route,spec);
}
async function leaveEditor(discard){
  try{
    if(editor===importEditor){importEditor.suspend();editor=ordinaryEditor;}
    else await editor.hide(discard);
    $('#editor-page').hidden=true;
    return true;
  }
  catch(error){
    S.dirty=true;
    location.replace(lastHash);
    toast(error.message,true);
    return false;
  }
}
async function routePage() {
  if(!S.meta)return;
  if(S.route==='settings')await settingsWrites;
  const requestedHash = location.hash;
  if(requestedHash.startsWith('#tag-review')&&!reviewSession){location.replace('#manage');return;}
  const batchTagRoute=requestedHash.startsWith('#batch-ai?');
  if(batchTagRoute || requestedHash.startsWith('#edit?')){
    const params=new URLSearchParams(requestedHash.split('?')[1]);
    if(reviewBusy()&&!params.has('author')&&!params.has('new-author')){
      explain(lockReason);location.replace(lastHash.startsWith('#edit')||lastHash.startsWith('#batch-ai')?'#manage':lastHash||'#manage');return;
    }
    if(!batchTagRoute && params.get('tool')==='ai-selection'){
      location.replace('#batch-ai?'+new URLSearchParams({ids:params.get('ids')||''}));
      return;
    }
    if(editor.active&&lastHash===location.hash)return;
    if(params.has('upload') && editor!==importEditor && editor.active){
      toast('请先结束当前编辑，再返回导入。');location.replace(lastHash);return;
    }
    if(!await clean()){location.replace(lastHash);return;}
    if(editor.active&&!await leaveEditor(true))return;
    S.dirty=false;S.modalDirty=false;lastHash=location.hash;
    editor=batchTagRoute?batchTagger:params.has('upload')?importEditor:ordinaryEditor;
    if(!batchTagRoute){$('#editor-page').replaceChildren(editor===importEditor?importHost:ordinaryHost);$('#editor-page').hidden=false;}
    S.load++;
    roamHome.leave();reader.close(false);clearCardPreviews();closeDetail(false);closeModal(false);groupBrowser.close();authorBrowser.hide();
    showTagReview(false);$('#library-view').hidden=true;$('#roam-home').hidden=true;$('#other-view').hidden=true;$('#selection-bar').hidden=true;
    document.body.dataset.page=batchTagRoute?'batch-ai':'edit';document.body.classList.remove('browsing');
    $('#crumb').textContent=$('#page-title').textContent=batchTagRoute?'批量 AI 打标':'编辑';
    window.scrollTo(0,0);
    try{
      await editor.open(params);
    }catch(error){
      if(location.hash!==requestedHash)return;
      if(editor===importEditor && importEditor.active)importEditor.suspend();
      else await editor.hide(false);
      editor=ordinaryEditor;
      $('#editor-page').hidden=true;
      S.dirty=false;
      S.key='';
      S.editorReturn=S.editorOrigin;
      location.replace(S.editorOrigin?.hash||'#library');
      toast(error.message,true);
    }
    return;
  }
  if(editor.active){
    if(!await clean()){location.replace(lastHash);return;}
    if(!S.editorReturn && requestedHash===S.editorOrigin?.hash)S.editorReturn=S.editorOrigin;
    if(!await leaveEditor(!S.editorSaved))return;
    S.dirty=false;$('#editor-page').hidden=true;S.editorSaved=false;S.key='';
  }
  if(editor===importEditor && !importEditor.active){editor=ordinaryEditor;$('#editor-page').hidden=true;}
  if((S.dirty||S.modalDirty) && !await clean()){location.replace(lastHash);return;}
  S.dirty=false;S.modalDirty=false;lastHash=location.hash;
  const [route,query=""]=(location.hash.slice(1)||"library").split("?");
  const params=new URLSearchParams(query);let spec={};
  try{spec=JSON.parse(params.get("spec")||"{}");if(!spec||typeof spec!=="object"||Array.isArray(spec))spec={};}catch(error){toast('筛选链接无效：'+error.message,true);}
  const themes=route==='roam' && params.get('themes')==='1';
  const key=route+"|"+JSON.stringify(spec)+"|"+(params.get("page")||0)+"|"+(params.get("sort")||"newest")+"|"+themes;
  const item=Number(params.get("item"));
  if(S.key===key){
    if(!item)closeDetail(false);
    await restorePageState(item);
    return;
  }
  // Library and roaming share the same query. Reuse its current page while the
  // server validates it, so switching layouts can paint from cached thumbnails.
  const sharedPage=(route==='browse' && S.route==='library') || (route==='library' && S.route==='browse');
  roamHome.leave();reader.close(false);clearCardPreviews();closeDetail(false);closeModal(false);document.body.classList.remove("browsing");
  S.load++;
  S.route=Object.hasOwn(labels,route)?route:"library";S.spec=spec;S.page=Math.max(0,parseInt(params.get("page"))||0);S.sort=params.get("sort")||"newest";S.key=key;S.selected.clear();updateSelection();
  if(themes&&!spec.mode)spec.mode='themes';
  $("#crumb").textContent=labels[S.route];$("#page-title").textContent=labels[S.route];
  const library=["library","browse"].includes(S.route), roaming=S.route==='roam';
  $("#library-view").hidden=!library;$("#roam-home").hidden=!roaming;$("#other-view").hidden=library||roaming||route==='tag-review';
  showTagReview(route==='tag-review');
  if(S.route==='browse')$("#page-title").textContent='全部作品';

  document.body.dataset.page=S.route;
  if(S.route!=='authors')authorBrowser.hide();
  renderNavigation();
  if(library){syncFilters();await loadMedia(true,sharedPage);if(S.route==='browse')await roamHome.resumePending();}
  else if(roaming){await roamHome.render(S.spec,S.page,reader.position());await roamHome.resumePending();}
  else if(route!=='tag-review')await renderOther();
  if(S.key!==key)return;
  if(S.searchFocus && library && [document.body,$("#search")].includes(document.activeElement)){const input=$("#search");input.focus({preventScroll:true});input.setSelectionRange(S.searchFocus.start,S.searchFocus.end);}
  S.searchFocus=null;
  await restorePageState(item);
}
async function restorePageState(item){
  const saved=S.editorReturn||S.authorReturn;
  S.editorReturn=null;S.authorReturn=null;
  if(saved?.group)await groupBrowser.open(await api("/api/detail?id="+saved.group), {resume:true});
  if(item)await openDetail(item);
  if(saved){
    S.selected=new Set(saved.selected);updateSelection();
    requestAnimationFrame(()=>window.scrollTo(0,saved.scroll));
  }
}
const searchMatchLabels = {notes:"个人备注", description:"作品简介", url:"来源网址",
  link_alias:"链接名称", alias:"显示别名", original_name:"文件名"};

function searchMatchMarkup(hit) {
  if (!hit) return "";
  const source = hit.member ? `组内：${hit.member} · ` : hit.member === "" ? "组内作品 · " : "";
  return `<div class="card-search-match"><span class="search-match-source">${esc(source + searchMatchLabels[hit.field])}</span><span>${esc(hit.before)}<mark>${esc(hit.match)}</mark>${esc(hit.after)}</span></div>`;
}

function card(row) {
  const mid=row.id, kind=row.media_type;
  const accessibleName=esc(title(row) || `作品 ${mid}`);
  const group=row.group;
  const roaming = S.route === "browse";
  const montage = group?.previews.length ? `<span class="group-montage" data-count="${group.previews.length}">${group.previews.map(id=>`<span><img src="/thumb/${id}" loading="lazy" alt=""></span>`).join("")}</span>` : "";
  const groupCount = group && !roaming ? `<span class="group-count">${group.member_count} 项</span>` : "";
  const preview=`/thumb/${mid}`;
  const poster = roaming && ['image','video'].includes(kind);
  const dimensions = roaming && row.width > 0 && row.height > 0 ? `width="${Number(row.width)}" height="${Number(row.height)}"` : '';
  const previewButton = `<button class="card-preview" data-open="${mid}" aria-label="查看${accessibleName}"><span class="placeholder">${icon(kind)}</span>${group?montage+groupCount:!row.missing?`<img src="${preview}" ${dimensions} ${poster ? `data-roam-poster="${mid}"` : ''} loading="lazy" decoding="async" alt="">`:''}<span class="card-type">${icon(kind)}${types[kind]||"文件"}${kind==='audio'&&row.duration?' · '+time(row.duration):''}</span>${row.missing?'<span class="card-missing">文件待检索</span>':''}</button>`;
  return `<article class="media-card ${S.selected.has(mid)?'selected':''}" data-id="${mid}"><input class="card-check" type="checkbox" data-select="${mid}" aria-label="选择${accessibleName}" ${S.selected.has(mid)?'checked':''}><button class="icon-button card-favorite ${row.favorite?'on':''}" data-favorite="${mid}" aria-label="${row.favorite?'取消收藏':'收藏'}${accessibleName}" aria-pressed="${!!row.favorite}">${icon('favorite')}</button>${roaming ? `<div class="roam-preview-box">${previewButton}</div>` : previewButton}<div class="card-info"><button class="card-name" data-open="${mid}" aria-label="查看${accessibleName}" title="${esc(title(row))}">${esc(title(row))}</button><div class="card-meta"><span class="card-author">${esc((row.authors||[]).map(a=>a.name).join("、")||"未标记发布者")}</span><span>${group?size(group.total_size):row.width?`${row.width} × ${row.height}`:size(row.file_size)}</span></div>${searchMatchMarkup(row.search_match)}</div></article>`;
}
let stopCardPreviews = null;
function clearCardPreviews() {
  stopCardPreviews?.();
  stopCardPreviews = null;
}
function renderCards(grid, markup) {
  clearCardPreviews();
  grid.innerHTML = markup;
  if (S.route === 'browse') {
    const stopPosters = upgradeRoamingPosters(grid,reportRoamFailure);
    const stopPlayback = observeRoaming(grid, {api, title, icon, fail:error=>toast(error.message,true), prefs:S.meta.settings,
      findRow:id => S.items.find(row => row.id === id)});
    stopCardPreviews = () => { stopPosters(); stopPlayback(); };
  }
}
function gridMarkup() {
  if (S.items.length) return S.items.map(card).join("");
  const filtered = Object.keys(S.spec).length;
  return empty("image", filtered ? "没有匹配结果" : "媒体库为空", filtered ? "请调整搜索或筛选条件。" : "导入图片、动图、视频或音频。", button(filtered ? "清除筛选" : "导入媒体", filtered ? "clear-filters" : "import"));
}
async function loadMedia(preserve=true, sharedPage=false, validateOnly=false) {
  const load=++S.load;const scroll=window.scrollY;
  const grid=$("#media-grid");grid.setAttribute("aria-busy","true");
  if(!preserve||!S.items.length){clearCardPreviews();grid.innerHTML=Array.from({length:8},()=>'<div class="skeleton"></div>').join("");}
  try {
    const query=new URLSearchParams({spec:JSON.stringify(S.spec),offset:S.page*60,sort:S.sort});
    grid.className="media-grid"+(S.view==="list"?" list":S.route==="browse"?" roam":"");
    const queryKey=query.toString();
    let painted;
    if((sharedPage || validateOnly) && S.gridQuery===queryKey && S.items.length){
      painted=gridMarkup();
      if(sharedPage){
        document.body.classList.toggle('browsing',S.route==='browse');
        renderCards(grid,painted);
        grid.removeAttribute('aria-busy');
      }
    }
    const data=await api("/api/media?"+query);
    if(load!==S.load || !['library','browse'].includes(document.body.dataset.page))return;
    S.gridQuery=queryKey;
    S.items=data.items;S.total=data.total;S.selected=new Set([...S.selected].filter(id=>S.items.some(r=>r.id===id)));
    if(S.page>0 && !data.items.length && data.total){navigate(S.route,S.spec,Math.ceil(data.total/60)-1);return;}
    const stats=S.meta.stats;$("#type-tabs").innerHTML=[["","全部"],...Object.entries(types)].map(([key,label])=>`<button class="type-tab ${(S.spec.media_type||'')===key?'active':''}" data-type="${key}" aria-pressed="${(S.spec.media_type||'')===key}">${label}<small>${key?(stats[key]?.count||0):Object.values(stats).reduce((a,v)=>a+v.count,0)}</small></button>`).join("");
    const special={favorites:"我的收藏",recent:"最近导入",untagged:"尚未分类",unauthored:"未标记发布者",missing:"文件待检索"};
    if(special[S.spec.collection])$("#page-title").textContent=special[S.spec.collection];
    $("#result-count").textContent=`共 ${S.total.toLocaleString()} 项${S.total?` · 第 ${S.page*60+1}–${S.page*60+S.items.length} 项`:""}`;
    document.body.classList.toggle('browsing',S.route==='browse');
    const markup=gridMarkup();
    if(markup!==painted)renderCards(grid,markup);
    $("#pagination").innerHTML=pagination(S.page, Math.ceil(S.total/60), 'data-action="media-page"', '媒体');
    const author=S.meta.authors.find(a=>a.id===S.spec.author_id);$("#author-profile").hidden=!author;
    if(author)$("#author-profile").innerHTML=`<div class="author-profile"><div class="avatar">${esc(author.name[0])}</div><div><h3>${esc(author.name)}</h3><p>${esc(author.introduction||"还没有发布者介绍")}</p>${button("编辑资料","edit-author",`data-id="${author.id}"`)}</div></div>`;
    updateSelection();if(preserve)window.scrollTo(0,scroll);
  } catch(error){if(load===S.load){clearCardPreviews();grid.innerHTML=empty("library","暂时无法载入",error.message,button("重新加载","refresh"));$("#result-count").textContent="载入失败";toast(error.message,true);}}
  finally{if(load===S.load)grid.removeAttribute("aria-busy");}
}
function updateSelection() {
  const count=S.selected.size;$("#selection-bar").hidden=!count;$("#selection-count").textContent=`已选 ${count} 项`;
  $("#select-all").checked=!!S.items.length&&count===S.items.length;$("#select-all").indeterminate=!!count&&count<S.items.length;
  $("#group-selected").disabled=$("#add-to-group").disabled=S.items.some(r=>S.selected.has(r.id)&&r.media_type==="group");
  for(const card of $$(".media-card",$("#media-grid"))){const selected=S.selected.has(Number(card.dataset.id));card.classList.toggle("selected",selected);$(".card-check",card).checked=selected;}
}
function select(id,shift=false){if(shift&&S.lastSelected){const a=S.items.findIndex(r=>r.id===S.lastSelected),b=S.items.findIndex(r=>r.id===id);for(const row of S.items.slice(Math.min(a,b),Math.max(a,b)+1))S.selected.add(row.id);}else if(S.selected.has(id))S.selected.delete(id);else S.selected.add(id);S.lastSelected=id;updateSelection();}
async function refreshed(message="已保存") {
  S.meta=await api("/api/bootstrap");
  renderNavigation();

  if(["library","browse"].includes(S.route)){syncFilters();await loadMedia();}
  else if(S.route==='roam'){if(!reader.active)await roamHome.render(S.spec,S.page,reader.position());}
  else await renderOther();
  if(message)toast(message);
}
function openItem(id){return navigate(S.route,S.spec,S.page,id);}
function adjacentDetailId(direction) {
  const ids = groupBrowser.id ? groupBrowser.visibleMemberIds : S.items.map(row => row.id);
  const index = ids.indexOf(S.detail?.id);
  return index >= 0 ? ids[index + direction] : undefined;
}
let detailRequest = 0;
async function closeDetail(guard=true){
  if(guard&&!await clean())return false;
  detailRequest++;
  if($('#lightbox').open)$('#lightbox').close();
  closeControls();groupBrowser.close();$("#detail").close();$("#detail-content").innerHTML="";S.detail=null;S.dirty=false;return true;
}
async function openDetail(id,forceInfo=false){
  const request=++detailRequest;
  if(S.detail?.id===id&&!forceInfo)return;
  const row=await api("/api/detail?id="+id);
  if(request!==detailRequest)return;
  S.detail=row;
  if(row.media_type==="group"&&!forceInfo){$("#detail").close();$("#detail-content").innerHTML="";S.dirty=false;await groupBrowser.open(row);return;}
  let preview=row.missing?`<div class="empty-state"><h3>文件不在原位置</h3>${button("重新检索路径","scan")}</div>`:previewMarkup(row,`/media/${id}`,esc(title(row))) || (row.media_type==="group"?`<div class="empty-state"><span class="empty-symbol">${icon("group")}</span><h3>${row.member_count} 个组成员</h3></div>`:`<div class="empty-state">${icon("other")}</div>`);
  const lossy = row.lossy_size > 0 && !row.lossy_pending;
  const revealFolder = button("打开所在文件夹", "reveal-file");
  $("#detail-content").innerHTML=`<div class="detail-header"><span>媒体详情</span><div><button class="icon-button" data-action="detail-prev" data-page-step="-1" aria-label="上一项">←</button><button class="icon-button" data-action="detail-next" data-page-step="1" aria-label="下一项">→</button><button class="icon-button" data-action="detail-close" aria-label="关闭详情">×</button></div></div><div class="detail-preview">${preview}</div><div class="detail-body"><h2>${esc(title(row))}</h2><div class="detail-actions detail-main-actions"><button class="button" data-favorite="${id}">${row.favorite?'★ 已收藏':'☆ 收藏'}</button>${button("编辑媒体","edit-detail")}${row.media_type!=="group"?`<a class="button" href="/media/${id}?download=1">${lossy ? "下载已压缩文件" : "下载原文件"}</a>${revealFolder}${button("重命名","rename")}${button("设置封面","cover")}`:revealFolder+button("重命名组","rename-group")}</div><h3>发布者</h3>${row.authors.map(a=>`<button class="tag-chip" data-author="${a.id}">${esc(a.name)}</button>`).join("")||'<p class="hint">尚未标记发布者</p>'}<h3>标签</h3>${row.tags.map(t=>`<button class="tag-chip" data-tag="${t.id}">${tagMark(t,esc)}${esc(t.name)}${t.auto?' · 继承':''}</button>`).join("")||'<p class="hint">尚未标记标签。</p>'}<h3>作品简介</h3><p class="description-text">${esc(row.description||"暂无简介")}</p><h3>来源链接</h3>${linkList(row.links,esc)||'<p class="hint">暂无链接</p>'}<dl class="detail-meta"><div><dt>分辨率</dt><dd>${row.width?`${row.width} × ${row.height}`:'—'}</dd></div><div><dt>${row.group?'成员文件总大小':lossy?'原始文件大小':'文件大小'}</dt><dd>${size(row.group?row.group.total_size:row.file_size)}</dd></div><div><dt>上传时间</dt><dd>${esc(publishedText(row.published_at))}</dd></div><div><dt>导入日期</dt><dd>${esc(row.imported_at?.slice(0,10))}</dd></div><div><dt>时长</dt><dd>${time(row.duration)}</dd></div><div><dt>原始名称</dt><dd>${esc(row.original_name)}</dd></div><div><dt>文件状态</dt><dd>${row.missing?'等待重新定位':lossy?'已进行有损压缩':'已记录'}</dd></div></dl><label class="field">显示别名<input id="detail-alias" value="${esc(row.alias||'')}" placeholder="填写显示别名" maxlength="300"></label><label class="field">备注<textarea id="detail-notes" placeholder="填写备注">${esc(row.notes||'')}</textarea></label>${row.media_type==="group"?'<p class="hint">组成员和阅读方式在组浏览页中管理。</p>':row.formats.length?`<div class="section-heading"><h3>${playbackKind(row)==="video"?"转换 / 提取音频":"格式转换"}</h3></div><div class="detail-actions"><select id="convert-format" aria-label="转换格式">${[...new Set([...row.formats,...(playbackKind(row)==='video'?['mp3','wav','flac']:[])])].map(f=>`<option>${esc(f)}</option>`).join('')}</select>${button("转换并下载","convert")}</div>${row.media_type==="animation" && playbackKind(row)==="image"?'<p class="hint">转换为静态图片格式时，仅导出第一帧。</p>':playbackKind(row)!=="image"?'<p class="hint">浏览器不支持此格式时，可下载文件或转换格式。</p>':''}`:''}</div><div class="detail-bottom">${button("移除","remove-detail",'class="danger-text"')}${button("保存备注与别名","save-detail")}</div>`;
  if(row.media_type==='group')$("#detail-content .detail-actions").insertAdjacentHTML('beforebegin', `<p class="disk-folder"><strong>库内文件夹</strong>　${row.disk_folder ? esc(row.disk_folder) : '等待路径检索整理'}</p>`);
  const detailPreview = $("#detail-content .detail-preview");
  if (S.route === 'browse' || reader.active) {
    const player = detailPreview.querySelector('audio,video');
    if (player) player.loop = S.meta.settings.roam_media_loop;
  } else {
    addPlaybackOptions(detailPreview,error=>toast(error.message,true));
  }
  for (const control of $$('.detail-header [data-page-step]')) {
    control.hidden = reader.active;
    control.disabled = !adjacentDetailId(Number(control.dataset.pageStep));
  }
  if(!$("#detail").open)$("#detail").showModal();
  $("#detail-alias").oninput=$("#detail-notes").oninput=()=>S.dirty=true;
}
async function closeModal(guard=true){if(guard&&editor.busy)return false;if(guard&&S.modalDirty&&!await askConfirmation('还有未保存的修改，确定放弃吗？','放弃修改','未保存的修改'))return false;closeControls();$("#modal").close();S.modalDirty=false;if(modalCleanup){modalCleanup();modalCleanup=null;}return true;}
function modal(heading,body,onSave,submit="保存",cleanup=null,explanation=null){if(editor.busy||($('#modal').open&&S.modalDirty))return false;closeModal(false);$("#modal-title").textContent=heading;if(explanation)$("#modal-title").insertAdjacentHTML("beforeend",hint(heading,explanation.topic,explanation.text));$("#modal-body").innerHTML=body;$("#modal-error").textContent="";$("#modal-submit").textContent=submit;$("#modal-submit").hidden=!onSave;$("#modal-submit").disabled=false;$("#modal-cancel").textContent="取消";modalSave=onSave;modalCleanup=cleanup;$("#modal").showModal();return true;}
async function batchEdit(mids){if(mids.length)openEditor({ids:mids.join(',')});}
function openEditor(values, confirmed=false){
  return openDraftPage('edit',values,confirmed);
}
async function openDraftPage(page,values,confirmed=false){
  if(reviewBusy()&&!values.author&&!values['new-author']){explain(lockReason);return false;}
  if(!confirmed&&!await clean())return;
  if(!editor.active||!S.editorOrigin)S.editorOrigin=pageState();
  sessionStorage.setItem('mfm-editor-origin',JSON.stringify(S.editorOrigin));
  S.dirty=false;S.modalDirty=false;
  location.hash='#'+page+'?'+new URLSearchParams(values);
  return true;
}
function editorOrigin(tagMap={},authorMap={}){
  const origin=S.editorOrigin||JSON.parse(sessionStorage.getItem('mfm-editor-origin')||'null')||{hash:'#library',scroll:0,selected:[]};
  if(Object.keys(tagMap).length||Object.keys(authorMap).length){
    const [route,query='']=origin.hash.split('?'),params=new URLSearchParams(query);
    let spec={};try{const value=JSON.parse(params.get('spec')||'{}');if(value&&typeof value==='object'&&!Array.isArray(value))spec=value;}catch{}
    for(const field of ['tag_ids','exclude_tag_ids'])if(Array.isArray(spec[field]))spec[field]=[...new Set(spec[field].map(id=>Object.hasOwn(tagMap,id)?tagMap[id]:id).filter(id=>id!=null))];
    if(Object.hasOwn(authorMap,spec.author_id))spec.author_id=authorMap[spec.author_id];
    if(params.has('spec'))params.set('spec',JSON.stringify(spec));
    origin.hash=route+(params.size?'?'+params:'');
  }
  return origin;
}
async function finishEditor(saved,tagMap={},authorMap={},saveMessage=''){
  if(!saved&&(S.dirty||S.modalDirty)&&!await clean())return;
  S.dirty=false;S.modalDirty=false;S.editorSaved=saved&&editor.active;
  if(!editor.active)S.key='';
  const origin=editorOrigin(tagMap,authorMap);
  S.editorReturn=origin;
  if(saved){
    try{S.meta=await api('/api/bootstrap');toast(saveMessage||'已保存');}
    catch(error){toast('已保存，刷新媒体库失败：'+error.message,true);}
  }
  location.hash=/^#(?:edit|batch-ai)\?/.test(origin.hash)?'#library':origin.hash;
}
async function favorite(mid){
  const row=(reader.active&&S.detail?.id===mid?S.detail:S.items.find(r=>r.id===mid))||S.detail||await api("/api/detail?id="+mid);
  const value=!row.favorite;
  await api('/api/annotations',{ids:[mid],favorite:value});
  if(reader.active)reader.syncFavorite(mid,value);
  if(S.detail?.id===mid){S.detail=null;await openDetail(mid);}
  await refreshed(value?'已加入收藏':'已取消收藏');
}
function groupSelected(){const mids=[...S.selected];modal("新建组",`<p class="hint">已选择 ${mids.length} 项。成员按当前选择顺序排列，现有标记会保留；已在其他组中的成员将移动到新组。</p><label class="field">组名称<input id="group-name" required maxlength="300" placeholder="给这组收藏起个名字"></label>`,async()=>{const result=await api("/api/group",{name:$("#group-name").value,ids:mids});S.modalDirty=false;closeModal(false);S.selected.clear();await refreshed("已创建组");openItem(result.id);},"创建组");}
async function addSelectedToGroup(){
  let selected=null, request=0, timer;
  const mids=[...S.selected];
  modal(`将 ${mids.length} 项加入组`,'<div data-ui-filter><input id="group-search" type="search" placeholder="输入组名称查找" aria-label="查找目标组"></div><div id="group-results" class="group-picker-results"></div>',async()=>{
    if(!selected)throw new Error("请选择目标组");
    await api('/api/group/add',{id:selected,ids:mids});S.modalDirty=false;closeModal(false);S.selected.clear();await refreshed('已加入组');
  },'加入组');
  async function results(){const revision=++request;const data=await api('/api/groups?'+new URLSearchParams({keyword:$('#group-search').value}));if(revision!==request||!$('#group-results'))return;$('#group-results').innerHTML=data.items.map(row=>`<label><input type="radio" name="target-group" value="${row.id}">${esc(title(row))}<span class="muted">${row.group.member_count} 项</span></label>`).join('')||'<p class="hint">没有匹配的组，请先新建组。</p>';}
  $('#group-search').oninput=()=>{clearTimeout(timer);timer=setTimeout(()=>results().catch(e=>toast(e.message,true)),200);};
  $('#group-results').onchange=event=>{selected=Number(event.target.value);S.modalDirty=true;};
  await results();
}
function remove(mids) {
  const selected = new Set(mids);
  const includesGroup = [S.detail, ...S.items].some(row => row?.media_type === 'group' && selected.has(row.id));
  const trash = includesGroup ? '' : '<option value="trash">媒体文件送入系统回收站</option>';
  const hint = includesGroup ? '所选项包含组。移除组会释放成员，组内的媒体文件会保留。'
    : '送入回收站后，可在系统回收站还原文件。工具会检查回到原位置的文件，并恢复媒体记录。';
  modal('移除所选媒体', `<p class="hint">将移除 ${mids.length} 项记录，并保存可恢复的标记与关系。</p>
    <label class="field">处理方式<select id="remove-mode">${trash}<option value="record">仅移除记录，保留媒体文件</option></select></label>
    <p class="hint">${hint}</p>`, async () => {
    await api('/api/remove', {ids:mids, trash:$('#remove-mode').value === 'trash'});
    S.modalDirty = false;
    closeModal(false);
    closeDetail(false);
    navigate(S.route, S.spec, S.page);
    S.selected.clear();
    await refreshed('已移除，恢复信息已保留');
  }, '确认移除');
}
function importDialog(){if(reviewBusy()){explain(lockReason);return;}modal("导入媒体",`<p class="hint">文件会复制到本地媒体库，通过内容指纹避免重复。浏览器会保留源文件。</p><div class="import-choices"><button type="button" class="import-choice" data-action="pick-files">${icon("image")}选择媒体文件<small>图片 · 动图 · 视频 · 音频</small></button><button type="button" class="import-choice" data-action="pick-folder">${icon("group")}选择整个文件夹<small>保留目录名称用于识别标记</small></button></div><p class="hint">也可以将文件直接拖入页面。导入前可检查、修改文件夹中的发布者、平台和标签。</p>`,null);}
let incomingFiles=Promise.resolve();
function upload(files,config=false){
  const batch=Array.from(files);
  const receive=incomingFiles.then(()=>receiveFiles(batch,config));
  incomingFiles=receive.catch(()=>{});
  return receive;
}
async function receiveFiles(files,config){
  if(reviewBusy()){explain(lockReason);return;}
  if(!files.length)return;
  if(editor.busy||document.querySelector('#action-confirm'))throw new Error('请等待当前操作完成后再选择文件。');
  if((config||!editor.active||S.modalDirty)&&!await clean())return;
  S.modalDirty=false;
  let uid;
  const controller=new AbortController();
  const {signal}=controller;
  const discard=()=>api('/api/upload/discard',{upload_id:uid}).catch(e=>toast(e.message,true));
  modal("正在接收文件",'<p class="hint">文件正在复制到临时区，尚未写入媒体库。</p><p id="upload-name"></p><progress id="upload-progress" max="100" value="0"></progress>',null,"",()=>{controller.abort();if(uid)discard();});
  try{
    // Always receive the batch ID so cancellation during startup can release it.
    uid=(await api('/api/upload/start',{})).upload_id;
    if(signal.aborted){await discard();return;}
    for(let index=0;index<files.length;index++){
      const file=files[index];$("#upload-name").textContent=`${index+1} / ${files.length} · ${file.name}`;
      const response=await fetch('/api/upload/file?'+new URLSearchParams({id:uid,name:file.webkitRelativePath||file.name}),{method:'POST',headers:{'X-Library-Token':S.meta.token,'Content-Type':'application/octet-stream'},body:file,signal});
      if(signal.aborted)return;
      if(!response.ok)await readResponse(response);$("#upload-progress").value=(index+1)*100/files.length;
    }
    const preview=await api(config?'/api/config/inspect':'/api/upload/preview',{upload_id:uid,queue:!config},{signal});
    if(signal.aborted)return;
    if(config){
      modalCleanup=null;
      modal("检查并恢复配置",`<p class="hint">当前库共 ${Object.values(S.meta.stats).reduce((n,v)=>n+v.count,0)} 条媒体记录。覆盖恢复会先备份数据库、设置与缩略图。配置包不包含原媒体。</p><pre class="config-info">${esc(JSON.stringify(preview,null,2))}</pre><label class="field">恢复方式<select id="config-mode"><option value="merge">合并到当前媒体库</option><option value="replace">覆盖当前媒体库（自动备份）</option></select></label>`,async()=>{const mode=$("#config-mode").value;if(mode==='replace'&&!await askConfirmation("确认用此配置包覆盖当前媒体库？系统将先备份当前库、设置和缩略图。"))return;await api("/api/config/import",{upload_id:uid,mode});modalCleanup=null;S.modalDirty=false;closeModal(false);navigate("tasks");await pollTasks();},"开始恢复",()=>api("/api/upload/discard",{upload_id:uid}).catch(e=>toast(e.message,true)));return;}
    if(!preview.total)throw new Error('没有可导入的媒体');
    modalCleanup=null;S.modalDirty=false;closeModal(false);
    if(importEditor.active)importEditor.add([{id:uid,name:files[0].name}]);
    else if(editor.active)toast('已暂存，结束当前编辑后处理导入。');
    else if(await openEditor({upload:uid},true))await routePage();
  }catch(error){if(!signal.aborted){modalCleanup=null;closeModal(false);if(uid)await discard();toast(error.message,true);}}
}
async function renderOther(){
  const view=$('#other-view');
  if(S.route==='authors'){
    await authorBrowser.render({spec:S.spec,page:S.page});
  }else if(S.route==='manage'){
    tagManager.render();
  }else if(S.route==='tasks')renderTasks();
  else if(S.route==='archives'){
    const page = S.archivePage;
    const data = await api('/api/archives?offset=' + page * 60);
    if (S.route !== 'archives' || S.archivePage !== page) return;
    const pages = Math.ceil(data.total / 60);
    if (page > Math.max(0, pages - 1)) { S.archivePage = Math.max(0, pages - 1); return renderOther(); }
    view.innerHTML=`<div class="panel"><h3>记录恢复 ${hint("记录恢复","recovery")}</h3>${data.items.map(r=>`<div class="archive-row"><div class="row-main"><h3>${esc(r.name)}</h3><p>${esc(r.created_at)} · ${r.file_trashed?'文件已送入系统回收站':'仅移除记录，媒体文件保留'}</p></div>${button('恢复记录','restore',`data-id="${r.id}"`)}</div>`).join('')||empty('archives','暂无移除记录','已移除的记录会显示在这里。')}</div><div class="pagination">${pagination(page, pages, 'data-action="archives-page"', '恢复记录')}<span>${data.total} 条记录</span></div>`;
  }else if(S.route==='settings'){
    pollSettings=renderSettings(view,{prefs:S.meta.settings,ffmpeg:S.meta.ffmpeg,dark:document.body.classList.contains('dark'),
      button,hint,api,esc,size,modal,closeModal,pollTasks,save:saveSettings,fail:message=>toast(message,true),
      recordsDeleted:async()=>{S.meta=await api('/api/bootstrap');renderNavigation();pollSettings?.('library');}});
  }
}
function renderTasks(){
  const status={queued:'排队中',running:'进行中',completed:'已完成',failed:'失败',cancelled:'已取消'};
  $('#other-view').innerHTML=`<div class="panel"><h3>后台任务 ${hint("后台任务",'tasks',"后台任务按顺序执行。本次运行保留最近 100 条，导入批次可跨次查看。")}</h3>${S.tasks.map(t=>`<article class="task-row"><div class="row-main"><h3>${esc(t.title)} <span class="task-state">${status[t.status]}</span></h3><p>${esc(t.message)}${t.status==='running'?' · '+t.progress+'%':''}</p>${t.status==='running'?`<progress max="100" value="${t.progress}"></progress>`:''}${t.result?.imported?`<p>新增 ${t.result.imported.length} · 重复 ${t.result.duplicates.length} · 失败 ${t.result.failed.length}</p>${t.result.failed.length?`<details><summary>查看失败原因</summary><p>${t.result.failed.map(r=>esc(r.join('：'))).join('<br>')}</p></details>`:''}`:''}${Number.isInteger(t.result?.done)&&Number.isInteger(t.result?.failed)?`<p>已重建 ${t.result.done-t.result.failed} 项 · 失败 ${t.result.failed} 项</p>`:''}${t.result?.summary?.missing?`<p>跳过 ${t.result.summary.missing} 个缺失文件</p>`:''}${t.result?.groups?`<p>发现 ${t.result.groups.length} 组相似图片</p>`:''}</div>${['queued','running'].includes(t.status)?button('取消','cancel-task',`data-id="${t.id}"`):''}${t.retryable?button('重试剩余文件','retry-task',`data-id="${t.id}"`):''}${t.result?.download?`<a class="button" href="${esc(t.result.download)}">下载结果</a>`:''}${t.result?.groups?button('查看结果','similar-results',`data-id="${t.id}"`):''}</article>`).join('')||empty('tasks','暂无任务','导入、转换和备份的进度会出现在这里。')}</div><div class="panel"><h3>最近导入批次</h3>${S.meta.batches.map(b=>`<div class="manage-row"><div class="row-main"><h3>${esc(b.created_at)}</h3><p>${esc(b.status==='finished'?'导入结束':b.status==='cancelled'?'已取消':'未完成')}</p></div>${button('查看媒体','batch',`data-id="${b.id}"`)}</div>`).join('')||'<p>还没有导入批次。</p>'}</div>`;
}
const taskSignature=items=>items.map(task=>task.id+task.status).join('|');
async function pollTasks(){
  try{const owner=reviewSession,reviewing=owner?.reviewing;
    const data=await api('/api/tasks'+(owner?.locked?'?review='+encodeURIComponent(owner.id):''));
    if(owner===reviewSession){
      if(reviewing&&owner.reviewing&&!data.tag_review_owned)owner.view.expire();
      remoteReviewBusy=!!data.tag_review_busy&&!owner?.locked;updateReviewLink();
    }
    S.tasks=data.items;
    if (S.meta) {
      S.meta.disk_usage = data.disk_usage;
      renderDiskUsage(data.disk_usage);
    }
    if(S.meta && data.external_revision>S.meta.revision && !editor.active && !S.dirty && !S.modalDirty &&
        !$('#modal').open && !$('#detail').open && !reader.active && !groupBrowser.id && !document.activeElement?.matches('input,textarea,select')){
      S.meta=await api('/api/bootstrap');
      applyTheme(S.meta.settings.theme);
      renderNavigation();
    
      if(['library','browse'].includes(S.route))await loadMedia(true,false,true);
      else if(S.route==='roam')await roamHome.render(S.spec,S.page,reader.position());
      else if(['archives','authors','manage','settings'].includes(S.route))await renderOther();
    }
    const signature=taskSignature(S.tasks);
    if(signature!==S.taskSignature){
      const old=S.taskSignature;
      const done=S.tasks.filter(t=>['completed','failed','cancelled'].includes(t.status)&&!old.includes(t.id+t.status));
      if(done.length){
        if(S.route==='settings')pollSettings?.('library');
        S.meta=await api('/api/bootstrap');
        renderNavigation();
      
        if(!editor.active&&['library','browse'].includes(S.route))await loadMedia(true,false,done.every(task=>task.title==='启动路径检索'));
        else if(!editor.active&&S.route==='roam'&&!reader.active)await roamHome.render(S.spec,S.page,reader.position());
        for(const t of done){
          if(!t.recheck_import_tags&&!t.import_tag_overlap)toast(t.title+'：'+t.message,t.status==='failed');
        }
      }
    }
    pollErrors.delete('tasks');
    S.taskSignature=signature;
    if(S.route==='settings'&&!editor.active)pollSettings?.('tasks', S.tasks);
    if(!editor.active&&S.route==='tasks'&&!$('#modal').open&&!$('#detail').open)renderTasks();
  }catch(error){pollFailure('tasks',error);}
}
async function editManaged(kind,id=null){
  if(kind==='tag'){await tagManager.tagEditor(id);return;}
  if(kind==='category'){tagManager.categoryEditor(id);return;}
  openEditor(id?{author:String(id)}:{'new-author':'1'});
}
async function showLogs(){
  const data=await api('/api/logs');
  modal('运行日志',`<div class="compact-toolbar">${button('刷新','logs-refresh')}${button('清除','logs-clear')}</div><pre class="diagnostic-log" id="diagnostic-log">${esc(data.text||'暂无日志')}</pre>`,null);
}
async function action(key,node){
  if(S.dirty && ["edit-detail","remove-detail","rename-group","rename","cover","convert"].includes(key)){if(!await clean())return;S.dirty=false;}
  switch(key){
    case 'roam-overview':navigate('roam',{},0,null,{sort:'newest'});break;
    case 'roam-read-current':{
      if(S.gridQuery!==new URLSearchParams({spec:JSON.stringify(S.spec),offset:S.page*60,sort:S.sort}).toString())break;
      const source={ids:S.items.map(row=>row.id),index:0,label:$('#page-title').textContent,
        page:S.page,total:S.total,spec:S.spec,sort:S.sort,origin:location.hash,originScroll:window.scrollY};
      await reader.open(source,node);
      break;
    }
    case 'logs-view':await showLogs();break;
    case 'logs-refresh':{const data=await api('/api/logs');$('#diagnostic-log').textContent=data.text||'暂无日志';break;}
    case 'logs-clear':if(await askConfirmation('清除全部运行日志？')){await api('/api/logs/clear',{});if(S.route==='settings')pollSettings?.('library');if($('#diagnostic-log'))$('#diagnostic-log').textContent='暂无日志';toast('日志已清除');}break;
    case 'capture-open':{const uid=S.pendingCapture;if(uid&&!editor.active&&await clean())await claimCapture(uid);break;}
    case 'bridge-retry':
      if(navigator.userAgent.includes('MediaFilesManagerDesktop')) window.open('/connect-chrome','_blank','noopener');
      else {window.postMessage({type:'mfm-discover'},location.origin);toast('正在重新查找Chrome扩展');}
      break;
    case 'icons-failed':case 'icons-all':await api('/api/icons/refresh',{all:key==='icons-all'});pollSettings?.('icons');toast('正在后台获取网站图标');break;
    case 'import':importDialog();break;
    case 'pick-files':$('#file-picker').click();break;
    case 'pick-folder':$('#folder-picker').click();break;
    case 'clear-filters':navigate(S.route);break;
    case 'refresh':if(await clean()){S.dirty=false;await refreshed('已刷新');}break;
    case 'media-page':{
      const page=Number(node.dataset.page);
      if(page!==S.page && await navigate(S.route,S.spec,page)!==false)window.scrollTo(0,0);
      break;
    }
    case 'detail-close':if(await clean()){S.dirty=false;const group=groupBrowser.id;if(group){$('#detail').close();$('#detail-content').innerHTML='';S.detail=null;}if(group||!reader.dismissItem())navigate(S.route,S.spec,S.page,group);}break;
    case 'detail-prev':case 'detail-next':{const id=adjacentDetailId(key==='detail-prev'?-1:1);if(id)openItem(id);break;}
    case 'edit-detail':await batchEdit([S.detail.id]);break;
    case 'reveal-file':{
      node.disabled = true;
      try {
        await api('/api/reveal-file', {id: S.detail.id});
      } finally {
        node.disabled = false;
      }
      break;
    }
    case 'remove-detail':remove([S.detail.id]);break;
    case 'save-detail':{
      const patch={},expected={};
      for(const field of ['notes','alias']){
        const before=S.detail[field]||'',value=$('#detail-'+field).value;
        if(value!==before){patch[field]=value;expected[field]=before;}
      }
      if(Object.keys(patch).length)await api('/api/annotations',{ids:[S.detail.id],...patch,expected});
      S.dirty=false;const id=S.detail.id;S.detail=null;await openDetail(id);await refreshed();break;
    }
    case 'rename':{const row=S.detail;modal('重命名',`<label class="field">文件名<input id="rename-name" required value="${esc(row.original_name)}"></label><label class="check-label"><input id="rename-physical" type="checkbox">同时重命名库内文件 ${hint("同时重命名库内文件","physicalRename")}</label>`,async()=>{await api('/api/rename',{id:row.id,name:$('#rename-name').value,expected:{original_name:row.original_name},physical:$('#rename-physical').checked});S.modalDirty=false;closeModal(false);S.detail=null;await openDetail(row.id);await refreshed();});break;}
    case 'cover':{const row=S.detail;modal('设置封面',`<div id="cover-picker"></div><label class="check-label"><input id="cover-hidden" type="checkbox" ${row.cover_hidden?'checked':''}>在媒体库中隐藏封面条目</label>`,async()=>{await api('/api/cover',{id:row.id,cover_id:S.coverSelection||null,hidden:$('#cover-hidden').checked,expected:{cover_media_id:row.cover_media_id,cover_hidden:row.cover_hidden}});S.modalDirty=false;closeModal(false);S.detail=null;await openDetail(row.id);await refreshed();});setupCoverPicker(row.cover_media_id||null,true);break;}
    case 'cover-page': S.coverPage=Number(node.dataset.page); await renderCoverPicker(); break;
    case 'cover-clear':S.coverSelection=null;S.modalDirty=true;await renderCoverPicker();break;
    case 'convert':await api('/api/convert',{id:S.detail.id,format:$('#convert-format').value});toast('转换已加入后台队列');await pollTasks();break;
    case 'rename-group':{const row=S.detail;modal('重命名组',`<label class="field">组名称<input id="rename-group-name" required maxlength="300" value="${esc(row.original_name)}"></label>`,async()=>{await api('/api/group/rename',{id:row.id,name:$('#rename-group-name').value.trim(),expected:{original_name:row.original_name}});closeModal(false);S.detail=null;await openDetail(row.id);await refreshed();});break;}
    case 'theme':await toggleTheme();break;
    case 'new-author':await editManaged('author');break;
    case 'edit-author':await editManaged('author',Number(node.dataset.id));break;
    case 'authors-prev':S.authorPage--;await renderOther();break;case 'authors-next':S.authorPage++;await renderOther();break;
    case 'archives-page': S.archivePage=Number(node.dataset.page); await renderOther(); break;
    case 'restore':await api('/api/restore',{id:Number(node.dataset.id)});await refreshed('记录已恢复');break;
    case 'scan':await api('/api/scan',{});toast('已开始后台检索');await pollTasks();break;
    case 'similar':modal('查找相似图片',`<label class="field"><span class="help-label">相似阈值（0–16）${hint("相似阈值","threshold",HELP.similar+HELP.threshold)}</span><input id="similar-threshold" type="number" min="0" max="16" value="8"></label>`,async()=>{await api('/api/similar',{threshold:Number($('#similar-threshold').value)});S.modalDirty=false;closeModal(false);navigate('tasks');await pollTasks();},'开始比较');break;
    case 'similar-results':{const task=S.tasks.find(t=>t.id===node.dataset.id);S.similarGroups=task.result.groups;S.similarPage=0;showSimilar();break;}
    case 'similar-page': S.similarPage=Number(node.dataset.page); showSimilar(); break;
    case 'rebuild-thumbs':await api('/api/rebuild-thumbs',{});toast('已加入后台队列');await pollTasks();break;
    case 'retry-task':await api('/api/task/retry',{id:node.dataset.id});toast('已重新加入队列');await pollTasks();break;
    case 'cancel-task':await api('/api/task/cancel',{id:node.dataset.id});toast('已请求取消，将在安全边界停止');break;
    case 'batch':collection('batch:'+node.dataset.id);break;
    case 'export-config':case 'export-json':await api('/api/export',{kind:key==='export-config'?'config':'json'});toast('正在后台准备导出');await pollTasks();break;
    case 'export-media':modal('打包媒体文件',`<label class="field"><span class="help-label">匹配标签 ${hint("打包媒体文件","exportMedia")}</span><select id="export-tags" multiple>${S.meta.tags.map(t=>`<option value="${t.id}">${esc(t.name)}</option>`).join('')}</select></label>`,async()=>{await api('/api/export',{kind:'media',tag_ids:[...$('#export-tags').selectedOptions].map(n=>Number(n.value))});S.modalDirty=false;closeModal(false);navigate('tasks');await pollTasks();},'开始打包');break;
    case 'config-import':$('#config-picker').click();break;
    case 'shutdown':if(await askConfirmation('确认退出本地服务？运行中的后台任务会先请求取消。')){await api('/api/shutdown',{});clearTimeout(pollTimer);$('#main').innerHTML=empty('library','本地服务已退出','关闭此网页即可。下次运行 app/main.py 继续使用。');}break;
  }
}
function showSimilar(){const groups=S.similarGroups||[],start=S.similarPage*10;modal(`相似图片 · ${groups.length} 组`,`<p class="hint">点击打开媒体详情进行人工比较。当前显示第 ${start+1}–${Math.min(start+10,groups.length)} 组。</p>${groups.slice(start,start+10).map((g,i)=>`<h3>第 ${start+i+1} 组 · ${g.length} 项</h3><div class="check-grid">${g.slice(0,60).map(r=>`<button class="similar-item" type="button" data-open="${r.id}"><img src="/thumb/${r.id}" loading="lazy" alt=""><span>${esc(r.original_name)}</span></button>`).join('')}</div>${g.length>60?'<p class="hint">此组仅预览前 60 项</p>':''}`).join('')}<div class="pagination">${pagination(S.similarPage, Math.ceil(groups.length/10), 'data-action="similar-page"', '相似结果')}</div>`,null);}

function setupCoverPicker(current,imagesOnly){S.coverSelection=current;S.coverPage=0;S.coverKeyword='';S.coverImagesOnly=imagesOnly;$('#cover-picker').innerHTML='<div class="search-row"><input id="cover-search" type="search" placeholder="搜索图片或动图" aria-label="搜索封面"><button class="button" type="button" data-action="cover-clear">取消封面</button></div><p id="cover-status" class="hint"></p><div id="cover-candidates" class="cover-candidates"></div><div id="cover-pagination" class="pagination"></div>';$('#cover-status').textContent=current?'保留现有封面':'未选择封面';$('#cover-search').oninput=e=>{clearTimeout(S.coverTimer);S.coverKeyword=e.target.value;S.coverTimer=setTimeout(()=>{S.coverPage=0;renderCoverPicker().catch(er=>toast(er.message,true));},300);};renderCoverPicker().catch(e=>toast(e.message,true));}
async function renderCoverPicker() {
  const list = $('#cover-candidates');
  const page = S.coverPage, keyword = S.coverKeyword;
  const query = new URLSearchParams({keyword, offset:page*60, images_only:S.coverImagesOnly?'1':'0'});
  const data = await api('/api/cover-candidates?' + query);
  if (!list?.isConnected || page !== S.coverPage || keyword !== S.coverKeyword) return;
  const pages = Math.ceil(data.total / 60);
  if (page > Math.max(0, pages - 1)) { S.coverPage = Math.max(0, pages - 1); return renderCoverPicker(); }
  list.innerHTML = data.items.map(r=>`<button type="button" class="cover-option ${r.id===S.coverSelection?'chosen':''}" data-cover="${r.id}" data-cover-name="${esc(title(r))}" title="${esc(title(r))}"><img src="/thumb/${r.id}" loading="lazy" alt=""><span>${esc(title(r))}</span></button>`).join('') || '<p class="hint">没有匹配的封面</p>';
  if (!S.coverSelection) $('#cover-status').textContent = '未选择封面';
  $('#cover-pagination').innerHTML = pagination(page, pages, 'data-action="cover-page"', '封面候选') + `<span>${data.total} 项</span>`;
}

let settingsWrites=Promise.resolve();
function saveSettings(changes){
  const write=settingsWrites.then(async()=>{
    const expected=Object.fromEntries(Object.keys(changes).filter(k=>k in S.meta.settings).map(k=>[k,S.meta.settings[k]]));
    const saved=await api('/api/settings',{...changes,expected});
    Object.assign(S.meta.settings,saved);
    return saved;
  });
  settingsWrites=write.catch(()=>{});
  return write;
}
async function toggleTheme(){
  const theme=document.body.classList.contains('dark')?'light':'dark';
  await saveSettings({theme});
  applyTheme(theme);
  const control=$('[data-action=theme]');
  if(control)control.textContent=theme==='dark'?'切换浅色外观':'切换深色外观';
}
document.addEventListener('click',event=>{
  (async()=>{const node=event.target.closest('button,a,input[data-select],[data-lightbox]');if(!node)return;
    if(node.dataset.route==='roam'){navigate('roam',{},0,null,{sort:'newest'});return;}
    if(node.dataset.route){navigate(node.dataset.route);return;}
    if(node.dataset.collection){collection(node.dataset.collection);return;}
    if(node.dataset.saved){const row=S.meta.collections.find(r=>r.id===Number(node.dataset.saved));if(row)navigate('library',JSON.parse(row.spec));return;}
    if(node.dataset.deleteCollection){if(await askConfirmation('删除此智能集合？媒体文件和标记会保留。')){await api('/api/collection',{id:Number(node.dataset.deleteCollection),delete:true});await refreshed('已删除集合');}return;}
    if(node.dataset.type!==undefined){const spec={...S.spec};if(node.dataset.type)spec.media_type=node.dataset.type;else delete spec.media_type;navigate(S.route,spec);return;}
    if(node.dataset.author){navigate('authors',{author_id:Number(node.dataset.author)});return;}
    if(node.dataset.tag){navigate('library',{tag_ids:[Number(node.dataset.tag)]});return;}
    if(node.dataset.select){select(Number(node.dataset.select),event.shiftKey);return;}
    if(node.dataset.favorite){if(S.dirty){if(!await clean())return;S.dirty=false;}await favorite(Number(node.dataset.favorite));return;}
    if(node.dataset.open){const id=Number(node.dataset.open);if(event.ctrlKey||event.metaKey||event.shiftKey){select(id,event.shiftKey);}else{if($('#modal').open&&!await closeModal())return;openItem(id);}return;}
    if(node.hasAttribute('data-lightbox')){const image=node.querySelector('img');if(image)openImage(image);return;}
    if(node.dataset.cover){S.coverSelection=Number(node.dataset.cover);S.modalDirty=true;for(const item of $$('[data-cover]'))item.classList.toggle('chosen',Number(item.dataset.cover)===S.coverSelection);$('#cover-status').textContent=node.dataset.coverName;return;}
    if(node.dataset.action)await action(node.dataset.action,node);
  })().catch(error=>toast(error.message,true));
});
$('#modal-form').addEventListener('submit',async event=>{event.preventDefault();if(!modalSave)return;const submit=$('#modal-submit');submit.disabled=true;try{await modalSave();}catch(error){$('#modal-error').textContent=error.message;}finally{submit.disabled=false;}});
$('#modal-form').addEventListener('input',event=>{if(!event.target.closest('[data-ui-filter]'))S.modalDirty=true;});
$('#modal-close').onclick=$('#modal-cancel').onclick=()=>closeModal();
$('#modal').addEventListener('cancel',event=>{event.preventDefault();closeModal();});
bindDetailDismiss($('#detail'),()=>action('detail-close').catch(e=>toast(e.message,true)));
const openImage=createImageViewer($('#lightbox'));
$('#import').onclick=importDialog;$('#refresh').onclick=()=>refreshed('已刷新').catch(e=>toast(e.message,true));
$('#theme-toggle').onclick=()=>toggleTheme().catch(e=>toast(e.message,true));
$('.skip-link').onclick=event=>{event.preventDefault();$('#main').focus();};
$('#search-icon').innerHTML=icon('search');$('#grid-view').innerHTML=icon('library');$('#list-view').innerHTML=icon('list');
$('#search').addEventListener('input',event=>{if(event.isComposing)return;clearTimeout(searchTimer);searchTimer=setTimeout(filterChanged,300);});$('#search').addEventListener('keydown',e=>{if(e.key==='Enter'&&!e.isComposing){clearTimeout(searchTimer);filterChanged();}});
$('#filters-toggle').onclick=()=>{const hidden=!$('#filters').hidden;$('#filters').hidden=hidden;$('#filters-toggle').setAttribute('aria-expanded',!hidden);};
$('#filters').onchange=filterChanged;$('#clear-filters').onclick=()=>navigate(S.route);$('#sort').onchange=()=>{S.sort=$('#sort').value;navigate(S.route,S.spec);};
$('#select-all').onchange=e=>{S.selected=new Set(e.target.checked?S.items.map(r=>r.id):[]);updateSelection();};
$('#clear-selection').onclick=()=>{S.selected.clear();updateSelection();};$('#batch-ai').onclick=()=>{if(S.selected.size)openDraftPage('batch-ai',{ids:[...S.selected].join(',')});};$('#batch-edit').onclick=()=>batchEdit([...S.selected]).catch(e=>toast(e.message,true));$('#group-selected').onclick=groupSelected;$('#add-to-group').onclick=()=>addSelectedToGroup().catch(e=>toast(e.message,true));
$('#favorite-selected').onclick=()=>api('/api/annotations',{ids:[...S.selected],favorite:true}).then(()=>refreshed('已加入收藏')).catch(e=>toast(e.message,true));$('#remove-selected').onclick=()=>remove([...S.selected]);
for(const view of ['grid','list'])$('#'+view+'-view').onclick=()=>{S.view=view;$('#grid-view').classList.toggle('active',view==='grid');$('#list-view').classList.toggle('active',view==='list');loadMedia().catch(e=>toast(e.message,true));};
for(const [id,config] of [['file-picker',false],['folder-picker',false],['config-picker',true]])$('#'+id).onchange=e=>{const files=[...e.target.files];e.target.value='';upload(files,config).catch(error=>toast(error.message,true));};
$('#save-collection').onclick=()=>modal('保存当前筛选为智能集合','<p class="hint">保存搜索、类型、标签和发布者等筛选条件，之后一键回到此媒体。</p><label class="field">集合名称<input id="collection-name" required maxlength="100"></label>',async()=>{await api('/api/collection',{name:$('#collection-name').value,spec:S.spec});S.modalDirty=false;closeModal(false);await refreshed('集合已保存');});
async function applyEditHistory(direction) {
  if (!S.meta || replayingEdit || !await clean()) return;
  replayingEdit = true;
  try {
    const {applied} = await api('/api/' + direction, {});
    if (applied === false) return;
    S.dirty = false;
    await refreshed('');
    if (S.detail) {
      const id = S.detail.id;
      S.detail = null;
      await openDetail(id);
    }
    toast(direction === 'undo' ? '已撤销' : '已重做');
  } catch (error) {
    toast(error.message, true);
  } finally {
    replayingEdit = false;
  }
}
document.addEventListener('input',e=>{if(e.target.id==='author-search'){clearTimeout(S.authorTimer);const position=e.target.selectionStart;S.authorKeyword=e.target.value;S.authorTimer=setTimeout(async()=>{S.authorPage=0;await renderOther();$('#author-search')?.focus();$('#author-search')?.setSelectionRange(position,position);},300);}if(e.target.id==='manage-search'){clearTimeout(S.manageTimer);const position=e.target.selectionStart;S.manageKeyword=e.target.value;S.manageTimer=setTimeout(async()=>{S.managePage=0;await renderOther();$('#manage-search')?.focus();$('#manage-search')?.setSelectionRange(position,position);},300);}});
const retriedStagedVideos=new WeakSet();
// Media elements hide the server's JSON error. Retrieve it only for an opened preview.
async function previewFailure(node){
  const src=node.currentSrc||node.getAttribute('src');
  if(!src)return;
  const url=new URL(src,location.href);
  if(url.origin!==location.origin)return;
  const error=node.error, code=error?.code;
  // Chromium can report a failed first request as "source not supported".
  if(node.matches('.editor-preview video')&&url.pathname.startsWith('/staged/')&&
     (code===MediaError.MEDIA_ERR_NETWORK||code===MediaError.MEDIA_ERR_SRC_NOT_SUPPORTED)&&
     !retriedStagedVideos.has(node)){
    retriedStagedVideos.add(node);
    setTimeout(()=>{
      if(node.isConnected&&node.src===url.href&&node.error===error)node.load();
    },300);
    return;
  }
  let detail=error?.message||('浏览器未能载入 '+url.pathname);
  try{
    const response=await fetch(url,{headers:{Range:'bytes=0-0'}});
    if(!response.ok)await readResponse(response);
    else {
      await response.body?.cancel();
      if(node.nextElementSibling?.matches('[data-desktop-player]'))return;
    }
  }catch(failure){detail=failure.message;}
  if(node.isConnected&&node.error===error)toast('媒体预览失败：'+detail,true);
}
document.addEventListener('error',event=>{
  const node=event.target;
  if(node.matches?.('img,video,audio') && node.closest('.editor-preview,#lightbox,#detail .detail-preview,.batch-player')){
    void previewFailure(node);
  }else if(node.tagName==='IMG'&&!node.hasAttribute('data-roam-poster')&&!node.closest('#roam-reader,#roam-home'))node.remove();
},true);
document.addEventListener('keydown', event => {
  if($('#action-confirm'))return;
  const shortcut = event.ctrlKey || event.metaKey;
  const key = event.key.toLowerCase();
  if (editor.active) {
    if (shortcut && key === 's') {
      event.preventDefault();
      if (!document.querySelector('dialog[open]')) editor.save().catch(error => toast(error.message, true));
    }
    return;
  }
  if (reader.active && !$('#detail').open) return;
  if (shortcut && key === 'f' && !$('#modal').open && !$('#detail').open) {
    event.preventDefault();
    if(S.route==='roam'){document.querySelector('#roam-home input[type=search]')?.focus();return;}
    if (!['library','browse'].includes(S.route)) navigate('library');
    setTimeout(() => $('#search').focus(), 30);
  }
  if (shortcut && key === 'o') {
    event.preventDefault();
    (event.shiftKey ? $('#folder-picker') : $('#file-picker')).click();
  }
  if (shortcut && key === 'z' && !$('#modal').open && !event.isComposing) {
    const field = document.activeElement;
    if (field.matches('input,textarea,select') || field.isContentEditable) return;
    event.preventDefault();
    applyEditHistory(event.shiftKey ? 'redo' : 'undo');
  }
  if (shortcut && key === 's' && $('#detail').open) {
    event.preventDefault();
    action('save-detail').catch(error => toast(error.message, true));
  }
  if (event.key === 'Escape' && !$('#detail').open && !$('#modal').open) {
    S.selected.clear();
    updateSelection();
  }
});
let dragDepth=0;document.addEventListener('dragenter',e=>{if(e.dataTransfer.types.includes('Files')){e.preventDefault();dragDepth++;$('#dropzone').hidden=false;}});document.addEventListener('dragleave',()=>{if(--dragDepth<=0){dragDepth=0;$('#dropzone').hidden=true;}});document.addEventListener('dragover',e=>{if(e.dataTransfer.types.includes('Files'))e.preventDefault();});document.addEventListener('drop',e=>{if(!e.dataTransfer.types.includes('Files'))return;e.preventDefault();dragDepth=0;$('#dropzone').hidden=true;upload(e.dataTransfer.files).catch(error=>toast(error.message,true));});
window.addEventListener('beforeunload',e=>{if(S.dirty||S.modalDirty||importEditor.active){e.preventDefault();e.returnValue='';}});window.addEventListener('hashchange',()=>routePage().catch(e=>toast(e.message,true)));
async function claimCapture(uid, automatic=false){
  const {claimed}=await api('/api/capture/ack',{upload_id:uid});
  if(!claimed||editor.active)return;
  if(automatic&&(document.hidden||S.dirty||S.modalDirty||document.querySelector('dialog[open]')))return;
  S.pendingCapture=null;
  $('#capture-banner').hidden=true;
  await openEditor({upload:uid},true);
}
async function poll(){
  if(document.body.dataset.page==='settings' && !document.hidden) pollSettings?.();
  await pollTasks();
  try{
    const query=new URLSearchParams();
    if(S.captureErrorRevision!==undefined)query.set('after_error',S.captureErrorRevision);
    for(const id of importEditor.ids)query.append('editing',id);
    const status=await api('/api/capture/status?'+query);
    pollErrors.delete('capture');
    if(status.icon_revision!==S.iconRevision){
      S.iconRevision=status.icon_revision;
      if(S.route==='settings')pollSettings?.('icons');
      for(const node of $$('[data-site-host]')){
        node.querySelector('img')?.remove();const img=document.createElement('img');img.alt='';
        img.src='/site-icon/'+encodeURIComponent(node.dataset.siteHost)+'?v='+status.icon_revision;node.append(img);
      }
    }
    if($('#bridge-status')){
      const connection=status.connection||S.localBridgeDiagnostic||{};
      $('#bridge-status').textContent=status.connected?'Chrome扩展已自动连接'+(connection.extension_version?' · '+connection.extension_version:''):'Chrome扩展未连接';
      $('#bridge-problem').textContent=status.connected?'无需设置，连接信息会自动更新。':connection.message||'尚未检测到扩展。请确认已加载新版扩展，并刷新工具网页。';
    }
    if(status.errors?.length)toast([...new Set(status.errors)].join('\n'),true);
    S.captureErrorRevision=status.error_revision;
    if(status.upload_id&&!reviewBusy()){
      S.pendingCapture=status.upload_id;
      const drafts=status.drafts||[];
      if(importEditor.active && !document.hidden){
        for(const entry of drafts){
          if(!importEditor.active || importEditor.ids.includes(entry.id))continue;
          const {claimed}=await api('/api/capture/ack',{upload_id:entry.id});
          if(claimed && importEditor.active)importEditor.add([entry]);
        }
        $('#capture-banner').hidden=true;
      }else if(editor.active){
        $('#capture-banner').hidden=false;
        $('#capture-banner').textContent='已获取作品，可在结束当前编辑后处理导入。';
      }else if(drafts[0]?.auto_open!==false && !editor.busy&&!document.hidden&&!S.dirty&&!S.modalDirty&&!document.querySelector('dialog[open]')){
        await claimCapture(status.upload_id,true);
      }else{
        $('#capture-banner').hidden=false;
        $('#capture-banner').innerHTML=`有 ${drafts.length||1} 批待处理导入。 ${button('打开编辑页','capture-open')}`;
      }
    }else{S.pendingCapture=null;$('#capture-banner').hidden=true;}
  }catch(error){pollFailure('capture',error);if($('#bridge-problem'))$('#bridge-problem').textContent='无法访问本地服务：'+error.message+'。请确认工具运行终端仍开启。';}
  pollTimer=setTimeout(poll,2000);
}
function removeAuthor(id, name) {
  modal('删除发布者', `<p>将永久删除发布者「${esc(name)}」的资料。</p>`, async () => {
    await api('/api/manage', {kind:'author', action:'delete_empty', id, expected:{name}});
    closeModal(false);
    if (S.route === 'authors' && S.spec.author_id === id) {
      S.meta = await api('/api/bootstrap');
      if (authorOrigins.at(-1)?.hash.split('?')[0] === '#authors') backFromAuthor();
      else navigate('authors');
      toast('已删除发布者');
    } else await refreshed('已删除发布者');
  }, '确认删除发布者');
}
const authorBrowser=createAuthorBrowser({host:$('#other-view'),api,esc,title,size,icon,navigate:(spec,page=0)=>navigate('authors',spec,page),back:backFromAuthor,open:openItem,edit:id=>editManaged('author',id),remove:removeAuthor,add:()=>editManaged('author'),loaded:items=>S.items=items,fail:error=>toast(error.message,true)});
const tagManager=createTagManager({openTagReview,host:$('#other-view'),api,meta:()=>S.meta,modal,closeModal,refreshed,dirty:value=>S.dirty=value,esc,mediaEditor:id=>openEditor({ids:id,tool:'ai'}),authorEditor:id=>openEditor(id?{author:id}:{"new-author":1}),fail:error=>toast(error.message,true)});
const groupBrowser=createGroupBrowser({api,esc,title,size,icon,hint,openMember:openItem,editInfo:id=>openDetail(id,true),close:()=>{if(!reader.dismissItem())navigate(S.route,S.spec,S.page);},changed:()=>refreshed(''),fail:error=>toast(error.message,true)});
const roamHome=createRoamHome({host:$('#roam-home'),api,meta:()=>S.meta,esc,title,icon,hint,reportRoamFailure,
  navigate:(spec,page)=>navigate('roam',spec,page,null,{sort:'newest'}),
  read:(source,node)=>reader.open(source,node),resume:()=>reader.position(),fail:error=>toast(error.message,true),
});
const reader=createRoamReader({dialog:$('#roam-reader'),api,meta:()=>S.meta,esc,title,icon,openItem,reportRoamFailure,
  fail:error=>toast(error.message,true),
  changed:(favorite,returning,row,modified)=>{
    if(favorite){roamHome.syncFavorite(row.id,row.favorite);return;}
    roamHome.showResume(reader.position());
    if(returning && modified && S.route==='roam')roamHome.refreshMembership();
    if(returning && S.route==='browse')void loadMedia(true,false,true);
  },
});
const draftOptions={api,meta:()=>S.meta,esc,dirty:value=>S.dirty=value,modal,closeModal,finish:finishEditor,fail:error=>toast(error.message,true)};
// The editor rebuilds its columns when the selected member or open tool changes.
const scrollEditor=$('#editor-page');
const scrollRegions='.editor-items,.editor-options,#ai-editor,.ai-picker-list,.editor-bulk-actions,.import-batch-ai,.import-batch-list';
function markScrollEdges(node){
  node.toggleAttribute('data-more-above',node.scrollTop>1);
  node.toggleAttribute('data-more-below',node.scrollHeight-node.clientHeight-node.scrollTop>1);
}
function markEditorPageEdges(){
  if(scrollEditor.hidden)return;
  const heading=scrollEditor.querySelector('.editor-heading');
  const page=document.scrollingElement;
  scrollEditor.toggleAttribute('data-heading-pinned',!!heading && page.scrollTop>1 && heading.getBoundingClientRect().top<=1);
  scrollEditor.toggleAttribute('data-page-below',page.scrollHeight-page.clientHeight-page.scrollTop>1);
}
const regionSizes=new ResizeObserver(entries=>{
  for(const {target} of entries)if(target!==scrollEditor)markScrollEdges(target);
  markEditorPageEdges();
});
let edgeFrame=0;
function watchScrollRegions(){
  if(edgeFrame)return;
  edgeFrame=requestAnimationFrame(()=>{
    edgeFrame=0;
    regionSizes.disconnect();
    regionSizes.observe(scrollEditor);
    for(const node of scrollEditor.querySelectorAll(scrollRegions)){
      regionSizes.observe(node);markScrollEdges(node);
    }
  });
}
new MutationObserver(watchScrollRegions).observe(scrollEditor,{childList:true,subtree:true});
scrollEditor.addEventListener('scroll',event=>{
  if(event.target.matches(scrollRegions))markScrollEdges(event.target);
},true);
scrollEditor.addEventListener('toggle',watchScrollRegions,true);
window.addEventListener('scroll',markEditorPageEdges,{passive:true});
window.addEventListener('resize',markEditorPageEdges);
const ordinaryHost=document.createElement('div');
const ordinaryEditor=createEditor({...draftOptions,host:ordinaryHost});
const importHost=document.createElement('div');
const importEditor=createImportWorkspace({...draftOptions,host:importHost,
  dirty:value=>{if(editor===importEditor)S.dirty=value;},
  suspendImport:()=>{
    if(!importEditor.canSuspend)return;
    const origin=editorOrigin();
    location.hash=/^#(?:edit|batch-ai)\?/.test(origin.hash)?'#library':origin.hash;
  },
  activity:({count,visible,running,notice})=>{
    const link=$('#import-link');
    link.hidden=visible||!count;
    link.setAttribute('aria-busy',String(running));
    link.textContent='待处理导入 · '+count+' 批'+(running?' · 打标中':notice?' · '+notice:'');
  },
  notify:toast
},(id,multiple)=>{
  if(editor!==importEditor || !location.hash.startsWith('#edit?') || !new URLSearchParams(location.hash.split('?')[1]).has('upload'))return;
  const hash='#edit?'+new URLSearchParams({upload:id});
  history.replaceState({...history.state,multipleImports:multiple},'',hash);
  lastHash=hash;
},async(tagMap,authorMap,message)=>{
  S.editorOrigin=editorOrigin(tagMap,authorMap);
  sessionStorage.setItem('mfm-editor-origin',JSON.stringify(S.editorOrigin));
  S.meta=await api('/api/bootstrap');
  toast(message||'本次导入已保存');
});
const batchTagger=createEditor({...draftOptions,host:$('#batch-ai-page'),batchMode:true});
let editor=ordinaryEditor;
$('#import-link').onclick=()=>{
  if(editor!==importEditor && editor.active){toast('请先结束当前编辑，再返回导入。');return;}
  if(importEditor.currentId)openEditor({upload:importEditor.currentId});
};
document.addEventListener('change',async event=>{
  if(event.target.id==='floating-enabled'){
    const values={floating_enabled:event.target.checked};
    try{await saveSettings(values);}catch(error){toast(error.message,true);if(S.route==='settings')await renderOther();}
  }
});
let bridgeReport=Promise.resolve();
window.addEventListener('message',event=>{
  if(event.source!==window||event.origin!==location.origin||event.data?.type!=='mfm-extension-status')return;
  if(!S.meta)return;
  const {phase,message,version}=event.data;
  S.localBridgeDiagnostic={phase,message,extension_version:version};
  if($('#bridge-problem')&&phase==='error'){
    $('#bridge-status').textContent='Chrome扩展连接失败';
    $('#bridge-problem').textContent=message;
  }
  if(['waiting','connecting','error'].includes(phase))bridgeReport=bridgeReport.catch(()=>{}).then(()=>api('/api/bridge/report',{phase,message,version}));
});
staticHelp();observeControls();observeCategoryColors();observeHelpTips();
(async()=>{try{S.meta=await api('/api/bootstrap?initial=1');remoteReviewBusy=!!S.meta.tag_review_busy;updateReviewLink();S.taskSignature=taskSignature(S.meta.task_states || []);applyTheme(S.meta.settings.theme);window.postMessage({type:'mfm-discover'},location.origin);await routePage();await poll();if(!S.meta.integrity_ok)toast('检测到库损坏，原数据库已备份，当前为空库。',true);}catch(error){$('#media-grid').innerHTML=empty('library','连接失败',error.message,button('重新加载','refresh'));toast(error.message,true);}})();


const pollErrors=new Map();
function pollFailure(source,error){
  if(pollErrors.get(source)!==error.message)toast(error.message,true);
  pollErrors.set(source,error.message);
}
function reportUIError(error){toast(String(error?.message||error),true);if(S.meta?.token)api('/api/logs/event',{events:[{phase:'ui.error',site:'ui',error:String(error?.message||error).slice(0,1000)}]}).catch(()=>{});}
window.addEventListener('error',event=>reportUIError(event.error||event.message));
window.addEventListener('unhandledrejection',event=>reportUIError(event.reason));
