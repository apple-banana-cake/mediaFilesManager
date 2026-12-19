// Runs against the disposable desktop test library and a fresh Chromium profile.
import assert from 'node:assert/strict';
import {spawn} from 'node:child_process';
import {once} from 'node:events';
import {cp,readFile,writeFile} from 'node:fs/promises';
import path from 'node:path';
import {setTimeout as delay} from 'node:timers/promises';

const [browser,profile,desktop,webPort,desktopLocator]=process.argv.slice(2);
const extension=path.join(profile,'test-extension');
await cp(path.resolve(import.meta.dirname,'../app/extension'),extension,{recursive:true});
// Keep all discovery traffic inside the fixture even if a personal manager is running.
const workerFile=path.join(extension,'background.js'), originalWorker=await readFile(workerFile,'utf8');
const fixturePorts = {web: webPort === '0' ? [] : [Number(webPort)], desktop: [Number(desktopLocator)]};
const fixtureWorker = originalWorker.replace(/^const discoveryPorts = \{[^}]+\};/m,
  'const discoveryPorts = ' + JSON.stringify(fixturePorts) + ';');
assert.notEqual(fixtureWorker,originalWorker);
// Headless Chromium has no clickable toolbar. Expose its handler only in the temporary copy.
await writeFile(workerFile,fixtureWorker+'\nglobalThis.testToolbarClick=toolbarClick;\n');
const manifest=JSON.parse(await readFile(path.join(extension,'manifest.json'),'utf8'));
const child=spawn(browser,['--headless','--no-first-run','--disable-gpu','--disable-background-networking',
  '--disable-sync','--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1',
  '--remote-debugging-address=127.0.0.1','--remote-debugging-port=0','--user-data-dir='+profile,
  '--load-extension='+extension,'--disable-extensions-except='+extension,'about:blank'],{windowsHide:true,stdio:'ignore'});
const exited=once(child,'exit');
const sockets=[];
async function until(label,read){
  for(let i=0;i<100;i++){
    const result=await read();
    if(result)return result;
    await delay(100);
  }
  throw Error('Timed out: '+label);
}
async function attach(target){
  const ws=new WebSocket(target.webSocketDebuggerUrl);
  sockets.push(ws);
  await once(ws,'open');
  const pending=new Map(), events=new Map();
  let id=0;
  ws.onmessage=({data})=>{
    const packet=JSON.parse(data);
    if(!packet.id){events.get(packet.method)?.(packet.params);return;}
    const handler=pending.get(packet.id);
    pending.delete(packet.id);
    if(packet.error)handler.reject(Error(packet.error.message));else handler.resolve(packet.result);
  };
  function call(method,params={}){
    return new Promise((resolve,reject)=>{
      pending.set(++id,{resolve,reject});ws.send(JSON.stringify({id,method,params}));
    });
  }
  async function evaluate(expression){
    const result=await call('Runtime.evaluate',{expression,awaitPromise:true,returnByValue:true,userGesture:true});
    if(result.exceptionDetails)throw Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
    return result.result.value;
  }
  return {call,evaluate,events};
}
const source='https://www.pixiv.net/artworks/151737034';
const original='https://i.pximg.net/img-original/fixture_p0.png';
try{
  const port=await until('browser startup',async()=>(await readFile(path.join(profile,'DevToolsActivePort'),'utf8').catch(()=>'' )).split('\n')[0]);
  const targets=async()=> (await fetch('http://127.0.0.1:'+port+'/json/list')).json();
  let worker;
  const extensionBase=await until('unpacked extension',async()=>{
    for(const target of await targets()){
      if(target.type!=='service_worker' || !target.url.startsWith('chrome-extension://') || !target.url.endsWith('/background.js'))continue;
      const candidate=await attach(target);
      if(await candidate.evaluate('globalThis.chrome?.runtime?.getManifest?.().name')===manifest.name){
        worker=candidate;
        return target.url.slice(0,-'background.js'.length);
      }
    }
  });
  const page=await attach((await targets()).find(target=>target.type==='page' && target.url==='about:blank'));
  try{
    await until('automatic connections',()=>worker.evaluate(`chrome.storage.local.get(['peer_web','peer_desktop']).then(v=>!!v.peer_web===${Number(webPort)>0} && !!v.peer_desktop)`));
  }catch(error){
    const addresses=[webPort,desktopLocator,new URL(desktop).port].filter(port=>Number(port)>0);
    const checks=await worker.evaluate(`Promise.all(${JSON.stringify(addresses)}.map(async port=>{
      try {
        const r=await fetch('http://127.0.0.1:'+port+'/bridge/discover',{method:'POST',redirect:'error',credentials:'omit'});
        const body=await r.json();return [r.status,body.error||body.mode];
      } catch(e){return e.message;}
    }))`);
    throw Error(error.message+' ('+extensionBase+', '+JSON.stringify(checks)+')');
  }
  if(Number(webPort)>0 && process.env.MFM_EXTENSION_GUIDE_DIR){
    await page.call('Page.navigate',{url:extensionBase+'options.html'});
    await until('both status labels',()=>page.evaluate("['桌面版','网页版'].every(label=>document.querySelector('#status')?.textContent.includes(label))"));
    const clip=await page.evaluate("const r=document.querySelector('main').getBoundingClientRect();({x:r.x,y:r.y,width:r.width,height:r.height,scale:1})");
    const {data}=await page.call('Page.captureScreenshot',{format:'webp',quality:94,clip});
    await writeFile(path.join(process.env.MFM_EXTENSION_GUIDE_DIR,'extension-4.webp'),Buffer.from(data,'base64'));
  }
  let desktopShown=false, finished=0;
  worker.events.set('Network.responseReceived',({response})=>{
    if(response.status!==200)return;
    if(response.url===desktop+'bridge/show-desktop')desktopShown=true;
    if(response.url===desktop+'bridge/finish')finished++;
  });
  await worker.call('Network.enable');

  // Only the two source-page responses and the original image are fixtures.
  // The worker, extension APIs, authenticated bridge and desktop editor are real.
  const picture=await readFile(path.join(profile,'fixture.png'));
  const metadata={urls:{original},pageCount:1,illustType:0,illustTitle:'Desktop browser fixture',width:24,height:32,userId:'123',userName:'Fixture artist'};
  async function intercept(client,patterns,respond){
    client.events.set('Fetch.requestPaused',async event=>{
      const [contentType,body]=respond(event.request.url);
      await client.call('Fetch.fulfillRequest',{requestId:event.requestId,responseCode:200,
        responseHeaders:[{name:'Content-Type',value:contentType}],body:Buffer.from(body).toString('base64')});
    });
    await client.call('Fetch.enable',{patterns:patterns.map(urlPattern=>({urlPattern}))});
  }
  await intercept(worker,[original],()=>['image/png',picture]);
  await intercept(page,['https://www.pixiv.net/*'],url=>url===source
    ? ['text/html','<!doctype html><title>Desktop fixture</title><p>Test artwork</p>']
    : ['application/json',JSON.stringify({body:metadata})]);
  await page.call('Page.navigate',{url:source});
  await page.call('Page.bringToFront');
  await until('source page',()=>page.evaluate("document.title==='Desktop fixture' && document.hasFocus()"));
  const panelTarget=async()=>(await targets()).find(t=>t.url.startsWith(extensionBase+'work.html'));
  if(Number(webPort)>0){
    // Open the manual panel document while keeping the source tab active.
    await worker.evaluate("chrome.tabs.create({url:chrome.runtime.getURL('work.html'),active:false}).then(tab=>tab.id)");
    const popup=await attach(await until('work panel',panelTarget));
    await until('selectable original',()=>popup.evaluate("document.querySelector('#get')?.hidden===false && !document.querySelector('#get').disabled"));
    assert.equal(await popup.evaluate("document.querySelector('#target').options.length"),2);
    const desktopOrigin=new URL(desktop).origin;
    if(await popup.evaluate("document.querySelector('#target').value")!==desktopOrigin){
      await popup.evaluate(`const target=document.querySelector('#target');target.value=${JSON.stringify(desktopOrigin)};target.dispatchEvent(new Event('change'))`);
      await until('desktop selection',()=>popup.evaluate(`document.querySelector('#target').value===${JSON.stringify(desktopOrigin)} && !document.querySelector('#get').disabled`));
    }
    await popup.evaluate("document.querySelector('#get').click()");
    await until('desktop draft',()=>desktopShown);
  }else{
    const click=()=>worker.evaluate("chrome.tabs.query({active:true,lastFocusedWindow:true}).then(([tab])=>testToolbarClick(tab))");
    await click();
    await until('automatic desktop draft',()=>desktopShown);
    assert.equal(await panelTarget(),undefined);
    await click();
    const popup=await attach(await until('conflict panel',panelTarget));
    await until('open draft link',()=>popup.evaluate("document.querySelector('#destinations a')?.textContent.includes('待确认')"));
    assert.equal(await popup.evaluate("document.querySelector('#target').options.length"),1);
    assert.equal(finished,1);
    await popup.evaluate('window.close()');
    await page.call('Page.bringToFront');
    await until('return to artwork',()=>page.evaluate('document.hasFocus()'));
  }

  const key={key:'C',code:'KeyC',modifiers:9,windowsVirtualKeyCode:67};
  await page.call('Input.dispatchKeyEvent',{...key,type:'keyDown'});
  await page.call('Input.dispatchKeyEvent',{...key,type:'keyUp'});
  await until('second submission by shortcut',async()=>{
    const status=await (await fetch(desktop+'api/capture/status')).json();
    if(status.error)throw Error(status.error);
    return finished===2;
  });
  assert.ok(!(await targets()).some(target=>target.type==='page' && target.url.startsWith('http://127.0.0.1:')));
  await page.call('Browser.close');
}finally{
  for(const socket of sockets)socket.close();
  if(child.exitCode===null)await Promise.race([exited,delay(1000)]);
  if(child.exitCode===null)child.kill();
  await exited;
}
