import {askConfirmation} from '/dialog.js';
import {enhanceControls} from '/controls.js';

export const autoEfforts = ['auto_low', 'auto_medium', 'auto_high'];
const labels = {auto_low:'自动偏低',auto_medium:'自动适中',auto_high:'自动偏高',auto_min:'自动最低',
  none:'无',minimal:'最低',low:'低',medium:'中',high:'高',xhigh:'很高',max:'最高','@on':'开启','@off':'关闭'};
export const effortLabel = value => value ? (Object.hasOwn(labels,value) ? labels[value] : value) : '服务默认';
export const strategies = {once:'单次分析',missing:'分步分类，补查遗漏',review:'分步分类，补查遗漏和疑难项'};
const sections = {
  common:['通用补充','每次打标、分类、补查和标签页整理都会发送。'],
  naming:['命名规则','分析作品和标签页整理时发送。'],
  media:['分析作品','识别作品内容、添加标签、去重时发送。'],
  classify:['文字分类','仅整理标签、分步分类和补查时发送。'],
  recheck:['补查要求','补查时和文字分类规则一起发送。单次分析不补查。'],
  organize:['标签页整理','只在标签页使用「AI 整理标签」时发送。']
};

export function bindRuleSettings(panel, {api, hint, modal, closeModal}) {
  panel.innerHTML = '<header><h2>AI 打标规则 '+hint('AI 打标规则','aiRules','查看并编辑发给模型的规则。打标时可以独立选择规则模式、思考强度和节省用量格式。')+'</h2></header>'+
    '<p class="hint">各模式保存在当前库。打标时选择使用哪一套规则，思考强度和格式另选。</p>'+
    '<label class="field">规则模式<select id="ai-rule-list" disabled></select></label>'+
    '<p class="hint" id="ai-rule-info"></p><div class="compact-toolbar">'+
    '<button type="button" class="button" id="ai-rule-edit" disabled>查看与编辑</button>'+
    '<button type="button" class="button" id="ai-rule-new" disabled>新增模式</button>'+
    '<button type="button" class="button" id="ai-rule-reset" disabled>恢复默认</button></div>'+
    '<p class="hint" id="ai-rule-status" role="status">正在读取规则…</p>';
  const get = id => panel.querySelector('#ai-rule-'+id);
  const list=get('list'), status=get('status');
  let modes=[];
  const selected=()=>modes.find(m=>m.id===list.value);
  const send=body=>api('/api/ai/rules',body);
  function select() {
    const mode=selected();
    get('info').textContent=(mode.builtin?'内置模式':'自定义模式')+' · '+strategies[mode.strategy];
    get('reset').textContent=mode.builtin?'恢复默认':'删除模式';
    status.textContent='';
  }
  function render(data,message='') {
    modes=data.modes;
    list.replaceChildren(...modes.map(m=>new Option(m.name,m.id)));
    list.value=data.id||modes[0].id;
    for(const el of panel.querySelectorAll('button,select'))el.disabled=false;
    select();
    status.textContent=message;
    enhanceControls(panel);
  }
  function edit(create) {
    const mode=selected(), draft={...mode.rules};
    if(create)draft.name='';
    const content='<div class="ai-rule-dialog"><div class="ai-rule-row">'+
      '<label class="field">模式名称<input id="ai-rule-name" required maxlength="48" placeholder="例如，服饰与配色"></label>'+
      '<label class="field">分类处理<select id="ai-rule-strategy"></select></label></div>'+
      '<p class="hint">'+(create?'已复制所选模式的规则。':'')+'分步处理最多分析三次，仅整理标签最多两次。多次请求可能增加费用。</p>'+
      '<label class="field" data-ui-filter>编辑哪段规则<select id="ai-rule-section"></select></label>'+
      '<p class="hint" id="ai-rule-use"></p><textarea id="ai-rule-text" aria-label="规则内容" maxlength="12000" rows="8" spellcheck="false" placeholder="写下随请求发送的要求。留空则省略这一段。"></textarea>'+
      '<div class="ai-rule-preview" data-ui-filter><div class="compact-toolbar"><strong>发送预览</strong>'+
      '<label class="check-label"><input type="checkbox" id="ai-rule-compact" checked>节省用量格式</label></div>'+
      '<div class="ai-rule-row"><select id="ai-rule-stage" aria-label="预览步骤"></select>'+
      '<button type="button" class="button" id="ai-rule-preview">预览规则</button></div>'+
      '<p class="hint">仅在本机预览。回复格式由程序附加，实际打标时还会附上本次标签或作品资料。请勿填写密钥。</p>'+
      '<pre id="ai-rule-output" hidden></pre></div></div>';
    if(!modal(create?'新增打标模式':'编辑打标规则',content,async()=>{
      const saved=await send({action:create?'create':'save',id:mode.id,version:mode.version,rules:draft});
      render(saved,'已保存。请在打标工具中选择此模式。');
      closeModal(false);
    },'保存模式',null,{topic:'aiRules',text:'选择要改的规则段，预览各步骤实际发送的规则。仅保存后生效。'}))return;
    const field=id=>document.querySelector('#ai-rule-'+id);
    const name=field('name'), strategy=field('strategy'), section=field('section'), text=field('text'),
      stage=field('stage'), compact=field('compact'), output=field('output');
    let revision=0;
    function invalidate(){revision++;output.hidden=true;}
    function showSection(){
      text.value=draft[section.value];
      field('use').textContent=sections[section.value][1]+' 留空可省略这段规则。';
    }
    function stages(){
      const once=strategy.value==='once';
      const choices=[[once?'single':'media','分析作品'],['classify','文字分类'],...(!once?[['recheck','补查']]:[]),['organize','标签页整理'],
        ['batch_media','导入批次 · 分析作品'],['batch_tags','导入批次 · 仅整理标签']];
      stage.replaceChildren(...choices.map(([id,label])=>new Option(label,id)));
      invalidate();
    }
    name.value=draft.name;
    name.oninput=()=>{draft.name=name.value;invalidate();};
    strategy.replaceChildren(...Object.entries(strategies).map(([id,label])=>new Option(label,id)));
    strategy.value=draft.strategy;
    strategy.onchange=()=>{draft.strategy=strategy.value;stages();};
    section.replaceChildren(...Object.entries(sections).map(([id,[label]])=>new Option(label,id)));
    if(!create && !draft.common)section.value='media';
    section.onchange=showSection;
    text.oninput=()=>{draft[section.value]=text.value;invalidate();};
    stage.onchange=compact.onchange=invalidate;
    field('preview').onclick=async()=>{
      const current=++revision;
      try {
        const data=await send({action:'preview',rules:{...draft,name:name.value.trim()||'预览'},compact:compact.checked});
        if(revision!==current)return;
        output.textContent=data.prompts[stage.value];
      }catch(error){if(revision!==current)return;output.textContent=error.message;}
      output.hidden=false;
      output.scrollIntoView({block:'nearest'});
    };
    stages();showSection();
    name.focus();
  }
  list.onchange=select;
  get('edit').onclick=()=>edit(false);
  get('new').onclick=()=>edit(true);
  get('reset').onclick=async()=>{
    const mode=selected(), action=mode.builtin?'reset':'delete';
    const message=mode.builtin?'恢复「'+mode.name+'」的全部默认规则和分类处理方式？':'删除模式「'+mode.name+'」？已保存的标签不受影响。';
    if(!await askConfirmation(message,get('reset').textContent,'AI 打标规则'))return;
    try{render(await send({action,id:mode.id,version:mode.version}),mode.builtin?'已恢复默认规则':'已删除模式');}
    catch(error){status.textContent=error.message;}
  };
  send({}).then(data=>render(data)).catch(error=>{status.textContent=error.message;});
}
