// Exercise the background worker with simulated Chrome and server replies.
import assert from 'node:assert/strict';
import {setTimeout as delay} from 'node:timers/promises';

const origin = 'http://127.0.0.1:8080';
const tool = {id:1, windowId:1, url:origin+'/'};
const source = {id:2, windowId:1, url:'https://www.pixiv.net/artworks/123'};
const discovery = {application:'media-files-manager', origin, protocol:2, key:'a'.repeat(40)};
const events = [];
let click, finishing, resultRequests = 0;
const ignore = async () => {};
const listener = {addListener() {}};

globalThis.chrome = {
  storage:{local:{remove:ignore, get:async()=>discovery, set:ignore}},
  runtime:{id:'fake', getManifest:()=>({version:'test', action:{default_title:'获取作品'}}),
    onMessage:{addListener(fn){click=()=>new Promise(resolve=>fn({type:"mfm-capture-shortcut"},{id:"fake",frameId:0,tab:source},resolve));}}, onInstalled:listener, onStartup:listener},
  alarms:{onAlarm:listener},
  action:{onClicked:{addListener(fn){click=fn;}}, setTitle:ignore, setBadgeBackgroundColor:ignore,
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
  constructor() { queueMicrotask(()=>{this.readyState=1;this.onopen();}); }
  send() {}
};
const setIntervalReal = globalThis.setInterval;
globalThis.setInterval = (...args) => setIntervalReal(...args).unref();
globalThis.fetch = async (value, options) => {
  const url = new URL(value);
  if (url.hostname==='i.pximg.net') return new Response('synthetic file');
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
assert.equal(events.some(([event,arg])=>event==='badge' && arg==='待确认'),false);

events.length = 0;
finishing = {upload_id:'second',open_editor:false,task_id:'job'};
await click();
await waitFor(()=>resultRequests===1);
assert.equal(events.some(([event,arg])=>event==='activate' || event==='notice' || arg==='待确认'),false);
await waitFor(()=>events.some(([event])=>event==='notice'));
assert.deepEqual(events.filter(([event,arg])=>event!=='badge' || arg==='待确认'),
  [['badge','待确认'],['notice',source.url]]);
