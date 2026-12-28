import {learn,packHint} from '/habits.js';
import {receiveInputs,outputInput,bindPresets} from '/tool-flow.js';
import {pagination} from '/controls.js';
import {catalog} from '/tool-catalog.js';

const pageSize = 36;
const kindNames = {video:'视频',image:'图片',audio:'音频',animation:'动图'};
const nameOf = row => row.alias || row.original_name || row.name || '未命名';
const live = task => ['running','queued'].includes(task?.status);

function fieldMarkup({key,label,choices,min,max,step,value,color,text}) {
  const control = choices
    ? `<select name="${key}">${Object.entries(choices).map(([k,v])=>`<option value="${k}">${v}</option>`).join('')}</select>`
    : text ? `<input type="text" name="${key}" maxlength="160" placeholder="如 海边 明亮 冷色">`
    : color ? `<input type="color" name="${key}" value="${color}">`
    : `<input type="number" required name="${key}" min="${min}" max="${max}" value="${value}" step="${step}">`;
  return `<label>${label}${control}</label>`;
}

function requestBlob(tool, items, options) {
  const inputs = items.map(row=>row.id || (row.result?{result:row.result}:{bytes:row.file.size,name:row.name.slice(-150)}));
  const json = new TextEncoder().encode(JSON.stringify({tool,inputs,options}));
  const prefix = new DataView(new ArrayBuffer(4));
  prefix.setUint32(0,json.byteLength);
  return new Blob([prefix,json,...items.filter(row=>row.file).map(row=>row.file)]);
}

export function renderWorkshop(host, key, {api,hint,icon,esc,size,navigate,toast,pollTasks,upload,androidPage,openEditor,spec,toolFlow,read,meta:library}) {
  const tool = catalog[key], selected = [];
  const root = document.createElement('div');
  root.className = 'workshop';
  const find = selector => root.querySelector(selector);
  const range = tool.min===tool.max ? tool.min : tool.min+' 至 '+tool.max;
  const local = tool.max>0 && !!tool.accept;
  root.innerHTML = `
    ${toolFlow.canReturn(spec.flow)?'<div><button class="button" data-back-origin>← 返回原位置</button></div>':''}
    <section class="work-config">
      <div class="work-heading"><span class="tool-symbol">${icon(tool.icon)}</span>
        <div><h2 class="help-label">${tool.name} ${hint(tool.name,'work'+key,tool.help)}</h2><p>${tool.help}</p></div></div>
      <div class="work-files" ${tool.max?'':'hidden'}>
        <div class="work-choices">
          <button type="button" class="button" data-library>${icon('library')}从媒体库选择</button>
          <button type="button" class="button" data-local ${local?'':'hidden'}>${icon('folder')}选择本机文件</button>
          <input type="file" hidden accept="${tool.accept}" ${tool.max>1?'multiple':''}>
          <span>选择 ${range} 份${local ? (androidPage?' · 提交时上传到电脑，不自动入库':' · 可拖放或粘贴，临时文件不会入库'):''}</span>
          <button type="button" class="button subtle" data-clear hidden>清空</button>
        </div>
        <div class="work-picker" hidden>
          <form class="work-choices"><input type="search" placeholder="搜索作品、标签、发布者或来源" maxlength="300" aria-label="搜索库内作品">
            <button class="button" type="submit">搜索</button><button class="button" type="button" data-finish>完成选择</button></form>
          <div data-items></div>
        </div>
        <div class="work-selected"></div>
        <details class="work-trim" hidden><summary>预览原片并设置起止点</summary><div></div></details>
      </div>
      <div data-presets></div>
      <form class="work-form">
        <div class="work-fields">${tool.fields.map(fieldMarkup).join('')}</div>
        <div class="work-choices">
          <button type="submit" class="button primary">${tool.submit}</button>
          <span data-status role="status">${tool.max?(androidPage?'在配对电脑处理，保留原件。':'仅在本机处理，原件保持不变。'):'准备好后开始，检查期间可切换页面。'}</span>
          <button type="button" class="button" data-stop hidden>取消</button>
        </div>
      </form>
    </section>
    <section class="work-results" aria-label="处理结果" hidden></section>`;
  host.replaceChildren(root);
  if(find('[data-back-origin]'))find('[data-back-origin]').onclick=()=>toolFlow.back(spec.flow);
  const origin=id=>({hash:'#'+key+'?'+new URLSearchParams({spec:JSON.stringify({task:id})}),scroll:window.scrollY,selected:[]});
  const process=(id,inputs)=>toolFlow.choose({...inputs,flow:spec.flow,origin:origin(id)}).catch(e=>toast(e.message,true));
  const picker = find('.work-picker'), files = find('[type=file]'), status = find('[data-status]');
  const form = find('.work-form'), submit = form.querySelector('[type=submit]');
  if(key==='packageMedia')packHint(library.library_id,form,esc);
  const trim = find('.work-trim');
  function previewClip() {
    const area = trim.querySelector('div');
    area.replaceChildren();
    const source = selected[0];
    if (!trim.open || !source || trim.hidden) return;
    const audio = source.media_type==='audio' || source.file?.type.startsWith('audio/');
    const player = document.createElement(audio ? 'audio' : 'video');
    player.controls=true;
    player.preload='metadata';
    if (!source.id && !source.url) source.url=URL.createObjectURL(source.file);
    player.src=source.id ? '/media/'+source.id : source.url;
    const actions=document.createElement('div');
    actions.className='work-choices';
    const note=document.createElement('span');
    player.onerror=()=>{note.textContent='当前播放器无法预览，可直接输入秒数。';};
    for (const start of [true,false]) {
      const button=document.createElement('button');
      button.type='button';
      button.className='button';
      button.textContent=start?'当前位置设为起点':'当前位置设为终点';
      button.onclick=()=>{
        const field = start ? form.elements.start : form.elements.seconds;
        const value = player.currentTime-(start?0:Number(form.elements.start.value));
        if (value<Number(field.min) || value>Number(field.max))
          return toast('终点应晚于起点，截取时长应在 '+field.min+' 至 '+field.max+' 秒之间。',true);
        field.value=value.toFixed(2);
        note.textContent=(start?'起点':'截取时长')+'已设为 '+field.value+' 秒。';
      };
      actions.append(button);
    }
    actions.append(note);
    area.append(player, actions);
  }
  trim.ontoggle=previewClip;
  const output = find('.work-results'), stop = find('[data-stop]');
  let tid = spec.task || '', busy = false, submitted = false, loaded = '', pickRevision=0, sequence=0;
  let picking = [], controller, pickRequest, disposed = false, copying = '';
  function inform(text, error=false) {
    status.textContent = text;
    status.classList.toggle('work-error',error);
  }
  function updateButtons() {
    submit.disabled = busy || selected.length<tool.min;
    submit.dataset.disabledReason = busy ? '请等待处理结束，或先取消当前任务。' : '请先选择 '+range+' 份文件。';
    stop.hidden = !busy;
    for (const el of root.querySelectorAll('.work-files button:not([data-pick-page]),.work-files input')) el.disabled=busy;
  }
  function revoke(row) { if (row.url?.startsWith("blob:")) URL.revokeObjectURL(row.url); }
  function thumbnail(row) {
    if (row.id) return `<img loading="lazy" src="/thumb/${row.id}" alt="">`;
    if (row.result && row.media_type==='image') return `<img loading="lazy" src="${esc(row.url)}" alt="">`;
    if (row.url && row.file?.type.startsWith('image/')) return `<img src="${row.url}" alt="">`;
    return icon(tool.icon);
  }
  function meta(row) {
    return [kindNames[row.media_type], row.width && row.height ? row.width+' × '+row.height : '',
      row.duration ? Number(row.duration).toFixed(1)+' 秒' : '',size(row.file_size)].filter(Boolean).join(' · ');
  }
  function redraw() {
    trim.hidden=!form.elements.start || !selected.length;
    previewClip();
    find('[data-clear]').hidden = !selected.length;
    find('.work-selected').innerHTML = selected.map((row,i)=>`
      <div class="work-item"><div class="work-thumb">${thumbnail(row)}</div>
        <div><b title="${esc(nameOf(row))}">${i+1}. ${esc(nameOf(row))}</b><small>${esc(meta(row))}</small></div>
        <div>${i?`<button type="button" class="icon-button" data-up="${i}" title="向前移动" aria-label="向前移动第 ${i+1} 项">↑</button>`:''}
        <button type="button" class="icon-button" data-remove="${i}" title="从选择中移除" aria-label="移除第 ${i+1} 项">×</button></div>
      </div>`).join('');
    for (const button of picker.querySelectorAll('[data-pick]'))
      button.setAttribute('aria-pressed',String(selected.some(row=>row.id===Number(button.dataset.pick))));
    find('[data-finish]').textContent = '完成选择（'+selected.length+'）';
    updateButtons();
  }
  function add(rows) {
    if (busy || disposed) return;
    if (!tool.max) return toast('此工具直接检查媒体库。');
    if (tool.max===1 && rows.length===1) selected.splice(0).forEach(revoke);
    if (rows.length + selected.length > tool.max) return toast('最多选择 '+tool.max+' 份，请减少文件数量。',true);
    selected.push(...rows);
    if (selected.length===tool.max) picker.hidden=true;
    redraw();
  }
  function addFiles(list) {
    if (!local || busy) return toast(busy?'请等待当前任务结束。':'此工具仅使用媒体库中的记录。');
    const batch = Array.from(list);
    if (!batch.length) return;
    if (batch.length > (tool.max===1 ? 1 : tool.max-selected.length)) return toast('最多选择 '+tool.max+' 份文件。',true);
    const previous = tool.max===1 ? 0 : selected.reduce((n,row)=>n+(row.file?.size || 0),0);
    if (batch.some(file=>!file.size) || previous+batch.reduce((n,f)=>n+f.size,0)>512*1024**2)
      return toast('文件为空或临时文件合计超过 512 MiB。',true);
    add(batch.map(file=>({file, name:file.name, file_size:file.size,
      url:/^image\/(jpeg|png|webp|gif|avif|bmp)$/.test(file.type) && file.size<=8*1024**2 && tool.max<=2 ? URL.createObjectURL(file) : ''})));
  }
  find('.work-selected').onclick = e => {
    const button = e.target.closest('button');
    if (!button || busy) return;
    if (button.hasAttribute('data-up')) {
      const i = Number(button.dataset.up);
      [selected[i-1],selected[i]] = [selected[i],selected[i-1]];
    } else revoke(selected.splice(Number(button.dataset.remove),1)[0]);
    redraw();
  };
  find('[data-clear]').onclick = () => { selected.splice(0).forEach(revoke); redraw(); };
  find('[data-local]').onclick = ()=>files.click();
  files.onchange = ()=>{addFiles(files.files); files.value='';};
  const search = picker.querySelector('input'), pickList = find('[data-items]');
  async function searchLibrary(page=0) {
    if (!tool.max || busy) return;
    picker.hidden=false;
    pickRequest?.abort();
    pickRequest = new AbortController();
    const revision=++pickRevision;
    pickList.textContent='正在读取…';
    const params = new URLSearchParams({tool:key,offset:page*pageSize,q:search.value.trim()});
    try {
      const data = await api('/api/tools/picker?'+params, undefined, {signal:pickRequest.signal});
      if (disposed || revision!==pickRevision) return;
      picking=data.items;
      pickList.innerHTML = picking.length ? `
        <div class="work-grid">${picking.map(row=>`<button type="button" class="work-choice" data-pick="${row.id}" aria-pressed="${selected.some(x=>x.id===row.id)}">
          <span class="work-thumb">${thumbnail(row)}</span><b>${esc(nameOf(row))}</b><small>${esc(meta(row))}</small></button>`).join('')}</div>
        <div class="pagination">${pagination(page,Math.ceil(data.total/pageSize),'data-pick-page','选择作品')}</div>` : '没有匹配的可用文件。';
    } catch (error) { if (revision===pickRevision) pickList.textContent=error.message; }
  }
  find('[data-library]').onclick = ()=>{searchLibrary();if (!androidPage) search.focus();};
  picker.querySelector('form').onsubmit = e=>{e.preventDefault();searchLibrary();};
  find('[data-finish]').onclick = ()=>{pickRevision++;pickRequest?.abort();picker.hidden=true;};
  pickList.onclick = e=>{
    const button=e.target.closest('button');
    if (!button || busy) return;
    if (button.hasAttribute('data-pick-page')) {
      searchLibrary(Number(button.dataset.page));
      return;
    }
    const id=Number(button.dataset.pick);
    const i=selected.findIndex(row=>row.id===id);
    if (i<0) add([picking.find(row=>row.id===id)]);
    else {selected.splice(i,1);redraw();}
  };
  function updateFields() {
    if (key==='collage') form.elements.columns.closest('label').hidden = form.elements.layout.value!=='grid';
    if (key==='convertPictures') form.elements.quality.closest('label').hidden = form.elements.format.value==='png';
  }
  form.onchange=updateFields;
  const saveLast=bindPresets({key,form,host:find('[data-presets]'),library:library.library_id,esc,toast,hint,updateFields});
  if(key==='visual'){
    const field=form.elements.exhibit;
    field.closest('label').insertAdjacentHTML('afterend',hint('主题展览','exhibits','清空参考图和文字，选择展览后开始查找。每次从当前库选出至多 36 张图。'));
    if(['season','tag','author','color'].includes(spec.exhibit)){
      field.value=spec.exhibit;
      field.dispatchEvent(new Event('change',{bubbles:true}));
    }
  }
  if (key==='colors' && /^#[0-9a-fA-F]{6}$/.test(spec.color)) form.elements.color.value=spec.color;
  updateFields();
  redraw();
  if (spec.inputs || spec.sourceTask) {
    receiveInputs(api,spec,key,library).then(rows=>{
      if(!disposed && !selected.length) add(rows);
    }).catch(e=>{if(!disposed)inform(e.message,true);});
  } else if (key==='compare' && Array.isArray(spec.pictures) && spec.pictures.length===2 &&
      spec.pictures.every(i=>Number.isSafeInteger(i) && i>0)) {
    Promise.all(spec.pictures.map(id=>api('/api/detail?id='+id))).then(rows=>{
      if (selected.length===0) add(rows);
    }).catch(error=>inform(error.message,true));
  }

  async function display(result, id, ticket) {
    const valid = ()=>!disposed && ticket===sequence;
    const single = result.download && !result.download.endsWith('.zip') && !result.download.endsWith('.txt');
    output.hidden=false;
    output.innerHTML = `<header class="work-choices"><h3>处理结果</h3>
        ${result.bytes?`<span>${size(result.bytes)}</span>`:''}
        ${result.download?`<a class="button primary" href="${esc(result.download)}" download>${result.views?'下载差异图':'下载结果'}</a>`:''}
        ${single && (result.bytes||0)<=96*1024**2?'<button type="button" class="button" data-import-copy>导入副本</button>':''}
        ${result.stats?'<button type="button" class="button" data-timeline>时间漫游 →</button>':''}</header>
      <p>${esc(result.message)}</p>${result.steps?.length?'<p class="hint">处理记录 · '+esc(result.steps.join(' → '))+' '+hint('处理记录','origins','导入副本后可以在详情查看处理记录和库内来源。')+'</p>':''}<div class="work-body"></div>`;
    const body = find('.work-body');
    if (find('[data-timeline]')) find('[data-timeline]').onclick=()=>navigate('roam',{mode:'time'});
    const next=outputInput(result,id);
    if(next){
      const header=find('.work-results header');
      header.insertAdjacentHTML('beforeend','<button type="button" data-process-result class="button">继续处理</button>');
      find('[data-process-result]').onclick=()=>process(id,{output:next});
    }
    const importCopy = find('[data-import-copy]');
    if (importCopy) importCopy.disabled=copying===id;
    if (importCopy) importCopy.onclick=async()=>{
      if (copying===id || tid!==id || disposed) return;
      // Refresh may redraw this same result while the download is in flight.
      // Keep the import tied to the task, not to one rendering of that task.
      copying=id;
      importCopy.disabled=true;
      try {
        if (androidPage) {
          const draft = await api('/api/phone/tool-copy', {id});
          if (!disposed && tid===id) await openEditor({upload:draft.upload_id});
          return;
        }
        const response=await fetch(result.download);
        if (!response.ok) throw new Error('结果已过期，请重新生成。');
        const file=await response.blob();
        if (!disposed && tid===id) await upload([new File([file], decodeURIComponent(result.download.split('/').pop()),{type:file.type})],false,id);
      } catch (e) { toast(e.message,true); }
      finally {
        if (copying===id) copying='';
        const current=find('[data-import-copy]');
        if (current && tid===id) current.disabled=false;
      }
    };
    if (result.facts) body.innerHTML = '<dl class="work-facts">'+result.facts.map(([name,value])=>
      `<div><dt>${esc(name)}</dt><dd>${esc(value)}</dd></div>`).join('')+'</dl>';
    if (result.stats) {
      body.innerHTML = statsMarkup(result.stats,esc,size);
      for (const bar of body.querySelectorAll('[data-share]')) bar.style.width=bar.dataset.share+'%';
    }
    if (result.preview) {
      const src=esc(result.preview);
      body.innerHTML += src.endsWith('.wav') ? `<audio controls src="${src}"></audio>`
        : src.endsWith('.mp4') ? `<video controls src="${esc(result.sample||result.preview)}"></video>
          <p>${result.sample?'兼容预览最多显示前 15 秒，下载保留完整片段。':'播放器不支持该编码时，请下载后查看。'}</p>`
        : `<img class="work-preview" alt="结果预览" src="${src}">`;
    }
    if(result.swatches?.length){
      const board=document.createElement('button');
      board.type='button';board.className='button';board.textContent='色卡放到灵感板';board.dataset.paletteBoard='';
      board.onclick=()=>navigate('board',{colors:result.swatches.map(s=>s[0])});
      body.append(board);
    }
    if (result.swatches) bindPalette(body,result.swatches,toast,color=>
      navigate('colors',{color,flow:toolFlow.canReturn(spec.flow)?spec.flow:toolFlow.remember(origin(id))}));
    if (result.views) bindComparison(body,result,esc);
    if (result.pairs) {
      const item = i=>result.refs[i-1] ? `<button type="button" class="button" data-open="${result.refs[i-1]}">${i}. ${esc(result.labels[i-1])}</button>`
        : `<b>${i}. ${esc(result.labels[i-1])}</b>`;
      body.innerHTML = result.pairs.map(([a,b,n])=>`<div class="work-pair">${item(a)}${item(b)}<span>${n}/5 帧相近</span></div>`).join('');
    }
    if (result.pages) {
      const list=document.createElement('div');
      const chosen=new Set();
      const canSelect=['colors','lookup','audit','visual'].includes(key);
      if(canSelect){
        body.insertAdjacentHTML('beforeend','<div class="work-choices work-batch"><button type="button" class="button" data-process-rows disabled>处理所选</button><span>勾选作品，可跨页选择</span></div>');
        find('[data-process-rows]').onclick=()=>process(id,{ids:[...chosen]});
      }
      body.append(list);
      let revision=0;
      async function loadPage(page) {
        const current=++revision;
        try {
          const data=await api('/api/tools/page?'+new URLSearchParams({id,page}));
          if (!valid() || current!==revision) return;
          const sequence=data.items.filter(r=>r.available).map(r=>r.id);
          list.innerHTML=(result.exhibit&&sequence.length?'<div class="version-bar"><strong>'+esc(result.exhibit)+'</strong><button type="button" class="button primary" data-exhibit-read>进入展览</button></div>':'')+`<div class="work-grid">${data.items.map(row=>`
            <div class="work-hit">
            ${canSelect&&row.available?'<input type="checkbox" aria-label="选择'+esc(row.name)+'" data-hit="'+row.id+'" '+(chosen.has(row.id)?'checked':'')+'>':''}
            <button type="button" class="work-choice" ${row.available?'data-open="'+row.id+'"':'disabled'}>
              <span class="work-thumb">${row.available?thumbnail(row):icon('missing')}</span>
              <b>${esc(row.name)}</b><small>${esc(row.reason)}</small>
            </button></div>`).join('')}</div>
            <div class="pagination">${pagination(page,result.pages,'data-work-page','结果')}</div>`;
          const show=list.querySelector('[data-exhibit-read]');
          if(show)show.onclick=()=>read({ids:sequence,index:0,label:result.exhibit,origin:location.hash},show).catch(e=>toast(e.message,true));
        } catch (error) { if (valid()) list.textContent=error.message; }
      }
      list.onchange=e=>{
        const mid=Number(e.target.dataset.hit);
        if(!mid)return;
        if(!e.target.checked)chosen.delete(mid);
        else if(chosen.size<120)chosen.add(mid);
        else {e.target.checked=false;toast('最多选择 120 份。',true);}
        const apply=find('[data-process-rows]');
        apply.disabled=!chosen.size;
        apply.textContent=chosen.size?'处理所选（'+chosen.size+'）':'处理所选';
      };
      list.onclick=e=>{
        const button=e.target.closest('[data-work-page]');
        if (button) { loadPage(Number(button.dataset.page)); output.scrollIntoView({block:'start'}); }
      };
      await loadPage(0);
    }
  }
  async function poll(tasks) {
    if (!tid || disposed || controller) return;
    const task = tasks.find(t=>t.id===tid && t.tool===key);
    if (!task) {
      if (!submitted && (tasks.length || loaded)) {
        tid=loaded='';
        busy=false;
        sequence++;
        output.hidden=true;
        output.replaceChildren();
        updateButtons();
        inform('此任务已过期，请重新处理。');
      }
      return;
    }
    submitted=false;
    busy=live(task);
    updateButtons();
    const mark=task.id+task.status;
    if (live(task)) {
      inform(task.message+(task.progress?' · '+task.progress+'%':''));
      return;
    }
    if (mark===loaded) return;
    loaded=mark;
    if (task.status!=='completed') return inform(task.message, task.status==='failed');
    const ticket=++sequence;
    try {
      const data=await api('/api/tasks?id='+encodeURIComponent(tid));
      if (disposed || ticket!==sequence) return;
      const result=data.items[0]?.result;
      if (result?.tool!==key) throw new Error('未找到结果，请重新处理。');
      inform('已完成，结果保留在本次运行的「任务」中。');
      await display(result,task.id,ticket);
      if (androidPage && !disposed && sequence===ticket && output.getBoundingClientRect().top>innerHeight*0.6) {
        const reveal = () => {
          if (!disposed && sequence===ticket && output.getBoundingClientRect().top>0)
            output.scrollIntoView({block:'start'});
        };
        reveal();
        const media = output.querySelector('img,video');
        if (media) media.addEventListener(media.tagName==='IMG'?'load':'loadedmetadata',reveal,{once:true});
      }
    } catch (error) { if (!disposed && ticket===sequence) inform(error.message,true); }
  }
  form.onsubmit=async e=>{
    e.preventDefault();
    if (busy || submit.disabled) return;
    picker.hidden=true;
    trim.open=false;
    const options=Object.fromEntries(new FormData(form));
    if (key==='videoClip') options.sample=!document.createElement('video').canPlayType('video/mp4; codecs="avc1.42E01E"');
    const body=requestBlob(key,selected,options);
    busy=true;
    tid=loaded='';
    sequence++;
    output.hidden=true;
    output.replaceChildren();
    updateButtons();
    inform(androidPage?'正在提交到电脑，请保持应用在前台…':'正在提交到本机…');
    controller=new AbortController();
    try {
      const reply=await api('/api/tools/run',{}, {body,signal:controller.signal,headers:{'Content-Type':'application/octet-stream'}});
      tid=reply.task_id;
      saveLast(options);
      if(key==='packageMedia')learn(library.library_id,[['pack','packageMedia',[options.folder,options.naming,options.metadata].join('/')]]);
      submitted=true;
      controller=null;
      inform('已加入任务，可切换页面。');
      await pollTasks();
    } catch(error) {
      controller=null;
      busy=false;
      updateButtons();
      inform(error.name==='AbortError'?'已取消。':error.message,true);
    }
  };
  stop.onclick=async()=>{
    if (controller) return controller.abort();
    if (!busy || !tid) return;
    try { await api('/api/task/cancel',{id:tid}); inform('正在取消…'); }
    catch(error) { inform(error.message,true); }
  };
  return {poll, add:addFiles, search:()=>find('[data-library]').click(),
    async refresh() {
      if (!picker.hidden) await searchLibrary();
      loaded='';
      await pollTasks();
    },
    pick:()=>local ? files.click() : find('[data-library]').click(),
    close:()=>{disposed=true;pickRevision++;pickRequest?.abort();selected.forEach(revoke);root.remove();}};
}

function statsMarkup(stats,esc,size) {
  const [all,stars,missing,bytes]=stats.totals;
  const totals=[['文件总数',all],['收藏',stars||0],['失效',missing||0],['登记大小',bytes?size(bytes):'0 B']];
  const bars=(label,rows)=>{
    const max=Math.max(1,...rows.map(a=>a[1]));
    return `<section><h4>${label}</h4>${rows.map(([name,count,volume])=>
      `<div class="work-bar"><span title="${esc(name)}">${esc(name)}</span><i data-share="${count/max*100}"></i><b>${count}${volume?' · '+size(volume):''}</b></div>`).join('')||'<p>暂无记录</p>'}</section>`;
  };
  return `<div class="work-totals">${totals.map(([label,value])=>`<div>${label}<strong>${value}</strong></div>`).join('')}</div>
    <div class="work-charts">${bars('文件类型',stats.types.map(([k,...rest])=>[kindNames[k]||k,...rest]))}
    ${bars('最近收到作品的月份',stats.months)}${bars('发布者前十',stats.authors)}${bars('标签前十',stats.tags)}${bars('来源网站前十',stats.hosts)}</div>`;
}

function bindPalette(body,swatches,toast,search) {
  const picture=body.querySelector('img');
  const cards=document.createElement('div');
  cards.className='work-swatches';
  const use=document.createElement('button');
  use.type='button';
  use.className='button';
  use.dataset.findColor='';
  function pick(hex){
    use.textContent='用 '+hex+' 找图';
    use.onclick=()=>search(hex);
  }
  pick(swatches[0][0]);
  body.prepend(cards,use);
  const swatch=(hex,percent)=>{
    const button=document.createElement('button');
    button.type='button';
    button.style.setProperty('--chip',hex);
    button.textContent=hex+(percent===undefined?' · 取样':' · '+percent+'%');
    button.onclick=async()=>{
      pick(hex);
      try { await navigator.clipboard.writeText(hex); toast('已复制 '+hex); }
      catch { toast('色值为 '+hex+'，此窗口无法访问剪贴板。'); }
    };
    return button;
  };
  for (const [hex,percent] of swatches) cards.append(swatch(hex,percent));
  let sample;
  picture.style.cursor='crosshair';
  picture.onclick=e=>{
    const canvas=document.createElement('canvas');
    canvas.width=canvas.height=1;
    const ctx=canvas.getContext('2d',{willReadFrequently:true});
    ctx.fillStyle='white';ctx.fillRect(0,0,1,1);
    const box=picture.getBoundingClientRect();
    const x=Math.floor((e.clientX-box.left)*picture.naturalWidth/box.width);
    const y=Math.floor((e.clientY-box.top)*picture.naturalHeight/box.height);
    ctx.drawImage(picture,x,y,1,1,0,0,1,1);
    const hex='#'+Array.from(ctx.getImageData(0,0,1,1).data.slice(0,3),v=>v.toString(16).padStart(2,'0')).join('').toUpperCase();
    sample?.remove();
    pick(hex);
    sample=swatch(hex);
    cards.prepend(sample);
    sample.focus({preventScroll:true});
  };
}

function bindComparison(body,result,esc) {
  body.innerHTML=`<div class="work-choices">
      <button class="button" type="button" data-view="side" aria-pressed="true">并排</button>
      <button class="button" type="button" data-view="slide">滑动</button>
      <button class="button" type="button" data-view="diff">差异</button>
      <label>同步缩放 <input aria-label="同步缩放" type="range" min="100" max="400" value="100" step="10"></label>
      <label hidden>分界线 <input aria-label="分界线" type="range" min="0" max="100" value="50"></label></div>
    <p>左图 · ${esc(result.labels[0])}　 右图 · ${esc(result.labels[1])}</p>
    <div class="work-comparison" data-mode="side">${result.views.map((url,i)=>`<div><img src="${esc(url)}" alt="${['左图','右图','差异图'][i]}"></div>`).join('')}</div>`;
  const stage=body.querySelector('.work-comparison');
  const [zoom,split]=body.querySelectorAll('input');
  for (const button of body.querySelectorAll('[data-view]')) button.onclick=()=>{
    stage.dataset.mode=button.dataset.view;
    for (const b of body.querySelectorAll('[data-view]')) b.setAttribute('aria-pressed',String(b===button));
    split.parentNode.hidden=stage.dataset.mode!=='slide';
  };
  zoom.oninput=()=>stage.style.setProperty('--zoom',zoom.value+'%');
  split.oninput=()=>stage.style.setProperty('--divider',split.value+'%');
  const panes=[...stage.children];
  for (const pane of panes) pane.onscroll=()=>{
    for (const other of panes) if (other!==pane && other.clientWidth) {
      other.scrollLeft=pane.scrollLeft;
      other.scrollTop=pane.scrollTop;
    }
  };
}
