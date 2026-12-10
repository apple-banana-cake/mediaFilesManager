import {pagination} from '/controls.js';
import {categoryMark} from '/media-meta.js';
import {addPlaybackOptions,previewMarkup} from '/playback.js';

const pageSize=30;
const title=row=>row.alias||row.original_name;
const types={image:'图片',video:'视频',audio:'音频',animation:'动图'};

export function createBatchTagPage({host,api,esc,hint,redraw,resolveDraft,resolveTags,fail}){
  let segments=[],total=0,allRows=[],visible=[],focused=null,lastFocusedId=null,page=0,allPage=0,pendingOnly=false;
  let request=0,loading=false,hasChanges=false,queueHTML='',tagHTML='';
  const find=selector=>host.querySelector(selector);

  function reset(){
    request++;
    segments=[];allRows=[];visible=[];focused=null;lastFocusedId=null;page=allPage=0;total=0;
    pendingOnly=false;loading=false;hasChanges=false;queueHTML=tagHTML='';
  }
  async function open(roots){
    reset();
    const groups=new Set(roots.filter(row=>row.media_type==='group').map(row=>row.id));
    for(const row of roots){
      if(groups.has(row.group_id))continue;
      const size=row.media_type==='group'?row.member_count:1;
      if(size>0){segments.push({row,start:total,end:total+size});total+=size;}
    }
    host.innerHTML=`<header class="editor-heading batch-heading"><h1>批量 AI 打标</h1>${hint('批量 AI 打标','libraryAI','逐件查看作品和已有标签。接受建议后，点「保存标签」一起写入媒体库。')}<span class="toolbar-spacer"></span><button class="button" data-editor="cancel">返回媒体库</button><button class="button primary" data-editor="save" id="editor-save" disabled>保存标签</button></header>
      <div class="batch-layout">
        <section class="batch-queue batch-card" data-page-region aria-labelledby="batch-queue-heading">
          <header><h2 id="batch-queue-heading">作品队列</h2><span>${total} 件</span></header>
          <div class="batch-filters" aria-label="筛选队列"><button type="button" data-batch-filter="all" aria-pressed="true">全部作品</button><button type="button" data-batch-filter="pending" aria-pressed="false">待审核</button></div>
          <div class="batch-list"></div><nav class="batch-pages" aria-label="作品分页"></nav>
        </section>
        <section class="batch-card batch-preview" aria-labelledby="batch-preview-heading"><header><h2 id="batch-preview-heading">作品预览</h2><span class="batch-kind"></span></header>
          <div class="batch-player"></div><h3 class="batch-name"></h3><h4>当前标签</h4><div class="batch-tags"></div>
        </section>
        <section class="batch-card batch-tools" id="ai-editor" aria-label="打标和审核"><header><h2>打标设置</h2></header><div class="batch-setup"></div>
          <div class="batch-review-panel"></div></section>
      </div>`;
    host.hidden=false;
    await loadPage(0);
  }

  async function loadPage(next){
    const version=++request;
    if(pendingOnly){loading=false;page=next;redraw();return;}
    const start=next*pageSize,end=Math.min(total,start+pageSize);
    loading=true;redraw();
    try{
      const chunks=await Promise.all(segments.filter(s=>s.start<end&&s.end>start).map(async s=>{
        if(s.row.media_type!=='group')return [s.row];
        const offset=Math.max(0,start-s.start),limit=Math.min(s.end,end)-s.start-offset;
        const data=await api('/api/members?'+new URLSearchParams({id:s.row.id,offset,limit,details:1}));
        if(data.total!==s.end-s.start)throw new Error('组成员数量已变化，请返回媒体库重新选择。');
        return data.items;
      }));
      if(version!==request)return;
      allRows=chunks.flat();allPage=page=next;
      focused=allRows.find(r=>r.id===lastFocusedId)||allRows[0]||null;
    }finally{if(version===request){loading=false;redraw();}}
  }

  function preview(){
    const row=focused && (resolveDraft(focused.id)||focused);
    const player=find('.batch-player');
    const id=row?String(row.id):'';
    if(player.dataset.mediaId!==id){
      player.dataset.mediaId=id;
      find('.batch-preview .playback-options')?.remove();
      player.innerHTML=row && !row.missing ? previewMarkup(row,'/media/'+row.id,esc(title(row))) : '';
      if(!player.firstChild)player.innerHTML='<p class="hint">'+(row?'原文件待重新定位':'没有可预览的作品')+'</p>';
      addPlaybackOptions(player,fail);
      find('.batch-name').textContent=row?title(row):'';
      find('.batch-kind').textContent=row?[types[row.media_type],row.width&&row.height?row.width+' × '+row.height:''].filter(Boolean).join(' · '):'';
    }
    const html=row?resolveTags(row).map(t=>'<span class="tag-chip" title="'+esc(t.category_name||'未分类')+'">'+categoryMark(t.category_name,t.category_color,esc)+esc(t.name)+'</span>').join(''):'';
    if(html!==tagHTML || !find('.batch-tags').hasChildNodes()){
      tagHTML=html;find('.batch-tags').innerHTML=html||'<span class="hint">暂无标签</span>';
    }
  }

  function update(state,entries){
    const count=pendingOnly?entries.length:total;
    if(pendingOnly)page=Math.min(page,Math.max(0,Math.ceil(count/pageSize)-1));
    visible=pendingOnly?entries.slice(page*pageSize,(page+1)*pageSize).map(e=>e.preview):allRows;
    if(pendingOnly)focused=visible.find(r=>r.id===focused?.id)||visible[0]||null;
    if(focused)lastFocusedId=focused.id;
    const html=visible.map(row=>{
      const pending=state.review.results.get(row.id)?.suggestions.length;
      const status=state.processing===row.id?'打标中':pending?pending+' 条待审核':state.review.outcomes.get(row.id)||'待打标';
      const checkbox=state.scope==='selected'?'<input type="checkbox" data-ai-work="'+row.id+'" aria-label="勾选 '+esc(title(row))+'" '+(state.selected.has(row.id)?'checked ':'')+(state.running?'disabled':'')+'>':'';
      return '<div class="batch-row">'+checkbox+'<button type="button" data-batch-work="'+row.id+'" aria-current="'+(row.id===focused?.id)+'"><img src="/thumb/'+row.id+'" loading="lazy" alt=""><span><strong>'+esc(title(row))+'</strong><small>'+esc(status)+'</small></span></button></div>';
    }).join('')||'<p class="hint">'+(loading?'正在载入作品…':pendingOnly?'没有待审核的作品':'所选组内没有成员')+'</p>';
    if(queueHTML!==html){
      const list=find('.batch-list'),previous=document.activeElement;
      const focusAttribute=previous.hasAttribute('data-ai-work')?'data-ai-work':'data-batch-work';
      const focusId=list.contains(previous)?Number(previous.getAttribute(focusAttribute)):null;
      queueHTML=html;list.innerHTML=html;
      if(focusId)list.querySelector('['+focusAttribute+'="'+focusId+'"]')?.focus({preventScroll:true});
    }
    const pages=find('.batch-pages'),pageKey=[page,count,loading].join('/');
    if(pages.dataset.key!==pageKey){
      pages.dataset.key=pageKey;pages.innerHTML=pagination(page,Math.ceil(count/pageSize),'data-batch-page','作品队列',loading);
    }
    for(const b of host.querySelectorAll('[data-batch-filter]')){
      b.setAttribute('aria-pressed',String((b.dataset.batchFilter==='pending')===pendingOnly));
      if(b.dataset.batchFilter==='pending')b.textContent='待审核 '+entries.length;
    }
    const save=find('#editor-save');
    save.disabled=!hasChanges||state.running||state.applying;
    save.dataset.disabledReason=state.running?'正在生成打标建议。':state.applying?'正在应用建议。':'请先接受需要保存的标签建议。';
    preview();
  }
  host.addEventListener('click',event=>{
    const button=event.target.closest('[data-batch-filter],[data-batch-page],[data-batch-work]');
    if(!button)return;
    if(button.hasAttribute('data-batch-work')){
      focused=visible.find(r=>r.id===Number(button.dataset.batchWork))||focused;redraw();
    }else if(button.hasAttribute('data-batch-page'))loadPage(Number(button.dataset.page)).catch(fail);
    else{
      const pending=button.dataset.batchFilter==='pending';
      if(pending===pendingOnly)return;
      pendingOnly=pending;loadPage(pending?0:allPage).catch(fail);
    }
  });
  return {open,update,reset,get current(){return focused;},get total(){return total;},
    groupOf:id=>visible.find(row=>row.id===id)?.group_id||null,setHasChanges(value){hasChanges=value;}};
}
