import {newSeed,day} from '/roam-views.js';

const modes = new Map([
  ['mix', ['随心发现','用最近浏览和收藏的标签、发布者调节推荐。没有记录时会随机选取。']],
  ['time', ['时光漫游','尽量从不同的接收月份各挑一件，兼顾数量较少的月份。']],
  ['forgotten', ['久未见面','先看近期记录以外的作品，再看较早浏览过的。']],
  ['surprise', ['意外发现','优先看与最近浏览和收藏的作品共享标签、发布者较少的内容。']],
  ['random', ['纯随机','从当前范围内随机抽取，优先排除刚展示过的作品。']],
  ['anniversary', ['收藏回顾','回顾往年本月接收的作品，优先展示往年今天接收的内容。']],
  ['similar', ['相似延伸','按共同标签、相同发布者或相近的图片指纹查找。']]
]);

const key = library => 'mfm-discovery:'+library;
function preferences(library) {
  let saved;
  try { saved=JSON.parse(localStorage.getItem(key(library))); } catch {}
  const history=Array.isArray(saved?.history) ? saved.history.filter(id=>Number.isSafeInteger(id)&&id>0).slice(0,300) : [];
  return {enabled:saved?.enabled===true, history, explore:Math.max(0,Math.min(100,Number(saved?.explore??50)||0))};
}
function save(library,prefs) {
  localStorage.setItem(key(library),JSON.stringify(prefs));
}

// The separate "continue browsing" bookmark is independent of this opt-in recency list.
export function rememberView(library,id) {
  if (!library || !Number.isSafeInteger(id) || id<1) return;
  const prefs=preferences(library);
  if (!prefs.enabled || prefs.history[0]===id) return;
  prefs.history=[id,...prefs.history.filter(mid=>mid!==id)].slice(0,300);
  try { save(library,prefs); } catch {}
}

function reason(row,mode,history){
  if (mode==='similar') {
    const source=[];
    if (row.distance<=12) source.push('画面相近');
    if (row.affinity) source.push('共同标签或发布者');
    return source.join(' · ');
  }
  if (mode==='forgotten') return history.includes(row.id)?'较早看过':'最近未记录';
  if (mode==='surprise'||mode==='mix') return row.affinity?'有熟悉的标签或发布者':'探索其他作品';
  return day(row.imported_at)+' 接收';
}

export function createDiscovery({api,meta,esc,hint,title,view,fail}) {
  let label='', round=0, recent=[], previousKey='';
  async function render(area,state,query,current,loaded) {
    const library=meta().library_id;
    const anchor=Number(state.anchor)||null;
    const prefs=preferences(library);
    const initial=modes.has(state.pick)?state.pick:'mix';
    const options=[...modes].map(([id,[name]])=>
      `<button type="button" data-discover="${id}" aria-pressed="${id===initial}">${name}</button>`).join('');
    area.innerHTML=`<section class="discover-panel">
        <div class="discover-picks" role="group" aria-label="发现方式">${options}</div>
        <div class="discover-line">
          <span class="help-label"><span data-intro></span>${hint('发现方式','discovery','每批最多 12 件。切换方式或换一批，不会改动作品、标注和收藏。')}</span>
          <button type="button" class="button" data-next-set>换一批</button>
        </div>
        <label class="discover-mix">熟悉的内容<input aria-label="尝试新内容的程度" type="range" min="0" max="100" step="5" value="${prefs.explore}">尝试新内容</label>
        <details class="discover-options"><summary>浏览记录 · <span data-history-state></span></summary>
          <p>开启后只在本浏览器按顺序记住最近浏览的 300 件作品编号。发现时会交给本机或配对电脑临时排序。关闭后不再记录或使用。清空不影响「继续浏览」书签。</p>
          <div><label><input type="checkbox" data-history-on ${prefs.enabled?'checked':''}>记住最近浏览</label>
          <button class="button" type="button" data-history-clear>清空记录</button></div>
        </details>
      </section>
      <div class="discover-result" aria-live="polite"></div>`;
    const root=area.querySelector('.discover-panel'), out=area.querySelector('.discover-result');
    const select=selector=>root.querySelector(selector);
    const next=select('[data-next-set]'), mix=select('.discover-mix'), slider=select('input[type=range]');
    const historyToggle=select('[data-history-on]'), clear=select('[data-history-clear]');
    const settings=select('.discover-options');
    function status(){
      const prefs=preferences(library);
      select('[data-history-state]').textContent=(prefs.enabled?'已开启':'已关闭')+' · '+prefs.history.length+' 件';
      clear.disabled=!prefs.history.length;
    }
    settings.ontoggle=status;
    status();
    async function refresh(mode,shuffle=false) {
      const request=++round;
      const valid=()=>current()&&root.isConnected&&request===round;
      const prefs=preferences(library);
      const history=prefs.enabled?prefs.history:[];
      const base=anchor||history[0];
      state.pick=mode;
      label=modes.get(mode)[0];
      for(const b of root.querySelectorAll('[data-discover]')) b.setAttribute('aria-pressed',String(b.dataset.discover===mode));
      mix.hidden=mode!=='mix';
      const intro=select('[data-intro]');
      intro.textContent=modes.get(mode)[1];
      next.disabled=true;
      loaded([]);
      out.textContent='正在挑选作品…';
      if(mode==='forgotten'&&!history.length){
        out.textContent='在「浏览记录」中开启记录，浏览几件作品后再来看看。';
        settings.open=true;
        return;
      }
      if(mode==='similar'&&!base){
        out.textContent='先打开任一作品的详情，点「找相似作品」。开启浏览记录后也可从最近看过的一件开始。';
        return;
      }
      const signature=JSON.stringify([mode,query.toString(),base && mode==='similar'?base:null]);
      const previous=shuffle && previousKey===signature?recent:[];
      try{
        if(mode==='similar'){
          const source=await api('/api/detail?id='+base);
          if(!valid())return;
          intro.textContent='从「'+(title(source)||'作品 '+base)+'」出发。'+modes.get(mode)[1];
        }
        const {items}=await api('/api/roam/discover',{
          mode,seed:newSeed(),previous,explore:Number(slider.value),
          history:['mix','surprise','forgotten'].includes(mode)?history:[],
          anchor:mode==='similar'?base:null,
          scope:JSON.parse(query.get('scope')),filters:JSON.parse(query.get('filters'))
        });
        if(!valid())return;
        previousKey=signature;
        recent=[...new Set([...items.map(x=>x.id),...previous])].slice(0,60);
        for(const row of items)row.discoveryReason=reason(row,mode,history);
        loaded(items);
        if(!items.length){
          out.innerHTML='<div class="rv-empty"><h3>在这个范围内没有合适的作品</h3><button class="button" data-rreset>清除条件</button></div>';
        }else{
          out.innerHTML='<div class="rv-grid rv-discover">'+items.map((row,i)=>view.card(row,i,'discover')).join('')+'</div>';
        }
      } catch(error){
        if(valid()){out.textContent='无法载入这批作品。请换一种方式或重试。';fail(error);}
      } finally {if(valid())next.disabled=false;}
    }
    function change(update) {
      try { save(library,{...preferences(library),...update}); }
      catch { historyToggle.checked=preferences(library).enabled;fail(new Error('当前浏览器不允许保存偏好。')); }
      status();
      refresh(state.pick);
    }
    historyToggle.onchange=()=>change({enabled:historyToggle.checked});
    clear.onclick=()=>change({history:[]});
    slider.onchange=()=>change({explore:Number(slider.value)});
    next.onclick=()=>refresh(state.pick,true);
    for(const b of root.querySelectorAll('[data-discover]')) b.onclick=()=>refresh(b.dataset.discover);
    return refresh(initial);
  }
  return {render,label:()=>label};
}
