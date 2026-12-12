// Each save attempt edits a submission copy. Returning to the editor keeps the draft intact.
const labels={name:'标签名称',category_name:'分类',aliases:'同类名称'};
const fields=Object.keys(labels);
const display=(key,value)=>Array.isArray(value)?value.join('、')||'无':value||(key==='category_name'?'未分类':'无');
const equal=(a,b)=>Array.isArray(a)&&Array.isArray(b)
  ? JSON.stringify([...a].sort())===JSON.stringify([...b].sort()) : a===b;
const summary=state=>fields.map(k=>labels[k]+'：'+display(k,state[k])).join(' · ');
export class ImportReviewPaused extends Error {}

async function chooseConflicts(batch, questions, esc){
  const dialog=document.createElement('dialog');
  dialog.id='import-tag-conflicts';
  dialog.className='modal';
  dialog.setAttribute('aria-labelledby','import-conflict-title');
  dialog.innerHTML='<form><div class="modal-heading"><h2 id="import-conflict-title">第 '+batch+' 次导入 · 核对标签修改</h2></div>'+
    '<div class="import-conflict-list"><p>这些共享标签在草稿打开后有变化。请为每项选择处理方式。</p>'+
    questions.map((q,i)=>'<fieldset><legend>'+esc(q.title)+'</legend><p>打开草稿时：'+esc(q.before)+'</p>'+
      '<p>'+esc(q.source?'第 '+q.source+' 次导入已保存':'库中现在')+'：'+esc(q.current)+'</p>'+
      '<p>本批打算：'+esc(q.wanted)+'</p><div class="import-conflict-choices">'+
      q.options.map((o,j)=>'<label><input type="radio" required name="choice-'+i+'" data-choice="'+i+'" value="'+j+'">'+esc(o[0])+'</label>').join('')+
      '</div>'+(q.rename?'<label>新标签名称<input type="text" maxlength="300" disabled></label>':'')+'</fieldset>').join('')+'</div><div class="modal-actions">'+
    '<button class="button" type="button">返回草稿</button><button class="button primary" type="submit">按所选继续导入</button></div></form>';
  document.body.append(dialog);
  const choices=await new Promise(resolve=>{
    dialog.querySelector('button').onclick=()=>dialog.close();
    dialog.onchange=e=>{
      if(e.target.type!=='radio')return;
      const input=e.target.closest('fieldset').querySelector('input[type=text]');
      if(input){input.disabled=e.target.value!=='1';input.required=!input.disabled;if(!input.disabled)input.focus();}
    };
    dialog.querySelector('form').onsubmit=e=>{
      e.preventDefault();
      const input=dialog.querySelector('input[type=text]:enabled');
      if(input&&!input.value.trim()){input.value='';input.reportValidity();return;}
      dialog.close('apply');
    };
    dialog.onclose=()=>{
      const selected=dialog.returnValue==='apply'?[...dialog.querySelectorAll('input:checked')].map(n=>({
        option:Number(n.value), name:n.closest('fieldset').querySelector('input[type=text]')?.value.trim()
      })):null;
      dialog.remove();
      resolve(selected);
    };
    dialog.showModal();
  });
  if(!choices)return false;
  choices.forEach(({option,name},i)=>questions[i].options[option][1](name));
  return true;
}

export function tagVersions(body, originals){
  const versions={};
  function checkMerge(tag){
    for(const id of tag.merge_ids||[])versions[id]=originals.get(id);
  }
  for(const row of body.items){
    for(const tag of row.tags||[]){
      if(Number.isInteger(tag))versions[tag]??=null;
      else checkMerge(tag);
    }
    for(const id of row.reviewed_remove||[])versions[id]??=null;
  }
  for(const change of body.taxonomy){
    versions[change.id]=change.expected;
    checkMerge(change);
  }
  return versions;
}

function replaceAttachment(items, id, replacement){
  for(const row of items){
    if(row.tags?.includes(id)){
      const accepted=new Set(row.reviewed_add);
      const tags=[], added=[];
      row.tags.forEach((tag,i)=>{
        const value=tag===id?replacement:tag;
        if(value==null)return;
        if(accepted.has(i))added.push(tags.length);
        tags.push(value);
      });
      row.tags=tags;
      if(row.reviewed_add)row.reviewed_add=added;
    }
    if(row.reviewed_remove)row.reviewed_remove=row.reviewed_remove.filter(v=>v!==id);
  }
}

function record(history,id,key,value,batch){
  if(!history.has(id))history.set(id,{});
  history.get(id)[key]={value,batch};
}
function remember(body,result,{history,batch}){
  for(const change of body.taxonomy)for(const key of fields){
    if(key in change)record(history,change.id,key,change[key],batch);
  }
  for(const [id,target] of Object.entries(result.tag_map||{}))record(history,Number(id),'replacement',target,batch);
  for(const row of body.items)for(const tag of row.tags||[]){
    if(tag.aliases && result.imported?.length)record(history,JSON.stringify([tag.name,tag.category_name||'']),'aliases',tag.aliases,batch);
  }
}

function confirmMerge(entry,source,state,originals){
  entry.merge_ids=[...new Set([...(entry.merge_ids||[]),source])];
  const main=entry.name||originals.get(entry.id)?.name;
  entry.aliases=[...new Set([...(entry.aliases||[]),state.name,...state.aliases])].filter(n=>n!==main);
}

async function resolveChanges(body,changed,originals,{history,batch},esc){
  const questions=[], versions=body.import_tag_versions;
  const edits=new Map(body.taxonomy.map(t=>[t.id,t]));
  const merges=new Map();
  function indexMerge(tag){
    for(const source of tag.merge_ids||[]){
      if(!merges.has(source))merges.set(source,[]);
      merges.get(source).push(tag);
    }
  }
  for(const change of body.taxonomy)indexMerge(change);
  for(const row of body.items)for(const tag of row.tags||[])if(typeof tag==='object')indexMerge(tag);
  for(const [key,current] of Object.entries(changed)){
    const id=Number(key),old=versions[id]||originals.get(id);
    const name=old?.name||'#'+id, change=edits.get(id), saved=history.get(id)||{};
    const parents=merges.get(id)||[];
    const sourceOf=(k,value)=>equal(saved[k]?.value,value)?saved[k]?.batch:null;
    if(!current){
      const visited=new Set([id]);
      let replacement=saved.replacement?.value;
      while(replacement && !visited.has(replacement) && history.get(replacement)?.replacement){
        visited.add(replacement);
        replacement=history.get(replacement).replacement.value;
      }
      if(visited.has(replacement))replacement=null;
      const keep=()=>{
        edits.delete(id);
        delete versions[id];
        replaceAttachment(body.items,id,replacement);
        if(replacement)versions[replacement]??=null;
        for(const parent of parents){
          if(replacement && replacement===parent.id){
            if(parent.merge_ids)parent.merge_ids=parent.merge_ids.filter(v=>v!==id);
          }else{delete parent.merge_ids;delete parent.aliases;}
        }
      };
      const identicalMerge=parents.length && parents.every(t=>replacement===t.id);
      if((change?.delete&&!replacement) || identicalMerge){keep();continue;}
      const targetName=originals.get(replacement)?.name||'#'+replacement;
      const status=replacement?'已合并到「'+targetName+'」':'原标签已不存在';
      const intent=change?Object.entries(change).filter(([k])=>k in labels).map(([k,v])=>labels[k]+' → '+display(k,v)).join('，'):'';
      questions.push({title:name,before:old?summary(old):name,current:status,source:saved.replacement?.batch,
        wanted:change?.delete?'删除全库标签':intent||(parents.length?'合并这个标签':'使用这个标签'),
        options:[[replacement?'沿用合并结果，跳过对原标签的修改':'跳过此标签，保留其余修改',keep]]});
      continue;
    }
    versions[id]=current;
    if(change)change.expected=current;
    const different=fields.filter(k=>!equal(old[k],current[k]));
    const sources=new Set(different.map(k=>sourceOf(k,current[k])));
    const priorBatch=sources.size===1?[...sources][0]:null;
    if(change?.delete){
      questions.push({title:name+' · 删除标签',before:summary(old),current:summary(current),source:priorBatch,wanted:'删除全库标签',
        options:[['保留库中标签',()=>edits.delete(id)],['仍然删除该标签',()=>{}]]});
    }else if(change){
      for(const k of different){
        if(!(k in change))continue;
        if(equal(current[k],change[k]))continue;
        const keep=()=>{
          change[k]=current[k];
          if(k==='aliases')delete change.merge_ids;
          if(k==='category_name')delete change.reviewed_move;
        };
        questions.push({title:name+' · '+labels[k],before:display(k,old[k]),current:display(k,current[k]),source:sourceOf(k,current[k]),
          wanted:display(k,change[k]),options:[['沿用库中值',keep],['采用本批修改',()=>{}]]});
      }
    }
    if(parents.length){
      questions.push({title:name+' · 合并标签',before:summary(old),current:summary(current),source:priorBatch,wanted:'将此标签合并到「'+
        (parents[0].name||originals.get(parents[0].id)?.name||'#'+parents[0].id)+'」',
        options:[['保留库中标签，跳过这项合并',()=>{for(const p of parents){delete p.merge_ids;delete p.aliases;}}],
          ['按本批计划合并',()=>{for(const p of parents)if(p.merge_ids?.includes(id))confirmMerge(p,id,current,originals);}]]});
    }
  }
  if(questions.length && !await chooseConflicts(batch,questions,esc))throw new ImportReviewPaused();
  body.taxonomy=[...edits.values()].filter(change=>fields.some(k=>k in change)||change.delete||change.merge_ids?.length);
}

// Keep the intended values in the draft copy until commit. If a third writer changes
// an already-matching value while the task waits, it still needs a fresh decision.
function pendingChanges(changes){
  const pending=[];
  for(const original of changes){
    const change={...original};
    for(const key of fields){
      if(equal(change[key],change.expected?.[key]) && !(key==='aliases'&&(change.merge_ids?.length||'name' in change))){
        delete change[key];
      }
    }
    if(!('category_name' in change))delete change.reviewed_move;
    if(!('aliases' in change))delete change.merge_ids;
    if(fields.some(k=>k in change)||change.delete||change.merge_ids?.length)pending.push(change);
  }
  return pending;
}

async function reviewOverlap(body,conflict,originals,{history,batch},esc){
  const {target,other,current}=conflict;
  const change=body.taxonomy.find(t=>t.id===target);
  const previous=history.get(other)||{};
  const source=fields.map(k=>equal(previous[k]?.value,current[k])?previous[k]?.batch:null).find(Boolean);
  let question;
  if(conflict.kind==='occupied'){
    const old=change.expected;
    question={title:old.name+' · 名称已被使用',before:summary(old),current:summary(current),source,
      wanted:(change.name||old.name)+'（'+display('category_name',change.category_name??old.category_name)+'）',rename:true,
      options:[['跳过对这个标签的修改',()=>{body.taxonomy=body.taxonomy.filter(t=>t!==change);}],
        ['使用不同名称',name=>{change.name=name;}]]};
  }else if(conflict.kind==='draft_tag'){
    const key=JSON.stringify(conflict.draft_names[0]);
    const matches=t=>typeof t==='object' && JSON.stringify([t.name,t.category_name||''])===key;
    const tag=body.items.flatMap(row=>row.tags||[]).find(t=>matches(t)&&t.aliases);
    const original=history.get(key)?.aliases;
    const attach=use=>{
      for(const row of body.items)if(row.tags)row.tags=row.tags.map(t=>matches(t)?target:t);
      body.import_tag_versions[target]=current;
      if(use){
        const edit=change||{id:target};
        Object.assign(edit,{expected:current,aliases:tag.aliases,merge_ids:tag.merge_ids||[]});
        if(!change)body.taxonomy.push(edit);
      }
    };
    question={title:tag.name+' · 同类名称',before:'本批按新标签编辑',current:summary(current),
      source:source||(equal(original?.value,current.aliases)?original.batch:null),wanted:display('aliases',tag.aliases),
      options:[['沿用库中值',()=>attach(false)],['采用本批修改',()=>attach(true)]]};
  }else{
    const keys=new Set(conflict.draft_names.map(key=>JSON.stringify(key)));
    const entries=body.items.flatMap(row=>(row.tags||[]).filter(t=>typeof t==='object' && 'aliases' in t &&
      keys.has(JSON.stringify([t.name,t.category_name||'']))));
    if(change && 'aliases' in change)entries.push(change);
    if(!entries.length)throw new Error('合并目标已变化，请在草稿中核对「'+current.name+'」。');
    const name=change?.name||originals.get(target)?.name||entries[0].name;
    question={title:name+' · 同类名称被其它标签使用',before:'计划合并的标签中没有「'+current.name+'」',current:summary(current),source,
      wanted:'继续将会把「'+current.name+'」及全部关联作品并入「'+name+'」',
      options:[['保留两个标签，跳过本次同类名称修改',()=>{for(const t of entries){delete t.aliases;delete t.merge_ids;}}],
        ['确认合并这两个标签',()=>{
          body.import_tag_versions[other]=current;
          for(const t of entries)confirmMerge(t,other,current,originals);
        }]]};
  }
  if(!await chooseConflicts(batch,[question],esc))throw new ImportReviewPaused();
}

export async function saveImport(body,originals,session,submit,esc){
  body.import_tag_versions=tagVersions(body,originals);
  for(;;){
    const submission={...body,taxonomy:pendingChanges(body.taxonomy)};
    const response=await submit(submission);
    if(response.tag_conflicts){await resolveChanges(body,response.tag_conflicts,originals,session,esc);continue;}
    if(response.import_tag_overlap){await reviewOverlap(body,response.import_tag_overlap,originals,session,esc);continue;}
    if(response.recheck_import_tags)continue;
    remember(submission,response,session);
    return response;
  }
}
