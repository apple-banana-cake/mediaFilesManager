// Pointer gestures complement the visible buttons. Leave vertical scrolling,
// zooming and native media controls to WebView.
export function swipePictures(host, selector, move) {
  let start, blockClick=false;
  host.addEventListener('pointerdown', e=>{
    blockClick=false;
    const picture=e.target.closest(selector);
    start=e.pointerType==='touch' && e.isPrimary && picture && !e.target.closest('audio,video')
      ? {picture, id:e.pointerId, x:e.clientX, y:e.clientY} : null;
  });
  host.addEventListener('pointercancel', ()=>{start=null;});
  host.addEventListener('pointerup', e=>{
    const from=start;
    start=null;
    if (!from || e.pointerId!==from.id || !from.picture.isConnected) return;
    const dx=e.clientX-from.x, dy=e.clientY-from.y;
    if (Math.abs(dx)<55 || Math.abs(dx)<Math.abs(dy)*2) return;
    blockClick=true;
    move(dx<0?1:-1);
  });
  host.addEventListener('click', e=>{
    if (blockClick && e.target.closest(selector)) {
      e.stopPropagation();
      e.preventDefault();
      blockClick=false;
    }
  },true);
}

export function installPhoneUI({icon, select, state, navigate, home, toast}) {
  const get=id=>document.getElementById(id);
  const nav=document.createElement('nav');
  nav.id='phone-nav';
  nav.setAttribute('aria-label','快捷导航');
  nav.innerHTML=`
    <button data-route="library">${icon('library')}媒体库</button>
    <button data-route="roam">${icon('browse')}漫游</button>
    <button data-route="tools">${icon('tools')}工具</button>
    <button id="phone-home"><svg viewBox="0 0 24 24" aria-hidden="true"><rect x="5" y="2" width="14" height="20" rx="3"/><path d="M10 18h4"/></svg>本机</button>`;
  document.body.append(nav);
  const add=get('import');
  add.className='';
  add.querySelector('span').textContent='导入';
  nav.children[2].before(add);
  get('phone-home').onclick=()=>home().catch(e=>toast(e.message,true));
  get('batch-edit').insertAdjacentHTML('beforebegin','<button id="phone-compare" class="button" hidden>对比两图</button>');
  get('phone-compare').onclick=()=>navigate('compare',{pictures:[...state.selected]});
  get('search').placeholder='搜作品、标签、发布者等';
  get('select-all').parentElement.lastChild.textContent='全选本页';
  const display=document.createElement('div');
  display.className='phone-display';
  document.querySelector('.search-row').append(display);
  display.append(get('select-all').parentElement,get('clear-filters'),document.querySelector('.view-options'));
  const grid=get('media-grid');
  let press, held;
  function reset() {
    clearTimeout(press?.timer);
    press=null;
  }
  grid.addEventListener('pointerdown', e=>{
    reset();
    held=null;
    const card=e.target.closest('.media-card [data-open]');
    if (!card || !e.isPrimary || e.pointerType!=='touch') return;
    press={x:e.clientX,y:e.clientY,timer:setTimeout(()=>{
      if (!card.isConnected || grid.closest('[hidden]')) return;
      select(Number(card.dataset.open));
      held=card;
    },450)};
  });
  grid.addEventListener('pointermove',e=>{
    if (press && Math.hypot(e.clientX-press.x,e.clientY-press.y)>10) reset();
  });
  for (const type of ['pointercancel','pointerup','pointerleave']) grid.addEventListener(type,reset);
  grid.addEventListener('contextmenu',e=>{
    if (e.target.closest('.media-card [data-open]')) e.preventDefault();
  });
  grid.addEventListener('click',e=>{
    if (held && held.contains(e.target)) {
      e.preventDefault();
      e.stopPropagation();
    }
    held=null;
  },true);
  swipePictures(get('detail'),'.detail-preview', step=>{
    get('detail').querySelector(step>0?'[data-action=detail-next]':'[data-action=detail-prev]')?.click();
  });
  swipePictures(get('roam-reader'),'.roam-reader-stage', step=>{
    get('roam-reader').querySelector(step>0?'[data-reader=next]':'[data-reader=previous]')?.click();
  });
}
