import {rememberView} from '/discovery.js';
import {bindDetailDismiss} from '/controls.js';
import {previewMarkup} from '/playback.js';
const MEDIA_PAGE = 60;

async function fetchSequence(api, source, page) {
  const query = source.roamQuery ? new URLSearchParams(source.roamQuery)
    : new URLSearchParams({spec:JSON.stringify(source.spec || {}),sort:source.sort || 'newest'});
  query.set('offset',page*MEDIA_PAGE);
  const {items,total}=await api((source.roamQuery?'/api/roam/items?':'/api/media?')+query);
  return {...source,ids:items.map(row=>row.id),index:0,page,total};
}

export function createRoamReader({reading,dialog, api, meta, esc, title, icon, openItem, fail, changed, reportRoamFailure, share}) {
  const $ = selector => dialog.querySelector(selector);
  const previous = $('[data-reader=previous]');
  const next = $('[data-reader=next]');
  const closeButton = $('[data-reader=close]');
  const stage = $('.roam-reader-stage');
  const rotationTools = $('.roam-reader-rotation');
  const infoPanel = $('.rv-reader-info');
  const infoToggle = $('[data-reader=info]');
  const favorite = $('[data-reader=favorite]');
  const detail = $('[data-reader=detail]');
  const send = document.createElement('button');
  send.type = 'button';
  send.className = 'button subtle';
  send.dataset.reader = 'share';
  send.hidden = true;
  if (share) infoToggle.after(send);
  function showInfo(open) {
    infoToggle.setAttribute('aria-expanded',String(open));
    infoPanel.hidden=!open;
  }
  function paintFavorite(value){
    favorite.setAttribute('aria-pressed',String(!!value));
    favorite.textContent=value?'★ 已收藏':'☆ 收藏';
  }
  let sequence;
  let current;
  let request = 0;
  let opener;
  let busy = false;
  let favoriteChanged = false;

  function unavailable(message) {
    rotationTools.hidden = true;
    stage.innerHTML = `<div class="rv-empty"><p>${esc(message)}</p><button type="button" class="button" data-reader="retry">重新载入</button></div>`;
  }
  stage.addEventListener('error', event => {
    if (stage.contains(event.target) && event.target.matches('img,video,audio')) {
      reportRoamFailure('roam.preview_failed');
      unavailable('媒体预览加载失败：'+(event.target.error?.message||event.target.currentSrc||event.target.src));
    }
  }, true);

  function storageKey() {
    return `mfm-roam-position:${meta().library_id}`;
  }

  function position() {
    try {
      const value = JSON.parse(localStorage.getItem(storageKey()));
      if (value && Array.isArray(value.ids) && value.ids.length <= MEDIA_PAGE
          && value.ids.every(id => Number.isSafeInteger(id) && id > 0)
          && Number.isInteger(value.index) && value.ids[value.index]) return value;
    } catch { /* Browsing is available with storage disabled. */ }
    return null;
  }

  function release() {
    send.hidden = true;
    rotationTools.hidden = true;
    for (const player of stage.querySelectorAll('audio,video')) {
      player.pause();
      player.removeAttribute('src');
      player.load();
    }
    stage.replaceChildren();
    current = null;
  }

  function rotate(delta) {
    const media = stage.querySelector('img,video');
    if (!media || busy) return;
    const angle = (Number(media.dataset.viewRotation || 0) + delta + 360) % 360;
    media.dataset.viewRotation = String(angle);
    media.style.setProperty('--view-angle', angle+'deg');
  }

  function controls(loading = false) {
    busy = loading;
    const offset = (sequence.page || 0) * MEDIA_PAGE;
    const ordinal = offset + sequence.index + 1;
    const total = sequence.total ?? sequence.ids.length;
    if ((ordinal <= 1 && document.activeElement === previous)
        || (ordinal >= total && document.activeElement === next)) closeButton.focus();
    previous.disabled = ordinal <= 1;
    next.disabled = ordinal >= total;
    $('.roam-reader-count').textContent = `${ordinal} / ${total}`;
    dialog.setAttribute('aria-busy', String(loading));
  }

  async function show() {
    const ticket = ++request;
    release();
    const id = sequence.ids[sequence.index];
    $('.roam-reader-title').textContent = sequence.label;
    favorite.disabled=detail.disabled=infoToggle.disabled=true;
    infoPanel.textContent='正在载入作品…';
    stage.textContent = '正在载入作品…';
    controls(true);
    try {
      const row = await api('/api/detail?id=' + id + '&roam=1');
      if (ticket !== request) return;
      current = row;
      if (!row.missing) rememberView(meta().library_id,row.id);
      const name=title(row);
      $('.roam-reader-name').textContent = name;
      const group = row.media_type === 'group';
      const source=group?row.cover:row;
      const preview=source && !row.missing && previewMarkup(source,'/media/'+source.id,esc(name));
      stage.innerHTML=preview || `<div class="roam-reader-cover">${icon(row.media_type)}${group?'暂无可显示的封面':''}</div>`;
      const player=stage.querySelector('audio,video');
      rotationTools.hidden=!stage.querySelector('img,video');
      if(player && source?.media_type!=='animation')player.loop=meta().settings.roam_media_loop;
      const typeName={image:'图片',animation:'动图',video:'视频',audio:'音频',group:'图集',other:'其他文件'}[row.media_type]||'文件';
      const info=[typeName,source?.width && source?.height && source.width+' × '+source.height,
        source?.lossy_size>0 && !source.lossy_pending && '库内文件已做有损压缩',
        row.imported_at && row.imported_at.slice(0,10)+' 接收',row.authors.map(a=>a.name).join('、'),
        row.tags.map(t=>t.name).join(' / '),sequence.topic].filter(Boolean);
      infoPanel.textContent=info.join(' · ');
      if(!group&&!row.missing){
        reading.follow(row,player);
        const mark=document.createElement('button');
        mark.type='button';mark.className='button';mark.textContent='保存接续位置';
        mark.onclick=()=>reading.publish({id:row.id,seconds:player?.currentTime||0});
        infoPanel.append(' ',mark);
      }
      paintFavorite(row.favorite);
      detail.textContent=group?'阅读此组':'作品详情';
      send.hidden=!share || row.missing || (group && !row.member_count);
      send.textContent=group?'分享整组 ZIP':'分享';
      favorite.disabled=detail.disabled=infoToggle.disabled=false;
      if(row.missing){
        reportRoamFailure('roam.file_missing');
        unavailable('文件不在原位置');
      }
      try { localStorage.setItem(storageKey(), JSON.stringify(sequence)); } catch {}
      if(history.state?.roamReader && sequence.origin===location.hash)
        history.replaceState({...history.state,roamReader:sequence},'');
    } catch (error) {
      if (ticket === request) {
        reportRoamFailure('roam.detail_failed');
        unavailable(error.message);
        $('.roam-reader-name').textContent='作品无法载入';
        infoPanel.textContent=error.message;
      }
    } finally {
      if (ticket === request) controls();
    }
  }

  async function step(delta) {
    if (!sequence || busy || (delta < 0 ? previous.disabled : next.disabled)) return;
    const index = sequence.index + delta;
    if (sequence.ids[index]) {
      sequence.index = index;
    } else {
      const ticket = request;
      controls(true);
      try {
        const {page} = sequence;
        const result = await fetchSequence(api, sequence, page + delta);
        if (ticket !== request) return;
        if (!result.ids.length) {
          sequence.total = Math.max(result.total, page * MEDIA_PAGE + sequence.ids.length);
          return;
        }
        if (delta < 0) result.index = result.ids.length - 1;
        sequence = result;
      } finally {
        if (ticket === request) controls();
      }
    }
    await show();
  }

  async function open(source, trigger, fromHistory = false) {
    if (!source?.ids.length) throw new Error('当前范围没有可浏览的作品');
    opener = trigger;
    sequence = {...source, ids: [...source.ids]};
    favoriteChanged=false;
    showInfo(false);
    $('.roam-reader-name').textContent='正在载入作品…';
    if(!fromHistory && source.origin===location.hash && !history.state?.roamReader)
      history.pushState({...history.state,roamReader:sequence},'');
    if (!dialog.open) dialog.showModal();
    closeButton.focus();
    await show();
  }

  function syncFavorite(id,value) {
    if(!current || current.id!==id)return;
    current.favorite=value;
    favoriteChanged=true;
    paintFavorite(value);
    changed(true,false,current);
  }

  function close(restoreFocus = true, fromHistory = false) {
    if (!dialog.open) return;
    request++;
    release();
    dialog.close();
    sequence = null;
    if(restoreFocus && !fromHistory && history.state?.roamReader?.origin===location.hash)history.back();
    if (restoreFocus && opener?.isConnected) opener.focus({preventScroll: true});
    changed(false, restoreFocus, null, favoriteChanged);
    opener = null;
  }

  bindDetailDismiss(dialog,close);
  window.addEventListener('popstate',()=>{
    const saved=history.state?.roamReader;
    if(saved?.origin===location.hash && !dialog.open)open(saved,document.activeElement,true).catch(fail);
    else if(!saved && dialog.open && sequence?.origin===location.hash && !document.querySelector('#group-browser[open],#detail[open]'))close(true,true);
  });
  dialog.addEventListener('click', event => {
    const control = event.target.closest('[data-reader]');
    if (!control) return;
    const handlers = {
      previous: () => step(-1),
      next: () => step(1),
      'rotate-left': () => rotate(-90),
      'rotate-right': () => rotate(90),
      close: () => close(),
      retry: () => show(),
      info: () => showInfo(infoPanel.hidden),
      share: () => {
        if (!current || busy) return;
        stage.querySelector('video,audio')?.pause();
        return share(current);
      },
      detail: async () => {
        stage.querySelector('video,audio')?.pause();
        if (current) {
          const origin=location.hash;
          await openItem(current.id);
          if(location.hash!==origin)history.replaceState({...history.state,fromRoamReader:origin},'');
        }
      },
      favorite: async () => {
        const row = current;
        if (!row) return;
        control.disabled = true;
        try {
          await api('/api/annotations', {ids: [row.id], favorite: !row.favorite});
          if(current===row)syncFavorite(row.id,!row.favorite);
          else changed(true,false,{...row,favorite:!row.favorite});
        } finally {
          if(current===row)control.disabled=false;
        }
      },
    };
    Promise.resolve().then(handlers[control.dataset.reader]).catch(fail);
  });
  function dismissItem(){
    if(!dialog.open || !sequence?.origin || history.state?.fromRoamReader!==sequence.origin)return false;
    history.back();
    return true;
  }
  return {open, close, position, syncFavorite, dismissItem, get active() { return dialog.open; }};
}
