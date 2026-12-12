import assert from 'node:assert/strict';
import {setTimeout as delay} from 'node:timers/promises';

const web='http://127.0.0.1:8765', desktop='http://127.0.0.1:8766';
const peer={origin:desktop,key:'desktop-fixture-'.repeat(3),mode:'desktop'};
const stored={...peer,peer_desktop:peer,preferred_mode:'desktop'};
const listeners={}, sockets=[], probed=new Set();
const event=name=>({addListener(fn){listeners[name]=fn;}});
let resumeDesktop, resumeTab;
const desktopGate=new Promise(resolve=>{resumeDesktop=resolve;});
const tabGate=new Promise(resolve=>{resumeTab=resolve;});
const noop=async()=>{};
globalThis.chrome={
  runtime:{id:'fixture',onMessage:event('message'),onInstalled:event('installed'),onStartup:event('startup'),
    getManifest:()=>({version:'test',action:{default_title:'采集'}}),getURL:file=>'chrome-extension://fixture/'+file},
  storage:{local:{get:async()=>({...stored}),set:async value=>Object.assign(stored,value)}},
  tabs:{query:async options=>options.url?[{id:1,url:'http://127.0.0.1:49152/'}]:[]},
  scripting:{executeScript:()=>tabGate},
  action:{setBadgeText:noop,setTitle:noop,onClicked:event('action')},
  contextMenus:{onClicked:event('menu')},windows:{},alarms:{onAlarm:event('alarm')}
};
globalThis.WebSocket=class {
  static OPEN=1;
  constructor(url){
    this.readyState=0;
    const port=new URL(url).port;
    sockets.push(port);
    (port==='8766'?desktopGate:Promise.resolve()).then(()=>{
      this.readyState=1;this.onopen();
    });
  }
  send(){}
  close(){this.readyState=3;this.onclose?.();}
};
globalThis.fetch=async (url,options)=>{
  if(!url.endsWith('/bridge/discover'))return Response.json({});
  const origin=new URL(url).origin;
  probed.add(origin);
  assert.equal(options.redirect,'error');
  assert.equal(options.credentials,'omit');
  if(origin===desktop)await desktopGate;
  if(origin!==web && origin!==desktop)throw Error('unused locator');
  return Response.json({application:'media-files-manager',protocol:2,mode:origin===web?'web':'desktop',
    key:origin===web?'web-fixture-'.repeat(4):peer.key});
};
const realTimeout=globalThis.setTimeout,realInterval=globalThis.setInterval;
globalThis.setTimeout=(...args)=>realTimeout(...args).unref();
globalThis.setInterval=(...args)=>realInterval(...args).unref();
await import('../app/extension/background.js');
const message=(packet,sender={id:'fixture'})=>new Promise(resolve=>listeners.message(packet,sender,resolve));
const started=performance.now();
const first=await Promise.race([
  message({type:'mfm-connection-status',retry:true}),
  delay(900,null,{ref:false}).then(()=>{throw Error('Fast web endpoint waited for the stalled desktop or tab');})
]);
const elapsed=performance.now()-started;
assert.equal(first.origin,web);
assert.equal(stored.origin,web);
assert.deepEqual(first.targets.map(t=>t.mode),['web']);
assert.ok(probed.has(web) && probed.has(desktop));
// The user changes the destination while the previous preferred peer is still starting.
assert.equal((await message({type:'work-select',origin:web},{id:'fixture',url:chrome.runtime.getURL('work.html')})).ok,true);
resumeDesktop();
await delay(20);
assert.deepEqual((await message({type:'mfm-connection-status'})).targets.map(t=>t.mode).sort(),['desktop','web']);
assert.equal(stored.origin,web);
assert.equal(sockets.filter(port=>port==='8765').length,1);
assert.equal(sockets.filter(port=>port==='8766').length,1);
resumeTab([{result:null}]);
console.log('Web ready in '+elapsed.toFixed(1)+' ms with the desktop handshake and tab lookup held open.');
