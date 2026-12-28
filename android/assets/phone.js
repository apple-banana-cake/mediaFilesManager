import {swipePictures} from '/phone-ui.js';
import {foldTagQuery,searchTags} from '/tag-search.js';
const $=id=>document.getElementById(id);
let online=false, state, scope, tags, offset=0, version=0, lastGrid, pending=false;
const tell=value=>{$('feedback').textContent=value?.message || value || ''};
async function api(url,body) {
  const response=await fetch(url,body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  const value=await response.json();
  if (!response.ok) throw new Error(value.error || '连接失败');
  return value;
}
function click(id,fn) {
  $(id).onclick=()=>Promise.resolve().then(fn).catch(tell);
}
function button(label,handler,cls='') {
  const b=document.createElement('button');
  b.type='button';b.textContent=label;b.className=cls;
  b.onclick=()=>Promise.resolve().then(handler).catch(tell);
  return b;
}
function status(connected,text) {
  online=connected;
  $('checkUpdate').hidden=!online;
  $('status').textContent=text;
  $('light').classList.toggle('on',online);
  $('enter').textContent=connected?'进入媒体库':'连接电脑';
}
let update, enterLater=false, awaitingPermission=false, accessResult;
async function checkUpdate(automatic=false) {
  if($('install').disabled)return false;
  $('checkUpdate').disabled=true;
  $('update').hidden=true;
  $('installState').textContent='';
  update=null;
  try {
    const result=await api('/phone/update',{});
    if(!result.available || result.code<=result.currentCode) {
      if(!automatic)tell(result.code?'当前版本 '+result.current+'，电脑上没有更新版本。':'电脑上暂无手机安装包。');
      return false;
    }
    update=result;
    $('updateTitle').textContent='发现新版 '+result.version;
    $('version').textContent='本机 '+result.current+' · '+(result.size/1048576).toFixed(1)+' MB · 从已配对电脑下载';
    $('update').hidden=false;
    return true;
  } catch(e) {
    // Older computers may not offer APK distribution. Keep the library usable.
    if(!automatic)tell('无法检查更新，请确认电脑端支持手机更新并已连接。'+e.message);
    return false;
  } finally { $('checkUpdate').disabled=false; }
}
click('checkUpdate',async()=>{
  tell('');
  enterLater=false;
  await checkUpdate();
});
click('later',()=>{
  awaitingPermission=false;
  $('update').hidden=true;
  if(enterLater)location.replace('/');
});
async function install() {
  if(!update || $('install').disabled)return;
  awaitingPermission=false;
  accessResult=undefined;
  $('install').disabled=$('later').disabled=$('enter').disabled=$('change').disabled=true;
  $('installState').textContent='正在下载并核对安装包，请保持应用在前台。';
  try {
    const result=await api('/phone/install',{sha256:update.sha256});
    awaitingPermission=!!result.permission;
    $('installState').textContent=awaitingPermission?'请在系统设置允许此应用安装更新，返回后继续。':'请在系统安装界面确认更新。取消后可重新下载。';
  } catch(e) {
    $('installState').textContent=e.message;
  } finally {
    $('install').disabled=$('later').disabled=$('enter').disabled=$('change').disabled=false;
    if(awaitingPermission && accessResult!==undefined)window.phoneInstallAccess(accessResult);
  }
}
click('install',install);
window.phoneInstallAccess=allowed=>{
  // WebView may pause before the permission response is delivered to fetch.
  if($('install').disabled){accessResult=allowed;return;}
  if(!awaitingPermission || $('update').hidden)return;
  awaitingPermission=false;
  if(allowed)install();
  else $('installState').textContent='没有安装权限，已取消更新。仍可使用当前版本。';
};
async function connect(enter=true,body={}) {
  if(pending)return;
  if(!state?.paired && !body.code){$('pair').hidden=false;$('address').focus();return;}
  pending=true;
  $('enter').disabled=true;
  $('update').hidden=true;
  status(false,'正在验证电脑…');
  tell('');
  try {
    await api('/phone/connect',body);
    $('code').value='';
    $('pair').hidden=true;
    status(true,'已安全连接');
    enterLater=enter;
    if(!await checkUpdate(true) && enter) location.replace('/');
    else await refresh();
  } catch(e) {
    status(false,'当前离线');tell(e);
    $('pair').hidden=false;
  } finally {pending=false;$('enter').disabled=false;}
}
function showDrafts() {
  $('count').textContent=state.drafts.length+' 批';
  $('localInfo').textContent=state.drafts.length?'点名称继续编辑，也可以传给电脑。原件会保留。':'从上方相册或文件选择，离线也可以暂存。';
  $('drafts').replaceChildren();
  for (const d of state.drafts) {
    const row=document.createElement('div'); row.className='batch';
    row.append(button(d.count+' 件 · '+d.name,async()=>{
      if(!online)await connect(false);
      if(online)location.href='/#edit?upload='+d.id;
    }),button('传到电脑',async()=>{
      if(!confirm('将这一批和编辑内容传到电脑待导入？电脑确认接收后会清理手机应用暂存，保留原件。'))return;
      if(!online)await connect(false);
      if(!online)return;
      for(const b of row.children)b.disabled=true;
      try {
        const result=await api('/api/editor/handoff',{upload_id:d.id});
        tell(result.pending?'已传到电脑待导入。':'电脑已完成此前提交的导入。');
        await refresh();
      } finally {for(const b of row.children)b.disabled=false;}
    }),button('取消',async()=>{
      if(!confirm('清理这一批应用暂存？相册和文件原件会保留。'))return;
      await api('/api/upload/discard',{upload_id:d.id});await refresh();
    },'quiet'));
    if(d.busy)for(const b of row.children)b.disabled=true;
    $('drafts').append(row);
  }
}
let checking=false, shared='', submitting=false;
async function remoteDrafts(){
  if(checking || !online)return;
  checking=true;
  try{
    const {drafts,link}=await api('/api/phone/drafts');
    $('remoteCount').textContent=drafts.length+' 批';
    $('remoteInfo').textContent=drafts.length?'点批次在手机编辑。若电脑正在编辑，请先在电脑点「交给手机」。':'暂无待导入批次。电脑在编辑时可点「交给手机」。';
    $('remoteDrafts').replaceChildren();
    for(const d of drafts){
      const row=document.createElement('div');row.className='batch';
      const edit=button(d.count+' 件 · '+d.name,()=>{location.href='/#edit?upload='+encodeURIComponent(d.id)});
      edit.disabled=d.busy;
      if(!d.busy)row.onclick=e=>{if(e.target!==edit)edit.click()};
      row.append(edit,document.createTextNode(d.busy?'编辑中':'接手 ›'));
      $('remoteDrafts').append(row);
    }
    if(!submitting){
      $('fetchWork').disabled=!!link?.pending;
      if(link?.message)$('linkResult').textContent=link.message;
    }
  }catch(e){
    $('remoteInfo').textContent='无法读取电脑待导入，请检查连接和电脑端版本。';
    $('remoteCount').textContent='';
    $('remoteDrafts').replaceChildren();
    $('fetchWork').disabled=false;
  }finally{checking=false;}
}
async function clearShared(){
  if(shared)await api('/phone/shared',{url:shared});
  shared='';
}
click('clearWork',async()=>{await clearShared();$('work').value='';$('work').focus()});
click('fetchWork',async()=>{
  const url=$('work').value.match(/https:\/\/[^\s<>"，。！？【】（）]+/i)?.[0].replace(/[).,;!\]]+$/,'');
  if(!url)throw new Error('请使用完整的 HTTPS 作品链接。短链接请先在浏览器打开，再复制详情页地址。');
  if(!online)await connect(false);
  if(!online || submitting)return;
  submitting=true;$('fetchWork').disabled=true;
  try {
    const result=await api('/api/phone/link',{url});
    $('linkResult').textContent=result.message;
    $('work').value=url;
    tell('');
    await clearShared();
  }catch(e){
    $('fetchWork').disabled=false;tell(e);
  }finally{submitting=false;}
});
window.phoneShared=()=>refresh().catch(tell);
let pageItems=[], viewing=-1, moving=false, viewedId;
function open(index) {
  const item=pageItems[index];
  if(!item)return;
  viewing=offset+index;
  viewedId=item.id;
  $('position').textContent=(viewing+1)+' / '+state.count;
  $('previousItem').disabled=viewing===0;
  $('nextItem').disabled=viewing+1>=state.count;
  const kind=item.kind, tag=kind==='audio'||kind==='video'?kind:'img';
  const player=document.createElement(tag);
  if(tag==='video')player.poster='/phone/thumb/'+item.id;
  player.src='/phone/file/'+item.id;
  if(tag!=='img'){player.controls=true;player.autoplay=true;}
  player.onerror=()=>{if(player.isConnected)$('viewer').querySelector('p').textContent='此设备无法播放该格式 · '+item.name};
  $('stage').replaceChildren(player);
  $('viewer').querySelector('p').textContent=item.name;
  if(!$('viewer').open)$('viewer').showModal();
}
async function step(delta) {
  const next=viewing+delta;
  if(moving || next<0 || next>=state.count)return;
  moving=true;
  try {
    offset=Math.floor(next/60)*60;
    await grid();
    if($('viewer').open)open(next-offset);
  } finally {moving=false;}
}
click('share',()=>{
  if(moving || !$('viewer').open)return;
  $('stage').querySelector('video,audio')?.pause();
  return api('/phone/share',{id:viewedId,offline:true});
});
click('previousItem',()=>step(-1));
click('nextItem',()=>step(1));
swipePictures($('stage'),'img',delta=>step(delta).catch(tell));
async function grid() {
  if(offset>=state.count)offset=0;
  const key=[offset,state.count,state.size,state.message].join();
  if(key===lastGrid)return;
  const {items}=await api('/phone/page?offset='+offset);
  pageItems=items;
  lastGrid=key;
  $('grid').replaceChildren();
  for(const [index,item] of items.entries()) {
    const b=button(item.name,()=>open(index)), img=document.createElement('img');
    img.alt=item.kind==='audio'?'音频':'离线媒体';img.loading='lazy';
    img.src='/phone/thumb/'+item.id;
    b.prepend(img);$('grid').append(b);
  }
  $('pager').hidden=state.count<=60;
  $('prev').disabled=offset===0;$('next').disabled=offset+60>=state.count;
  $('page').textContent=(1+offset/60)+' / '+Math.ceil(state.count/60);
}
async function refresh() {
  const first=!state;
  state=await api('/phone/state');
  if(first){$('address').value=state.address;$('pair').hidden=state.paired;}
  if(state.shared && state.shared!==shared){
    shared=state.shared;$('work').value=shared;
    $('inbox').scrollIntoView();
  }
  if(state.paired)$('addressLine').textContent=state.address;
  $('forget').hidden=!state.paired;
  $('clear').disabled=state.busy;
  $('sync').disabled=state.busy || !state.paired;
  $('space').textContent=state.count+' 件 · '+(state.size/1048576).toFixed(1)+' MB';
  $('syncState').textContent=state.message || (state.count?'可直接打开本机副本':'默认只在电脑保存。可选择要保留在手机上的媒体。');
  if(state.progress)tell(state.progress);
  showDrafts();await grid();await remoteDrafts();
}
function chips() {
  $('chosen').replaceChildren();
  for(const key of ['tags','groups','items']) for(const id of scope[key]||[]) {
    const name=scope.names?.[key+id] || ({tags:'标签',groups:'组',items:'媒体'})[key]+' #'+id;
    $('chosen').append(button(name+' ×',()=>{
      scope[key]=scope[key].filter(v=>v!==id);delete scope.names?.[key+id];chips();return find();
    }));
  }
}
async function find() {
  const n=++version,kind=$('kind').querySelector('[aria-pressed=true]').dataset.kind,keyword=$('keyword').value.trim();
  $('matches').replaceChildren();
  if(!online)return;
  let rows;
  if(kind==='tags'){
    tags??=(await api('/api/bootstrap')).tags;
    rows=searchTags(tags,foldTagQuery(keyword));
  } else if(kind==='groups')rows=(await api('/api/groups?keyword='+encodeURIComponent(keyword))).items;
  else rows=(await api('/api/media?spec='+encodeURIComponent(JSON.stringify({keyword})))).items.filter(v=>v.media_type!=='group');
  if(n!==version)return;
  for(const item of rows.filter(v=>!scope[kind]?.includes(v.id)).slice(0,24)){
    const label=item.name||item.alias||item.original_name||'#'+item.id;
    $('matches').append(button('＋ '+label,()=>{
      (scope[kind]??=[]).push(item.id);
      (scope.names??={})[kind+item.id]=label;chips();return find();
    }));
  }
  if(!$('matches').children.length)$('matches').textContent='没有其他匹配项';
}
click('enter',()=>online && update ? location.replace('/') : connect(true));
click('linkJump',()=>{$('inbox').scrollIntoView();$('work').focus({preventScroll:true});});
click('offlineJump',()=>$('offline').scrollIntoView());
click('change',()=>{$('pair').hidden=!$('pair').hidden;});
$('pair').onsubmit=e=>{e.preventDefault();connect(!$('work').value,{address:$('address').value,code:$('code').value})};
click('forget',async()=>{
  if(!confirm('解除此手机的配对并清空离线副本？请同时在电脑上撤销设备。'))return;
  await api('/phone/forget',{});location.reload();
});
click('album',()=>api('/phone/pick',{album:true}));
click('files',()=>api('/phone/pick',{album:false}));
window.phonePicked=async id=>{
  if(online)location.href='/#edit?upload='+id;
  else {await refresh();tell('已暂存在手机，连接电脑后点击批次继续编辑。');}
};
click('configure',async()=>{
  if(!online)await connect(false);
  if(!online)return;
  scope=JSON.parse(JSON.stringify(state.scope));
  $('favorites').checked=!!scope.favorites;$('all').checked=!!scope.all;
  $('scope').hidden=false;chips();await find();
});
let searchTimer,composing=false;
function filterOffline() {
  clearTimeout(searchTimer);
  if(!composing)searchTimer=setTimeout(()=>find().catch(tell),250);
}
$('keyword').addEventListener('compositionstart',()=>{composing=true;clearTimeout(searchTimer)});
$('keyword').addEventListener('compositionend',()=>{composing=false;filterOffline()});
$('keyword').oninput=filterOffline;
$('kind').onclick=e=>{
  const choice=e.target.closest('[data-kind]');
  if(!choice)return;
  for(const button of $('kind').children)button.setAttribute('aria-pressed',String(button===choice));
  clearTimeout(searchTimer);
  find().catch(tell);
};
$('scope').onsubmit=e=>{
  e.preventDefault();
  if(composing)return;
  clearTimeout(searchTimer);
  find().catch(tell);
};
click('saveScope',async()=>{
  scope.all=$('all').checked;scope.favorites=$('favorites').checked;
  if(scope.all&&!confirm('保存全部媒体会占用较多手机空间，继续？'))return;
  try {await api('/phone/scope',scope);$('scope').hidden=true;await refresh();}catch(e){tell(e)}
});
click('cancel',()=>{$('scope').hidden=true});
click('sync',async()=>{await api('/phone/sync',{});await refresh()});
click('clear',async()=>{
  if(!confirm('清空手机离线副本并重置范围？电脑媒体和待导入文件都将保留。'))return;
  await api('/phone/clear',{});$('scope').hidden=true;await refresh();
});
click('prev',()=>{offset-=60;return grid()});
click('next',()=>{offset+=60;return grid()});
click('close',()=>$('viewer').close());
$('viewer').onclose=()=>{$('stage').replaceChildren();viewing=-1;};
(async()=>{
  await refresh();
  if(state.paired) await connect(!location.hash && !state.shared);
  else status(false,'首次使用');
  setInterval(()=>{if(!document.hidden)refresh().catch(tell)},2500);
  setInterval(()=>{
    if(!online && !pending && state.paired && !document.hidden && !$('code').value &&
       $('address').value===state.address && !document.querySelector('input:focus')) connect(false);
  },20000);
})().catch(tell);
