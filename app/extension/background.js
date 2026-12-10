Promise.resolve(chrome.storage.local.remove?.('x_capture_comments')).catch(()=>{});
import {readPixiv} from './pixiv.js';
import {readTenorPage} from './tenor.js';
import {readTikTokPage} from './tiktok.js';
import {readBilibiliPage} from './bilibili.js';
import {readRule34Page} from './rule34.js';
import {readDanbooruPage} from './danbooru.js';
import {readXPage,buildXCapture,selectCapture} from './x.js';
import {showCaptureNotice} from './capture-notice.js';
let socket=null,heartbeat=null,working=false,connecting=null,discovering=null;
let latestCapture;
let diagnostic={phase:'waiting',message:'尚未发现工具网页。请启动工具，扩展会自动连接。'};
let logEvents=[],flushingLogs=false;
async function recordDiagnostic(phase,metrics={},error='',captureId=''){
  logEvents.push({phase,metrics,error:String(error).slice(0,1000),capture_id:captureId,site:phase.startsWith('x.')?'x':'browser',version:chrome.runtime.getManifest().version});
  logEvents=logEvents.slice(-30);
  if(flushingLogs||!await config())return;
  flushingLogs=true;
  try{const batch=logEvents.slice(),cfg=await config();const response=await fetch(cfg.origin+'/bridge/diagnostics',{method:'POST',headers:{'X-Bridge-Key':cfg.key,'Content-Type':'application/json'},body:JSON.stringify({events:batch}),signal:AbortSignal.timeout(1500)});if(response.ok)logEvents=logEvents.filter(e=>!batch.includes(e));}catch{}
  finally{flushingLogs=false;}
}
function localOrigin(value){const url=new URL(value);if(url.protocol!=='http:'||url.hostname!=='127.0.0.1'||url.username||url.password)throw new Error('工具地址必须是本机127.0.0.1');return url.origin;}
function clearCaptureError(){
  return Promise.all([
    chrome.action.setBadgeText({text:''}),
    chrome.action.setTitle({title:chrome.runtime.getManifest().action.default_title})
  ]);
}
async function config(){const value=await chrome.storage.local.get(['origin','key']);if(!value.origin||!value.key)return null;try{return {origin:localOrigin(value.origin),key:value.key};}catch{return null;}}
async function request(path,body){let cfg=await config();if(!cfg){await discoverOpenTabs();cfg=await config();}if(!cfg)throw new Error('尚未发现工具，请先启动工具并打开网页');const binary=body instanceof Blob;const response=await fetch(cfg.origin+path,{method:'POST',headers:{'X-Bridge-Key':cfg.key,'Content-Type':binary?'application/octet-stream':'application/json'},body:binary?body:JSON.stringify(body),signal:AbortSignal.timeout(binary?180000:30000)});const result=await response.json();if(!response.ok)throw new Error(result.error||'本地工具请求失败');return result;}
async function show(){
  const cfg=await config();
  if(!cfg)return;
  const desktop=await request('/bridge/show-desktop',{}).catch(()=>null);
  if(desktop?.shown)return;
  const tabs=await chrome.tabs.query({});
  const matches=tabs.filter(tab=>tab.url?.startsWith(cfg.origin+'/') && new URL(tab.url).pathname==='/')
    .sort((a,b)=>(b.lastAccessed||0)-(a.lastAccessed||0));
  if(matches.length){
    await chrome.tabs.update(matches[0].id,{active:true});
    await chrome.windows.update(matches[0].windowId,{focused:true});
  }else await chrome.tabs.create({url:cfg.origin+'/'});
}

async function finishCapture(result, tab, captureId, count) {
  const {task_id, upload_id} = result;
  try {
    if (task_id && typeof result.open_editor === 'boolean') {
      const deadline = Date.now() + 15 * 60 * 1000;
      do {
        await new Promise(resolve => setTimeout(resolve, 2000));
        result = await request('/bridge/capture-result', {task_id, upload_id});
      } while (result.pending && Date.now() < deadline);
      if (result.pending) {
        await chrome.scripting.executeScript({target:{tabId:tab.id}, func:showCaptureNotice,
          args:[tab.url, '媒体已接收，仍在准备导入。可在媒体管理器查看进度。']}).catch(()=>{});
        return;
      }
    }
  } catch (error) {
    if (latestCapture === captureId) {
      await chrome.action.setBadgeBackgroundColor({color:'#a34640'});
      await chrome.action.setBadgeText({text:'!'});
      await chrome.action.setTitle({title:error.message});
    }
    await chrome.scripting.executeScript({target:{tabId:tab.id}, func:showCaptureNotice,
      args:[tab.url, '采集处理未完成。可在媒体管理器查看状态。']}).catch(()=>{});
    return;
  }
  if (result.open_editor === false && latestCapture === captureId) {
    await chrome.action.setBadgeBackgroundColor({color:'#357456'}).catch(()=>{});
    await chrome.action.setBadgeText({tabId:tab.id,text:'待确认'}).catch(()=>{});
    await chrome.action.setTitle({tabId:tab.id,title:'获取完成，等待确认导入'}).catch(()=>{});
  }
  if (result.open_editor !== false) await show().catch(()=>{});
  else await chrome.scripting.executeScript({target:{tabId:tab.id}, func:showCaptureNotice,
    args:[tab.url]}).catch(()=>{});
  await recordDiagnostic('capture.finished',{uploaded:count},'',captureId);
}
async function limitedBlob(response,limit){
  if(Number(response.headers.get('content-length')||0)>limit)throw new Error('资源超过大小限制');
  const reader=response.body.getReader();let total=0,chunks=[];
  for(;;){const part=await reader.read();if(part.done)break;total+=part.value.byteLength;if(total>limit){await reader.cancel();throw new Error('资源超过大小限制');}chunks.push(part.value);}
  return new Blob(chunks,{type:response.headers.get('content-type')||'application/octet-stream'});
}
async function downloadCaptureAsset(url, kind, strict) {
  const limit = (['video','audio'].includes(kind) ? 512 : 64) * 1024 * 1024;
  const response = await fetch(url.href, {
    credentials:'omit', redirect:strict?'error':'follow', signal:AbortSignal.timeout(180000)
  });
  if (!response.ok) throw new Error('原始资源下载失败：'+response.status);
  return limitedBlob(response, limit);
}

async function webpCaptureType(blob) {
  const header = new Uint8Array(await blob.slice(0, 21).arrayBuffer());
  const ascii = (start, end) => String.fromCharCode(...header.subarray(start, end));
  if (header.length < 21 || ascii(0, 4) !== 'RIFF' || ascii(8, 12) !== 'WEBP') {
    throw new Error('下载的文件与声明的 WebP 格式不符');
  }
  const chunk = ascii(12, 16);
  if (chunk === 'VP8X') return (header[20] & 2) ? 'animation' : 'image';
  if (chunk === 'VP8 ' || chunk === 'VP8L') return 'image';
  throw new Error('无法识别下载的 WebP 类型');
}

async function pngCaptureType(blob) {
  const data = new DataView(await blob.arrayBuffer());
  if (data.byteLength < 8 || data.getUint32(0) !== 0x89504e47 || data.getUint32(4) !== 0x0d0a1a0a) {
    throw new Error('下载的文件与声明的 PNG 格式不符');
  }
  for (let offset = 8; offset + 12 <= data.byteLength;) {
    const length = data.getUint32(offset);
    const type = data.getUint32(offset + 4);
    offset += length + 12;
    if (offset > data.byteLength) break;
    if (type === 0x6163544c && length === 8) return 'animation'; // acTL precedes IDAT in APNG.
    if (type === 0x49444154) return 'image';
  }
  throw new Error('无法识别下载的 PNG 类型');
}
const tiktokImageHost = /^p\d+(?:-[a-z0-9-]+)?\.tiktokcdn\.com$/;
function mediaDownloadUrl(site, asset) {
  const url = new URL(asset.url);
  const host = url.hostname;
  let allowed = false;
  if (site === 'tiktok') {
    allowed = asset.kind === 'image' ? tiktokImageHost.test(host)
      : asset.kind === 'video' && ['v16-webapp.tiktok.com','v16-webapp-prime.tiktok.com','v19-webapp-prime.tiktok.com'].includes(host)
        && url.pathname.startsWith('/video/');
  } else if (site === 'bilibili') {
    allowed = asset.kind === 'image' ?
      /^i[012]\.hdslb\.com$/.test(host) && /^\/bfs\/(article|new_dyn|album)\//.test(url.pathname) :
      ['audio','video'].includes(asset.kind) && host.endsWith('.bilivideo.com');
  } else if (site === 'tenor') {
    allowed = ['media.tenor.com','media1.tenor.com'].includes(host) && /^\/(?:m\/)?[\w-]+\/[^/]+\.gif$/i.test(url.pathname);
  } else if (site === 'rule34') {
    allowed = /^(?:[a-z0-9-]+\.)?rule34\.xxx$/.test(host) &&
      /^\/{1,2}images\/[0-9]+\/[a-z0-9_-]+\.(jpe?g|png|gif|webp|mp4|webm)$/i.test(url.pathname) &&
      !/\/(?:sample|thumbnail)[-_.]/i.test(url.pathname);
  } else if (site === 'danbooru') {
    const prefix = host === 'cdn.donmai.us' ? '/original/' :
      host === 'danbooru.donmai.us' ? '/data/original/' : '';
    allowed = prefix && url.pathname.startsWith(prefix) &&
      /^(?:[a-f0-9]{2}\/[a-f0-9]{2}\/)?[a-f0-9]{32}\.(jpe?g|png|gif|webp|avif|mp4|webm|zip)$/.test(url.pathname.slice(prefix.length));
  } else {
    allowed = (host.endsWith('.pximg.net') && url.pathname.includes('/img-original/')) ||
      (host === 'pbs.twimg.com' && url.pathname.startsWith('/media/') && url.searchParams.get('name') === 'orig') ||
      (host === 'video.twimg.com' && url.pathname.endsWith('.mp4'));
  }
  if (!allowed || url.protocol !== 'https:' || url.username || url.password || url.port) {
    throw new Error('当前作品未提供可用的媒体下载地址');
  }
  return url;
}

// Only the browser needs the full, expiring playback addresses for these sites.
function publicCaptureMetadata(result, urls) {
  const {site,source_url,title,description,tags,published_at,page_count,capture_id,author} = result;
  const assets = result.assets.map((asset, index) => {
    const url = urls[index];
    const stableImage = site === 'bilibili' && asset.kind === 'image';
    return {kind:asset.kind, capture_type:asset.capture_type, format:asset.format,
      width:asset.width, height:asset.height, url:url.origin + (stableImage ? url.pathname : '/')};
  });
  return {site,source_url,title,description,tags,published_at,page_count,capture_id,assets,
    author:author && {id:author.id, name:author.name, handle:author.handle}};
}

function allowAvatar(site, avatar) {
  if (avatar.protocol !== 'https:' || avatar.username || avatar.password || avatar.port) return false;
  if (site === 'bilibili') return /^i[012]\.hdslb\.com$/.test(avatar.hostname) && avatar.pathname.startsWith('/bfs/face/');
  if (site === 'tiktok') return tiktokImageHost.test(avatar.hostname);
  if (site === 'tenor') return avatar.hostname === 'c.tenor.com';
  return avatar.hostname.endsWith('.pximg.net') || avatar.hostname === 'pbs.twimg.com';
}

async function readWork(tab, captureId='') {
  let result;
  if(/^https:\/\/www\.pixiv\.net\/(?:[a-z]{2}\/)?artworks\/\d+/.test(tab?.url||'')){
    const [read]=await chrome.scripting.executeScript({target:{tabId:tab.id},func:readPixiv});result=read.result;
  }else if(/^https:\/\/(?:www\.)?x\.com\/[A-Za-z0-9_]+\/status\/\d+/.test(tab?.url||'')){
    const [read]=await chrome.scripting.executeScript({target:{tabId:tab.id},world:'MAIN',func:readXPage,args:[{diagnostics:true}]});
    const page=read.result;if(!page)throw new Error('无法读取当前X帖子');
    await recordDiagnostic('x.read',page.diagnostics||{},'',captureId);
    if(page.tweet)result=buildXCapture(page);
    else{
      const id=new URL(page.source_url).pathname.split('/').pop();
      const token=((Number(id)/1e15)*Math.PI).toString(36).replace(/(0+|\.)/g,'');
      const response=await fetch('https://cdn.syndication.twimg.com/tweet-result?id='+id+'&token='+token,{credentials:'omit',signal:AbortSignal.timeout(15000)});
      await recordDiagnostic('x.syndication',{status:response.status},'',captureId);
      if(!response.ok)throw new Error('X作品数据不可访问，请展开原帖并重试：'+response.status);
      result=buildXCapture(page,await response.json());
    }
  }else if(tab?.url?.startsWith('https://tenor.com/')){
    const [read]=await chrome.scripting.executeScript({target:{tabId:tab.id},func:readTenorPage});
    result=read?.result;
    if(!result)throw new Error('无法读取当前 Tenor 动图，请打开详情页并刷新后重试');
  }else if(tab?.url?.startsWith('https://www.tiktok.com/') || tab?.url?.startsWith('https://www.bilibili.com/')){
    const tiktok = new URL(tab.url).hostname === 'www.tiktok.com';
    const [read] = await chrome.scripting.executeScript({target:{tabId:tab.id},
      world:'MAIN', func:tiktok?readTikTokPage:readBilibiliPage});
    result = read?.result;
    if (!result || result.error) throw new Error(result?.error || (tiktok ?
      '请打开或播放一个 TikTok 作品后重试' : '请打开哔哩哔哩视频或含图的图文详情页后重试'));
    if (result.site !== (tiktok ? 'tiktok' : 'bilibili')) throw new Error('作品来源与当前网站不一致');
  }else if(/^https:\/\/(?:www\.)?rule34\.xxx\//.test(tab?.url||'')){
    const [read]=await chrome.scripting.executeScript({target:{tabId:tab.id},func:readRule34Page});
    result=read?.result;
    if (!result || result.error) throw new Error(result?.error || '请打开 Rule34.xxx 的单帖详情页后重试');
    if (result.site !== 'rule34') throw new Error('作品来源与当前网站不一致');
  }else if(tab?.url?.startsWith('https://danbooru.donmai.us/')){
    const [read]=await chrome.scripting.executeScript({target:{tabId:tab.id},func:readDanbooruPage});
    result=read?.result;
    if (!result || result.error) throw new Error(result?.error || '请打开 Danbooru 的单帖详情页后重试');
    if (result.site !== 'danbooru') throw new Error('作品来源与当前网站不一致');
  }else throw new Error('请打开受支持站点的作品后重试');
  if (result?.error) throw new Error(result.error);
  if (!result?.assets?.length || result.assets.length > 1000) throw new Error('没有可预览的作品资源');
  return result;
}

// Frames of one animation and separate sound/picture tracks form one selectable item.
function workParts(work) {
  if (work.animation || work.assets.some(asset => asset.kind === 'audio')) return [work.assets];
  return work.assets.map(asset => [asset]);
}

async function workSignature(work) {
  const keys = work.assets.map(asset => {
    const url = new URL(asset.url);
    return [url.origin, url.pathname, asset.kind];
  });
  const bytes = new TextEncoder().encode(JSON.stringify([work.source_url, keys]));
  const hash = await crypto.subtle.digest('SHA-256', bytes);
  return Array.from(new Uint8Array(hash), n => n.toString(16).padStart(2,'0')).join('');
}

async function capture(mode="auto", sourceTab=null, selection=null){
  if (working) return {error:'已有获取任务正在进行，请稍后重试'};
  working=true;
  let uid=null;
  const captureId=globalThis.crypto?.randomUUID?.()||Date.now().toString(36);
  try{
    const [tab]=await chrome.tabs.query({active:true,lastFocusedWindow:true});
    if (sourceTab && (tab?.id !== sourceTab.id || tab.url !== sourceTab.url)) return {error:'当前标签页已变化，请重新打开面板'};
    latestCapture=captureId;
    await recordDiagnostic('capture.start',{mode,online:globalThis.navigator?.onLine??null},'',captureId);
    let result = await readWork(tab, captureId);
    const parts = workParts(result);
    let positions = parts.map((_, i) => i + 1);
    if (selection) {
      if (await workSignature(result) !== selection.signature) throw new Error('当前作品或媒体顺序已变化，请重新打开面板核对');
      const indices = selection.positions;
      if (!Array.isArray(indices) || !indices.length || indices.length > parts.length ||
          !indices.every((n,i) => Number.isInteger(n) && n >= 1 && n <= parts.length && (!i || n > indices[i-1]))) {
        throw new Error('请选择当前作品中的媒体');
      }
      positions = indices;
      result = {...result, assets:indices.flatMap(n => parts[n-1]), page_count:indices.length};
    }
    const danbooru = result?.site === 'danbooru';
    const booru = danbooru || result?.site === 'rule34';
    const original = booru ? result.assets?.[0] : null;
    let downloadedOriginal;
    if (mode !== 'video' && (original?.format === 'webp' || (danbooru && original?.format === 'png'))) {
      downloadedOriginal = await downloadCaptureAsset(mediaDownloadUrl(result.site, original), 'image', true);
      original.capture_type = await (original.format === 'webp' ?
        webpCaptureType(downloadedOriginal) : pngCaptureType(downloadedOriginal));
    }
    const originalParts = workParts(result);
    result=selectCapture(result,mode);
    if (mode !== 'auto') positions = positions.filter((_,i) => originalParts[i].some(asset => result.assets.includes(asset)));
    result.capture_id=captureId;
    await recordDiagnostic('capture.metadata',{assets:result.assets?.length||0,published_at:!!result.published_at},'',captureId);
    if(!result?.assets?.length)throw new Error('无法取得完整作品资源');
    const newSite = result.site === 'tiktok' || result.site === 'bilibili';
    const urls = result.assets.map(asset => mediaDownloadUrl(result.site, asset));
    let metadata = result;
    if (newSite) metadata = publicCaptureMetadata(result, urls);
    if (booru) {
      const [{origin, pathname}] = urls;
      metadata = {...result, assets:[{...result.assets[0], url:origin+pathname}]};
    }
    metadata = {...metadata, work_total:parts.length, work_positions:positions,
      assets:metadata.assets.map(({preview_url, ...asset}) => asset)};
    // Limit media Referer rules to this extension's requests during the capture.
    const sourceHost = new URL(tab.url).hostname;
    const cdns = newSite ? [...new Set(urls.map(url => url.hostname))] :
      sourceHost === 'www.pixiv.net' ? ['pximg.net'] : [];
    if (cdns.length) await chrome.declarativeNetRequest.updateSessionRules({removeRuleIds:[1001],addRules:[{id:1001,priority:1,
      action:{type:'modifyHeaders',requestHeaders:[{header:'referer',operation:'set',value:'https://'+sourceHost+'/'}]},
      condition:{requestDomains:cdns,initiatorDomains:[chrome.runtime.id],resourceTypes:['xmlhttprequest']}}]});
    const prepared=await request('/bridge/prepare',metadata);uid=prepared.upload_id;
    for(let index=0;index<result.assets.length;index++){
      const asset=result.assets[index],url=urls[index];
      const blob = downloadedOriginal ?? await downloadCaptureAsset(url, asset.kind, newSite || booru || result.site==='tenor');
      await request('/bridge/image?id='+uid+'&index='+index,blob);
    }
    try{
      const avatar=new URL(result.author.avatar_url);
      if(allowAvatar(result.site,avatar)){
        const avatarResponse=await fetch(avatar.href,{credentials:'omit',redirect:newSite||result.site==='tenor'?'error':'follow',signal:AbortSignal.timeout(10000)});
        if(avatarResponse.ok){const data=await limitedBlob(avatarResponse,1024*1024);await request('/bridge/avatar?id='+uid,data);}
      }
    }catch{} // The library's existing author-work cover is the fallback.
    const finished=await request('/bridge/finish',{upload_id:uid});
    await clearCaptureError().catch(()=>{});
    void finishCapture(finished,tab,captureId,result.assets.length).catch(()=>{});
  }catch(error){
    await recordDiagnostic('capture.failed',{},error.message||String(error),captureId);
    const message=error.message||String(error);await chrome.action.setBadgeBackgroundColor({color:'#a34640'});await chrome.action.setBadgeText({text:'!'});await chrome.action.setTitle({title:message});
    if(socket?.readyState===WebSocket.OPEN)socket.send(JSON.stringify({type:'error',error:message}));
    try{await request('/bridge/error',{error:message,upload_id:uid});}catch{}
    return {error:message};
  }finally{working=false;await chrome.declarativeNetRequest.updateSessionRules({removeRuleIds:[1001]});}
}

async function connectionProblem(cfg){
  try{
    const response=await fetch(cfg.origin+'/bridge/status',{headers:{'X-Bridge-Key':cfg.key},signal:AbortSignal.timeout(3000)});
    const data=await response.json();
    return response.ok?'本地服务可访问，但扩展连接未建立。请更新扩展后重试。':data.error||'本地服务拒绝连接，请重新打开工具网页以自动更新连接信息。';
  }catch(error){return '本地服务无法访问：'+error.message+'。请确认工具的运行终端仍开启，然后重新打开工具网页。';}
}
async function connect(){
  if(socket?.readyState===WebSocket.OPEN)return diagnostic;
  if(connecting)return connecting;
  const cfg=await config();
  if(!cfg)return diagnostic={phase:'waiting',message:'尚未发现工具网页。请启动工具，无需填写地址或配对码。'};
  diagnostic={phase:'connecting',message:'已发现工具，正在自动连接。'};
  connecting=new Promise(resolve=>{
    const ws=new WebSocket(cfg.origin.replace('http:','ws:')+'/bridge/socket?key='+encodeURIComponent(cfg.key));socket=ws;
    let settled=false;
    const finish=value=>{if(!settled){settled=true;resolve(value);}};
    const timeout=setTimeout(()=>{if(ws.readyState!==WebSocket.OPEN)ws.close();},5000);
    ws.onopen=()=>{
      clearTimeout(timeout);diagnostic={phase:'connected',message:'已自动连接工具。',origin:cfg.origin};
      ws.send(JSON.stringify({type:'hello',version:chrome.runtime.getManifest().version}));
      clearCaptureError().catch(()=>{});
      clearInterval(heartbeat);heartbeat=setInterval(()=>{if(ws.readyState===WebSocket.OPEN)ws.send(JSON.stringify({type:'ping'}));},20000);
      recordDiagnostic('bridge.connected',{queued:logEvents.length}).catch(()=>{});
      finish(diagnostic);
    };
    ws.onmessage = event => {
      if (socket !== ws) return;
      const body = JSON.parse(event.data);
      if (body.type === 'capture_shortcut') chrome.storage.local.set({capture_shortcut:body.value});
      if (body.type === 'capture') capture();
      if (['capture_image','capture_animation','capture_video'].includes(body.type)) capture(body.type.replace('capture_', ''));
      if (body.type === 'show') show();
    };
    ws.onclose=async()=>{
      clearTimeout(timeout);
      if(socket!==ws){finish(diagnostic);return;}
      socket=null;clearInterval(heartbeat);
      diagnostic={phase:'error',message:await connectionProblem(cfg),origin:cfg.origin};finish(diagnostic);
      setTimeout(()=>discoverOpenTabs().then(()=>connect()).catch(()=>{}),3000);
    };
    ws.onerror=()=>ws.close();
  });
  try{return await connecting;}finally{connecting=null;}
}
async function acceptDiscovery(info){
  const origin=localOrigin(info.origin);
  if(info.application!=='media-files-manager'||info.protocol!==2||typeof info.key!=='string'||info.key.length<32)throw new Error('自动连接信息无效，请更新工具和扩展');
  const previous=await config();
  if(!previous||previous.origin!==origin||previous.key!==info.key){
    if(socket){const old=socket;socket=null;old.close();}
    connecting=null;
    await chrome.storage.local.set({origin,key:info.key});
  }
  return connect();
}
async function discoverOpenTabs(){
  if(discovering)return discovering;
  discovering=(async()=>{
    const tabs=(await chrome.tabs.query({url:'http://127.0.0.1/*'})).sort((a,b)=>Number(b.active)-Number(a.active)||(b.lastAccessed||0)-(a.lastAccessed||0));
    let legacy=null,problem=null;
    for(const tab of tabs){
      try{
        const [{result}]=await chrome.scripting.executeScript({target:{tabId:tab.id},func:()=>{
          const marker=document.querySelector('meta[name="mfm-connection"]');
          if(!marker){
            if(document.querySelector('meta[name="application-name"][content="MediaFilesManager"]'))return {application:'media-files-manager',legacy:true,origin:location.origin};
            return null;
          }
          try{return {...JSON.parse(marker.content),origin:location.origin};}catch{return null;}
        }});
        if(result?.application==='media-files-manager'){
          if(result.legacy){
            legacy={phase:'error',origin:result.origin,message:'工具网页仍连接旧版本服务，无法自动配对。请退出旧服务并重新启动工具，再使用新打开的页面。'};
            await chrome.scripting.executeScript({target:{tabId:tab.id},files:['discovery.js']});
            continue;
          }
          await chrome.scripting.executeScript({target:{tabId:tab.id},files:['discovery.js']});
          return await acceptDiscovery(result);
        }
      }catch(error){problem={phase:'error',message:'无法读取工具网页的连接信息：'+error.message+'。请确认Chrome允许本扩展访问127.0.0.1页面。'};}
    }
    if(legacy)return diagnostic=legacy;
    if(problem&&!await config())return diagnostic=problem;
    return connect(); // A cached connection also works while the tool tab is closed.
  })();
  try{return await discovering;}finally{discovering=null;}
}
// Status checks only send canonical work addresses to the authenticated local service.
function detailSource(raw) {
  let url;
  try { url = new URL(raw); } catch { return null; }
  if (url.protocol !== 'https:') return null;
  const path = url.pathname.replace(/\/$/, '');
  const h = url.host;
  const id = url.searchParams.get('id');
  if (['rule34.xxx','www.rule34.xxx'].includes(h) && /^\/(?:index\.php)?$/.test(url.pathname) &&
      url.searchParams.get('page')==='post' && url.searchParams.get('s')==='view' && /^[1-9]\d*$/.test(id))
    return 'https://rule34.xxx/index.php?page=post&s=view&id='+id;
  const pixiv = path.match(/^\/(?:[a-z]{2}\/)?artworks\/(\d+)$/);
  if (h === 'www.pixiv.net' && pixiv) return url.origin+'/artworks/'+pixiv[1];
  const tweet = path.match(/^(\/[\w]+\/status\/\d+)(?:\/(?:photo|video)\/\d+)?$/);
  if (['x.com','www.x.com'].includes(h) && tweet) return 'https://x.com'+tweet[1];
  if (h === 'www.bilibili.com' && /^\/video\/BV[A-Za-z0-9]{10}$/.test(path)) {
    const part = url.searchParams.get('p');
    return url.origin+path+'/'+(part && /^[1-9]\d*$/.test(part) && part !== '1' ? '?p='+part : '');
  }
  if ((h === 'tenor.com' && /^\/(?:[\w-]+\/)?view\/(?:[^/]+-)?\d+$/.test(path)) ||
      (h === 'danbooru.donmai.us' && /^\/posts\/\d+$/.test(path)) ||
      (h === 'www.bilibili.com' && /^\/opus\/\d+$/.test(path)) ||
      (h === 'www.tiktok.com' && /^\/@[\w.]+\/(photo|video)\/\d+$/.test(path))) return url.origin+path;
  return null;
}

async function refreshWorkBadge(tab) {
  if (!tab?.id) return;
  const source = detailSource(tab.url);
  let label = '';
  if (source && await config()) {
    try {
      const status = await request('/bridge/work-status',{source_url:source});
      label = status.drafts.length ? '待确认' : ({saved:'已收',partial:'部分',linked:'已收录'})[status.state] || '';
    } catch {}
  }
  if ((await chrome.tabs.get(tab.id)).url !== tab.url) return;
  await chrome.action.setBadgeText({tabId:tab.id,text:label});
  await chrome.action.setTitle({tabId:tab.id,title:label ? '当前作品 · '+label : chrome.runtime.getManifest().action.default_title});
  if (label) await chrome.action.setBadgeBackgroundColor({tabId:tab.id,color:'#35675d'});
}
function refreshActiveBadge() {
  chrome.tabs.query({active:true,lastFocusedWindow:true}).then(([tab]) => refreshWorkBadge(tab)).catch(()=>{});
}
chrome.tabs.onUpdated?.addListener((id,change,tab) => {
  if (tab.active && (change.url || change.status === 'complete')) refreshWorkBadge(tab).catch(()=>{});
});
chrome.tabs.onActivated?.addListener(refreshActiveBadge);
chrome.windows.onFocusChanged?.addListener(refreshActiveBadge);

function previewUrl(part) {
  const asset = part[0];
  const raw = asset.preview_url || (asset.kind === 'image' && asset.format !== 'zip' ? asset.url : '');
  try {
    const url = new URL(raw);
    const allowed = /^(?:[\w-]+\.)?(?:pximg\.net|rule34\.xxx|donmai\.us|tenor\.com)$/.test(url.hostname)
      || url.hostname==='pbs.twimg.com' || tiktokImageHost.test(url.hostname) || /^i[012]\.hdslb\.com$/.test(url.hostname);
    if (!allowed || url.protocol !== 'https:' || url.username || url.password || url.port) return '';
    if (url.hostname==='pbs.twimg.com' && url.pathname.startsWith('/media/')) url.searchParams.set('name','small');
    if (/^i[012]\.hdslb\.com$/.test(url.hostname) && !url.pathname.includes('@')) url.pathname += '@240w_160h_1c.webp';
    return url.href;
  } catch { return ''; }
}

async function panelMessage(message) {
  if ((await discoverOpenTabs()).phase !== 'connected') throw new Error('请启动媒体管理器并打开工具网页，再重新打开面板。');
  const [tab] = await chrome.tabs.query({active:true,lastFocusedWindow:true});
  if (message.type === 'work-get') {
    const result = await capture('auto', message.tab, message);
    if (result?.error) throw new Error(result.error);
    return {ok:true};
  }
  const work = await readWork(tab);
  const parts = workParts(work);
  const status = await request('/bridge/work-status',{source_url:work.source_url,total:parts.length});
  if (new URL(tab.url).hostname === 'www.pixiv.net') {
    await chrome.declarativeNetRequest.updateSessionRules({removeRuleIds:[1002],addRules:[{id:1002,priority:1,
      action:{type:'modifyHeaders',requestHeaders:[{header:'referer',operation:'set',value:'https://www.pixiv.net/'}]},
      condition:{requestDomains:['pximg.net'],initiatorDomains:[chrome.runtime.id],resourceTypes:['image']}}]});
  }
  return {tab:{id:tab.id,url:tab.url}, signature:await workSignature(work), title:work.title,
    authors:(work.authors || [work.author]).map(a => a?.name).filter(Boolean),
    source:work.source_url, origin:(await config()).origin, status,
    items:parts.map(part => ({type:work.animation ? 'animation' : part[0].capture_type || part[0].kind, preview:previewUrl(part)}))};
}

chrome.runtime.onMessage.addListener((message,sender,respond)=>{
  if (['work-preview','work-get'].includes(message?.type) && sender.id === chrome.runtime.id &&
      sender.url === chrome.runtime.getURL('work.html')) {
    panelMessage(message).then(respond, error => respond({error:error.message || '无法获取当前作品'}));
    return true;
  }
  if (message?.type === 'mfm-capture-shortcut' && sender.id === chrome.runtime.id && sender.frameId === 0 && sender.tab?.id != null) {
    discoverOpenTabs().then(async status => {
      if (status.phase === 'connected') await capture('auto', sender.tab);
      else await chrome.runtime.openOptionsPage();
    }).then(() => respond({}), () => respond({error:'采集连接失败'}));
    return true;
  }
  if(message?.type==='mfm-discovered'){
    try{
      if(sender.id!==chrome.runtime.id||!sender.tab?.url||localOrigin(sender.tab.url)!==localOrigin(message.origin))throw new Error('自动连接消息来源无效');
      acceptDiscovery(message).then(respond,error=>respond({phase:'error',message:error.message}));
    }catch(error){respond({phase:'error',message:error.message});}
    return true;
  }
  if(message?.type==='mfm-connection-status'){
    if(sender.id!==chrome.runtime.id)return false;
    (message.retry?discoverOpenTabs():Promise.resolve(diagnostic)).then(respond,error=>respond({phase:'error',message:error.message}));
    return true;
  }
});

chrome.runtime.onInstalled.addListener(()=>{chrome.alarms.create('reconnect',{periodInMinutes:.5});discoverOpenTabs().catch(()=>{});});
chrome.runtime.onStartup.addListener(()=>discoverOpenTabs().catch(()=>{}));
chrome.alarms.onAlarm.addListener(()=>{if(socket?.readyState!==WebSocket.OPEN)discoverOpenTabs().catch(()=>{});});
discoverOpenTabs().catch(error=>{diagnostic={phase:'error',message:error.message};});
