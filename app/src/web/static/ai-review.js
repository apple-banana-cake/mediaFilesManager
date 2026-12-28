import {categoryMark} from '/media-meta.js';
import {foldTagQuery, searchTags} from '/tag-search.js';
import {categoryInput, setOptionSource} from '/controls.js';

const actions = {add:'添加标签', remove:'移除标记', alias:'保留已有名称', primary:'保留建议名称', move:'调整分类'};
const categories = {general:'一般', artist:'画师', character:'角色', copyright:'所属作品', meta:'元信息'};

function categoryFor(s) {
  return s.action==='move' || !s.matchedTag ? s.category : s.matchedTag.category_name||'';
}

export function reviewEntry(id, label, model, suggestions) {
  return {id, label, model, suggestions, picked:new Set(), anchor:null};
}

function describe(suggestion) {
  if (suggestion.action==='move') return [actions.move,(suggestion.fromCategory||'未分类')+' → '+suggestion.category,
    suggestion.matchedTag?.id?'影响所有使用该标签的作品':'保存时按此分类创建草稿标签',suggestion.reason].filter(Boolean).join(' · ');
  const category=categoryFor(suggestion);
  return [actions[suggestion.action], Object.hasOwn(categories,category) ? categories[category] : category,
    suggestion.action==='remove' && suggestion.target && '本件保留「'+suggestion.target+'」',
    suggestion.action==='alias' && '统一为「'+suggestion.target+'」（全库）',
    suggestion.action==='primary' && '「'+suggestion.target+'」统一为「'+suggestion.name+'」（全库）', suggestion.reason].filter(Boolean).join(' · ');
}

export function reviewChips(entry, colors, esc, hint, declined=[]) {
  const chips=entry.suggestions.map((s,i)=>{
    const category=categoryFor(s);
    const prefix={remove:'移除',alias:'别名',primary:'主名称',move:'调分类'}[s.action]||'';
    return '<button type="button" class="tag-chip ai-proposal" data-proposal="'+i+'" title="'+esc(describe(s))+'">'+
      categoryMark(category,colors.get(category),esc)+(prefix?'<small>'+prefix+'</small> ':'')+esc(s.name)+(declined.some(r=>r.when===s.action&&r.value===s.name)?' <small>曾多次拒绝</small>':'')+'</button>';
  }).join('');
  return '<div class="ai-pick-heading"><span aria-live="polite" class="ai-pick-count"></span>'+
    hint('选择建议','aiTagging','单击选中一项，Ctrl 单击增减选中项，Shift 单击选择一段。接受、编辑和拒绝作用于这件作品中选中的建议。')+'</div>'+
    '<div class="ai-review-chips" role="group" aria-label="待审核标签">'+chips+'</div>'+
    '<small class="ai-pick-detail"></small><div class="ai-proposal-actions" aria-label="处理选中建议">'+
    [['accept','接受'],['edit','编辑'],['reject','拒绝']].map(([op,label])=>'<button type="button" class="button" data-ai-op="'+op+'">'+label+'</button>').join('')+'</div>';
}

export function selectSuggestion(entry, index, event) {
  const {suggestions,picked}=entry;
  const target=suggestions[index], additive=event.ctrlKey || event.metaKey;
  if (!target) return;
  if (!additive) picked.clear();
  if (event.shiftKey) {
    entry.anchor ??= suggestions[0];
    const anchor=suggestions.indexOf(entry.anchor);
    for (const s of suggestions.slice(Math.min(anchor,index), Math.max(anchor,index)+1)) picked.add(s);
  } else {
    if (additive && picked.has(target)) picked.delete(target); else picked.add(target);
    entry.anchor=target;
  }
}

export function syncReviewSelection(panel, entry, busy) {
  for (const chip of panel.querySelectorAll('[data-proposal]')) {
    const picked=entry.picked.has(entry.suggestions[Number(chip.dataset.proposal)]);
    chip.classList.toggle('selected',picked);
    chip.setAttribute('aria-pressed',String(picked));
    chip.disabled=busy;
  }
  const count=entry.picked.size;
  panel.querySelector('.ai-pick-count').textContent='已选 '+count+' 项';
  const detail=panel.querySelector('.ai-pick-detail');
  detail.hidden=count!==1;
  detail.textContent=count===1?describe(entry.picked.values().next().value):'';
  for (const button of panel.querySelectorAll('.ai-proposal-actions button')){
    button.disabled=busy||!count;
    button.dataset.disabledReason=busy?'请等待当前 AI 操作完成。':'请先选中一条或多条待审核建议。';
  }
}

export function discardSuggestion(entry, suggestion) {
  entry.suggestions.splice(entry.suggestions.indexOf(suggestion),1);
  entry.picked.delete(suggestion);
  if (entry.anchor===suggestion) entry.anchor=null;
}

export function batchReview(entries,{esc,modal,closeModal,onApply}) {
  const groups=new Map();
  for(const entry of entries)for(const s of entry.suggestions){
    const key=JSON.stringify([s.action,s.name,s.targetKey,s.target||'',categoryFor(s),s.fromCategory]);
    if(!groups.has(key))groups.set(key,{suggestion:s,items:[],examples:[],works:new Set()});
    const group=groups.get(key);
    group.items.push(s);
    if(!group.works.has(entry.id)&&group.examples.length<3)group.examples.push(entry.label);
    group.works.add(entry.id);
  }
  const rows=[...groups.values()].sort((a,b)=>b.works.size-a.works.size),picked=new Set();
  let page=0;
  modal('按相同建议处理','<p>同一操作、标签和目标归为一项。勾选后将处理列出的所有相关作品。</p>'+
    '<label class="field">批量操作<select id="ai-batch-action"><option value="accept">接受到草稿</option><option value="reject">拒绝建议</option></select></label>'+
    '<div id="ai-batch-rows"></div><div id="ai-batch-pages" class="compact-toolbar"></div>',async()=>{
    if(!picked.size)throw new Error('请勾选要处理的建议。');
    const reject=document.querySelector('#ai-batch-action').value==='reject';
    closeModal(false);
    await onApply(new Set([...picked].flatMap(i=>rows[i].items)),reject);
  },'处理勾选项',null,{topic:'libraryAI',text:'一项可对应多件作品。接受或拒绝只作用于列出过该建议的作品；接受后，点击页面上的保存按钮即可一起生效。'});
  const list=document.querySelector('#ai-batch-rows'),pages=document.querySelector('#ai-batch-pages');
  function render(){
    list.innerHTML=rows.slice(page*30,page*30+30).map(({suggestion:s,works,examples},j)=>{
      const i=page*30+j;
      return '<label class="ai-review-row"><input type="checkbox" data-batch-row="'+i+'" '+(picked.has(i)?'checked':'')+'><span><strong>'+
        esc(s.name)+' · '+works.size+' 件作品</strong><small>'+esc(describe(s))+'</small><small>'+esc(examples.join('、'))+(works.size>examples.length?' 等':'')+'</small></span></label>';
    }).join('');
    pages.innerHTML='<button type="button" class="button" data-step="-1" '+(!page?'disabled':'')+'>上一页</button><span>'+(page+1)+' / '+Math.ceil(rows.length/30)+'</span>'+
      '<button type="button" class="button" data-step="1" '+((page+1)*30>=rows.length?'disabled':'')+'>下一页</button>';
  }
  list.onchange=e=>{const i=Number(e.target.dataset.batchRow);if(e.target.checked)picked.add(i);else picked.delete(i);};
  pages.onclick=e=>{if(e.target.dataset.step){page+=Number(e.target.dataset.step);render();}};
  render();
}

export function editSuggestions(entry, {esc,modal,closeModal,hint,tags,categories,onEdit}) {
  const picked=entry.suggestions.filter(s=>entry.picked.has(s));
  if (!picked.length) return;
  const fields=picked.map(s=>{
    const name='<label class="field">建议名称<input data-edit="name" required maxlength="300" value="'+esc(s.name)+'"></label>';
    let controls=name;
    if (s.action==='move') {
      controls='<p>当前分类 · '+esc(s.fromCategory||'未分类')+'</p><label class="field">建议移到<input data-edit="category" maxlength="300" value="'+esc(s.category)+'"></label>'+
        '<small>'+(s.matchedTag?.id?'保存后，所有使用此标签的作品都会显示新分类。':'确认保存时，草稿中使用这个标签的作品会一起采用此分类。')+'</small>';
    } else if (s.action!=='remove') {
      controls+='<label class="field"><span>同类名称 '+hint('同类名称','aiTaxonomy','选择统一显示的名称。已有标签的作品关联和同类名称会一起合并，最终确认保存后对全库生效。')+'</span>'+
        '<select data-edit="action" aria-label="同类名称处理方式">'+
        [['add','直接添加标签'],['alias','使用已有标签，建议名称作为同类名称'],['primary','使用建议名称，已有标签作为同类名称']].map(([v,label])=>
          '<option value="'+v+'" '+(s.action===v?'selected':'')+'>'+label+'</option>').join('')+'</select></label>'+
        '<div data-existing><label class="field">选择已有标签<select data-edit="target" data-search-placeholder="搜索标签或同类名称" aria-label="选择已有标签"></select></label>'+
        '<small data-impact aria-live="polite"></small></div>';
    }
    return '<fieldset class="ai-edit-suggestion"><legend>'+esc(actions[s.action])+' · '+esc(s.name)+'</legend>'+controls+
      '<small>'+esc(s.reason||'')+'</small></fieldset>';
  }).join('');
  const existing=tags.filter(t=>t.id);
  modal('编辑待审核标签',fields,()=>{
    const edits=Array.from(document.querySelectorAll('#modal-body .ai-edit-suggestion'),(row,i)=>{
      if (picked[i].action==='move') {
        const category=row.querySelector('[data-edit=category]').value.trim();
        if (!category || category===picked[i].fromCategory) throw new Error('请填写不同于当前分类的目标分类。');
        return {category};
      }
      const name=row.querySelector('[data-edit=name]').value.trim();
      if (!name) throw new Error('请填写标签名称。');
      const action=row.querySelector('[data-edit=action]')?.value||'remove';
      if (action==='remove' && name===picked[i].name) return {action,name};
      if (action==='add'||action==='remove') return {action,name,target:'',targetKey:null};
      const tag=existing.find(t=>t.key===row.querySelector('[data-edit=target]').value);
      if (!tag) throw new Error('请选择已有标签。');
      if (name.toLowerCase()===tag.name.toLowerCase()) throw new Error('两个名称相同，可直接添加已有标签。');
      return {action,name,target:tag.name,targetKey:tag.key};
    });
    onEdit(picked,edits);
    closeModal(false);
  },'保存建议');
  const option=t=>new Option(t.name+'（'+(t.category_name||'未分类')+'）',t.key);
  document.querySelectorAll('#modal-body .ai-edit-suggestion').forEach((row,i)=>{
    const s=picked[i], select=row.querySelector('[data-edit=target]');
    if (s.action==='move') categoryInput(row.querySelector('[data-edit=category]'),categories);
    if (!select) return;
    if (existing.includes(s.matchedTag)) select.add(option(s.matchedTag));
    setOptionSource(select,(query,selected)=>{
      const matches=searchTags(existing,foldTagQuery(query));
      return {count:matches.length,optionAt:i=>option(matches[i]),selectedIndex:matches.findIndex(t=>t.key===selected)};
    });
    const refresh=()=>{
      const action=row.querySelector('[data-edit=action]').value;
      row.querySelector('[data-existing]').hidden=action==='add';
      const tag=existing.find(t=>t.key===select.value);
      const name=row.querySelector('[data-edit=name]').value.trim();
      const pair=action==='primary'?[tag?.name,name]:[name,tag?.name];
      row.querySelector('[data-impact]').textContent=tag&&name?'全库统一名称：'+pair.join(' → ')+'。保存后沿用「'+(tag.category_name||'未分类')+'」分类。':'请选择含义相同的已有标签。';
    };
    row.addEventListener('change',refresh);row.querySelector('[data-edit=name]').addEventListener('input',refresh);refresh();
  });
}
