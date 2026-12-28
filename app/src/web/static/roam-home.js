import {createDiscovery,rememberView} from '/discovery.js';
import {reducedQuery} from '/media-meta.js';
import {bindTagSearch,foldTagQuery,tagMatch} from '/tag-search.js';
import {upgradeRoamingPosters} from '/roaming.js';
import {playbackKind, createAnimation, observeRecommendedMedia} from '/playback.js';
import {createScrollingFeed} from '/roam-gallery.js';
import {balanceCardRows} from '/controls.js';
import {createViews, modes, newSeed, pageQuery, shelfNames, topicList} from '/roam-views.js';

const PAGE = 60;
const TOPICS = 12;
const scrollPositions = new Map();

export function createRoamHome({reading,host,api,meta,esc,title,icon,hint,navigate,read,resume,fail,reportRoamFailure}) {
  const view=createViews({esc,title,icon});
  const discovery=createDiscovery({api,meta,esc,hint,title,view,fail});
  let revision=0, state={}, page=0, result=null, shelves=null, activeKey='', activeMode='home';
  let entries=[], scopeTopic, query, focusAfter;
  let releasePosters, releaseLayout, preview, previewTimer, walkBatch;
  let releaseWalk, feed, pageRequest;
  let overviewSeed=newSeed(), olderTrail=[];
  let walkPage=null, walkPath=[], walkKey='';
  const rounds=new Map();
  const lastModes=new Map();
  // The top bar can wrap when an import or review is waiting.
  const topbar=document.querySelector('.topbar');
  const barSize=new ResizeObserver(()=>{
    host.style.setProperty('--roam-top', topbar.offsetHeight+'px');
  });
  function jumpToGallery(){
    const heading=host.querySelector('#rv-gallery-title');
    if(!heading)return;
    heading.focus({preventScroll:true});
    heading.scrollIntoView({block:'start'});
  }
  const modeState=(spec,number)=>JSON.stringify([spec,number]);
  const previewViewport=new IntersectionObserver(entries=>{
    if(entries.some(entry=>!entry.isIntersecting && entry.target.contains(preview)))stopPreview();
  });
  function rememberRound(seed,overview){
    rounds.set(seed,overview);
    if(rounds.size>8)rounds.delete(rounds.keys().next().value);
  }
  function freshWalk(seed=newSeed(),overview=rounds.get(state.seed)||shelves){
    const lanes=[overview?.related||[],overview?.older||[],overview?.recent||[]];
    const ids=new Set();
    for(let i=0;i<5;i++)for(const rows of lanes){
      if(i<rows.length)ids.add(rows[(i+seed%rows.length)%rows.length].id);
    }
    if(overview)rememberRound(seed,overview);
    return {seed,at:0,lead:[...ids]};
  }
  async function startWalk(keepFilters=false){
    const ticket=revision, seed=newSeed();
    const overview=(!keepFilters&&activeMode==='gallery'&&shelves) || await api('/api/roam?seed='+seed);
    if(ticket!==revision)return;
    focusAfter='.rv-walk-step button:not(:disabled)';
    go({...(keepFilters?state:{}),mode:'walk',...freshWalk(seed,overview),work:undefined});
  }
  function reasonFor(row){
    const overview=rounds.get(state.seed);
    const related=overview?.related.find(r=>r.id===row.id);
    if(related)return '与收藏的'+(related.anchor_name?'《'+related.anchor_name+'》':'作品')+(related.reason_weight===3?'同有标签「'+related.reason+'」。':'同属发布者「'+related.reason+'」。');
    if(overview?.older.some(r=>r.id===row.id))return '从较早接收的作品中选出。';
    if(overview?.recent.some(r=>r.id===row.id))return '最近七天接收的作品。';
    if(state.lead?.includes(row.id))return '本轮推荐中的作品。';
    return '从当前浏览范围内随机选出。';
  }
  function stopPreview(){
    clearTimeout(previewTimer);
    previewViewport.disconnect();
    if(!preview)return;
    preview.pause?.();preview.remove();preview.removeAttribute('src');preview.load?.();preview=null;
  }
  function releaseGrid(){
    feed?.close();feed=null;
    releaseWalk?.();releaseWalk=null;
    stopPreview();releasePosters?.();releasePosters=null;releaseLayout?.();releaseLayout=null;
  }
  function previewCard(event){
    const card=event.target.closest('.rv-gallery .rv-work');
    if(!card||card.contains(event.relatedTarget)||event.pointerType==='touch')return;
    stopPreview();
    const index=Number(card.dataset.rindex);
    const row=feed?.batch(index)?.[index%PAGE], prefs=meta().settings;
    if(!row||row.missing||!prefs.roam_enabled||!['animation','video'].includes(row.media_type)||
      !prefs['roam_'+row.media_type]||matchMedia('(prefers-reduced-motion: reduce)').matches)return;
    previewTimer=setTimeout(()=>{
      if(document.hidden||document.querySelector('dialog[open]')||!card.isConnected)return;
      preview=createAnimation(playbackKind(row),'/media/'+row.id);
      preview.classList.add('playing-animation');
      preview.addEventListener(preview.tagName==='VIDEO'?'loadeddata':'load',
        event=>event.currentTarget.classList.add('ready'),{once:true});
      preview.addEventListener('error',event=>{
        if(event.currentTarget!==preview || !preview.isConnected)return;
        reportRoamFailure('roam.card_playback_failed',preview.error?.message||('无法播放 '+preview.currentSrc));
        stopPreview();
      },{once:true});
      card.querySelector('.rv-picture').append(preview);
      previewViewport.observe(card);
    },350);
  }
  for(const event of ['pointerover','focusin'])host.addEventListener(event,previewCard);
  for(const event of ['pointerout','focusout'])host.addEventListener(event,e=>{
    const card=e.target.closest('.rv-work');
    if(card&&!card.contains(e.relatedTarget))stopPreview();
  });
  document.addEventListener('visibilitychange',()=>{if(document.hidden)stopPreview();});
  host.addEventListener('error',e=>{
    const img=e.target,box=img.closest?.('.rv-picture');
    if(!box||img.tagName!=='IMG'||img===preview||box.querySelector('.rv-preview-error'))return;
    reportRoamFailure('roam.poster_failed');
    img.classList.add('rv-broken');
    box.insertAdjacentHTML('beforeend','<span class="rv-preview-error">预览不可用</span>');
  },true);
  function leave() {
    pageRequest?.abort();
    barSize.disconnect();
    const position=feed?.bookmark()||window.scrollY;
    releaseGrid();
    if(!activeKey)return;
    scrollPositions.delete(activeKey);
    scrollPositions.set(activeKey,position);
    if(scrollPositions.size>80)scrollPositions.delete(scrollPositions.keys().next().value);
    activeKey='';
    revision++;
  }
  function go(spec={},number=0) { navigate(spec,number); }
  function density() {
    try{return localStorage.getItem('mfm-roam-density-'+activeMode)||'standard';}catch{return 'standard';}
  }
  function openMode(mode) {
    const previous=lastModes.get(mode);
    if(mode==='home')go(...(lastModes.get('gallery')||[{},0]));
    else if(previous)go(...previous);
    else if(mode==='walk')return startWalk();
    else go({mode});
  }
  async function topicInfo(topics){
    if(!topics.length)return [];
    const query=new URLSearchParams({format:'summary'});
    for(const [kind,name] of [['tag','tags'],['collection','collections'],['rule','rules']]){
      query.set(name,topics.filter(t=>t.key.startsWith(kind+':')).map(t=>t.key.split(':')[1]).join(','));
    }
    const info=await api('/api/roam/themes?'+query);
    return topics.map(t=>({...t,...(info[t.key]||{ids:[],total:0})}));
  }
  function heading(mode,topic) {
    document.querySelector('#page-title').textContent=mode==='home'?'漫游':topic&&mode==='themes'?topic.name:modes[mode][0];
    document.querySelector('#crumb').textContent=mode==='home'?'漫游':'漫游 / '+modes[mode][0];
  }
  function empty(filtered) {
    return `<div class="rv-empty"><h3>${filtered?'没有符合条件的作品':'这里还没有作品'}</h3>
      ${filtered && reducedQuery(state.q)?'<button class="button" data-rshorter>去掉最后一个词</button>':''}
      ${filtered?'<button class="button" data-rreset>清除浏览条件</button>':'<button class="button" data-action="import">导入媒体</button>'}</div>`;
  }
  function renderResult(firstPage=page,mark=null) {
    const area=host.querySelector('#rv-items')||host.querySelector('#rv-content');
    if(!area||!result)return;
    if(activeMode!=='gallery')releaseGrid();
    const {items,total}=result,mode=activeMode;
    const footer=host.querySelector('.rv-footer');
    footer.hidden=false;
    const adjustable=['gallery','compact'].includes(mode);
    const bar=`<div class="rv-resultbar"><span role="status">${total.toLocaleString()} 件作品${scopeTopic?' · '+esc(scopeTopic.name):''}</span>${adjustable?view.density(mode,density()):''}</div>`;
    if(!items.length){
      const filtered=!!(state.q||state.fav||state.tag||state.type||state.month);
      area.innerHTML=bar+(mode==='time'?view.timeline(result):'')+(scopeTopic&&!filtered?'<div class="rv-empty"><h3>这个主题还没有作品</h3><button class="button" data-rdirectory>返回主题目录</button></div>':empty(filtered));
      return;
    }
    if(mode==='walk'){
      const position=Math.min(Number(state.at)||0,total-1);
      const index=position%PAGE;
      const row=walkPage||items[index]||items[0];
      const prefs=meta().settings;
      area.innerHTML=view.walk(row,index,total,position,items.slice(index+1,index+4),reasonFor(row),prefs);
      rememberView(meta().library_id,row.id);
      releaseWalk=observeRecommendedMedia(area,row.cover||row,prefs,fail);
      return;
    }
    if(mode==='gallery'||mode==='time'){
      const timeline=mode==='time';
      area.innerHTML=bar+(timeline?view.timeline(result):`<div class="rv-grid rv-gallery" data-density="${esc(density())}"></div>`)+
        '<div class="rv-gallery-notice" role="status" hidden></div>';
      const params=query.toString();
      feed=createScrollingFeed({grid:area.querySelector(timeline?'.rv-dates':'.rv-gallery'),notice:area.querySelector('.rv-gallery-notice'),
        footer,timelineBatch:timeline?view.timelineBatch:null,
        initial:result,firstPage,mark,pageSize:PAGE,card:view.card,report:reportRoamFailure,
        fetchPage:(n,signal)=>api('/api/roam/items?'+params+'&offset='+n*PAGE,undefined,{signal}),
        refresh:()=>render(state,page,resume()).catch(fail)});
      return;
    }
    area.innerHTML=bar+`<div class="rv-grid rv-${mode}" data-density="${esc(density())}">${items.map((row,i)=>view.card(row,i,mode)).join('')}</div>`+view.pager(page,total,PAGE);
    if(mode==='themes'||(mode==='compact'&&density()!=='list'))releaseLayout=balanceCardRows(area.querySelector('.rv-grid'));
  }
  function replaceFilter(key,value) {
    const next={...state,mode:activeMode};
    if(value)next[key]=value;else delete next[key];
    if(next.mode==='walk'){Object.assign(next,freshWalk());delete next.work;}
    focusAfter=key==='q'?(activeMode==='gallery'?'.rv-home-gallery [name=q]':'[name=q]'):null;
    go(next);
  }
  async function render(spec,number,position) {
    const key=modeState(spec,number);
    const scroll=key===activeKey?(feed?.bookmark()||window.scrollY):scrollPositions.get(key)||0;
    const overviewPage=!Object.hasOwn(modes,spec.mode)||['home','gallery'].includes(spec.mode);
    const mark=(overviewPage||spec.mode==='time') && (pendingResume?.galleryMark || (typeof scroll==='object'?scroll:null));
    releaseGrid();
    pageRequest?.abort();
    pageRequest = new AbortController();
    const {signal} = pageRequest;
    const ticket=++revision;
    const current=()=>!signal.aborted && ticket===revision&&!host.hidden;
    const walkStep=state.mode==='walk' && spec.mode==='walk' && state.seed===spec.seed && state.at!==spec.at;
    state={...spec}; page=number;
    const mode=overviewPage?'gallery':state.mode;
    activeMode=mode;activeKey=key;
    barSize.observe(topbar);
    lastModes.set(mode,[state,page]);
    entries=topicList(meta());
    scopeTopic=entries.find(t=>t.key===state.scope);
    result=null;walkPage=null;
    heading(overviewPage?'home':mode,scopeTopic);
    const nav=view.nav(overviewPage?'home':mode);
    const directory=mode==='themes'&&!state.scope;
    const header=directory?`<div class="rv-intro"><p>${modes.themes[1]}</p>${view.search(state.q||'','搜索主题名称')}</div>`:
      overviewPage?'':(mode==='themes'?`<button class="rv-back" data-rdirectory>← 所有主题</button>`:'')+view.filters(state,meta(),entries,scopeTopic);
    if(['themes','walk'].includes(mode))document.querySelector('#page-title').insertAdjacentHTML('beforeend',hint(modes[mode][0],'roamOverview',modes[mode][1]));
    host.innerHTML=nav+header+'<div id="rv-content" aria-busy="true"><div class="rv-skeleton" role="status" aria-label="正在载入作品"></div></div>'+
      '<footer class="rv-footer" aria-hidden="true" hidden>'+icon('browse')+'</footer>';
    bindTagSearch(host.querySelector('[data-rfield=tag]'),meta().tags);
    const selected=host.querySelector('.rv-nav [aria-current]');
    if(selected){
      const nav=selected.parentElement;
      nav.scrollLeft+=selected.getBoundingClientRect().left-nav.getBoundingClientRect().left-(nav.clientWidth-selected.offsetWidth)/2;
    }
    const area=host.querySelector('#rv-content');
    try {
      if(overviewPage){
        const overview=await api('/api/roam?seed='+overviewSeed);
        if(!current())return;
        if(!overview.recent.length&&!overview.older.length&&!overview.related.length){
          const fallback=await api('/api/roam/items');
          if(!current())return;
          overview.all=fallback.items.slice(0,5);
          if(!overview.all.length){
            shelves=overview;area.innerHTML=view.home(overview,position);host.querySelector('.rv-footer').hidden=false;return;
          }
        }
        shelves=overview;
        area.innerHTML=view.home(overview,position)+`<section class="rv-home-gallery" aria-labelledby="rv-gallery-title"><h2 id="rv-gallery-title" tabindex="-1">沉浸画廊</h2>${view.filters({...state,mode:'gallery'},meta(),entries,scopeTopic)}<div id="rv-items" aria-busy="true"></div></section>`;
        reading.home(area);
        host.querySelector('[data-rjump]').hidden=false;
        releasePosters=upgradeRoamingPosters(area,reportRoamFailure);
      }
      if(mode==='discover' && (!state.scope||scopeTopic)){
        query=pageQuery(state,scopeTopic?.scope||{});
        await discovery.render(area,state,query,current,items=>{
          result={items,total:items.length};
        });
        return;
      }
      if(directory){
        const needle=foldTagQuery(String(state.q||''));
        const matches=entries.filter(t=>(t.name+' '+t.kind).toLocaleLowerCase().includes(needle) ||
          (t.key.startsWith('tag:') && tagMatch(t,needle).rank));
        const topics=await topicInfo(matches.slice(page*TOPICS,(page+1)*TOPICS));
        if(!current())return;
        area.innerHTML=(!needle&&!page?'<div class="version-bar"><b>动态主题展</b>'+hint('动态主题展','exhibits','从当前库挑选至多 36 张作品，点击进入检索工具生成展览。')+
          [['season','本季回顾'],['tag','今日话题'],['author','今日发布者'],['color','今日色彩']].map(([k,v])=>'<button type="button" class="button" data-exhibit="'+k+'">'+v+'</button>').join('')+'</div>':'')+(topics.length?view.catalogue(topics):'<div class="rv-empty">没有匹配的主题。 <button data-rreset class="button">清除条件</button></div>')+view.pager(page,matches.length,TOPICS);
        host.querySelector('.rv-footer').hidden=false;
        for(const node of area.querySelectorAll('[data-exhibit]'))node.onclick=()=>{
          location.hash='#visual?spec='+encodeURIComponent(JSON.stringify({exhibit:node.dataset.exhibit}));
        };
        if(topics.length)releaseLayout=balanceCardRows(area.querySelector('.rv-topics'));
      } else if(state.scope&&!scopeTopic){
        (area.querySelector('#rv-items')||area).innerHTML='<div class="rv-empty">这个主题已移除。 <button class="button" data-rdirectory>返回主题目录</button></div>';
      } else {
        query=pageQuery(state,scopeTopic?.scope||{});
        if(mode==='walk' && state.lead?.length && !rounds.has(state.seed)){
          const overview=await api('/api/roam?seed='+state.seed);
          if(!current())return;
          rememberRound(state.seed,overview);
        }
        const at=Math.max(0,Number(state.at)||0);
        let firstPage=mark?Math.floor(mark.index/PAGE):page;
        const offset=(mode==='walk'?Math.floor(at/PAGE):firstPage)*PAGE;
        const address='/api/roam/items?'+query+'&offset='+offset;
        let data=walkStep && walkBatch?.address===address?walkBatch.data:await api(address,undefined,{signal});
        if(!current())return;
        if(mode==='walk' && data.total>0 && at>=data.total){go({...state,at:data.total-1,work:undefined});return;}
        if(mark && offset && !data.items.length){
          firstPage=Math.max(0,Math.ceil(data.total/PAGE)-1);
          if(data.total)data=await api('/api/roam/items?'+query+'&offset='+firstPage*PAGE,undefined,{signal});
          if(!current())return;
        }else if(offset && !data.items.length){
          if(mode==='walk')go({...state,at:Math.max(0,data.total-1)});
          else {scrollPositions.delete(key);go(state,Math.max(0,Math.ceil(data.total/PAGE)-1));}
          return;
        }
        result=data;
        if(mode==='walk'&&data.total){
          walkBatch={address,data};
          const round=query.toString();
          if(walkKey!==round){walkPath=[];walkKey=round;}
          const row=data.items[at%PAGE];
          const id=Number(state.work)||walkPath[at]||row?.id;
          walkPage=data.items.find(x=>x.id===id);
          walkPage ||= row;
          if(walkPage)walkPath[at]=walkPage.id;
        }
        renderResult(firstPage,mark);
      }
    } catch(error) {
      if(current()){
        reportRoamFailure('roam.list_failed');
        const failedArea=area.querySelector('#rv-items')||area;
        failedArea.innerHTML=`<div class="rv-empty"><p>${esc(error.message)}</p><button class="button" data-rretry>重新载入</button></div>`;
      }
    } finally {
      if(current()){
        area.removeAttribute('aria-busy');
        area.querySelector('#rv-items')?.removeAttribute('aria-busy');
        const focus=focusAfter;
        focusAfter=null;
        if(focus)host.querySelector(focus)?.focus({preventScroll:true});
        if(feed && (mark||page))feed.restore(mark||{index:page*PAGE,top:0});
        else if(spec.mode==='gallery' && !scrollPositions.has(key) && !scroll)host.querySelector('.rv-home-gallery')?.scrollIntoView();
        else window.scrollTo(0,typeof scroll==='number'?scroll:0);
      }
    }
  }
  function reset(){
    const scope=activeMode==='themes'?state.scope:null;
    go({mode:activeMode,...(scope?{scope}:{}),...(activeMode==='walk'?freshWalk():{}),
        ...(activeMode==='discover'?{pick:state.pick,anchor:state.anchor}:{})});
  }
  function syncFavorite(id,value) {
    const all=[...(result?.items||[]),...(shelves?.recent||[]),...(shelves?.related||[]),...(shelves?.older||[])];
    const visibleRow=feed?.favorite(id,value);
    if(visibleRow)all.push(visibleRow);
    if(walkPage)all.push(walkPage);
    for(const row of all)if(row.id===id)row.favorite=value;
    for(const node of host.querySelectorAll('[data-rstar]')){
      if(Number(node.dataset.rstar)!==id)continue;
      node.setAttribute('aria-pressed',String(!!value));node.classList.toggle('on',!!value);
      node.setAttribute('aria-label',(value?'取消收藏 ':'收藏 ')+(title(all.find(r=>r.id===id)||{})||`作品 ${id}`));
    }
  }
  async function click(node){
    const d=node.dataset;
    if('rjump' in d){jumpToGallery();return;}
    if(d.rmode==='home' && activeMode==='gallery'){window.scrollTo(0,0);return;}
    if(d.rmode){if(d.rmode===activeMode)return;focusAfter='[data-rmode="'+d.rmode+'"]';await openMode(d.rmode);return;}
    if('rstart' in d){await startWalk();return;}
    if(d.rtopic){go({mode:'themes',scope:d.rtopic});return;}
    if('rdirectory' in d){const from=lastDirectory||[{mode:'themes'},0];focusAfter=state.scope?'[data-rtopic="'+CSS.escape(state.scope)+'"]':null;go(...from);return;}
    if('rshorter' in d){go({...state,q:reducedQuery(state.q),at:0,work:undefined});return;}
    if('rreset' in d){reset();return;}
    if('rclear' in d){replaceFilter(d.rclear,null);return;}
    if('rpage' in d){go(state,Number(d.page));return;}
    if('rretry' in d){await render(state,page,resume());return;}
    if('rresume' in d){
      const saved=resume();
      if(saved?.origin && saved.origin!==location.hash){
        pendingResume=saved;
        location.hash=saved.origin;
      }else if(saved)await read(saved,node);
      return;
    }
    if(d.rdensity){
      try{localStorage.setItem('mfm-roam-density-'+activeMode,d.rdensity);}catch{}
      if(feed){
        feed.changeDensity(d.rdensity);
        for(const option of host.querySelectorAll('[data-rdensity]'))option.setAttribute('aria-pressed',String(option===node));
        return;
      }
      renderResult();host.querySelector('[data-rdensity="'+d.rdensity+'"]')?.focus();return;
    }
    if('rround' in d){await startWalk(true);return;}
    if('rstep' in d && result){
      const pos=(Number(state.at)||0)+Number(d.rstep);
      if(pos>=0&&pos<result.total){
        scrollPositions.set(modeState({...state,at:pos,work:walkPath[pos]||undefined},0),window.scrollY);
        focusAfter=pos===result.total-1?'[data-rround]':'[data-rstep="1"]';
        go({...state,at:pos,work:walkPath[pos]||undefined});
      }
      return;
    }
    if('rstar' in d){
      const id=Number(d.rstar),value=node.getAttribute('aria-pressed')!=='true';
      node.disabled=true;
      try{
        await api('/api/annotations',{ids:[id],favorite:value});
        syncFavorite(id,value);
        if(activeMode==='gallery'||state.fav||scopeTopic?.scope.collection==='favorites'){
          focusAfter=(node.closest('.rv-gallery')?'.rv-gallery ':'')+'[data-rstar="'+id+'"]';
          await render(state,page,resume());
        }
      }finally{node.disabled=false;}
      return;
    }
    if('rshuffle' in d && shelves){
      const ticket=revision;
      node.disabled=true;
      try{
        overviewSeed=newSeed();
        olderTrail=[...new Set([...shelves.older.map(x=>x.id),...olderTrail])].slice(0,60);
        const data=await api('/api/roam?section=older&seed='+overviewSeed+'&previous='+olderTrail.join(','));
        if(ticket!==revision)return;
        if(!data.older.length){await render(state,page,resume());return;}
        shelves.older=data.older;
        const cards=node.closest('section').querySelector('.rv-shelf-row');
        const lead=cards===host.querySelector('.rv-shelf-row') && data.older.length!==5;
        cards.classList.toggle('rv-spread',lead);
        cards.dataset.count=data.older.length;
        cards.innerHTML=view.shelfCards('older',data.older,lead);
        if(lead){
          releasePosters?.();
          releasePosters=upgradeRoamingPosters(cards,reportRoamFailure);
        }
      }finally{node.disabled=false;}
      return;
    }
    let sequence;
    if(d.rshelf){
      const rows=shelves?.[d.rshelf];
      if(rows)sequence={ids:rows.map(r=>r.id),index:Number(d.index),label:shelfNames[d.rshelf]};
    }else if('rindex' in d && feed){
      const index=Number(d.rindex),rows=feed.batch(index);
      if(rows)sequence={ids:rows.map(row=>row.id),index:index%PAGE,page:Math.floor(index/PAGE),total:result.total,
        galleryMark:feed.bookmark(),label:scopeTopic?.name||modes[activeMode][0],topic:scopeTopic?.name,roamQuery:query.toString()};
    }else if('rindex' in d && result){
      const ids=result.items.map(r=>r.id),index=Number(d.rindex);
      if(activeMode==='walk'&&walkPage)ids[(Number(state.at)||0)%PAGE]=walkPage.id;
      sequence=activeMode==='discover'?{ids,index,label:discovery.label()}:
        {ids,index,label:scopeTopic?.name||modes[activeMode][0],page:activeMode==='walk'?Math.floor((Number(state.at)||0)/PAGE):page,
        total:result.total,topic:scopeTopic?.name,roamQuery:query.toString()};
    }
    stopPreview();
    if(sequence)await read({...sequence,origin:location.hash,originScroll:window.scrollY},node);
  }
  let lastDirectory, pendingResume;
  host.addEventListener('click',event=>{
    const node=event.target.closest('button');
    if(!node)return;
    if(node.dataset.rtopic && activeMode==='themes'&&!state.scope) lastDirectory=[{...state},page];
    click(node).catch(fail);
  });
  host.addEventListener('submit',event=>{
    if(!event.target.matches('[data-rsearch]'))return;
    event.preventDefault();
    const q=event.target.elements.q.value.trim();
    if(activeMode==='gallery' && !event.target.closest('.rv-home-gallery'))go({mode:'compact',q});
    else replaceFilter('q',q);
  });
  host.addEventListener('search',event=>{
    if(!event.target.value&&state.q&&!event.target.closest('.rv-home-tools'))replaceFilter('q',null);
  },true);
  host.addEventListener('change',event=>{
    const el=event.target,key=el.dataset.rfield;
    if(key)replaceFilter(key,el.type==='checkbox'?el.checked:el.value);
  });
  return {
    leave,render,syncFavorite,
    focusSearch(){
      const gallery=host.querySelector('.rv-home-gallery');
      const scope=gallery && gallery.getBoundingClientRect().top<innerHeight/2 ? gallery : host;
      const input=scope.querySelector('[data-rsearch] input');
      if(!input)return;
      input.focus({preventScroll:true});
      input.scrollIntoView({block:'nearest'});
    },
    refreshMembership(){
      if(activeKey&&(state.fav||state.scope||activeMode==='gallery')){
        const trigger=document.activeElement?.closest('[data-rindex],[data-rshelf]');
        if(trigger)focusAfter=trigger.hasAttribute('data-rindex')?'[data-rindex="'+trigger.dataset.rindex+'"]':'[data-rshelf="'+trigger.dataset.rshelf+'"][data-index="'+trigger.dataset.index+'"]';
        render(state,page,resume()).catch(fail);
      }
    },
    showResume(position){
      if(activeMode==='gallery'&&position&&!host.querySelector('[data-rresume]'))host.querySelector('.rv-intro')?.insertAdjacentHTML('beforeend',`<button class="button" data-rresume>${icon('recent')}继续浏览</button>`);
    },
    async resumePending(){
      if(!pendingResume)return;
      const saved=pendingResume;pendingResume=null;
      if(saved.origin===location.hash){
        if(feed && saved.galleryMark)feed.restore(saved.galleryMark);
        else window.scrollTo(0,saved.originScroll||0);
        const index=feed?(saved.page||0)*PAGE+saved.index:saved.index;
        const opener=host.hidden
          ? document.querySelector('#media-grid [data-open="'+saved.ids[saved.index]+'"]') || document.querySelector('#search')
          : host.querySelector('[data-rindex="'+index+'"]') || host.querySelector('[data-rmode]');
        await read(saved,opener);
      }
    },
  };
}
