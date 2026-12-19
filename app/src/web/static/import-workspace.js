import {createEditor} from '/editor.js';
import {askConfirmation} from '/dialog.js';
import {helpTip} from '/media-meta.js';
import {ImportReviewPaused} from '/import-tag-review.js';

export function createImportWorkspace(options, selectRoute, refreshLibrary) {
  const {host,api,esc,dirty,fail}=options;
  const drafts=new Map();
  const tagHistory=new Map();
  const sidebar=document.createElement('aside');
  sidebar.className='editor-sidebar import-batches';
  let current=null, multiple=false, changing=false, run=null, sequence=0;
  let visible=false, notice='', choosing=false, anchor=null, batchScrollTop=0;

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
      helpTip('批次打标','importBatches',esc,'使用当前成员列选定的模型和打标方式。')+'</div>'+
      (run?'<strong class="batch-current" role="status"></strong><button type="button" class="button" data-import-stop>停止后续打标</button>':
        (choosing?'':'<button type="button" class="button" data-import-all data-tag-write>全部打标</button>')+
        '<button type="button" class="button" data-import-choose aria-expanded="'+choosing+'">'+(choosing?'退出选择':'打标选中批次')+'</button>')+
      (choosing&&!run?'<small>单击选一批，Ctrl 增减，Shift 连选。</small><div class="import-batch-options">'+
        entries.map(d=>'<button type="button" class="button" data-import-check="'+esc(d.id)+'" aria-pressed="'+d.selected+'">'+batchCaption(d)+'</button>').join('')+
        '</div><button type="button" class="button primary" data-import-run data-tag-write data-disabled-reason="请先选择要打标的批次。" '+(entries.some(d=>d.selected)?'':'disabled')+'>开始打标</button>':'')+'</div>';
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
    if(label&&run?.draft)label.textContent='第 '+run.draft.number+' 次导入 · '+run.draft.status;
  }
  async function load(draft){
    if(draft.loading)return draft.loading;
    if(draft.editor)return;
    draft.panel=document.createElement('div');
    draft.editor=createEditor({...options,host:draft.panel,workspaceLocked:()=>Boolean(run)||changing,dirty:value=>{draft.dirty=value;syncDirty();},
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
        if(!running && run?.draft===draft)run.failed ||= failed;
        publish(!running && run?.draft!==draft?'第 '+draft.number+' 次导入打标 · '+status:'',failed);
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
    tagHistory.clear();
    current=null;multiple=false;sequence=0;choosing=false;anchor=null;batchScrollTop=0;
    sidebar.replaceChildren();host.replaceChildren();host.hidden=true;
  }
  async function analyze(all){
    if(run||changing||[...drafts.values()].some(d=>d.running))throw new Error('请等待当前打标完成。');
    const selection=[...drafts.values()].filter(d=>all||d.selected);
    if(!selection.length)throw new Error('请先勾选要打标的导入批次。');
    const configuration=current?.editor?.configuration;
    if(!configuration)throw new Error('请先在成员列的 AI 打标中选择连接与模型。');
    choosing=false;
    for(const d of selection)d.status='等待打标';
    const job={stop:false,draft:null,failed:false};run=job;
    const outcomes=[];
    publish();
    try{
      for(const draft of selection){
        if(job.stop||!drafts.has(draft.id))break;
        job.draft=draft;draft.status='正在打标…';sidebarContent();
        try{
          await load(draft);
          if(job.stop){draft.status='已停止。';break;}
          draft.editor.collect();
          draft.status=await draft.editor.runImport(configuration);
        }catch(error){draft.status=error.message;job.failed=true;}
        outcomes.push('第 '+draft.number+' 次导入：'+draft.status);
      }
    }finally{
      if(run===job){
        for(const d of selection)if(d.status==='等待打标')d.status='未开始';
        run=null;sidebarContent();
        publish((job.stop?'按批次打标已停止':'按批次打标已结束')+'。'+outcomes.join('\n'),job.failed);
      }
    }
  }
  sidebar.addEventListener('scroll',e=>{
    if(e.target.matches('.editor-items,.import-batch-list'))batchScrollTop=e.target.scrollTop;
  },true);
  sidebar.addEventListener('input',e=>e.stopPropagation());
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
      if(button.hasAttribute('data-import-stop')){if(run){run.stop=true;run.draft?.editor?.stopImport();}return;}
      if(button.hasAttribute('data-import-choose')){choosing=!choosing;sidebarContent();sidebar.querySelector('[data-import-choose]').focus();return;}
      if(button.hasAttribute('data-import-all')||button.hasAttribute('data-import-run')){await analyze(button.hasAttribute('data-import-all'));return;}
      if(button.dataset.importCheck){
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
    suspend(){
      current?.editor?.collect();
      current?.editor?.flush().catch(fail);
      current?.panel.querySelectorAll('audio,video').forEach(player=>player.pause());
      visible=false;
      host.remove();
      publish();
    },
    async hide(discard){
      if(run){run.stop=true;run.draft?.editor?.stopImport();}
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
    get busy(){return changing||Boolean(run)||Boolean(current?.editor?.busy);},
    async save(){if(!changing&&!run)await current?.editor?.save();}
  };
}
