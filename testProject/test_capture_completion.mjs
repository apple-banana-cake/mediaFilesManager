// Exercise the background worker with simulated Chrome and server replies.
import assert from 'node:assert/strict';
import {setTimeout as delay} from 'node:timers/promises';

const origin = 'http://127.0.0.1:8080';
const tool = {id:1, windowId:1, url:origin+'/'};
const source = {id:2, windowId:1, url:'https://www.pixiv.net/artworks/123'};
const discovery = {application:'media-files-manager', origin, protocol:2, key:'a'.repeat(40)};
const events = [], sockets = [];
let click, toolbarClick, finishing, resultRequests = 0, desktop = false;
const ignore = async () => {};
const listener = {addListener() {}};

globalThis.chrome = {
  storage:{local:{remove:ignore, get:async()=>discovery, set:ignore}},
  runtime:{id:'fake', getManifest:()=>({version:'test', action:{default_title:'获取作品'}}),
    onMessage:{addListener(fn){click=()=>new Promise(resolve=>fn({type:"mfm-capture-shortcut"},{id:"fake",frameId:0,tab:source},resolve));}}, onInstalled:listener, onStartup:listener},
  alarms:{onAlarm:listener},
  contextMenus:{onClicked:listener},
  action:{onClicked:{addListener(fn){toolbarClick=fn;}}, setTitle:async ({tabId,title})=>{if(tabId) events.push(['title',title]);}, setBadgeBackgroundColor:ignore,
    async setBadgeText({text}) { events.push(['badge',text]); }},
  tabs:{async query(query){return query.active?[source]:[tool];},
    async update(id){events.push(['activate',id]);}},
  windows:{update:ignore},
  declarativeNetRequest:{updateSessionRules:ignore},
  scripting:{async executeScript({target,func,args}) {
    if (target.tabId===tool.id) return [{result:discovery}];
    if (func.name==='showCaptureNotice') { events.push(['notice', ...args]); return []; }
    assert.equal(func.name,'readPixiv');
    return [{result:{site:'pixiv',source_url:source.url,title:'样片',author:{id:'1',name:'作者'},
      assets:[{kind:'image',url:'https://i.pximg.net/img-original/fixture.png'}]}}];
  }}
};
globalThis.WebSocket = class {
  static OPEN = 1;
  readyState = 0;
  constructor(url) { this.url=url;sockets.push(this);queueMicrotask(()=>{this.readyState=1;this.onopen();}); }
  send(data) { const msg=JSON.parse(data);if(msg.type==='phone_link')events.push(['phone',msg.event]); }
};
const setIntervalReal = globalThis.setInterval;
globalThis.setInterval = (...args) => setIntervalReal(...args).unref();
globalThis.fetch = async (value, options) => {
  const url = new URL(value);
  if (url.hostname==='i.pximg.net') return new Response('synthetic file');
  if (url.pathname==='/bridge/show-desktop') {
    events.push(['desktop',desktop]);
    return Response.json({shown:desktop});
  }
  if (url.pathname==='/bridge/capture-result') {
    assert.deepEqual(JSON.parse(options.body),{task_id:'job',upload_id:'second'});
    resultRequests++;
    return Response.json(resultRequests===1 ? {pending:true} : {open_editor:false});
  }
  if (url.pathname==='/bridge/finish') return Response.json(finishing);
  if (url.pathname==='/bridge/prepare') return Response.json({upload_id:finishing.upload_id});
  return Response.json({});
};

async function waitFor(predicate) {
  const until = Date.now()+6500;
  while (!predicate() && Date.now()<until) await delay(20);
  assert.ok(predicate(), JSON.stringify(events));
}

await import('../app/extension/background.js');
finishing = {upload_id:'first',open_editor:true};
await click();
await waitFor(()=>events.some(([event])=>event==='activate'));
assert.deepEqual(events.filter(([event])=>event==='activate'), [['activate',1]]);
assert.equal(events.some(([event])=>event==='notice'),false);
assert.equal(events.some(([event,arg])=>event==='badge' && arg!==''),false);

events.length = 0;
desktop = true;
await click();
await waitFor(()=>events.some(([event])=>event==='desktop'));
assert.equal(events.some(([event])=>event==='activate'),false);

events.length = 0;
finishing = {upload_id:'second',open_editor:false,task_id:'job'};
await click();
await waitFor(()=>resultRequests===1);
assert.equal(events.some(([event,arg])=>event==='activate' || event==='notice' || event==='title'),false);
await waitFor(()=>events.some(([event])=>event==='notice'));
assert.deepEqual(events.filter(([event,arg])=>event!=='badge' || arg!==''),
  [['title','获取完成，等待确认导入'],['notice',source.url]]);

// A new X animation goes straight from the toolbar to the selected manager.
events.length=0;
source.url='https://x.com/artist/status/123/video/1';
const post='https://x.com/artist/status/123', video='https://video.twimg.com/fixture/640x480/test.mp4';
const script=chrome.scripting.executeScript, fetchFixture=globalThis.fetch;
chrome.scripting.executeScript=async options=>options.func.name==='readXPage'
  ? [{result:{source_url:post,tweet:{id_str:'123',user:{screen_name:'artist'},
    mediaDetails:[{type:'animated_gif',video_info:{variants:[{content_type:'video/mp4',url:video}]}}]}}}]
  : script(options);
finishing={upload_id:'animation',open_editor:false};
const steps=[];
globalThis.fetch=async (url,options)=>{
  if(url.endsWith('/bridge/work-status')){
    steps.push(JSON.parse(options.body));
    return Response.json({state:'none',drafts:[],count:0,positions:{},media_ids:[]});
  }
  if(url.endsWith('/bridge/prepare'))steps.push(JSON.parse(options.body).assets[0].capture_type);
  if(url===video){steps.push(url);return new Response('synthetic mp4');}
  if(url.endsWith('/bridge/finish'))steps.push('finished');
  return fetchFixture(url,options);
};
await toolbarClick(source);
await waitFor(()=>events.some(([event])=>event==='notice'));
assert.deepEqual(steps,[{source_url:post,total:1},'animation',video,'finished']);
assert.deepEqual(events.find(([event])=>event==='notice'),['notice',source.url]);

// A link uses the requesting connection, a fresh active tab, and the exact work.
const ws=sockets.findLast(socket=>socket.url.startsWith(origin.replace('http:','ws:')+'/'));
const ticket='b'.repeat(32);
const sendLink=url=>ws.onmessage({data:JSON.stringify({type:'phone_link',url,ticket})});
const fresh={...source, id:22, url:post, status:'complete', active:true};
const actions=[];
chrome.tabs.create=async props=>{actions.push(['new',props]);return fresh;};
chrome.tabs.get=async id=>{assert.equal(id,fresh.id);return fresh;};
chrome.tabs.query=async query=>query.active?[fresh]:[tool];
chrome.tabs.remove=async id=>actions.push(['close',id]);
let existing=false;
const previous=globalThis.fetch;
globalThis.fetch=async (url,options)=>{
  if(url.endsWith('/bridge/prepare'))actions.push(['prepared',JSON.parse(options.body).phone_ticket]);
  if(url.endsWith('/bridge/work-status') && existing)return Response.json({state:'none',drafts:['earlier']});
  return previous(url,options);
};
events.length=0;
sendLink('https://127.0.0.1/example');
assert.deepEqual(actions,[]);
assert.deepEqual(events,[['phone','failed']]);
sendLink(post);
await waitFor(()=>actions.some(([action])=>action==='close'));
assert.deepEqual(actions,[['new',{url:post,active:true}],['prepared',ticket],['close',22]]);
assert.equal(events.some(([e])=>e==='activate'||e==='notice'),false);
actions.length=0;
existing=true;
sendLink(post);
await waitFor(()=>events.some(([e,v])=>e==='phone'&&v==='draft'));
assert.equal(actions.some(([e])=>e==='prepared'),false);
actions.length=0;
events.length=0;
fresh.url='https://x.com/another/status/999';
sendLink(post);
await waitFor(()=>events.some(([e,v])=>e==='phone'&&v==='failed'));
assert.deepEqual(actions,[['new',{url:post,active:true}]]);
