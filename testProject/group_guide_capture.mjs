import {spawn} from 'node:child_process';
import {once} from 'node:events';
import {readFile, writeFile} from 'node:fs/promises';
import path from 'node:path';
import {setTimeout as delay} from 'node:timers/promises';

const [browser, profile, url, group, output] = process.argv.slice(2);
const child = spawn(browser, ['--headless', '--disable-gpu', '--disable-background-networking', '--no-first-run',
  '--remote-debugging-address=127.0.0.1', '--remote-debugging-port=0', `--user-data-dir=${profile}`, 'about:blank'],
  {windowsHide:true, stdio:'ignore'});
const exited = once(child, 'exit');
let socket;
async function until(read) {
  for (let attempt = 0; attempt < 150; attempt++) {
    if (child.exitCode !== null) throw Error('截图浏览器提前退出');
    const result = await read();
    if (result) return result;
    await delay(100);
  }
  throw Error('等待截图浏览器超时');
}
try {
  const port = await until(async () => (await readFile(path.join(profile,'DevToolsActivePort'),'utf8').catch(()=>'' )).split('\n')[0]);
  const pages = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
  socket = new WebSocket(pages.find(page=>page.type==='page').webSocketDebuggerUrl);
  await once(socket, 'open');
  const pending = new Map();
  let sequence = 0;
  socket.onmessage = ({data}) => {
    const packet = JSON.parse(data), entry = pending.get(packet.id);
    if (entry) {
      pending.delete(packet.id);
      if (packet.error) entry.reject(Error(packet.error.message)); else entry.resolve(packet.result);
    }
  };
  const call = (method, params={}) => new Promise((resolve,reject)=>{
    const id=++sequence; pending.set(id,{resolve,reject}); socket.send(JSON.stringify({id,method,params}));
  });
  const evaluate = async expression => (await call('Runtime.evaluate',{expression,returnByValue:true,userGesture:true})).result.value;
  await call('Page.enable');
  await call('Emulation.setDeviceMetricsOverride',{width:1280,height:820,deviceScaleFactor:1,mobile:false});
  await call('Page.navigate',{url});
  const click = async selector => until(()=>evaluate(`(()=>{const node=document.querySelector(${JSON.stringify(selector)}); if(!node)return false; node.click();return true;})()`));
  if(['ai','connections','tag-model','taxonomy','library-ai','organize-tags','draft-tags','series-display','usage'].includes(process.argv[7])) {
    const {captureAI} = await import('./ai_guide_capture.mjs');
    await captureAI({url,group,single:process.argv[8],mode:process.argv[7],output,call,evaluate,click,until});
  } else if(process.argv[7]==='capture-notice') {
    const module = await readFile(new URL('../app/extension/capture-notice.js', import.meta.url), 'utf8');
    await call('Emulation.setDeviceMetricsOverride',{width:880,height:500,deviceScaleFactor:1,mobile:false});
    await call('Page.navigate',{url:'about:blank'});
    await until(()=>evaluate("location.href==='about:blank' && !!document.body"));
    await evaluate(`(()=>{
      document.body.style.cssText='margin:0;font:16px system-ui;color:#172b23;background:#edf1ef';
      document.body.innerHTML='<main><h1>港湾傍晚</h1><canvas width="760" height="305"></canvas></main>';
      document.querySelector('main').style.cssText='width:760px;margin:42px auto';
      const art=document.querySelector('canvas').getContext('2d');
      art.fillStyle='#a3c5d1';art.fillRect(0,0,760,305);
      art.fillStyle='#fae7b0';art.beginPath();art.arc(190,119,43,0,Math.PI*2);art.fill();
      art.fillStyle='#5e969e';art.fillRect(0,177,760,128);
      art.fillStyle='#395b5f';art.beginPath();art.moveTo(0,305);art.lineTo(250,250);art.lineTo(402,254);art.lineTo(540,211);art.lineTo(760,221);art.lineTo(760,305);art.fill();
      ${module.replace('export function', 'function')}
      showCaptureNotice(location.href);
    })()`);
    await call('Runtime.evaluate',{expression:'document.fonts.ready',awaitPromise:true});
    const shot=await call('Page.captureScreenshot',{format:'webp',quality:94});
    await writeFile(path.join(output,'captureQueue-1.webp'),Buffer.from(shot.data,'base64'));
  } else if(process.argv[7]==='import-conflicts') {
    // Render the production review dialog using the same two synthetic drafts as the UI regression.
    await until(()=>evaluate("document.querySelector('.media-card')!==null"));
    await evaluate(`(async()=>{
      const {saveImport}=await import('/import-tag-review.js');
      const originals=new Map(['海岸风景','沿岸灯塔'].map((name,i)=>[i+1,{name,category_name:'',aliases:[]}]));
      const history=new Map(),body=category=>({items:[],taxonomy:[...originals].map(([id,expected])=>({id,expected,category_name:category}))});
      const esc=text=>String(text).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;');
      await saveImport(body('地点示例'),originals,{history,batch:1},async()=>({}),esc);
      const tag_conflicts=Object.fromEntries([...originals].map(([id,s])=>[id,{...s,category_name:'地点示例'}]));
      let checked=false;
      await saveImport(body('风景示例'),originals,{history,batch:3},async()=>{
        if(checked)return {};
        checked=true;return {tag_conflicts};
      },esc);
      const expected=originals.get(1),current={name:'月光',category_name:'主题',aliases:['月色']};
      await saveImport({items:[],taxonomy:[{id:1,expected,name:'月色'}]},originals,{history,batch:4},
        async submission=>submission.taxonomy[0]?.name==='月色'?{import_tag_overlap:{kind:'occupied',target:1,other:3,current}}:{},esc);
    })()`);
    await click('#import-tag-conflicts input[name=choice-0][value="0"]');
    await click('#import-tag-conflicts input[name=choice-1][value="1"]');
    async function captureConflict(step){
      await call('Runtime.evaluate',{expression:'document.fonts.ready',awaitPromise:true});
      const clip=await evaluate("(()=>{const r=document.querySelector('#import-tag-conflicts').getBoundingClientRect();return {x:r.x,y:r.y,width:r.width,height:r.height,scale:1.5}})()");
      const shot=await call('Page.captureScreenshot',{format:'webp',quality:94,clip});
      await writeFile(path.join(output,'importTagConflicts-'+step+'.webp'),Buffer.from(shot.data,'base64'));
    }
    await captureConflict(1);
    await click('#import-tag-conflicts button[type=submit]');
    await until(()=>evaluate("document.querySelector('#import-tag-conflicts')?.textContent.includes('名称已被使用')"));
    await click('#import-tag-conflicts input[value="1"]');
    await evaluate("document.querySelector('#import-tag-conflicts input[type=text]').value='海边月夜'");
    await captureConflict(2);
  } else if(process.argv[7]==='reader-rotation') {
    const spec=JSON.stringify({mode:'gallery',q:'海角灯塔-旋转示例'});
    await call('Page.navigate',{url:url+'#roam?'+new URLSearchParams({spec})});
    await call('Page.bringToFront');
    await click('.rv-gallery .rv-work');
    await until(()=>evaluate("document.querySelector('#roam-reader video')?.readyState>=3"));
    await evaluate("document.querySelector('#roam-reader video').play()");
    await until(()=>evaluate("document.querySelector('#roam-reader video').currentTime>=1"));
    await evaluate("document.querySelector('#roam-reader video').pause()");
    await call('Runtime.evaluate',{expression:'document.fonts.ready',awaitPromise:true});
    for(const step of [1,2]){
      if(step===2){
        await click('[data-reader=rotate-right]');
        await until(()=>evaluate("document.querySelector('#roam-reader video').dataset.viewRotation==='90'"));
      }
      await delay(250);
      const clip=await evaluate("(()=>{const r=document.querySelector('#roam-reader').getBoundingClientRect();return {x:r.left+scrollX,y:r.top+scrollY,width:r.width,height:r.height,scale:1}})()");
      const shot=await call('Page.captureScreenshot',{format:'webp',quality:94,clip,captureBeyondViewport:false});
      await writeFile(path.join(output,'readerRotation-'+step+'.webp'),Buffer.from(shot.data,'base64'));
    }
  } else if(process.argv[7]==='timeline') {
    const spec=JSON.stringify({mode:'time',q:'山色习作'});
    await call('Page.navigate',{url:url+'#roam?'+new URLSearchParams({spec})});
    await until(()=>evaluate("document.querySelectorAll('.rv-day').length>=2 && [...document.querySelectorAll('.rv-day img')].slice(0,7).every(img=>img.naturalWidth>0)"));
    await call('Runtime.evaluate',{expression:'document.fonts.ready',awaitPromise:true});
    const shot=await call('Page.captureScreenshot',{format:'webp',quality:94});
    await writeFile(path.join(output,'roamOverview-3.webp'),Buffer.from(shot.data,'base64'));
  } else if(process.argv[7]==='gallery') {
    const spec=JSON.stringify({mode:'gallery',q:'港湾画廊样片'});
    await call('Page.navigate',{url:url+'#roam?'+new URLSearchParams({spec})});
    await until(()=>evaluate("document.querySelector('.rv-gallery img[src^=\"/preview/\"]')?.naturalHeight>=960"));
    await call('Runtime.evaluate',{expression:'document.fonts.ready',awaitPromise:true});
    const shot=await call('Page.captureScreenshot',{format:'webp',quality:94});
    await writeFile(path.join(output,'galleryScroll-1.webp'),Buffer.from(shot.data,'base64'));
    await call('Page.bringToFront');
    const point=await evaluate("(()=>{const r=document.querySelector('.rv-gallery .rv-work[data-rindex=\"0\"]').getBoundingClientRect(); return {x:r.left+r.width/2,y:r.top+r.height/2}})()");
    await call('Input.dispatchMouseEvent',{type:'mouseMoved',...point});
    await until(()=>evaluate("document.querySelector('.rv-gallery video.ready')?.currentTime>0.7"));
    const clip=await evaluate("(()=>{const r=document.querySelector('.rv-gallery video').closest('.rv-card').getBoundingClientRect();return {x:r.x+scrollX,y:r.y+scrollY,width:r.width,height:r.height,scale:1}})()");
    const playing=await call('Page.captureScreenshot',{format:'webp',quality:94,clip});
    await writeFile(path.join(output,'galleryScroll-2.webp'),Buffer.from(playing.data,'base64'));
  } else if(process.argv[7]==='tag-rename') {
    await call('Emulation.setDeviceMetricsOverride',{width:1500,height:1000,deviceScaleFactor:1.5,mobile:false});
    await call('Page.navigate',{url:url+'#edit?ids='+Number(process.argv[8])});
    async function capture(selectors, name) {
      await call('Runtime.evaluate',{expression:'document.fonts.ready.then(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))))',awaitPromise:true});
      const clip=await evaluate(`(()=>{const boxes=Array.from(document.querySelectorAll(${JSON.stringify(selectors)}),n=>n.getBoundingClientRect());
        const x=Math.min(...boxes.map(r=>r.left)),y=Math.min(...boxes.map(r=>r.top));
        return {x:x+scrollX,y:y+scrollY,width:Math.max(...boxes.map(r=>r.right))-x,height:Math.max(...boxes.map(r=>r.bottom))-y,scale:1}})()`);
      const shot=await call('Page.captureScreenshot',{format:'webp',quality:95,clip});
      await writeFile(path.join(output,name+'.webp'),Buffer.from(shot.data,'base64'));
    }
    await click('[data-drop-category="主题"]');
    await click('.editor-tag-settings summary');
    await evaluate("document.querySelector('.editor-tag-settings').scrollIntoView({block:'center',behavior:'instant'})");
    await click('#editor-setting-tag + .select-control button');
    await capture('.editor-tag-settings,.select-popup','tagSettings-1');
    await evaluate("(()=>{const n=document.querySelector('.select-popup input');n.value='自然';n.dispatchEvent(new Event('input'))})()");
    await capture('.editor-tag-settings,.select-popup','tagSettings-2');
    await click('.select-popup [role=option]');
    await capture('.editor-tag-settings','tagSettings-3');
    await click('[data-editor=tag-aliases]');
    await capture('#modal','tagSettings-4');
    await click('#modal-cancel');
    await evaluate("(()=>{const input=document.querySelector('#editor-tag-query');input.value='自然';input.dispatchEvent(new Event('input',{bubbles:true}))})()");
    await click('#editor-setting-tag + .select-control button');
    await until(()=>evaluate("document.querySelectorAll('.select-popup [role=option]').length===2"));
    await capture('#editor-tag-query,#editor-tags,.editor-tag-settings,.select-popup','tagSettings-5');
    await click('.select-popup [role=option]');
    await click('[data-editor=tag-rename]');
    await evaluate("document.querySelector('#editor-rename-tag').value='自然观察'");
    await capture('#modal','tagRename-1');
    await click('#modal-submit');
    await click('#editor-save');
    await until(()=>evaluate("document.querySelector('.edit-diff')?.textContent.includes('自然观察')"));
    await capture('#modal','tagRename-2');
  } else {
    await click(`.media-card[data-id="${group}"] .card-preview`);
    await click('#group-browser[open] [data-group-action=info]');
    await until(()=>evaluate(`document.querySelector('#detail[open] .disk-folder')?.textContent.includes('data/media/')`));
    await call('Runtime.evaluate',{expression:'document.fonts.ready',awaitPromise:true});
    const clip = await evaluate(`(()=>{const box=document.querySelector('#detail').getBoundingClientRect();return {x:box.x,y:box.y,width:box.width,height:Math.min(560,box.height),scale:1}})()`);
    const shot = await call('Page.captureScreenshot',{format:'webp',quality:94,clip});
    const destination = process.argv[7] === 'reveal-group' ? path.join(output, 'revealFile-3.webp') : output;
    await writeFile(destination, Buffer.from(shot.data,'base64'));
  }
  await call('Browser.close');
} finally {
  socket?.close();
  if (child.exitCode === null) await Promise.race([exited,delay(1500)]);
  if (child.exitCode === null) child.kill();
}
