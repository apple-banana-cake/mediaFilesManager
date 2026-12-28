import {createEditor} from '/editor.js';
import {usageRows, usageMarkup} from '/ai-editor.js';
import {askConfirmation} from '/dialog.js';
import {helpTip} from '/media-meta.js';
import {ImportReviewPaused} from '/import-tag-review.js';

// The browser-to-library body has its own limit, independent of model input size.
function* packets(batches){
  const encoder=new TextEncoder(),limit=8*1024*1024-65536;
  const bytes=value=>encoder.encode(JSON.stringify(value)).length+1;
  let packet=[],size=0;
  for(const {items,...header} of batches){
    const overhead=bytes({...header,items:[]});
    let batch;
    for(const item of items){
      const n=bytes(item);
      if(n+overhead>limit)throw new Error('单件作品的标签资料过大，请精简后再试。');
      if(size+n+(batch?0:overhead)>limit){
        yield packet;
        packet=[];size=0;batch=null;
      }
      if(!batch){batch={...header,items:[]};packet.push(batch);size+=overhead;}
      batch.items.push(item);size+=n;
    }
  }
  if(packet.length)yield packet;
}

export function createImportWorkspace(options, selectRoute, refreshLibrary) {
  const {host,api,esc,dirty,fail}=options;
  const drafts=new Map();
  const limits={max_mib:32,max_images:512,max_requests:8};
  let preview='',limitsOpen=false;
  function capacity(){
    return '<details class="batch-limits" '+(limitsOpen?'open':'')+'><summary>分批与预估</summary>'+
      helpTip('分批与预估','batchCapacity',esc,'预估只在电脑上准备图文。到达请求上限会停止，已收到的结果可继续审核。')+
      [['max_images','每次最多图片',512],['max_mib','图文容量 MiB',32],['max_requests','本轮最多请求',100]].map(([key,label,max])=>
        '<label>'+label+'<input type="number" inputmode="numeric" min="1" max="'+max+'" data-limit="'+key+'" value="'+esc(String(limits[key]))+'"></label>').join('')+
      '<button type="button" class="button" data-estimate>'+ (choosing?'预估所选':'预估全部')+'</button></details>'+
      '<small class="batch-estimate" role="status">'+esc(preview)+'</small>';
  }
  const tagHistory=new Map();
  const sidebar=document.createElement('aside');
  sidebar.className='editor-sidebar import-batches';
  let current=null, multiple=false, changing=false, run=null, sequence=0;
  let usage='',usageOpen=true,visible=false, notice='', choosing=false, anchor=null, batchScrollTop=0;

  function publish(message='',failed=false){
    if(!visible && message)notice=failed?'打标出错':'打标已结束';
    options.activity({count:drafts.size,visible,running:!!run||[...drafts.values()].some(d=>d.running),notice});
    if(!visible && message)options.notify(message,failed);
  }

  function add({id,name}){
    if(drafts.has(id))return;
    drafts.set(id,{id,name,number:++sequence,selected:false,status:'',dirty:true});
    if(drafts.size>1)multiple=true;
  }
  const batchName = draft => draft.editor?.name ?? draft.name ?? '';
  const progressText = d => [d.status, d.pending ? '待审核 '+d.pending+' 条' : ''].filter(Boolean).join(' ');
  function batchCaption(draft){
    const name = batchName(draft);
    return '第 '+draft.number+' 次导入'+(name?' · '+esc(name):'');
  }
  function syncDirty(){dirty([...drafts.values()].some(d=>d.dirty));}
  function batchScrollRegion(list){
    // On narrow screens the list itself scrolls. On wider screens its enclosing column scrolls.
    return getComputedStyle(list).overflowY==='auto'?list:list.parentElement;
  }
  function sidebarContent(){
    if(!multiple||!current)return;
    const layout=current.panel.querySelector('.media-editor-layout');
    if(layout)layout.prepend(sidebar);
    else {
      const empty=document.createElement('div');
      empty.className='media-editor-layout';
      current.panel.append(empty);
      empty.append(sidebar);
    }
    const heading=current.panel.querySelector('.editor-heading');
    const cancel=heading.querySelector('[data-editor=cancel]');
    if(cancel && !heading.querySelector('[data-import-cancel-all]')){
      cancel.textContent='取消导入';
      cancel.insertAdjacentHTML('afterend','<button type="button" class="button" data-import-cancel-all>取消全部批次导入</button>');
      heading.querySelector('[data-import-cancel-all]').onclick=()=>reviewAll(false).catch(fail);
      cancel.parentElement.insertAdjacentHTML('beforeend','<button type="button" class="button" data-import-save-all data-tag-write>确认所有批次导入</button>');
      heading.querySelector('[data-import-save-all]').onclick=()=>reviewAll(true).catch(fail);
    }
    const entries=[...drafts.values()];
    sidebar.innerHTML='<div class="editor-items"><h3>导入批次</h3><div class="import-batch-list"></div></div>'+
      '<div class="editor-tools import-batch-ai"><div class="help-label"><strong>批次打标</strong>'+
      helpTip('批次打标','importStream',esc,'将所选批次一起发给当前模型，逐件接收建议。停止接收无法撤回已发送的内容。')+'</div>'+
      (run?'<strong class="batch-current" role="status"></strong><button type="button" class="button" data-import-stop>停止接收</button>':
        (choosing?'':'<button type="button" class="button" data-import-all data-tag-write>全部打标</button>')+
        '<button type="button" class="button" data-import-choose aria-expanded="'+choosing+'">'+(choosing?'退出选择':'打标选中批次')+'</button>')+
      (choosing&&!run?'<small>单击选一批，Ctrl 增减，Shift 连选。</small><div class="import-batch-options">'+
        entries.map(d=>'<button type="button" class="button" data-import-check="'+esc(d.id)+'" aria-pressed="'+d.selected+'">'+batchCaption(d)+'</button>').join('')+
        '</div><button type="button" class="button primary" data-import-run data-tag-write data-disabled-reason="请先选择要打标的批次。" '+(entries.some(d=>d.selected)?'':'disabled')+'>开始打标</button>':'')+
      (!run?capacity():'<small class="batch-attempt"></small>')+
      (usage&&!choosing?'<details class="ai-usage" '+(usageOpen?'open':'')+'><summary>本轮批次用量</summary>'+usage+'</details>':'')+'</div>';
    const limitsPanel=sidebar.querySelector('.batch-limits');
    if(limitsPanel)limitsPanel.ontoggle=()=>{if(limitsPanel.isConnected)limitsOpen=limitsPanel.open;};
    const panel=sidebar.querySelector('.ai-usage');
    if(panel)panel.ontoggle=()=>{if(panel.isConnected)usageOpen=panel.open;};
    const list=sidebar.querySelector('.import-batch-list');
    list.innerHTML=entries.map(d=>
      '<button type="button" class="editor-item '+(current===d?'active':'')+'" aria-pressed="'+(current===d)+'" data-batch-id="'+esc(d.id)+'"><span class="member-copy"><strong>第 '+d.number+' 次导入</strong><span class="member-name">'+esc(batchName(d))+'</span><small class="batch-progress" aria-busy="'+!!d.running+'">'+esc(progressText(d))+'</small></span></button>').join('');
    updateCurrentProgress();
    current.editor?.fitSidebar();
    if(sidebar.isConnected){
      const region=batchScrollRegion(list);
      region.scrollTop=batchScrollTop;
      batchScrollTop=region.scrollTop;
    }
  }
  function updateCurrentProgress(){
    const label=sidebar.querySelector('.batch-current');
    if(label&&run?.estimate)label.textContent='正在本地预估…';
    else if(label&&run?.draft)label.textContent='第 '+run.draft.number+' 次导入 · '+run.draft.status;
  }
  async function load(draft){
    if(draft.loading)return draft.loading;
    if(draft.editor)return;
    draft.panel=document.createElement('div');
    draft.editor=createEditor({...options,host:draft.panel,workspaceLocked:()=>changing||!!run?.pending.has(draft),dirty:value=>{draft.dirty=value;syncDirty();},
      importSession:{history:tagHistory, batch:draft.number},
      onPending:count=>{
        if(draft.pending===count)return;
        draft.pending=count;
        const badge=sidebar.querySelector('[data-batch-id="'+CSS.escape(draft.id)+'"] .batch-progress');
        if(badge)badge.textContent=progressText(draft);
      },
      onTagging:(running,status,failed)=>{
        draft.running=running;
        draft.status=status||(running?'正在打标…':'');
        const badge=sidebar.querySelector('[data-batch-id="'+CSS.escape(draft.id)+'"] .batch-progress');
        if(badge){badge.textContent=progressText(draft);badge.setAttribute('aria-busy',String(running));}
        if(run?.draft===draft)updateCurrentProgress();
        const involved=run?.pending.has(draft);
        if(!running && involved){
          run.failed ||= failed;
          run.pending.delete(draft);
        }
        publish(!running && !involved?'第 '+draft.number+' 次导入打标 · '+status:'',failed);
      },
      finish:(...args)=>finishDraft(draft,...args),afterRender:()=>{if(current===draft)sidebarContent();}});
    draft.loading=draft.editor.open(new URLSearchParams({upload:draft.id}));
    try{await draft.loading;}
    catch(error){
      await draft.editor.hide(false);
      draft.editor.dispose();
      draft.editor=null;
      throw error;
    }finally{draft.loading=null;}
  }
  async function show(draft){
    try{await load(draft);}catch(error){
      if((current && current!==draft) || !multiple)throw error;
      draft.panel.hidden=false;
      draft.panel.innerHTML='<div class="editor-heading"><h2>导入批次未能打开</h2><button type="button" class="button" data-suspend>暂时离开</button><button type="button" class="button" data-retry>重新载入</button><button type="button" class="button" data-editor="cancel">取消本次导入</button></div><p role="alert"></p>';
      draft.panel.querySelector('p').textContent=error.message;
      draft.panel.querySelector('[data-suspend]').onclick=options.suspendImport;
      draft.panel.querySelector('[data-retry]').onclick=async()=>{
        if(changing)return;
        changing=true;
        try{await show(draft);}catch(e){fail(e);}finally{changing=false;}
      };
      draft.panel.querySelector('[data-editor=cancel]').onclick=()=>finishDraft(draft,false).catch(fail);
    }
    if(!drafts.has(draft.id))return;
    if(current!==draft){
      const list=sidebar.querySelector('.import-batch-list');
      if(list?.isConnected)batchScrollTop=batchScrollRegion(list).scrollTop;
      current?.editor?.closeQuickTags();
      current?.editor?.collect();
      current?.panel.querySelectorAll('audio,video').forEach(player=>player.pause());
    }
    current=draft;
    host.replaceChildren(draft.panel);
    host.hidden=false;
    draft.editor?.showPreview();
    if(visible)selectRoute(draft.id,multiple);
    sidebarContent();
    draft.editor?.fitSidebar();
  }
  async function finishDraft(draft,saved,...result){
    if(changing||current!==draft)return;
    const discardMessage=draft.id.startsWith('pc-')
      ? '这会删除电脑上的本批待导入文件和草稿。要保留草稿，请返回并点「交回电脑」。确定放弃？'
      : '放弃这次导入及其未保存的修改？';
    if(!saved && draft.dirty && !await askConfirmation(discardMessage,'放弃导入','取消本次导入'))return;
    changing=true;
    try{
      if(draft.editor){
        await draft.editor.hide(!saved);
        draft.editor.dispose();
      }else await api('/api/upload/discard',{upload_id:draft.id});
      drafts.delete(draft.id);
      current=null;
      syncDirty();
      publish();
      if(drafts.size){
        if(saved)try{await refreshLibrary(...result);}catch(error){fail(error);}
        await show(drafts.values().next().value);
      }else{
        resetWorkspace();
        await options.finish(saved,...result);
      }
    }finally{changing=false;}
  }
  // Keep the confirmation scoped to the batches present when it opens. New arrivals stay pending.
  async function reviewAll(save){
    if(changing||run||[...drafts.values()].some(d=>d.editor?.busy||d.running))throw new Error('请等待当前操作完成。');
    const entries=[...drafts.values()];
    const title=save?'确认所有批次导入':'取消全部批次导入';
    const body=save?'<p>将按顺序保存以下 '+entries.length+' 批。展开一批可核对修改和成组选项。仅保存已接受的打标建议。</p>'+
      entries.map(d=>'<details data-import-review="'+esc(d.id)+'"><summary>'+batchCaption(d)+'</summary><div></div></details>').join(''):
      '<p>将放弃以下 '+entries.length+' 批的草稿和未保存修改。</p><ul>'+entries.map(d=>'<li>'+batchCaption(d)+'</li>').join('')+'</ul>';
    const opened=options.modal(title,body,async()=>{
      if(changing)return;
      changing=true;
      const progress=document.createElement('p');
      progress.setAttribute('role','status');
      document.querySelector('#modal-body').replaceChildren(progress);
      let processing,completed=0,lastResult=[];
      try{
        for(const d of entries){
          processing=d;
          progress.textContent='正在处理第 '+d.number+' 次导入（'+(completed+1)+' / '+entries.length+'）';
          if(save){
            await load(d);
            lastResult=await d.editor.commitImport();
          }
          if(d.loading)await d.loading.catch(()=>{});
          if(d.editor){await d.editor.hide(!save);d.editor.dispose();}
          else await api('/api/upload/discard',{upload_id:d.id});
          drafts.delete(d.id);
          if(current===d)current=null;
          completed++;syncDirty();publish();
          if(save&&drafts.size)try{await refreshLibrary(...lastResult);}catch(error){fail(error);}
        }
      }catch(error){
        if(!(error instanceof ImportReviewPaused))fail(new Error('已处理 '+completed+' 批，第 '+processing.number+' 次导入未完成：'+error.message));
      }finally{
        try{
          options.closeModal(false);
          if(drafts.size){
            const next=drafts.has(processing?.id)?processing:drafts.values().next().value;
            current=null;
            await show(next);
          }else{
            resetWorkspace();await options.finish(save,...lastResult);
          }
        }finally{changing=false;syncDirty();publish();}
      }
    },title);
    if(!opened||!save)return;
    for(const detail of document.querySelectorAll('#modal [data-import-review]')){
      const draft=drafts.get(detail.dataset.importReview);
      detail.ontoggle=async()=>{
        if(!detail.open||changing||detail.dataset.loaded)return;
        const box=detail.querySelector('div');
        box.textContent='正在加载…';
        try{
          await load(draft);
          if(!detail.isConnected||changing)return;
          box.innerHTML=draft.editor.importReview();
          const check=box.querySelector('[id="editor-include-existing"]');
          if(check){check.removeAttribute('id');check.onchange=()=>draft.editor.includeExisting(check.checked);}
          detail.dataset.loaded='1';
        }catch(error){box.textContent=error.message;}
      };
    }
  }
  function resetWorkspace(){
    usage='';preview='';tagHistory.clear();
    current=null;multiple=false;sequence=0;choosing=false;anchor=null;batchScrollTop=0;
    sidebar.replaceChildren();host.replaceChildren();host.hidden=true;
  }
  function stopReceiving(){
    if(!run)return;
    run.controller.abort();
  }
  async function analyze(all,estimate=false){
    if(run||changing||[...drafts.values()].some(d=>d.running||d.editor?.busy))throw new Error('请等待当前打标完成。');
    const selection=[...drafts.values()].filter(d=>all||d.selected);
    if(!selection.length)throw new Error('请先勾选要打标的导入批次。');
    const configuration=current?.editor?.configuration;
    if(!configuration)throw new Error('请先在成员列的 AI 打标中选择连接与模型。');
    if(document.documentElement.classList.contains('android')&&selection.some(d=>!d.id.startsWith('pc-')))
      throw new Error('请先把手机本地批次传到电脑待导入，再接手打标。');
    for(const input of sidebar.querySelectorAll('[data-limit]')){
      if(!input.value||!input.checkValidity()){
        limitsOpen=input.closest('details').open=true;input.focus();
        throw new Error('请填写 1 至 '+input.max+' 之间的整数。');
      }
    }
    preview='';
    if(!estimate){
      choosing=false;usage='';limitsOpen=false;
      for(const d of selection)d.status='等待打标';
    }
    const job={estimate,stop:false,draft:null,failed:false,pending:new Set(selection),controller:new AbortController()};
    run=job;
    const groups=[],items=[];
    let failure,complete=false,local=0,received=0,offset=0,attempts=0,spent=0,requests=0;
    const totals={},reports={},plan={planned:0,input_bytes:0,works:0,images:0,local:0};
    function combine(base,delta){
      const result={...base};
      for(const [key,value] of Object.entries(delta))result[key]=(result[key]||0)+value;
      return result;
    }
    job.controller.signal.addEventListener('abort',()=>{if(!failure)job.stop=true;},{once:true});
    function advance(){
      const next=groups.find(g=>!g.task.done);
      job.draft=next?.draft;
      if(next)next.task.progress();
    }
    function receive({kind,value}){
      if(job.stop||run!==job)return;
      if(kind==='error')throw new Error(value);
      if(estimate){
        if(kind==='result'){
          Object.assign(plan,combine(plan,value));
          complete=true;
        }
        return;
      }
      if(kind==='attempt'||kind==='split'){
        if(kind==='attempt')attempts=spent+value;
        const status=sidebar.querySelector('.batch-attempt');
        if(status)status.textContent=kind==='split'?'容量超限，正在拆分':'请求 '+attempts+' / '+limits.max_requests;
      }else if(kind==='item'){
        const item=items[offset+value.index];
        if(!item)throw new Error('收到未知的作品编号。');
        if(value.reused||value.unchanged)local++;
        received++;
        item.task.receive(item.index,value);
        if(item.draft===job.draft)advance();
      }else if(kind==='usage'||kind==='result'){
        const combined=combine(totals,value.usage);
        const combinedReports=combine(reports,value.reports||Object.fromEntries(Object.keys(value.usage).map(key=>[key,1])));
        usage=usageMarkup(usageRows(requests+value.requests,local,combined,combinedReports),esc);
        if(kind==='result'){
          requests+=value.requests;
          Object.assign(totals,combined);Object.assign(reports,combinedReports);
          attempts=spent+(value.attempts??value.requests);
          complete=true;
        }
      }
    }
    sidebarContent();publish();
    try{
      for(const draft of selection){
        if(job.stop)break;
        await load(draft);
        if(job.stop)break;
        draft.editor.collect();
        const task=await draft.editor.prepareImport(configuration,job.controller,estimate);
        if(!task){
          job.pending.delete(draft);draft.status='没有待打标的成员。';
          continue;
        }
        groups.push({draft,task});
        task.batch.items.forEach((_,index)=>items.push({draft,task,index}));
      }
      if(job.stop||!groups.length)return;
      if(!estimate)advance();
      for(const batches of packets(groups.map(g=>g.task.batch))){
        if(job.stop)break;
        spent=attempts;
        if(spent>=limits.max_requests)throw new Error('已达到本轮请求上限，可继续未完成的作品。');
        complete=false;
        const payload={...groups[0].task.settings,...limits,max_requests:limits.max_requests-spent,estimate_only:estimate,batches};
        await api('/api/ai/tag/stream',payload,{signal:job.controller.signal,receive});
        if(!complete&&!job.stop)throw new Error('连接已中断，已保留收到的建议。');
        offset+=batches.reduce((n,b)=>n+b.items.length,0);
      }
      if(job.stop)return;
      if(estimate){
        limitsOpen=false;
        preview='上次预估 · '+plan.works+' 件，'+plan.images+' 张图，约 '+(plan.input_bytes/1048576).toFixed(2)+' MiB，预计 '+plan.planned+' 次请求，本地复用 '+plan.local+' 件。'+
          (plan.planned>limits.max_requests?'超出本轮上限，将分轮完成。':'未向模型发送。');
      }else{
        if(groups.some(g=>!g.task.done))throw new Error('部分作品没有收到结果，请继续未完成的作品。');
        api('/api/logs/event',{phase:'ai.batch',outcome:'finished',completed:received,failed:0,usage:{requests,reused:local,...totals},reports}).catch(()=>{});
      }
    }catch(error){
      if(!job.stop){
        failure=error;job.failed=true;
        if(estimate)preview=error.message;
        else usage='<small role="alert">'+esc(error.message)+'</small>'+usage;
        job.controller.abort();
      }
    }finally{
      if(run===job&&estimate){
        if(job.stop)preview='已停止预估。';
        run=null;sidebarContent();publish();
      }else if(run===job){
        for(const {draft,task} of groups){
          if(task.done)continue;
          task.finish(failure,job.stop);
          if(job.stop&&!task.started)draft.status='未开始';
        }
        for(const d of job.pending)d.status=failure?.message||'未开始';
        if(job.stop)usage='<small>已停止接收，服务未报告完整用量。</small>'+usage;
        if(attempts)usage='<small>已发起 '+attempts+' / '+limits.max_requests+' 次请求</small>'+usage;
        run=null;sidebarContent();
        const outcomes=selection.map(d=>'第 '+d.number+' 次导入：'+d.status);
        publish((job.stop?'按批次打标已停止':failure?'按批次打标中断：'+failure.message:'按批次打标已结束')+'。'+outcomes.join('\n'),job.failed);
      }
    }
  }
  sidebar.addEventListener('scroll',e=>{
    if(e.target.matches('.editor-items,.import-batch-list'))batchScrollTop=e.target.scrollTop;
  },true);
  sidebar.addEventListener('input',e=>{
    e.stopPropagation();
    if(e.target.matches('[data-limit]')){
      limits[e.target.dataset.limit]=e.target.value===''?'':Number(e.target.value);
      preview=sidebar.querySelector('.batch-estimate').textContent='';
    }
  });
  sidebar.addEventListener('keydown',e=>{
    if(e.key!=='Escape'||!choosing||!e.target.closest('.import-batch-ai')||e.target.closest('.help-tip'))return;
    e.preventDefault();
    e.stopPropagation();
    sidebar.querySelector('[data-import-choose]').click();
  });
  sidebar.addEventListener('click',async e=>{
    if(e.target.closest('.help-tip'))return;
    e.stopPropagation();
    const button=e.target.closest('button');
    if(!button||changing||current?.editor?.busy)return;
    try{
      if(button.hasAttribute('data-import-stop')){stopReceiving();return;}
      if(button.hasAttribute('data-estimate')){await analyze(!choosing,true);return;}
      if(button.hasAttribute('data-import-choose')){preview='';choosing=!choosing;sidebarContent();sidebar.querySelector('[data-import-choose]').focus();return;}
      if(button.hasAttribute('data-import-all')||button.hasAttribute('data-import-run')){await analyze(button.hasAttribute('data-import-all'));return;}
      if(button.dataset.importCheck){
        preview=sidebar.querySelector('.batch-estimate').textContent='';
        const entries=[...drafts.values()], target=drafts.get(button.dataset.importCheck);
        const additive=e.ctrlKey||e.metaKey;
        if(!additive)for(const d of entries)d.selected=false;
        if(e.shiftKey){
          const start=Math.max(0,entries.indexOf(anchor)),end=entries.indexOf(target);
          for(const d of entries.slice(Math.min(start,end),Math.max(start,end)+1))d.selected=true;
        }else{target.selected=additive?!target.selected:true;anchor=target;}
        for(const option of sidebar.querySelectorAll('[data-import-check]')){
          option.setAttribute('aria-pressed',String(drafts.get(option.dataset.importCheck).selected));
        }
        sidebar.querySelector('[data-import-run]').disabled=!entries.some(d=>d.selected);
        button.focus();
        return;
      }
      const draft=drafts.get(button.dataset.batchId);
      if(draft && draft!==current){
        changing=true;
        try{await show(draft);}finally{changing=false;}
      }
    }catch(error){fail(error);}
  });
  return {
    async open(params){
      const id=params.get('upload');
      if(!drafts.size)multiple=Boolean(history.state?.multipleImports);
      visible=true;notice='';
      add({id});
      changing=true;
      try{await show(drafts.get(id));syncDirty();}
      catch(error){
        if(!drafts.get(id)?.editor)drafts.delete(id);
        throw error;
      }finally{changing=false;publish();}
    },
    add(entries){
      const size=drafts.size;
      for(const entry of entries)add(entry);
      if(size!==drafts.size && current){
        if(visible)selectRoute(current.id,multiple);
        sidebarContent();syncDirty();publish();
      }
    },
    flush(leaving=false){
      return Promise.all([...drafts.values()].map(d=>d.editor?.flush(leaving)));
    },
    showQuickTags(){if(!changing)current?.editor?.showQuickTags();},
    suspend(){
      current?.editor?.closeQuickTags();
      current?.editor?.collect();
      current?.editor?.flush().catch(fail);
      current?.panel.querySelectorAll('audio,video').forEach(player=>player.pause());
      visible=false;
      host.remove();
      publish();
    },
    async hide(discard){
      stopReceiving();
      changing=true;
      try{
        // Keep the visible editor usable if releasing another batch fails.
        const order=[...drafts.values()].filter(d=>d!==current);
        if(current)order.push(current);
        for(const d of order){
          if(d.loading)await d.loading.catch(()=>{});
          if(d.editor){await d.editor.hide(discard);d.editor.dispose();}
          else if(discard)await api('/api/upload/discard',{upload_id:d.id});
          drafts.delete(d.id);
        }
      }catch(error){sidebarContent();syncDirty();throw error;}
      finally{changing=false;}
      resetWorkspace();run=null;visible=false;notice='';publish();
    },
    get ids(){return [...drafts.keys()];},
    get currentId(){return current?.id||drafts.keys().next().value;},
    get canSuspend(){return !changing&&!current?.editor?.busy;},
    get active(){return drafts.size>0;},
    get busy(){return changing||Boolean(current?.editor?.busy);},
    async save(){if(!changing)await current?.editor?.save();}
  };
}
