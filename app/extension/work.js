'use strict';
const get = id => document.getElementById(id);
const selected = new Set();
const size = 24;
let work, page = 0, busy = false;
const kinds = {image:'图片',animation:'动图',video:'视频'};
function link(text, hash, owner='') {
  const a = document.createElement('a');
  a.textContent = text;
  a.href = work.origin + '/' + hash;
  a.target = '_blank';
  a.rel = 'noopener';
  a.onclick = async event => {
    event.preventDefault();
    try {
      const tabs = await chrome.tabs.query({url:work.origin+'/*'});
      let existing = tabs.find(t => t.url === a.href);
      if (!existing && owner) {
        // A suspended batch may belong to a library tab showing a different route.
        for (const tab of tabs) {
          if (new URL(tab.url).pathname !== '/') continue;
          const [read] = await chrome.scripting.executeScript({target:{tabId:tab.id},
            func:()=>sessionStorage.getItem('mfm-page')}).catch(()=>[]);
          if (read?.result === owner) {
            await chrome.scripting.executeScript({target:{tabId:tab.id},args:[hash],
              func:route=>{location.hash=route;}});
            existing=tab;
            break;
          }
        }
      }
      if (existing) {
        await chrome.tabs.update(existing.id,{active:true});
        await chrome.windows.update(existing.windowId,{focused:true});
      } else await chrome.tabs.create({url:a.href});
    } catch (error) { get('message').textContent = error.message; }
  };
  return a;
}
function updateSelection() {
  get('get').disabled = busy || !selected.size;
  get('get').textContent = busy ? '正在获取…' : '获取所选（'+selected.size+'）';
}
function renderItems() {
  const container = get('items');
  container.replaceChildren();
  container.scrollTop = 0;
  work.items.slice(page*size,(page+1)*size).forEach((item,i) => {
    const pos = page*size+i+1, type = kinds[item.type] || '媒体';
    const card = document.createElement('div'), label = document.createElement('label');
    const thumb = document.createElement('span'), check = document.createElement('input');
    card.className = 'item'; thumb.className = 'thumb';
    thumb.textContent = type;
    if (item.preview) {
      const img = document.createElement('img');
      img.alt = '第 '+pos+' 项预览'; img.loading = 'lazy';
      img.onerror = () => {thumb.textContent=type;};
      img.src = item.preview;
      thumb.replaceChildren(img);
    }
    check.type='checkbox'; check.checked=selected.has(pos);
    check.onchange = () => {if(check.checked) selected.add(pos); else selected.delete(pos); updateSelection();};
    label.append(thumb,check,'第 '+pos+' 项 · '+type);
    card.append(label);
    const mid = work.status.positions[pos];
    if (mid) card.append(link('已入库 · 查看','#library?item='+mid));
    container.append(card);
  });
  const pages = Math.ceil(work.items.length/size);
  get('pages').hidden=pages<=1; get('page').textContent=(page+1)+' / '+pages;
  get('prev').disabled=!page; get('next').disabled=page+1>=pages;
  updateSelection();
}
async function load() {
  page=0; selected.clear(); work=null;
  get('selection').hidden=get('get').hidden=get('retry').hidden=get('authors').hidden=true;
  get('site').textContent='当前作品'; get('title').textContent='作品预览';
  get('destinations').replaceChildren(); get('message').textContent=''; get('state').textContent='正在识别…';
  try {
    const result = await chrome.runtime.sendMessage({type:'work-preview'});
    if (!result || result.error) throw new Error(result?.error || '请重新加载扩展');
    work=result;
    const status=work.status;
    get('site').textContent=new URL(work.source).hostname;
    get('title').textContent=work.title || '当前作品';
    get('authors').textContent='作者　'+(work.authors.join('、') || '页面未提供');
    get('authors').hidden=false;
    const label={none:'尚未入库',partial:'已收部分',saved:'已入库',linked:'已有来源记录'}[status.state];
    const amount = status.state === 'linked' ? ' '+status.media_ids.length+' 条' : status.count ? ' '+status.count+'/'+work.items.length : '';
    get('state').textContent=(status.drafts.length?'待确认'+(status.count?' · ':''):'')+
      (!status.drafts.length || status.count ? label+amount:'');
    const dest=get('destinations');
    status.drafts.forEach((uid,i) => dest.append(link('打开待确认草稿'+(status.drafts.length>1?' '+(i+1):''),'#edit?upload='+encodeURIComponent(uid), status.draft_owners?.[uid])));
    if(status.media_ids.length) dest.append(link('查看库内作品','#library?item='+status.media_ids[0]));
    work.items.forEach((_,i) => {if(!status.positions[i+1]) selected.add(i+1);});
    get('total').textContent='作品媒体 · '+work.items.length+' 项';
    get('selection').hidden=get('get').hidden=false;
    renderItems();
  } catch(error) {
    get('state').textContent='无法读取'; get('message').textContent=error.message; get('retry').hidden=false;
  }
}
get('all').onclick=()=>{work.items.forEach((_,i)=>selected.add(i+1));renderItems();};
get('clear').onclick=()=>{selected.clear();renderItems();};
get('prev').onclick=()=>{page--;renderItems();};
get('next').onclick=()=>{page++;renderItems();};
get('retry').onclick=load;
get('get').onclick=async()=>{
  if(busy || !selected.size) return;
  busy=true; updateSelection();
  try {
    const reply=await chrome.runtime.sendMessage({type:'work-get',tab:work.tab,signature:work.signature,positions:[...selected].sort((a,b)=>a-b)});
    if(!reply?.ok) throw new Error(reply?.error || '获取失败，请重新打开面板');
    get('message').textContent='媒体已提交，请在工具中确认导入。';
    get('retry').hidden=false;
  } catch(error) {get('message').textContent=error.message;get('retry').hidden=false;}
  finally{busy=false;updateSelection();}
};
load();
