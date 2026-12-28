import {catalog} from '/tool-catalog.js';

function usable(key, rows, meta) {
  const tool=catalog[key], types=meta.tool_types?.[key]||[];
  return rows.length>=tool.min && rows.length<=tool.max && rows.every(row=>
    types.includes(row.media_type) && !(row.result && key==='packageMedia') &&
    !(key==='frames' && !(row.media_type==='animation' && /\.(gif|webp|apng|png)$/i.test(row.file_name||''))) &&
    !(row.result && types.length===1 && types[0]==='image' && row.file_size>96*1024**2));
}

export async function libraryInputs(api, ids) {
  if (!Array.isArray(ids) || !ids.length || ids.length>120 || !ids.every(x=>Number.isSafeInteger(x)&&x>0))
    throw new Error('请选择 1 至 120 份作品。');
  return (await api('/api/tools/selection?ids='+ids.join(','))).items;
}

export function outputInput(result, id) {
  if (!result?.output_kind || !result.download || result.bytes>512*1024**2) return null;
  const name=decodeURIComponent(result.download.split('/').pop());
  return {result:id, file_name:name, name, media_type:result.output_kind, file_size:result.bytes, url:result.download};
}

export async function receiveInputs(api, spec, key, meta) {
  let rows;
  if (spec.sourceTask) {
    if (!/^[a-f0-9]{32}$/.test(spec.sourceTask)) throw new Error('处理结果无效。');
    const task=(await api('/api/tasks?id='+spec.sourceTask)).items[0];
    const input=task?.id===spec.sourceTask && outputInput(task.result,task.id);
    if (!input) throw new Error('处理结果已过期，请重新生成。');
    rows=[input];
  } else rows=await libraryInputs(api,spec.inputs);
  if (!usable(key,rows,meta)) throw new Error('输入文件已变化，请重新选择。');
  return rows;
}

// Return state stays in this page. Never follow an origin URL supplied in a shared link.
export function createToolFlow({api,modal,closeModal,navigate,meta,pageState,restore,esc,icon,toast}) {
  const origins=new Map();
  let serial=0;
  function remember(page) {
    if (origins.size>=20) origins.delete(origins.keys().next().value);
    origins.set(++serial,page);
    return serial;
  }
  function back(flow) {
    const page=origins.get(flow);
    if (page) restore(page);
  }
  async function choose({ids,output,flow,origin}) {
    const page=origin||pageState();
    const rows=output?[output]:await libraryInputs(api,ids);
    if (!origin && page.hash!==(location.hash||'#library')) return;
    const choices=Object.entries(catalog).filter(([key])=>usable(key,rows,meta()));
    if(!choices.length) return toast('当前组合没有可用工具，可减少选择或选择相同类型的文件。',true);
    const description=output?'直接使用上一步生成的副本。':'已选 '+rows.length+' 份文件，按选择和组内顺序带入。';
    const markup='<p class="hint">'+description+' 原件保持不变。</p><div class="tool-flow-list">'+choices.map(([key,tool])=>
      `<button type="button" class="button" data-use-tool="${key}">${icon(tool.icon)}<span>${esc(tool.name)}<small>${esc(tool.description)}</small></span></button>`).join('')+'</div>';
    if(!modal(output?'继续处理':'用工具处理',markup,null,'',null,
      {topic:'toolFlow',text:'根据文件类型和数量列出可用工具。点选后可调整参数，提交后才开始处理。'})) return;
    const handle=origins.has(flow)?flow:remember(page);
    for(const button of document.querySelectorAll('[data-use-tool]')) button.onclick=async()=>{
      await closeModal(false);
      const inputs=output?{sourceTask:output.result}:{inputs:rows.map(row=>row.id)};
      await navigate(button.dataset.useTool,{...inputs,flow:handle});
    };
  }
  return {choose, back, canReturn:flow=>origins.has(flow), remember};
}

export function bindPresets({key,form,host,library,esc,toast,hint,updateFields}) {
  const fields=catalog[key].fields;
  if (!fields.length) return ()=>{};
  const storage='mfm-tool-presets:'+library+':'+key;
  const read=()=>{
    try {
      const value=JSON.parse(localStorage.getItem(storage));
      if (Array.isArray(value?.named)) return value;
    } catch {}
    return {named:[]};
  };
  const persist=value=>{
    try { localStorage.setItem(storage,JSON.stringify(value)); return true; }
    catch { toast('当前浏览器无法保存方案。',true); return false; }
  };
  host.innerHTML=`<details class="work-presets"><summary>常用方案</summary>
    <div class="work-choices">
      <button type="button" class="button" data-last>沿用上次参数</button>
      <button type="button" class="button" data-defaults>恢复默认</button>
      ${hint('常用方案','toolPresets','只保存当前工具的参数，不包含文件。上次参数来自最近一次提交，在当前浏览器或手机中保存。')}
    </div>
    <div class="work-choices">
      <input type="text" data-name maxlength="40" placeholder="方案名称" aria-label="方案名称">
      <button type="button" class="button" data-save>保存当前参数</button>
    </div><div class="preset-list"></div></details>`;
  const find=s=>host.querySelector(s);
  const apply=options=>{
    if (!options) return;
    for(const f of fields){
      const input=form.elements.namedItem(f.key);
      const value=options[f.key]??f.value??f.color??Object.keys(f.choices)[0];
      input.value=String(value);
      if (!input.value || !input.validity.valid) input.value=String(f.value??f.color??Object.keys(f.choices)[0]);
      input.dispatchEvent(new Event('change',{bubbles:true}));
    }
    updateFields();
    toast('参数已填入，确认后再处理。');
  };
  function draw(){
    const saved=read();
    find('[data-last]').disabled=!saved.last;
    const list=find('.preset-list');
    list.innerHTML=saved.named.map((v,i)=>`<div class="work-choices"><b>${esc(v.name)}</b>
      <button type="button" class="button" data-apply="${i}">套用</button>
      <button type="button" class="button" data-delete="${i}">删除方案</button></div>`).join('');
    list.onclick=e=>{
      const node=e.target.closest('button');
      if(!node)return;
      if(node.dataset.apply!=null)apply(saved.named[Number(node.dataset.apply)].options);
      else {
        const current=read(), name=saved.named[Number(node.dataset.delete)].name;
        current.named=current.named.filter(v=>v.name!==name);
        if (persist(current))draw();
      }
    };
  }
  find('[data-last]').onclick=()=>apply(read().last);
  find('[data-defaults]').onclick=()=>apply({});
  find('[data-save]').onclick=()=>{
    const name=find('[data-name]').value.trim(), saved=read();
    if(!name)return toast('请填写方案名称。',true);
    if(saved.named.some(v=>v.name===name))return toast('已有同名方案，请换一个名称。',true);
    if(saved.named.length>=20)return toast('每个工具最多保存 20 个方案。',true);
    if(!form.reportValidity())return;
    saved.named.push({name,options:Object.fromEntries(new FormData(form))});
    if(persist(saved)){find('[data-name]').value='';draw();toast('已保存常用方案。');}
  };
  draw();
  return options=>{if(persist({...read(),last:options}))draw();};
}
