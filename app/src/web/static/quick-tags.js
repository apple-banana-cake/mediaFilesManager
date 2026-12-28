import {foldTagQuery, searchTags, tagMatch} from '/tag-search.js';

// The dialog keeps focus on the search field while the active option changes.
export function openQuickTags({tags, row, esc, toggle}) {
  const dialog=document.createElement('dialog');
  dialog.className='quick-tags';
  dialog.setAttribute('aria-labelledby','quick-tags-title');
  dialog.innerHTML=`<header><h2 id="quick-tags-title">快速打标</h2><button type="button" class="button">完成</button></header>
    <input id="quick-tag-search" type="search" role="combobox" aria-expanded="true" aria-controls="quick-tag-list"
      aria-autocomplete="list" aria-label="搜索标签或同类名称" placeholder="名称、同类名称、拼音或首字母" autocomplete="off" autofocus>
    <div id="quick-tag-list" role="listbox" aria-label="标签候选"></div>
    <footer><span role="status"></span><small>↑ ↓ 选择 · 回车添加或移除 · Esc 关闭</small></footer>`;
  const input=dialog.querySelector('input'), list=dialog.querySelector('[role=listbox]');
  const status=dialog.querySelector('[role=status]');
  let results=[], selected=0, composing=false, query='';
  const pageSize=60;
  function highlight(){
    const option=list.querySelector('[data-index="'+selected+'"]');
    list.querySelector('[aria-selected=true]')?.setAttribute('aria-selected','false');
    if(!option){input.removeAttribute('aria-activedescendant');return;}
    option.setAttribute('aria-selected','true');
    input.setAttribute('aria-activedescendant',option.id);
    option.scrollIntoView({block:'nearest'});
  }
  function draw(){
    const start=Math.floor(selected/pageSize)*pageSize;
    list.innerHTML=results.slice(start,start+pageSize).map((tag,offset)=>{
      const i=start+offset, attached=row.tags.includes(tag.key);
      const {alias}=tagMatch(tag,query);
      return `<div role="option" id="quick-tag-${i}" data-index="${i}" aria-selected="false"
        aria-posinset="${i+1}" aria-setsize="${results.length}">
        <span><strong>${esc(tag.name)}</strong> <small>${alias?esc(alias)+' · ':''}${esc(tag.category_name||'未分类')}</small></span>
        <span class="quick-tag-action ${attached?'attached':''}">${attached?'已选 · 移除':'＋ 添加'}</span></div>`;
    }).join('')||'<p class="hint">没有匹配的标签</p>';
    if(start)list.insertAdjacentHTML('afterbegin','<button type="button" class="button" data-step="-1">上一页</button>');
    if(start+pageSize<results.length)list.insertAdjacentHTML('beforeend','<button type="button" class="button" data-step="1">下一页</button>');
    highlight();
  }
  function search(){
    query=foldTagQuery(input.value);
    results=searchTags(tags,query);
    selected=0;
    status.textContent=results.length+' 个候选';
    draw();
    list.scrollTop=0;
  }
  function choose(index){
    const tag=results[index];
    if(!tag||!toggle(tag.key))return;
    selected=index;
    status.textContent=(row.tags.includes(tag.key)?'已添加「':'已移除「')+tag.name+'」';
    draw();
    input.focus({preventScroll:true});
    input.select();
  }
  input.addEventListener('compositionstart',()=>{composing=true;});
  input.addEventListener('compositionend',()=>{composing=false;search();});
  input.oninput=e=>{if(!composing&&!e.isComposing)search();};
  dialog.onkeydown=e=>{
    if(composing||e.isComposing||e.keyCode===229)return;
    if(e.ctrlKey||e.metaKey||e.altKey)return;
    const delta={ArrowUp:-1,ArrowDown:1,PageUp:-8,PageDown:8}[e.key];
    if(delta){
      e.preventDefault();e.stopPropagation();
      if(!results.length)return;
      selected=Math.max(0,Math.min(results.length-1,selected+delta));
      if(list.querySelector('[data-index="'+selected+'"]'))highlight();else draw();
    }else if(e.key==='Enter'&&e.target===input){
      e.preventDefault();e.stopPropagation();
      if(!e.repeat)choose(selected);
    }else if(e.key==='Escape'||e.key==='F2'){
      e.preventDefault();e.stopPropagation();
      dialog.close();
    }
  };
  list.onmousedown=e=>e.preventDefault();
  list.onclick=e=>{
    const option=e.target.closest('[data-index]');
    if(option)choose(Number(option.dataset.index));
    else if(e.target.dataset.step){
      selected=(Math.floor(selected/pageSize)+Number(e.target.dataset.step))*pageSize;
      draw();list.scrollTop=0;input.focus();
    }
  };
  dialog.onwheel=e=>{
    e.stopPropagation();
    if(!list.contains(e.target))e.preventDefault();
  };
  dialog.querySelector('header button').onclick=()=>dialog.close();
  dialog.onclose=()=>dialog.remove();
  document.body.append(dialog);
  dialog.showModal();
  search();
  input.focus({preventScroll:true});
  return dialog;
}
