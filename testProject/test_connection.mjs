import assert from 'node:assert/strict';
import {pathToFileURL} from 'node:url';
import path from 'node:path';
const root=path.resolve(import.meta.dirname,'..');
const config={};const listeners={};const sockets=[];let optionsOpened=0;
const defaultTitle='Synthetic capture action';
let badge='',actionTitle=defaultTitle;
let info={origin:'http://127.0.0.1:19327',key:'synthetic-key-'.repeat(4),protocol:2,mode:'desktop',application:'media-files-manager',instance:'fixture'};
let toolOpen=false,failSocket=false;
const event=name=>({addListener(fn){listeners[name]=fn;}});
globalThis.chrome={
 storage:{local:{get:async()=>({...config}),set:async value=>Object.assign(config,value)}},
 runtime:{id:'a'.repeat(32),getURL:p=>'chrome-extension://fixture/'+p,getManifest:()=>({version:'1.1.0',action:{default_title:defaultTitle}}),onMessage:event('message'),onInstalled:event('installed'),onStartup:event('startup'),openOptionsPage:async()=>optionsOpened++},
 tabs:{onUpdated:event("tabUpdated"),query:async()=>toolOpen?[{id:1,url:'http://127.0.0.1:9999/other',active:false},{id:2,url:info.origin+'/',active:true}]:[],update:async()=>{},create:async()=>{}},
 windows:{update:async()=>{}},
 scripting:{executeScript:async ({target})=>[{result:target.tabId===2?{...info}:null}]},
 action:{setBadgeBackgroundColor:async()=>{},setBadgeText:async({text})=>{badge=text;},setTitle:async({title})=>{actionTitle=title;},onClicked:event('action')},
 contextMenus:{onClicked:event('menu')},
 alarms:{create(){},onAlarm:event('alarm')},declarativeNetRequest:{updateSessionRules:async()=>{}}
};
const realTimeout=globalThis.setTimeout,realInterval=globalThis.setInterval;
globalThis.setTimeout=(fn,ms)=>{const t=realTimeout(fn,ms);if(ms!==750)t.unref();return t;};
globalThis.setInterval=(fn,ms)=>{const t=realInterval(fn,ms);t.unref();return t;};
globalThis.fetch=async()=>{throw new Error('fixture offline');};
class WS{
 static CONNECTING=0;static OPEN=1;static CLOSED=3;
 constructor(url){this.url=url;this.readyState=0;this.sent=[];sockets.push(this);queueMicrotask(()=>{if(failSocket){this.onerror?.();return;}this.readyState=1;this.onopen?.();});}
 send(data){this.sent.push(JSON.parse(data));}
 close(){this.readyState=3;queueMicrotask(()=>this.onclose?.());}
}
globalThis.WebSocket=WS;
await import(pathToFileURL(path.join(root,'app/extension/background.js')).href);
const settle=async()=>{for(let i=0;i<10;i++)await new Promise(setImmediate);};
const message=(data,sender={id:chrome.runtime.id})=>new Promise(resolve=>listeners.message(data,sender,resolve));
await settle();
// First install: no manager tab, previous credentials, or web service.
assert.equal(config.origin,undefined);
assert.equal(sockets.length,0);
const initialPanel={id:chrome.runtime.id,url:chrome.runtime.getURL('work.html')};
assert.ok((await message({type:'work-preview'},initialPanel)).disconnected);
const challenge='1234567890abcdef'.repeat(2);
const pair={type:'work-pair-desktop',port:19327,challenge};
assert.ok(!listeners.message(pair,{id:chrome.runtime.id,url:'https://example.org/'},()=>{}));
let enrollments=0;
const offlineFetch=globalThis.fetch;
globalThis.fetch=async (url,options)=>{
  if(!url.endsWith('/bridge/desktop-pair'))return Response.json({});
  assert.equal(url,info.origin+'/bridge/desktop-pair');
  assert.equal(options.redirect,'error');
  assert.deepEqual(JSON.parse(options.body),{challenge,begin:enrollments===0});
  enrollments++;
  return Response.json(enrollments===1?{pending:true}:info);
};
assert.deepEqual(await message(pair,initialPanel),{ok:true});
assert.equal(enrollments,2);
globalThis.fetch=offlineFetch;
const originalPeer=config.peer_desktop;
assert.equal(config.origin,info.origin);assert.equal(config.key,info.key);
assert.equal(optionsOpened,0);
assert.equal((await message({type:'mfm-connection-status'})).phase,'connected');
assert.equal(sockets[0].sent[0].type,'hello');assert.equal(sockets[0].sent[0].version,'1.1.0');
// An error followed by a successful capture on the same connection must restore the action.
const toolTabs=chrome.tabs.query,discoveryScript=chrome.scripting.executeScript,offline=globalThis.fetch;
const createTab=chrome.tabs.create;
const createdTabs=[];
let desktopShown=true;
globalThis.fetch=async()=>Response.json({shown:desktopShown});
chrome.tabs.query=async()=>[{id:4,url:info.origin+'/connect-chrome'}];
chrome.tabs.create=async tab=>createdTabs.push(tab);
sockets[0].onmessage({data:JSON.stringify({type:'show'})});
await settle();
assert.equal(createdTabs.length,0);
desktopShown=false;
sockets[0].onmessage({data:JSON.stringify({type:'show'})});
await settle();
assert.equal(createdTabs.length,0,'A desktop command must never open a manager tab');
chrome.tabs.query=toolTabs;
chrome.tabs.create=createTab;
globalThis.fetch=offline;
let activeUrl='https://example.org/',finished=0;
chrome.tabs.query=async options=>options.active?[{id:3,url:activeUrl}]:toolTabs(options);
const imageUrl='https://i.pximg.net/img-original/fixture_p0.png';
chrome.scripting.executeScript=async options=>options.target.tabId===3
  ? [{result:{assets:[{url:imageUrl,kind:'image'}]}}] : discoveryScript(options);
globalThis.fetch=async url=>{
  if(url===imageUrl)return new Response(new Uint8Array([1]));
  if(url.endsWith('/bridge/finish'))finished++;
  return Response.json(url.endsWith('/bridge/prepare')?{upload_id:'fixture'}:{});
};
await message({type:'mfm-capture-shortcut'},{id:chrome.runtime.id,frameId:0,tab:{id:3,url:activeUrl}});
assert.equal(badge,'!');assert.match(actionTitle,/请打开/);
activeUrl='https://www.pixiv.net/artworks/1';
await message({type:'mfm-capture-shortcut'},{id:chrome.runtime.id,frameId:0,tab:{id:3,url:activeUrl}});
assert.equal(finished,1);assert.equal(badge,'');assert.equal(actionTitle,defaultTitle);
sockets.at(-1).onmessage({data:JSON.stringify({type:'capture_shortcut',value:'Ctrl+Alt+K'})});
await settle();
assert.equal(config.capture_shortcut,'Ctrl+Alt+K');
const sender = {id:chrome.runtime.id,frameId:0,tab:{id:3,url:activeUrl}};
await message({type:'mfm-capture-shortcut'},sender);
assert.equal(finished,2);
await message({type:'mfm-capture-shortcut'},{...sender,tab:{id:4,url:activeUrl}});
assert.equal(finished,2);
// Signed CDN addresses are needed for the two downloads, but not by the local tool.
const streams = ['video','audio'].map((kind,index)=>({
  kind,capture_type:'video',url:'https://media.bilivideo.com/private-path/'+index+'.m4s?ticket=fixture'
}));
const transferred = [], uploads = [];
let metadata;
activeUrl='https://www.bilibili.com/video/BV1234567890/?p=2';
chrome.scripting.executeScript=async options=>{
  if(options.target.tabId!==3)return discoveryScript(options);
  assert.equal(options.func.name,'readBilibiliPage');
  return [{result:{site:'bilibili',source_url:activeUrl,page_count:1,assets:streams,
    author:{id:'1',name:'Fixture',avatar_url:'https://example.org/private-avatar'}}}];
};
globalThis.fetch=async (url,options)=>{
  if(streams.some(stream=>stream.url===url)){
    transferred.push(url);assert.equal(options.credentials,'omit');
    return new Response(new Uint8Array([1]));
  }
  if(url.endsWith('/bridge/prepare'))metadata=JSON.parse(options.body);
  if(url.includes('/bridge/image?'))uploads.push(new URL(url).searchParams.get('index'));
  return Response.json(url.endsWith('/bridge/prepare')?{upload_id:'fixture'}:{});
};
await message({type:'mfm-capture-shortcut'},{id:chrome.runtime.id,frameId:0,tab:{id:3,url:activeUrl}});
assert.equal(badge,'');
assert.deepEqual(transferred,streams.map(s=>s.url));assert.deepEqual(uploads,['0','1']);
assert.deepEqual(metadata.assets.map(a=>[a.kind,a.url]),[['video','https://media.bilivideo.com/'],['audio','https://media.bilivideo.com/']]);
assert.doesNotMatch(JSON.stringify(metadata),/ticket=|private-/);

// The floating commands distinguish animated WebP from still WebP using the
// original bytes, and the upload reuses the same download.
const rule34Source='https://rule34.xxx/index.php?page=post&s=view&id=901';
const webpDownload='https://wimg.rule34.xxx/images/12/fixture.webp?session=demo';
let rule34Downloads=0, preparedWebp, uploadedWebp;
activeUrl=rule34Source;
chrome.scripting.executeScript=async options=>{
  if(options.target.tabId!==3)return discoveryScript(options);
  assert.equal(options.func.name,'readRule34Page');
  return [{result:{site:'rule34',source_url:rule34Source,page_count:1,assets:[{
    url:webpDownload,format:'webp',kind:'image',capture_type:'image'
  }]}}];
};
const animatedWebpHeader=Buffer.from('524946461600000057454250565038580a00000002000000010000010000','hex');
globalThis.fetch=async (url,options)=>{
  if(url===webpDownload){
    rule34Downloads++;
    assert.equal(options.credentials,'omit');
    return new Response(animatedWebpHeader);
  }
  if(url.endsWith('/bridge/prepare'))preparedWebp=JSON.parse(options.body);
  if(url.includes('/bridge/image?'))uploadedWebp=Buffer.from(await options.body.arrayBuffer());
  return Response.json(url.endsWith('/bridge/prepare')?{upload_id:'fixture'}:{});
};
sockets.at(-1).onmessage({data:JSON.stringify({type:'capture_image'})});
await settle();
assert.equal(rule34Downloads,1);assert.equal(preparedWebp,undefined);
assert.match(actionTitle,/当前作品没有图片/);
sockets.at(-1).onmessage({data:JSON.stringify({type:'capture_animation'})});
await settle();
assert.equal(rule34Downloads,2);assert.deepEqual(uploadedWebp,animatedWebpHeader);
assert.equal(preparedWebp.assets[0].capture_type,'animation');
assert.equal(preparedWebp.assets[0].url,'https://wimg.rule34.xxx/images/12/fixture.webp');
assert.equal(badge,'');

const danbooruPage='https://danbooru.donmai.us/posts/999999901';
const pngOriginal='https://cdn.donmai.us/original/ab/cd/abcd0123456789abcdef0123456789ab.png';
// A short synthetic PNG header is enough for the worker to inspect the control chunk.
const apngHeader=Buffer.from('89504e470d0a1a0a000000086163544c000000020000000000000000','hex');
activeUrl=danbooruPage;
let danbooruDownloads=0, preparedPng, uploadedPng;
chrome.scripting.executeScript=async options=>{
  if(options.target.tabId!==3)return discoveryScript(options);
  assert.equal(options.func.name,'readDanbooruPage');
  return [{result:{site:'danbooru',source_url:danbooruPage,page_count:1,assets:[{
    url:pngOriginal+'?ticket=fixture', format:'png', kind:'image', capture_type:'image'
  }]}}];
};
globalThis.fetch=async (url,options)=>{
  if(url===pngOriginal+'?ticket=fixture'){
    danbooruDownloads++;
    assert.equal(options.credentials,'omit');
    return new Response(apngHeader);
  }
  if(url.endsWith('/bridge/prepare'))preparedPng=JSON.parse(options.body);
  if(url.includes('/bridge/image?'))uploadedPng=Buffer.from(await options.body.arrayBuffer());
  return Response.json(url.endsWith('/bridge/prepare')?{upload_id:'fixture'}:{});
};
sockets.at(-1).onmessage({data:JSON.stringify({type:'capture_animation'})});
await settle();
assert.equal(danbooruDownloads,1);
assert.equal(preparedPng.assets[0].capture_type,'animation');
assert.equal(preparedPng.assets[0].url,pngOriginal);
assert.deepEqual(uploadedPng,apngHeader);
assert.equal(badge,'');
// Preview three items, change selection, and verify that only the requested original arrives.
activeUrl='https://www.pixiv.net/artworks/345';
const panel={id:chrome.runtime.id,url:chrome.runtime.getURL('work.html')};
const pages=[0,1,2].map(i=>({url:'https://i.pximg.net/img-original/345_p'+i+'.png',kind:'image'}));
const requests=[];
let selectedBody;
chrome.scripting.executeScript=async options=>options.target.tabId===3 ? [{result:{
  source_url:activeUrl,assets:pages,title:'Fixture gallery',author:{name:'A'},page_count:3}}] : discoveryScript(options);
globalThis.fetch=async (url,options)=>{
  if(url.startsWith('https://i.pximg.net/')) {requests.push(url);return new Response('fixture')}
  if(url.endsWith('/bridge/show-desktop'))return Response.json({shown:true});
  if(url.endsWith('/bridge/work-status'))return Response.json({state:'none',drafts:[],positions:{},media_ids:[],count:0});
  if(url.endsWith('/bridge/prepare'))selectedBody=JSON.parse(options.body);
  return Response.json(url.endsWith('/bridge/prepare')?{upload_id:'fixture'}:{});
};
chrome.tabs.get=async id=>({id,url:activeUrl});
const normalFetch=globalThis.fetch;
globalThis.fetch=async(url,options)=>url.endsWith('/bridge/work-status')
  ? Response.json({state:'partial',drafts:[],positions:{},media_ids:[1],count:1}) : normalFetch(url,options);
listeners.tabUpdated(3,{status:'complete'},{id:3,active:true,url:activeUrl});
await settle();assert.equal(badge,'');assert.match(actionTitle,/部分/);
globalThis.fetch=normalFetch;
const preview=await message({type:'work-preview'},panel);
assert.equal(preview.items.length,3);assert.equal(requests.length,0);
const pick={type:'work-get',tab:preview.tab,signature:preview.signature,positions:[1,3]};
assert.equal((await message(pick,panel)).ok,true);
assert.deepEqual(requests,[pages[0].url,pages[2].url]);
assert.deepEqual(selectedBody.work_positions,[1,3]);assert.equal(selectedBody.work_total,3);
pages.reverse();
assert.match((await message(pick,panel)).error,/变化/);
assert.equal(requests.length,2);
// The toolbar checks the target's live status before downloading any originals.
const clicked={id:3,url:activeUrl,windowId:5,active:true};
const popups=[],windows=[],notices=[];
chrome.action.setPopup=async details=>popups.push(details);
chrome.action.openPopup=async ({windowId})=>popups.push(windowId);
chrome.windows.create=async details=>windows.push(details);
const galleryScript=chrome.scripting.executeScript;
chrome.scripting.executeScript=async options=>options.func.name==='showCaptureNotice'
  ? notices.push(options.args[1]) : galleryScript(options);
const empty={state:'none',count:0,positions:{},media_ids:[],drafts:[]};
let liveStatus=empty,prepares=0,probes=0;
globalThis.fetch=async (url,options)=>{
  if(url.endsWith('/bridge/work-status') && JSON.parse(options.body).total){
    probes++;
    assert.equal(new URL(url).origin,info.origin);
    assert.deepEqual(JSON.parse(options.body),{source_url:clicked.url,total:3});
    return Response.json(liveStatus);
  }
  if(url.endsWith('/bridge/prepare'))prepares++;
  return normalFetch(url,options);
};
requests.length=0;
await listeners.action(clicked);
assert.equal(probes,1);assert.equal(prepares,1);
assert.deepEqual(requests,pages.map(p=>p.url));
assert.deepEqual(selectedBody.work_positions,[1,2,3]);
assert.deepEqual(popups,[]);assert.deepEqual(windows,[]);
requests.length=0;
for(const conflict of [{state:'saved',count:3},{state:'partial',count:1},{state:'linked',count:4},{drafts:['waiting']}]){
  liveStatus={...empty,...conflict};
  await listeners.action(clicked);
  assert.deepEqual(popups.splice(0),[{tabId:3,popup:'work.html'},5,{tabId:3,popup:''}]);
}
assert.deepEqual(requests,[]);assert.equal(prepares,1);
assert.deepEqual(notices,[]);
liveStatus={};
await listeners.action(clicked);
assert.match(notices.pop(),/入库状态/);
assert.equal(prepares,1);assert.deepEqual(popups,[]);assert.deepEqual(windows,[]);
liveStatus=empty;
const toolbarFetch=globalThis.fetch;
globalThis.fetch=async (url,options)=>{
  const response=await toolbarFetch(url,options);
  if(url.endsWith('/bridge/work-status'))activeUrl='https://www.pixiv.net/artworks/999';
  return response;
};
await listeners.action(clicked);
assert.match(notices.pop(),/标签页已变化/);
assert.equal(prepares,1);assert.deepEqual(popups,[]);assert.deepEqual(windows,[]);
activeUrl=clicked.url;
globalThis.fetch=toolbarFetch;
await listeners.action(clicked);
assert.equal(prepares,2);assert.deepEqual(popups,[]);assert.deepEqual(windows,[]);
assert.equal(badge,'');
await listeners.menu({menuItemId:'work-panel'},clicked);
assert.deepEqual(popups.splice(0),[{tabId:3,popup:'work.html'},5,{tabId:3,popup:''}]);
assert.equal(prepares,2);
// A standalone panel must still read and submit the original tab while it has focus.
chrome.action.openPopup=async()=>{throw Error('unavailable')};
liveStatus={...empty,drafts:['waiting']};
await listeners.action(clicked);
assert.equal(windows.length,1);
assert.equal(windows[0].url,panel.url+'?tab=3');
assert.equal(popups.at(-1).popup,'');
const standalone={...panel,url:windows[0].url};
assert.equal(listeners.message({type:'work-preview'},{...panel,url:'https://example.org/work.html?tab=3'},()=>{}),false);
chrome.tabs.query=async options=>options.active?[{id:99,url:standalone.url}]:toolTabs(options);
chrome.tabs.get=async id=>({...clicked,id});
const loaded=await message({type:'work-preview'},standalone);
assert.equal(loaded.tab.id,3);
assert.equal((await message({...pick,signature:loaded.signature},standalone)).ok,true);
assert.equal(prepares,3);
chrome.tabs.get=async id=>({...clicked,id,active:false});
assert.match((await message({...pick,signature:loaded.signature},standalone)).error,/已切换/);
assert.equal(prepares,3);
chrome.tabs.query=toolTabs;chrome.scripting.executeScript=discoveryScript;globalThis.fetch=offline;
// A tool moved to another port supplies fresh connection information automatically.
const other={...info,mode:'web',origin:'http://127.0.0.1:19123'};
globalThis.fetch=async()=>Response.json({desktop:true});
await message({type:'mfm-discovered',...other},{id:chrome.runtime.id,tab:{url:other.origin+'/'}});
assert.equal(config.origin,info.origin,'A browser tab must not replace a live desktop pairing');
const dual=await message({type:'work-select',origin:other.origin},panel);
assert.equal(dual.ok,true);
await message({type:'mfm-discovered',...info},{id:chrome.runtime.id,tab:{url:info.origin+'/connect-chrome'}});
assert.equal(config.origin,other.origin,'Background discovery must preserve a chosen destination');
const sentTo=[];
globalThis.fetch=async(url,options)=>{
  if(url.endsWith('/bridge/show-desktop')) sentTo.push(new URL(url).origin);
  return Response.json({shown:true});
};
const desktopSocket=sockets.find(s=>s.url.startsWith(info.origin.replace('http:','ws:')));
const webSocket=sockets.find(s=>s.url.startsWith(other.origin.replace('http:','ws:')));
desktopSocket.onmessage({data:JSON.stringify({type:'show'})});
webSocket.onmessage({data:JSON.stringify({type:'show'})});
await settle();
assert.deepEqual(sentTo.sort(),[info.origin,other.origin].sort());
// Commands from each ball retain its own endpoint while the popup is set to web.
const captures=[];
chrome.tabs.query=async options=>options.active?[{id:3,url:activeUrl}]:toolTabs(options);
chrome.scripting.executeScript=async options=>options.target.tabId===3 ? [{result:{
  source_url:activeUrl,assets:[pages[0]],title:'Fixture',author:{name:'A'},page_count:1}}] : discoveryScript(options);
globalThis.fetch=async url=>{
  if(url.startsWith('https:'))return new Response('fixture');
  if(url.endsWith('/bridge/prepare'))captures.push(new URL(url).origin);
  return Response.json(url.endsWith('/bridge/prepare')?{upload_id:'fixture'}:{shown:true});
};
desktopSocket.onmessage({data:JSON.stringify({type:'capture'})});
webSocket.onmessage({data:JSON.stringify({type:'capture'})});
await settle();
assert.deepEqual(captures.sort(),[info.origin,other.origin].sort());
chrome.tabs.query=toolTabs;
chrome.scripting.executeScript=discoveryScript;
const stale=await message({...pick,origin:info.origin},panel);
assert.match(stale.error,/连接已变化/);
await message({type:'work-select',origin:info.origin},panel);
webSocket.close();
await settle();
globalThis.fetch=offline;
info={...info,origin:'http://127.0.0.1:19328',key:'replacement-key-'.repeat(4)};
const updated=await message({type:'mfm-discovered',...info},{id:chrome.runtime.id,tab:{url:info.origin+'/'}});
assert.equal(updated.phase,'connected');assert.equal(config.origin,info.origin);assert.equal(config.key,info.key);
const rejected=await message({type:'mfm-discovered',...info,origin:'http://127.0.0.1:5555'},{id:chrome.runtime.id,tab:{url:info.origin+'/'}});
assert.equal(rejected.phase,'error');assert.equal(config.origin,info.origin);
// A refused connection is explained, without asking for manual addresses or tokens.
toolOpen=false;failSocket=true;sockets.at(-1).close();await settle();
const unavailable=await message({type:'mfm-connection-status',retry:true});
assert.equal(unavailable.phase,'error');assert.match(unavailable.message,/本地服务无法访问/);
assert.equal(optionsOpened,0);
// Recognized old pages must produce an actionable diagnosis, not an endless search.
toolOpen=true;info={origin:info.origin,application:'media-files-manager',legacy:true};
const legacy=await message({type:'mfm-connection-status',retry:true});
assert.equal(legacy.phase,'error');assert.match(legacy.message,/旧版本服务/);
// A host-permission rejection must also be reported, rather than swallowed.
toolOpen=true;delete config.origin;delete config.key;
chrome.scripting.executeScript=async()=>{throw new Error('Cannot access contents of the page');};
const blocked=await message({type:'mfm-connection-status',retry:true});
assert.equal(blocked.phase,'error');assert.match(blocked.message,/Cannot access contents/);
// Simulate a fresh service worker at next browser startup, with no loopback tabs.
Object.assign(config,{...originalPeer,peer_desktop:originalPeer});
delete config.peer_web;
toolOpen=false;failSocket=false;
const socketsBefore=sockets.length;
await import(pathToFileURL(path.join(root,'app/extension/background.js')).href+'?restart');
await settle();
assert.equal(sockets.length,socketsBefore+1);
assert.equal(new URL(sockets.at(-1).url).port,'19327');
assert.equal((await message({type:'mfm-connection-status'})).phase,'connected');
assert.equal(optionsOpened,0);
console.log('Automatic discovery: first connection, port change, source validation and failure diagnostics passed');
