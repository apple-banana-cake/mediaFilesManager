// Shared feedback for native disabled buttons and temporarily locked tag actions.
let feedback,timer,installed=false,lockText='',observer;
const tagActions=['new-tag','new-category','edit','delete','rename-category','delete-category','inline-save','merge','move','aliases','ai-media'];
const baseControls=['#import','#batch-edit','#batch-ai','[data-tag-write]','#batch-ai-page #editor-save','[data-edit-tag]','[data-mid]',
  '[data-action="edit-detail"]','[data-action="config-import"]','[data-action="capture-open"]',
  '[data-action="pick-files"]','[data-action="pick-folder"]','.editor-tag-settings [data-editor]','[data-editor="new-tag"]',
  '[data-pick-tag]','[data-editor="bulk-tags"]','[data-editor="bulk-remove-tags"]',
  ...['run','accept','all','edit','batch-review'].map(action=>'[data-ai-op="'+action+'"]'),
  ...tagActions.map(action=>'[data-tag-action="'+action+'"]')].join(',');

export function explain(message){
  if(!feedback){
    feedback=document.createElement('div');
    feedback.className='action-feedback';
    feedback.setAttribute('popover','manual');
    feedback.setAttribute('role','status');
    document.body.append(feedback);
  }
  feedback.textContent=message;
  if(feedback.showPopover){if(feedback.matches(':popover-open'))feedback.hidePopover();feedback.showPopover();}
  else{(document.querySelector('dialog[open]')||document.body).append(feedback);feedback.hidden=false;}
  clearTimeout(timer);
  timer=setTimeout(()=>{if(feedback.hidePopover)feedback.hidePopover();else feedback.hidden=true;},5200);
}

function mark(node){
  node.dataset.reviewLocked='';
  node.setAttribute('aria-disabled','true');
}
let tagControls=baseControls;
export function setTagWriteLock(message,otherPage=false){
  const selector=otherPage?baseControls+',[data-tag-action="ai-organize"]':baseControls;
  if(message===lockText && selector===tagControls)return;
  tagControls=selector;
  lockText=message;
  observer?.disconnect();
  for(const node of document.querySelectorAll('[data-review-locked]')){
    delete node.dataset.reviewLocked;
    node.removeAttribute('aria-disabled');
  }
  if(!message)return;
  document.querySelectorAll(tagControls).forEach(mark);
  // While locked, also cover controls created by routing, pagination and dialogs.
  observer=new MutationObserver(changes=>{
    for(const change of changes)for(const node of change.addedNodes){
      if(node.nodeType!==1)continue;
      if(node.matches(tagControls))mark(node);
      node.querySelectorAll(tagControls).forEach(mark);
    }
  });
  observer.observe(document.body,{childList:true,subtree:true});
}

function reason(button){
  if(lockText&&button.matches(tagControls))return lockText;
  if(!button.matches(':disabled,[aria-disabled="true"]'))return '';
  const d=button.dataset;
  if(d.disabledReason)return d.disabledReason;
  if(d.tagAction==='aliases'){
    const selected=document.querySelector('#tag-selection-count')?.textContent||'已选 0';
    return '同类名称每次只能编辑一个标签。当前'+selected+' 个，请只勾选一个。';
  }
  if(['merge','move','clear'].includes(d.tagAction))return '请先勾选要操作的标签。';
  if(d.tagAction==='ai-organize')return '库中还没有可以整理的标签。';
  if(d.pane)return '至少保留一个分栏。可以点另一个分栏按钮切换或恢复双栏。';
  if(d.groupMode)return '阅读模式需要组内媒体都是图片或动图。';
  if(d.groupAction==='move')return Number(d.direction)<0?'已经是组内第一项。':'已经是组内最后一项。';
  const direction=d.pageStep??d.step??({prev:-1,next:1}[d.aiOp]);
  if(direction)return Number(direction)<0?'已到开头，没有上一项。':'已到末尾，没有下一项。';
  if(d.creatorFavorite!==undefined||d.rstar!==undefined)return '正在保存收藏状态。';
  if(d.rshuffle!==undefined)return '正在读取下一批推荐作品。';
  if(d.reader)return '请等待当前作品载入或收藏操作完成。';
  if(d.proposal!==undefined)return '请等待当前 AI 操作完成，再选择建议。';
  if(d.modelLoad!==undefined||d.profile!==undefined)return '正在打标或读取模型，请等当前请求完成。';
  if(d.editor&&button.closest('.editor-tag-settings'))return '请先选择要编辑的标签。';
  if(d.aiOp==='all')return '请先生成待审核的建议，并等当前处理完成。';
  if(['accept','reject','edit'].includes(d.aiOp))return '请先选中要处理的建议，并等当前操作完成。';
  if(d.aiOp)return '当前 AI 操作正在进行，请等待完成。';
  if(d.action==='icons-all'||d.action==='icons-failed')return document.querySelector('#settings-icons')?.textContent||'正在读取图标状态。';
  if(button.matches('[data-delete-records]'))return '请先勾选要删除的记录。';
  if(button.closest('#ai-settings fieldset:disabled'))return '正在读取或处理 AI 连接，请等待完成。';
  if(button.closest('fieldset:disabled')?.querySelector('[name^="roam"],[data-pref^="roam"]'))return '请先在设置中启用漫游预览。';
  const select=button.closest('.select-control')?.previousElementSibling;
  if(select){
    if(select.id==='ai-model')return '请先获取可用模型。';
    if(select.id==='ai-profile')return '还没有可编辑的连接，请先新建 API。';
    if(select.id==='tag-ai-profile')return document.querySelector('#tag-ai-status')?.textContent||'请先添加 AI 连接。';
    if(select.matches('[data-ai-effort]'))return document.querySelector('[data-ai-op=stop]')?'正在打标，请在处理完成后更改思考强度。':select.closest('.ai-field')?.querySelector('small')?.textContent||'此模型使用服务默认的思考强度。';
    if(select.matches('[data-ai-scope]'))return '正在打标，请在处理完成后更改范围。';
  }
  switch(button.id){
    case 'group-selected':case 'add-to-group':return '所选项目中包含组，请只勾选单件作品。';
    case 'ai-manage':return '还没有已保存的 AI 连接，请先新建 API。';
    case 'ai-new':return '正在读取 AI 连接。';
    case 'org-save':return document.querySelector('#org-state')?.textContent.includes('正在')?'请等待当前整理操作完成。':'请先勾选待保存的建议。';
    case 'org-exit':return '正在保存，请等待结果。';
    case 'editor-save':return '请先接受标签建议或修改草稿，并等当前处理完成。';
    case 'modal-submit':return document.querySelector('#tag-ai-status')?.textContent||'正在处理当前请求，请稍候。';
    case 'storage-retry':return '正在读取或检查存储状态，请稍候。';
    case 'record-scan':return '正在检索或处理媒体记录，请稍候。';
  }
  return '正在处理当前操作，请稍候。';
}

export function installButtonFeedback(){
  if(installed)return;
  installed=true;
  const blocked=event=>{
    const node=event.target.closest?.('button,[role="button"],[data-review-locked]');
    if(!node)return;
    const message=reason(node);
    if(!message)return;
    event.preventDefault();event.stopImmediatePropagation();
    explain(message);
  };
  // Native disabled buttons suppress click, but receive pointer events.
  document.addEventListener('pointerup',e=>{
    if(e.button===0&&e.target.closest?.('button:disabled'))blocked(e);
  },true);
  document.addEventListener('click',blocked,true);
  document.addEventListener('dragstart',event=>{
    if(lockText&&event.target.closest?.('[data-pick-tag]'))blocked(event);
  },true);
  document.addEventListener('keydown',event=>{
    if(lockText&&event.key==='Enter'&&event.target.id==='editor-new-tag'&&!event.isComposing){
      event.preventDefault();event.stopImmediatePropagation();explain(lockText);
    }
  },true);
}

if(document.body.classList.contains('guide'))installButtonFeedback();
