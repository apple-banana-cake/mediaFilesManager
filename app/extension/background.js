Promise.resolve(chrome.storage.local.remove?.('x_capture_comments')).catch(()=>{});
import {readPixiv} from './pixiv.js';
import {readTenorPage} from './tenor.js';
import {readTikTokPage} from './tiktok.js';
import {readBilibiliPage} from './bilibili.js';
import {readRule34Page} from './rule34.js';
import {readDanbooruPage} from './danbooru.js';
import {readXPage,buildXCapture,selectCapture} from './x.js';
import {showCaptureNotice} from './capture-notice.js';
const sessions = new Map();
const working = new Set();
const latestCapture=new Map();
let discoveries = Promise.resolve(), discovering = null;
const logsByMode=new Map();
async function recordDiagnostic(phase,metrics={},error='',captureId='',cfg){
  cfg ??= await config();
  if (!cfg) return;
  const event={phase,metrics,error:String(error).slice(0,1000),capture_id:captureId,
    site:phase.startsWith('x.')?'x':'browser',version:chrome.runtime.getManifest().version};
  let log=logsByMode.get(cfg.mode);
  if (!log || log.origin!==cfg.origin || log.key!==cfg.key) {
    log={origin:cfg.origin,key:cfg.key,events:[],sending:false};
    logsByMode.set(cfg.mode,log);
  }
  log.events.push(event);
  if(log.events.length>30) log.events.shift();
  if(log.sending)return;
  log.sending=true;
  try {
    const batch=log.events.slice();
    const response=await fetch(cfg.origin+'/bridge/diagnostics',{method:'POST',headers:{'X-Bridge-Key':cfg.key,
      'Content-Type':'application/json'},body:JSON.stringify({events:batch}),signal:AbortSignal.timeout(1500)});
    if(response.ok) log.events=log.events.filter(entry=>!batch.includes(entry));
  } catch {} finally {log.sending=false;}
}
function localOrigin(value){const url=new URL(value);if(url.protocol!=='http:'||url.hostname!=='127.0.0.1'||url.username||url.password)throw new Error('工具地址必须是本机127.0.0.1');return url.origin;}
function clearCaptureError(tabId){
  return Promise.all([
    chrome.action.setBadgeText({tabId,text:''}),
    chrome.action.setTitle({tabId,title:chrome.runtime.getManifest().action.default_title})
  ]);
}
async function config(){const value=await chrome.storage.local.get(['origin','key','mode']);if(!value.origin||!value.key)return null;try{return {origin:localOrigin(value.origin),key:value.key,mode:value.mode || 'web'};}catch{return null;}}
async function request(path,body,cfg){
  cfg ??= await config();
  if(!cfg){await discoverOpenTabs(); cfg=await config();}
  if(!cfg)throw new Error('尚未检测到媒体管理器，请确认网页版或桌面版已启动');
  const binary=body instanceof Blob;
  const response=await fetch(cfg.origin+path,{
    method:'POST', headers:{'X-Bridge-Key':cfg.key,'Content-Type':binary?'application/octet-stream':'application/json'},
    body:binary?body:JSON.stringify(body), signal:AbortSignal.timeout(binary?180000:30000)
  });
  const result=await response.json();
  if(!response.ok)throw new Error(result.error||'本地工具请求失败');
  return result;
}
async function show(cfg){
  cfg ??= await config();
  if(!cfg)return;
  const desktop=await request('/bridge/show-desktop',{},cfg);
  if(desktop?.shown)return;
  if(cfg.mode==='desktop')throw new Error('请回到桌面窗口查看采集结果');
  const tabs=await chrome.tabs.query({});
  const matches=tabs.filter(tab=>tab.url?.startsWith(cfg.origin+'/') && new URL(tab.url).pathname==='/')
    .sort((a,b)=>(b.lastAccessed||0)-(a.lastAccessed||0));
  if(matches.length){
    await chrome.tabs.update(matches[0].id,{active:true});
    await chrome.windows.update(matches[0].windowId,{focused:true});
  }else await chrome.tabs.create({url:cfg.origin+'/'});
}

async function finishCapture(result, tab, captureId, count, cfg) {
  const {task_id, upload_id} = result;
  try {
    if (task_id && typeof result.open_editor === 'boolean') {
      const deadline = Date.now() + 15 * 60 * 1000;
      do {
        await new Promise(resolve => setTimeout(resolve, 2000));
        result = await request('/bridge/capture-result', {task_id, upload_id},cfg);
      } while (result.pending && Date.now() < deadline);
      if (result.pending) {
        await chrome.scripting.executeScript({target:{tabId:tab.id}, func:showCaptureNotice,
          args:[tab.url, '媒体已接收，仍在准备导入。可在媒体管理器查看进度。']}).catch(()=>{});
        return;
      }
    }
  } catch (error) {
    if (latestCapture.get(cfg.mode) === captureId && (await config())?.origin===cfg.origin) {
      await chrome.action.setBadgeBackgroundColor({color:'#a34640'});
      await chrome.action.setBadgeText({text:'!'});
      await chrome.action.setTitle({title:error.message});
    }
    await chrome.scripting.executeScript({target:{tabId:tab.id}, func:showCaptureNotice,
      args:[tab.url, '采集处理未完成。可在媒体管理器查看状态。']}).catch(()=>{});
    return;
  }
  if (result.open_editor === false && latestCapture.get(cfg.mode) === captureId && (await config())?.origin===cfg.origin) {
    await chrome.action.setBadgeText({tabId:tab.id,text:''}).catch(()=>{});
    await chrome.action.setTitle({tabId:tab.id,title:'获取完成，等待确认导入'}).catch(()=>{});
  }
  if (result.open_editor !== false) await show(cfg).catch(error=>
    chrome.scripting.executeScript({target:{tabId:tab.id},func:showCaptureNotice,args:[tab.url,error.message]}).catch(()=>{}));
  else await chrome.scripting.executeScript({target:{tabId:tab.id}, func:showCaptureNotice,
    args:[tab.url]}).catch(()=>{});
  await recordDiagnostic('capture.finished',{uploaded:count},'',captureId,cfg);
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

async function readWork(tab, captureId='',cfg) {
  let result;
  if(/^https:\/\/www\.pixiv\.net\/(?:[a-z]{2}\/)?artworks\/\d+/.test(tab?.url||'')){
    const [read]=await chrome.scripting.executeScript({target:{tabId:tab.id},func:readPixiv});result=read.result;
  }else if(/^https:\/\/(?:www\.)?x\.com\/[A-Za-z0-9_]+\/status\/\d+/.test(tab?.url||'')){
    const [read]=await chrome.scripting.executeScript({target:{tabId:tab.id},world:'MAIN',func:readXPage,args:[{diagnostics:true}]});
    const page=read.result;if(!page)throw new Error('无法读取当前X帖子');
    await recordDiagnostic('x.read',page.diagnostics||{},'',captureId,cfg);
    if(page.tweet)result=buildXCapture(page);
    else{
      const id=new URL(page.source_url).pathname.split('/').pop();
      const token=((Number(id)/1e15)*Math.PI).toString(36).replace(/(0+|\.)/g,'');
      const response=await fetch('https://cdn.syndication.twimg.com/tweet-result?id='+id+'&token='+token,{credentials:'omit',signal:AbortSignal.timeout(15000)});
      await recordDiagnostic('x.syndication',{status:response.status},'',captureId,cfg);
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

async function activeWorkTab(panelTabId) {
  // A separate panel window has focus on browsers without action.openPopup.
  if (panelTabId != null) {
    const tab = await chrome.tabs.get(panelTabId);
    if (!tab.active) throw new Error('原作品标签页已切换，请重新打开面板');
    return tab;
  }
  const [tab] = await chrome.tabs.query({active:true,lastFocusedWindow:true});
  return tab;
}

async function workStatus(work, total, cfg) {
  const status = await request('/bridge/work-status',{source_url:work.source_url,total},cfg);
  if (!['none','partial','saved','linked'].includes(status?.state) || !Array.isArray(status.drafts)) {
    throw new Error('无法确认作品入库状态，请重试');
  }
  return status;
}

// A phone request must match both the tab we opened and the adapter's current work.
function phoneIdentity(value) {
  const url = new URL(value);
  if (url.protocol !== 'https:' || url.username || url.password || url.port) return '';
  const path = url.pathname.replace(/\/$/, '');
  const id = path.match(/[0-9]+$/)?.[0];
  switch (url.hostname) {
    case 'www.pixiv.net': if (/^\/(?:[a-z]{2}\/)?artworks\/[0-9]+$/.test(path)) return 'pixiv:'+id; break;
    case 'x.com': if (/^\/[A-Za-z0-9_]+\/status\/[0-9]+$/.test(path)) return 'x:'+id; break;
    case 'tenor.com': if (/^\/(?:[a-z]{2,3}(?:-[A-Za-z0-9]+)*\/)?view\/(?:[^/]+-)?[0-9]+$/.test(path)) return 'tenor:'+id; break;
    case 'www.tiktok.com': if (/^\/@[\w.]+\/(?:video|photo)\/[0-9]+$/.test(path)) return 'tiktok:'+id; break;
    case 'www.bilibili.com':
      if (/^\/opus\/[0-9]+$/.test(path)) return 'bili:'+path;
      if (/^\/video\/BV[A-Za-z0-9]{10}$/.test(path)) return 'bili:'+path+':'+(url.searchParams.get('p')||'1');
      break;
    case 'rule34.xxx':
      if (path==='/index.php' && url.searchParams.get('page')==='post' && url.searchParams.get('s')==='view'
          && /^[1-9][0-9]*$/.test(url.searchParams.get('id'))) return 'rule:'+url.searchParams.get('id');
      break;
    case 'danbooru.donmai.us': if (/^\/posts\/[1-9][0-9]*$/.test(path)) return 'dan:'+id;
  }
  return '';
}

let phoneLinkBusy = false;
async function phoneLink({url,ticket}, cfg, ws) {
  const report = event => {
    if (ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({type:'phone_link',ticket,event}));
  };
  if (phoneLinkBusy || working.has(cfg.origin)) return report('busy');
  phoneLinkBusy = true;
  let tab, identity;
  try {
    identity = phoneIdentity(url);
    if (!identity || !/^[0-9a-f]{32}$/.test(ticket)) return report('failed');
    tab = await chrome.tabs.create({url,active:true});
    const end = Date.now()+45000;
    while (Date.now()<end) {
      await new Promise(resolve=>setTimeout(resolve,400));
      const current = await chrome.tabs.get(tab.id);
      if (!current.active) return report('failed');
      if (current.status!=='complete') continue;
      if (phoneIdentity(current.url)!==identity) return report('failed');
      report('reading');
      const result = await capture({sourceTab:current, cfg, phone:{ticket,identity}});
      if (result?.event) report(result.event);
      else if (result?.error) report('failed');
      return;
    }
    report('failed');
  } catch { report('failed'); }
  finally {
    phoneLinkBusy = false;
    if (tab) {
      try {
        const current = await chrome.tabs.get(tab.id);
        if (!current.pinned && !current.pendingUrl && phoneIdentity(current.url)===identity)
          await chrome.tabs.remove(tab.id);
      } catch {} // The user may have closed or navigated the tab.
    }
  }
}

async function capture({mode='auto', sourceTab, selection, cfg, checkConflicts=false, panelTabId, phone}={}){
  cfg ??= await config();
  if (!cfg || (selection?.origin && selection.origin!==cfg.origin)) return {error:'媒体库连接已变化，请重新打开扩展面板'};
  const ruleId=cfg.mode==='desktop'?1003:1001;
  if (working.has(cfg.origin)) return {error:'已有获取任务正在进行，请稍后重试'};
  working.add(cfg.origin);
  let uid=null;
  const captureId=globalThis.crypto?.randomUUID?.()||Date.now().toString(36);
  try{
    const tab=await activeWorkTab(panelTabId);
    if (sourceTab && (tab?.id !== sourceTab.id || tab.url !== sourceTab.url)) return {error:'当前标签页已变化，请重新获取'};
    await recordDiagnostic('capture.start',{mode,online:globalThis.navigator?.onLine??null},'',captureId,cfg);
    let result;
    // A freshly opened page may still be filling its active post after load.
    for (let attempt=0; ; attempt++) {
      try { result = await readWork(tab, captureId,cfg); break; }
      catch (error) {
        if (!phone || attempt>=2) throw error;
        await new Promise(resolve=>setTimeout(resolve,1000));
        const current = await activeWorkTab();
        if (current?.id!==tab.id || current.url!==tab.url) return {event:'failed'};
      }
    }
    const parts = workParts(result);
    if (phone && phoneIdentity(result.source_url)!==phone.identity) return {event:'failed'};
    if (checkConflicts || phone) {
      const status = await workStatus(result, parts.length, cfg);
      const current = await activeWorkTab();
      if (current?.id !== tab.id || current.url !== tab.url) return {error:'当前标签页已变化，请重新获取'};
      if (phone) {
        if (status.drafts.length) return {event:'draft'};
        if (status.state!=='none') return {event:status.state==='saved'?'saved':'partial'};
      } else if ((await config())?.origin !== cfg.origin) return {error:'采集目标已切换，请重新获取'};
      if (status.state !== 'none' || status.drafts.length) return {conflict:true};
    }
    latestCapture.set(cfg.mode,captureId);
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
    await recordDiagnostic('capture.metadata',{assets:result.assets?.length||0,published_at:!!result.published_at},'',captureId,cfg);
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
    if (cdns.length) await chrome.declarativeNetRequest.updateSessionRules({removeRuleIds:[ruleId],addRules:[{id:ruleId,priority:1,
      action:{type:'modifyHeaders',requestHeaders:[{header:'referer',operation:'set',value:'https://'+sourceHost+'/'}]},
      condition:{requestDomains:cdns,initiatorDomains:[chrome.runtime.id],resourceTypes:['xmlhttprequest']}}]});
    if (phone) metadata.phone_ticket=phone.ticket;
    const prepared=await request('/bridge/prepare',metadata,cfg);uid=prepared.upload_id;
    for(let index=0;index<result.assets.length;index++){
      const asset=result.assets[index],url=urls[index];
      const blob = downloadedOriginal ?? await downloadCaptureAsset(url, asset.kind, newSite || booru || result.site==='tenor');
      await request('/bridge/image?id='+uid+'&index='+index,blob,cfg);
    }
    try{
      const avatar=new URL(result.author.avatar_url);
      if(allowAvatar(result.site,avatar)){
        const avatarResponse=await fetch(avatar.href,{credentials:'omit',redirect:newSite||result.site==='tenor'?'error':'follow',signal:AbortSignal.timeout(10000)});
        if(avatarResponse.ok){const data=await limitedBlob(avatarResponse,1024*1024);await request('/bridge/avatar?id='+uid,data,cfg);}
      }
    }catch{} // The library's existing author-work cover is the fallback.
    const finished=await request('/bridge/finish',{upload_id:uid},cfg);
    if ((await config())?.origin===cfg.origin) await clearCaptureError().catch(()=>{});
    if (!phone) void finishCapture(finished,tab,captureId,result.assets.length,cfg).catch(()=>{});
  }catch(error){
    await recordDiagnostic('capture.failed',{},error.message||String(error),captureId,cfg);
    const message=error.message||String(error);
    if ((await config())?.origin===cfg.origin) {
      await chrome.action.setBadgeBackgroundColor({color:'#a34640'});
      await chrome.action.setBadgeText({text:'!'});
      await chrome.action.setTitle({title:message});
    }
    try{await request('/bridge/error',{error:message,upload_id:uid},cfg);}catch{}
    return {error:message};
  }finally{await chrome.declarativeNetRequest.updateSessionRules({removeRuleIds:[ruleId]}).finally(()=>working.delete(cfg.origin));}
}

async function connectionProblem(cfg){
  try{
    const response=await fetch(cfg.origin+'/bridge/status',{headers:{'X-Bridge-Key':cfg.key},signal:AbortSignal.timeout(800)});
    const data=await response.json();
    return response.ok?'本地服务可访问，但扩展连接未建立。请更新扩展后重试。':data.error||'本地服务拒绝连接，请重新连接媒体管理器。';
  }catch(error){return '本地服务无法访问：'+error.message+'。请确认对应的媒体管理器仍在运行。';}
}
function connect(cfg) {
  const current=sessions.get(cfg.origin);
  if (current?.key===cfg.key && current.ws.readyState<2) return current.ready;
  if (current) current.ws.close();
  const ws=new WebSocket(cfg.origin.replace('http:','ws:')+'/bridge/socket?key='+encodeURIComponent(cfg.key));
  const session={...cfg,ws};
  sessions.set(cfg.origin,session);
  session.ready=new Promise(resolve=>{
    const timeout=setTimeout(()=>{if(ws.readyState!==WebSocket.OPEN)ws.close();},1500);
    let heartbeat;
    ws.onopen=()=>{
      clearTimeout(timeout);
      ws.send(JSON.stringify({type:'hello',version:chrome.runtime.getManifest().version}));
      heartbeat=setInterval(()=>{if(ws.readyState===WebSocket.OPEN)ws.send(JSON.stringify({type:'ping'}));},20000);
      recordDiagnostic('bridge.connected',{},'','',cfg).catch(()=>{});
      resolve({phase:'connected',origin:cfg.origin,message:'已连接'+(cfg.mode==='desktop'?'桌面版':'网页版')});
    };
    ws.onmessage=event=>{
      if (sessions.get(cfg.origin)!==session) return;
      const body=JSON.parse(event.data);
      if(body.type==='discover')discoverOpenTabs(true).catch(()=>{});
      if(body.type==='phone_link') void phoneLink(body,cfg,ws);
      if (body.type==='capture_shortcut') chrome.storage.local.set({capture_shortcut:body.value});
      if (body.type==='capture' || ['capture_image','capture_animation','capture_video'].includes(body.type))
        capture({mode:body.type==='capture'?'auto':body.type.slice(8),cfg});
      if (body.type==='show') show(cfg).catch(error=>recordDiagnostic('capture.show_failed',{},error.message,'',cfg));
    };
    ws.onclose=async()=>{
      clearTimeout(timeout);
      clearInterval(heartbeat);
      if(sessions.get(cfg.origin)===session){
        sessions.delete(cfg.origin);
        if(session.published){
          notifyTargets();
          scheduleDiscoveryRetries();
        }
      }
      if(session.published)return;
      resolve({phase:'error',origin:cfg.origin,message:await connectionProblem(cfg)});
    };
    ws.onerror=()=>ws.close();
  });
  return session.ready;
}

function openTargets(){
  return [...sessions.values()].filter(s=>s.published && s.ws.readyState===WebSocket.OPEN)
    .map(({origin,mode})=>({origin,mode}));
}
function notifyTargets(selectedOrigin){
  chrome.runtime.sendMessage?.({type:'mfm-targets',targets:openTargets(),selectedOrigin})?.catch(()=>{});
}
function changeSelection(update){
  const next=discoveries.then(update);
  discoveries=next.catch(()=>{});
  return next;
}
async function selectTarget(cfg,remember=false) {
  const values={origin:cfg.origin,key:cfg.key,mode:cfg.mode};
  if(remember)values.preferred_mode=cfg.mode;
  await chrome.storage.local.set(values);
  await clearCaptureError().catch(()=>{});
  refreshActiveBadge();
}
async function acceptDiscovery(info, select=false, automatic=false) {
  const origin=localOrigin(info.origin);
  if(info.application!=='media-files-manager'||info.protocol!==2||typeof info.key!=='string'||info.key.length<32)
    throw new Error('自动连接信息无效，请更新工具和扩展');
  const mode=info.mode==='desktop'?'desktop':'web', cfg={origin,key:info.key,mode};
  // Only changes to the selected destination are serialized. Handshakes run independently.
  const result=await connect(cfg);
  if(result.phase!=='connected')return result;
  return changeSelection(async()=>{
    const session=sessions.get(origin);
    if(session?.key!==cfg.key || session.ws.readyState!==WebSocket.OPEN)return {phase:'waiting'};
    const slot='peer_'+mode;
    const saved=await chrome.storage.local.get(['origin','mode','preferred_mode',slot]);
    const old=saved[slot], current=sessions.get(saved.origin);
    const previous=old && sessions.get(old.origin);
    if(automatic && !select && previous?.published && previous!==session && previous.ws.readyState===WebSocket.OPEN){
      session.ws.close();
      return previous.ready;
    }
    if(previous && previous!==session)previous.ws.close();
    const preferred=saved.preferred_mode || saved.mode;
    if(!session.published || old?.key!==cfg.key){
      await chrome.storage.local.set({[slot]:cfg,...(!saved.preferred_mode && preferred?{preferred_mode:preferred}:{})});
    }
    const shouldSelect=select || !current?.published || current.ws.readyState!==WebSocket.OPEN || preferred===mode;
    if(shouldSelect && (select || saved.origin!==origin || !session.published))await selectTarget(cfg,select);
    const changed=!session.published;
    session.published=true;
    if(changed || select)notifyTargets(shouldSelect?origin:saved.origin);
    return result;
  });
}

// Each service has a default port and a locator for custom or temporary ports.
const discoveryPorts = {web: [8765, 18765], desktop: [8766, 18766]};
const portRequests = new Map();
async function readPort(origin) {
  const response=await fetch(origin+'/bridge/discover',{method:'POST',credentials:'omit',redirect:'error',
    cache:'no-store',signal:AbortSignal.timeout(1000)});
  if(!response.ok || !response.headers.get('content-type')?.includes('application/json'))return;
  return response.json();
}
async function probePort(origin, follow=true){
  if (sessions.get(origin)?.published) return;
  // A user action or locator may hit the same address as a pending background check.
  if (!portRequests.has(origin)) {
    portRequests.set(origin, readPort(origin).finally(() => portRequests.delete(origin)));
  }
  const info = await portRequests.get(origin);
  if(info?.application!=='media-files-manager' || !['desktop','web'].includes(info.mode))return;
  if(follow && Number.isInteger(info.port) && info.port>0 && info.port<=65535)
    return probePort('http://127.0.0.1:'+info.port,false);
  if(info.protocol===2 && info.key)return acceptDiscovery({...info,origin},false,true);
}

async function tabLookup(operation){
  let timer;
  try{
    return await Promise.race([operation,new Promise((_,reject)=>{
      timer=setTimeout(()=>reject(new Error('标签页未及时响应')),1000);
    })]);
  }finally{clearTimeout(timer);}
}
async function inspectManagerTab(tab){
  const [{result}]=await tabLookup(chrome.scripting.executeScript({target:{tabId:tab.id},injectImmediately:true,func:()=>{
    const marker=document.querySelector('meta[name="mfm-connection"]');
    if(marker)return {...JSON.parse(marker.content),origin:location.origin};
    if(document.querySelector('meta[name="application-name"][content="MediaFilesManager"]'))
      return {application:'media-files-manager',legacy:true};
  }}));
  if(result?.application!=='media-files-manager')return;
  // Existing tabs may predate extension installation. Install the retry listener without blocking connection.
  chrome.scripting.executeScript({target:{tabId:tab.id},files:['discovery.js']}).catch(()=>{});
  if(result.legacy)return {phase:'error',message:'工具网页仍连接旧版本服务，请重启工具。'};
  return acceptDiscovery(result);
}

let nextDiscovery=0;
async function runDiscovery(ready){
  const saved=await chrome.storage.local.get(['origin','key','mode','peer_desktop','peer_web']);
  const known=new Map();
  for(const cfg of [saved,saved.peer_web,saved.peer_desktop]){
    if(!cfg?.key)continue;
    try{known.set(localOrigin(cfg.origin),cfg);}catch{} // Ignore obsolete stored addresses.
  }
  let failure, tabFailure, success;
  async function observe(job){
    const result=await job;
    if(result?.phase==='connected'){success=result;ready(result);}
    else if(result?.phase==='error')failure=result;
  }
  const probes = new Set(Object.values(discoveryPorts).flat().map(port => 'http://127.0.0.1:' + port));
  const jobs=[];
  for(const [origin,cfg] of known){
    probes.add(origin);
    jobs.push(observe(acceptDiscovery({...cfg,application:'media-files-manager',protocol:2},false,true)));
  }
  for (const origin of probes) jobs.push(observe(probePort(origin)));
  jobs.push((async()=>{
    const tabs=await tabLookup(chrome.tabs.query({url:'http://127.0.0.1/*'}));
    const origins=new Set();
    await Promise.allSettled(tabs.map(async tab=>{
      const url=new URL(tab.url||'about:blank');
      if(tab.discarded || tab.frozen || !['/','/connect-chrome'].includes(url.pathname) ||
        origins.has(url.origin) || sessions.get(url.origin)?.published)return;
      origins.add(url.origin);
      try{
        const result=await inspectManagerTab(tab);
        if(result?.phase==='error')tabFailure=result;else await observe(result);
      }catch(error){tabFailure={phase:'error',message:'无法读取工具网页的连接信息：'+error.message};}
    }));
  })());
  await Promise.allSettled(jobs);
  return success || tabFailure || failure || {phase:'waiting',message:'正在等待网页版或桌面版启动。'};
}

async function discoverOpenTabs(force=false){
  const cfg=await config(), current=cfg && sessions.get(cfg.origin);
  const live=current?.published && current.ws.readyState===WebSocket.OPEN;
  if(!discovering && (force || !live || (openTargets().length<2 && Date.now()>=nextDiscovery))){
    let ready;
    discovering=new Promise(resolve=>{ready=resolve;});
    nextDiscovery=Date.now()+2000;
    runDiscovery(ready).then(ready,error=>ready({phase:'error',message:error.message}))
      .finally(()=>{discovering=null;});
  }
  return live ? current.ready : discovering;
}

// An already open browser gets no tab event when a local service starts.
// Between full checks, only contact the missing service's loopback ports.
let portTimer, retryTimer;
function probeMissingServices() {
  const connected = new Set(openTargets().map(target => target.mode));
  if (connected.size === 2) {
    clearInterval(portTimer);
    portTimer = null;
    return;
  }
  if (discovering) return;
  for (const [mode, ports] of Object.entries(discoveryPorts)) {
    if (connected.has(mode)) continue;
    for (const port of ports) probePort('http://127.0.0.1:' + port).catch(() => {});
  }
}

function scheduleDiscoveryRetries(){
  if (!portTimer) portTimer = setInterval(probeMissingServices, 2500);
  if(retryTimer)return;
  const delays=[350,1000];
  function schedule(){
    if(!delays.length || openTargets().length===2){retryTimer=null;return;}
    retryTimer=setTimeout(async()=>{
      if(openTargets().length<2)await discoverOpenTabs(true).catch(()=>{});
      schedule();
    },delays.shift());
  }
  schedule();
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
  const cfg=await config();
  if (source && cfg) {
    try {
      const status = await request('/bridge/work-status',{source_url:source},cfg);
      label = status.drafts.length ? '待确认' : ({saved:'已收',partial:'部分',linked:'已收录'})[status.state] || '';
    } catch {}
  }
  if ((await chrome.tabs.get(tab.id)).url !== tab.url || (await config())?.origin!==cfg?.origin) return;
  await chrome.action.setBadgeText({tabId:tab.id,text:''});
  await chrome.action.setTitle({tabId:tab.id,title:label ? '当前作品 · '+label : chrome.runtime.getManifest().action.default_title});
}
function refreshActiveBadge() {
  chrome.tabs.query({active:true,lastFocusedWindow:true}).then(([tab]) => refreshWorkBadge(tab)).catch(()=>{});
}
chrome.tabs.onUpdated?.addListener((id,change,tab) => {
  if (tab.active && (change.url || change.status === 'complete')){
    if(detailSource(tab.url))discoverOpenTabs().catch(()=>{});
    refreshWorkBadge(tab).catch(()=>{});
  }
});
function onBrowserActive(){
  discoverOpenTabs().catch(()=>{});
  refreshActiveBadge();
}
chrome.tabs.onActivated?.addListener(onBrowserActive);
chrome.windows.onFocusChanged?.addListener(id=>{
  if(id>=0)onBrowserActive();
  else if(!openTargets().some(target=>target.mode==='desktop')){
    // Launching the native window can take focus before its server thread starts.
    discoverOpenTabs(true).catch(()=>{});
    scheduleDiscoveryRetries();
  }
});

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

async function openWorkPanel(tab) {
  if (chrome.action.openPopup) {
    await chrome.action.setPopup({tabId:tab.id,popup:'work.html'});
    try {
      await chrome.action.openPopup({windowId:tab.windowId});
      return;
    } catch {
      // Some Chrome versions expose openPopup only to policy-installed extensions.
    } finally {
      await chrome.action.setPopup({tabId:tab.id,popup:''}).catch(()=>{});
    }
  }
  await chrome.windows.create({type:'popup',width:420,height:640,
    url:chrome.runtime.getURL('work.html?tab='+tab.id)});
}

async function toolbarClick(tab, manual=false) {
  try {
    await clearCaptureError(tab.id).catch(()=>{});
    if (manual) return await openWorkPanel(tab);
    const connection = await discoverOpenTabs(true);
    if (connection.phase !== 'connected') throw new Error('尚未连接媒体管理器，请启动网页版或桌面版后重试');
    const result = await capture({sourceTab:tab,checkConflicts:true});
    if (result?.error) throw new Error(result.error);
    if (result?.conflict) await openWorkPanel(tab);
  } catch (error) {
    await chrome.action.setBadgeText({tabId:tab.id,text:'!'}).catch(()=>{});
    await chrome.action.setTitle({tabId:tab.id,title:error.message}).catch(()=>{});
    await chrome.scripting.executeScript({target:{tabId:tab.id},func:showCaptureNotice,
      args:[tab.url,error.message]}).catch(()=>{});
  }
}
chrome.action.onClicked.addListener(toolbarClick);
chrome.runtime.onInstalled.addListener(()=>{
  chrome.contextMenus.create({id:'work-panel',contexts:['action'],title:'选择媒体和接收端'});
});
chrome.contextMenus.onClicked.addListener((info,tab)=>{
  if (info.menuItemId === 'work-panel') return toolbarClick(tab,true);
});

async function panelMessage(message, panelTabId) {
  if (message.type==='work-pair-desktop') return pairDesktop(message.port,message.challenge);
  if ((await discoverOpenTabs(message.type==='work-preview')).phase !== 'connected')
    return {disconnected:true,error:'尚未检测到媒体管理器。启动网页版或桌面版后可重新检测。'};
  if (message.type==='work-select') {
    const session=sessions.get(message.origin);
    if (!session || session.ws.readyState!==WebSocket.OPEN) throw new Error('所选工具已关闭');
    await changeSelection(()=>selectTarget(session,true));
    return {ok:true};
  }
  const cfg=await config();
  if (message.type === 'work-open-draft' || message.type === 'work-open-item') {
    if (cfg?.origin !== message.origin) throw new Error('连接的媒体库已切换，请重新打开扩展面板');
    const result=await request('/bridge/show-desktop',{upload_id:message.upload_id,media_id:message.media_id},cfg);
    if(cfg.mode==='desktop' && !result.shown)throw new Error('未能唤回桌面窗口，请从任务栏打开桌面版');
    return result;
  }
  if (message.type === 'work-get') {
    const result = await capture({sourceTab:message.tab,selection:message,cfg,panelTabId});
    if (result?.error) throw new Error(result.error);
    return {ok:true};
  }
  const tab = await activeWorkTab(panelTabId);
  const work = await readWork(tab,'',cfg);
  const parts = workParts(work);
  const status = await workStatus(work,parts.length,cfg);
  if (new URL(tab.url).hostname === 'www.pixiv.net') {
    await chrome.declarativeNetRequest.updateSessionRules({removeRuleIds:[1002],addRules:[{id:1002,priority:1,
      action:{type:'modifyHeaders',requestHeaders:[{header:'referer',operation:'set',value:'https://www.pixiv.net/'}]},
      condition:{requestDomains:['pximg.net'],initiatorDomains:[chrome.runtime.id],resourceTypes:['image']}}]});
  }
  return {tab:{id:tab.id,url:tab.url}, signature:await workSignature(work), title:work.title,
    authors:(work.authors || [work.author]).map(a => a?.name).filter(Boolean),
    source:work.source_url, origin:cfg.origin, status,
    targets:openTargets(),
    items:parts.map(part => ({type:work.animation ? 'animation' : part[0].capture_type || part[0].kind, preview:previewUrl(part)}))};
}

async function pairDesktop(port,challenge){
  if(!Number.isInteger(port) || port<1 || port>65535 || typeof challenge!=='string' || !/^[0-9a-f]{32}$/.test(challenge))
    throw new Error('桌面端口或连接请求无效');
  const origin='http://127.0.0.1:'+port;
  const deadline=Date.now()+60000;
  let begin=true;
  while(Date.now()<deadline){
    let response;
    try{
      response=await fetch(origin+'/bridge/desktop-pair',{method:'POST',credentials:'omit',redirect:'error',
        headers:{'Content-Type':'application/json'},body:JSON.stringify({challenge,begin}),signal:AbortSignal.timeout(3000)});
    }catch{throw new Error('未找到桌面版。请先启动桌面版，并核对端口。');}
    const info=await response.json().catch(()=>({}));
    if(!response.ok)throw new Error(info.error || '该端口没有支持直接连接的桌面版');
    if(info.pending!==true){
      if(info.mode!=='desktop')throw new Error('该服务不是桌面版');
      const status=await acceptDiscovery({...info,origin},true);
      if(status.phase!=='connected')throw new Error(status.message);
      return {ok:true};
    }
    begin=false;
    await new Promise(resolve=>setTimeout(resolve,750));
  }
  throw new Error('桌面连接请求已过期，请重新连接');
}

chrome.runtime.onMessage.addListener((message,sender,respond)=>{
  if (['work-preview','work-get','work-open-draft','work-open-item','work-select','work-pair-desktop'].includes(message?.type) &&
      sender.id === chrome.runtime.id) {
    const source = sender.url?.match(/\?tab=(\d+)$/);
    const panel = sender.url === chrome.runtime.getURL('work.html'+(source?.[0] || ''));
    const options = message.type==='work-pair-desktop' && sender.url===chrome.runtime.getURL('options.html');
    if (!panel && !options) return false;
    const panelTabId = source ? Number(source[1]) : undefined;
    panelMessage(message,panelTabId).then(respond, error => respond({error:error.message || '无法获取当前作品'}));
    return true;
  }
  if (message?.type === 'mfm-capture-shortcut' && sender.id === chrome.runtime.id && sender.frameId === 0 && sender.tab?.id != null) {
    discoverOpenTabs().then(async status => {
      if (status.phase === 'connected') await capture({sourceTab:sender.tab});
      else await chrome.runtime.openOptionsPage();
    }).then(() => respond({}), () => respond({error:'采集连接失败'}));
    return true;
  }
  if(message?.type==='mfm-discovered'){
    try{
      if(sender.id!==chrome.runtime.id||!sender.tab?.url||localOrigin(sender.tab.url)!==localOrigin(message.origin))throw new Error('自动连接消息来源无效');
      discoverOpenTabs(message.retry===true || message.select===true).catch(()=>{});
      acceptDiscovery(message,message.select===true).then(respond,error=>respond({phase:'error',message:error.message}));
    }catch(error){respond({phase:'error',message:error.message});}
    return true;
  }
  if(message?.type==='mfm-connection-status'){
    if(sender.id!==chrome.runtime.id)return false;
    discoverOpenTabs(message.retry===true).then(status=>respond({...status,targets:openTargets()}),
      error=>respond({phase:'error',message:error.message}));
    return true;
  }
});

function startDetection(){
  chrome.alarms.create('reconnect',{periodInMinutes:.5});
  discoverOpenTabs(true).catch(()=>{});
}
chrome.runtime.onInstalled.addListener(startDetection);
chrome.runtime.onStartup.addListener(startDetection);
chrome.alarms.onAlarm.addListener(()=>{if(openTargets().length<2)discoverOpenTabs(true).catch(()=>{});});
discoverOpenTabs().catch(()=>{});
scheduleDiscoveryRetries();
