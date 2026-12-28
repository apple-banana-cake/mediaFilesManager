import {providerIcon, showAIError, modelLabel} from '/ai-settings.js';
import {autoEfforts, effortLabel, strategies} from '/ai-rules.js';
import {reviewEntry, reviewChips, selectSuggestion, syncReviewSelection, discardSuggestion, editSuggestions, batchReview} from '/ai-review.js';

const identity = row => row.file ?? row.id;
const spelling = name => name.normalize('NFKC').trim().toLowerCase().replaceAll('ß','ss').replaceAll('ς','σ').replace(/[ _-]+/g, '_');
const legacyEfforts = new Map([['economy','auto_low'],['balanced','auto_medium'],['accurate','auto_high']]);

function classificationStatus(issues, attached, suggestions) {
  const addressed=new Set(suggestions.filter(s=>s.action==='move'||s.action==='remove'||(s.action==='alias'&&s.matchedTag?.category_name)).map(s=>s.name));
  const pending=new Set(attached.filter(t=>!t.category_name&&!addressed.has(t.name)).map(t=>t.name));
  for(const s of suggestions)if(s.action==='add'&&s.matchedTag&&!s.matchedTag.category_name&&!addressed.has(s.name))pending.add(s.name);
  const conflicts=issues?.conflicts||[], uncertain=issues?.uncertain||[];
  for(const name of [...conflicts,...uncertain])pending.delete(name);
  return {missing:pending.size, conflicts:conflicts.length, uncertain:uncertain.length,
    invalid:issues?.invalid||0, failed:Number(Boolean(issues?.retry_failed)),
    examples:[...conflicts.slice(0,3),...uncertain.slice(0,3),...[...pending].slice(0,3)].slice(0,3)};
}

function tagIndex(tags) {
  const browseCategories=new Set(['所属作品','copyright','主题','情境']);
  const known = tags.filter(t=>t.id).sort((a,b)=>(b.usage_count||0)-(a.usage_count||0) ||
    Number(browseCategories.has(b.category_name))-Number(browseCategories.has(a.category_name)) || a.id-b.id);
  const byName=new Map(), byWord=new Map();
  for (const tag of known) {
    for (const name of [tag.name,...(tag.aliases||[])]) {
      const canonical=spelling(name);
      const previous=byName.get(canonical);
      byName.set(canonical,previous===undefined||previous===tag?tag:null);
      for (const word of canonical.split('_')) {
        if(!byWord.has(word))byWord.set(word,new Set());
        byWord.get(word).add(tag.name);
      }
    }
  }
  function match(name,category) {
    const key=spelling(name), unique=byName.get(key);
    if(unique!==null || !category) return unique;
    const same=known.filter(t=>t.category_name===category && [t.name,...(t.aliases||[])].some(n=>spelling(n)===key));
    return same.length===1?same[0]:null;
  }
  const common=[...new Set(known.filter(t=>match(t.name)===t).slice(0,96).map(t=>t.name))].sort();
  return {match, common, candidates(names){
    const result=new Set(common);
    for(const name of names){
      const tag=match(name);
      if(tag)result.add(tag.name);
      if(result.size===256)return [...result];
    }
    for(const name of names)for(const word of spelling(name).split('_'))for(const value of byWord.get(word)||[]){
      if(match(value))result.add(value);
      if(result.size===256)return [...result];
    }
    return [...result].sort();
  }};
}

import {rejected,rules as habitRules} from '/habits.js';

export function usageRows(requests,local,totals,reports){
  const counts=[['input','总输入'],['cached','缓存读取'],['written','缓存写入'],['uncached','未命中输入'],['output','总输出'],['reasoning','其中推理']];
  const rows=[['成功请求',requests+' 次'],['本地复用',local+' 件']];
  if(requests){
    for(const [key,label] of counts){
      const partial=reports[key]<requests?'（'+reports[key]+'/'+requests+' 次报告）':'';
      rows.push([label,reports[key]?totals[key]+partial:'未报告']);
    }
    if(reports.input===requests && reports.output===requests)
      rows.push(['输入与输出合计',String(totals.input+totals.output)]);
    if(reports.cached===requests && reports.input===requests && totals.input>0 && totals.cached<=totals.input){
      rows.push(['输入缓存命中率',(100*totals.cached/totals.input).toFixed(2)+'%']);
      if(reports.output===requests)
        rows.push(['命中输入占全部 token',(100*totals.cached/(totals.input+totals.output)).toFixed(2)+'%']);
    }
  }
  return rows;
}

export function usageMarkup(rows,esc){
  return '<dl>'+rows.map(([key,value])=>'<div><dt>'+esc(key)+'</dt> <dd>'+esc(value)+'</dd></div>').join('')+'</dl>';
}

export function createAIEditor({host, api, esc, modal, closeModal, hint, context, apply, changed, renderMembers, refreshDraft, locked, workbench, onTagging, onPending}) {
  let state;
  function reset() {
    if (state) state.stop = true;
    const reviews={};
    for(const mode of ['media','tags_only']){
      reviews[mode]={results:new Map(),outcomes:new Map(),completed:new Map(),checks:new Map(),shown:null,refreshDone:null};
    }
    state = {profiles:[], profile:null, model:'', choices:new Map(), requests:new Map(), effort:'', levels:[], discovered:false,
      ruleModes:[], rule:null, compact:true,
      selected:new Set(), selectedGroups:new Map(), processing:null, mode:'media', reviews, review:reviews.media,
      scope:'current', choosing:false, running:false, applying:false, stop:false, status:'', visited:new Set(),
      interrupted:false, usage:[]};
  }
  reset();
  function selectMode(mode){
    if(state.mode===mode)return;
    state.mode=mode;state.review=state.reviews[mode];
    state.status='';state.usage=[];state.interrupted=false;
  }
  function connectionError(session, title, error) {
    showAIError(modal, esc, title, error, () => state===session && host.isConnected && host.querySelector('#ai-editor') && !host.closest('[hidden]'));
  }
  const button = (text, op, disabled=false, reason='') => '<button type="button" class="button" data-ai-op="'+op+'" '+(disabled?'disabled data-disabled-reason="'+esc(reason)+'"':'')+'>'+text+'</button>';
  function preferenceKey(profile, model) {
    return 'mfm-ai-use-'+JSON.stringify([context().libraryId,profile.id,profile.format,profile.base,model]);
  }
  function readPreference(key) {
    try { return localStorage.getItem(key) || ''; } catch { return ''; }
  }
  function writePreference(key, value) {
    try { if (value) localStorage.setItem(key,value); else localStorage.removeItem(key); } catch {}
  }
  function selectModel(profile, model) {
    state.profile=profile;
    state.model=model;
    const key=preferenceKey(profile,model), saved=readPreference(key);
    state.effort=saved==='@default'?'':legacyEfforts.get(saved)||saved||'auto_low';
    state.levels=state.effort && !autoEfforts.includes(state.effort) ? [state.effort] : [];
    state.compact=readPreference(key+'-format')!=='full';
    const id=readPreference(key+'-rule')||(legacyEfforts.has(saved)?saved:saved&&!autoEfforts.includes(saved)?'single':'economy');
    state.rule=state.ruleModes.find(m=>m.id===id)||state.ruleModes[0];
    state.discovered=false;
  }
  function rememberModel() {
    const {profile,model}=state;
    writePreference(preferenceKey(profile,null),model);
    writePreference('mfm-ai-model-'+context().libraryId,JSON.stringify({id:profile.id,base:profile.base,format:profile.format,model}));
  }
  async function loadModels(profile, {refresh=false, cachedOnly=false}={}) {
    const session=state;
    const active=profile===session.profile;
    const requested=active ? session.model : readPreference(preferenceKey(profile,null)) || profile.model;
    const attempt={cachedOnly};
    session.requests.set(profile.id,attempt);
    if (!cachedOnly) draw();
    try {
      const result=await api('/api/ai/models',{id:profile.id,expected_base:profile.base,expected_format:profile.format,
        usage_model:requested,cached:!refresh,cached_only:cachedOnly});
      if (state!==session || session.requests.get(profile.id)!==attempt) return;
      if (result.models) session.choices.set(profile.id,result.models);
      if (result.discovered===false || profile!==session.profile || requested!==session.model || session.running) return;
      if (result.model!==session.model) {
        session.status='目录中已没有 '+session.model+'，已选用 '+result.model+'。';
        selectModel(profile,result.model);
        rememberModel();
      }
      session.levels=result.notice ? session.levels : result.efforts;
      session.discovered=!result.notice;
      if (result.notice) session.status=result.notice;
      else if (session.effort && !autoEfforts.includes(session.effort) && !session.levels.includes(session.effort)) {
        session.effort='';
        writePreference(preferenceKey(profile,session.model)+'-rule',session.rule.id);
        writePreference(preferenceKey(profile,session.model),'@default');
        session.status='模型可用的思考档位已更新，当前使用服务默认。';
      }
    } catch(error) {
      if (state===session && session.requests.get(profile.id)===attempt && !cachedOnly && (refresh || profile===session.profile)) {
        session.status=error.message;
        connectionError(session,'获取模型失败',error);
      }
    } finally {
      if (state===session && session.requests.get(profile.id)===attempt) {
        session.requests.delete(profile.id);
        draw();
      }
    }
  }
  function startSession(scope='current') {
    reset();
    state.scope=scope;
    const session = state;
    session.ready=api('/api/ai/profiles',{}).then(({profiles,rule_modes})=>{
      if (session !== state) return;
      state.profiles = profiles;
      state.ruleModes=rule_modes;
      let previous;
      try {previous=JSON.parse(readPreference('mfm-ai-model-'+context().libraryId));} catch {}
      const last=profiles.find(p=>p.id===previous?.id && p.base===previous.base && (!previous.format || previous.format===p.format));
      for (const p of profiles) {
        const preferred=readPreference(preferenceKey(p,null)) || (p===last && typeof previous.model==='string' && previous.model) || p.model;
        state.choices.set(p.id,[...new Set([preferred,p.model,...Object.keys(p.model_tests||{})])]);
        if (p===(last || profiles[0])) selectModel(p,preferred);
      }
      draw();
      if (state.profile) loadModels(state.profile,{cachedOnly:true});
    }).catch(error=>{if(session===state){state.status=error.message;draw();}});
  }
  function findTarget(name, tags) {
    const possible = tags.filter(t=>t.id && [t.name,...(t.aliases||[])].some(n=>spelling(n)===spelling(name)));
    return possible.length===1 ? possible[0] : null;
  }
  function review(rows, catalog, current) {
    const suggestions = [];
    const seen = new Set();
    for (const raw of rows) {
      const s = {...raw};
      let classifyTarget;
      if (s.action === 'add') {
        const target = catalog.match(s.name,s.category);
        if (target) {
          s.matchedTag=target;
          if ([target.name,...(target.aliases||[])].some(n=>n.toLowerCase()===s.name.toLowerCase())) {
            s.name=target.name;
            if (!target.category_name && s.category && !s.fallback) classifyTarget=target;
          }
          else Object.assign(s,{action:'alias',target:target.name});
        }
        if (s.action==='add' && current.some(tag=>tag.name===s.name) && !classifyTarget) continue;
      }
      if (s.action==='move' || s.action==='remove') {
        const attached=current.filter(tag=>tag.name===s.name);
        if(attached.length!==1)continue;
        s.matchedTag=attached[0];
        if(s.action==='move'){
          s.fromCategory=s.matchedTag.category_name||'';
          if(s.fromCategory===s.category)continue;
        }
      }else if(!s.matchedTag){
        s.matchedTag=catalog.match(s.action==='alias'?s.target:s.name,s.action==='add'?s.category:null);
      }
      s.targetKey=s.matchedTag?.key;
      const key = JSON.stringify([s.action,s.name,s.target]);
      if (!seen.has(key) && !(classifyTarget && current.includes(classifyTarget))) {suggestions.push(s);seen.add(key);}
      if(classifyTarget) {
        // Adding an existing label and changing it everywhere are independent decisions.
        const moveKey=JSON.stringify(['move',classifyTarget.name,'']);
        if(!seen.has(moveKey)){
          suggestions.push({action:'move',name:classifyTarget.name,target:'',targetKey:classifyTarget.key,
            matchedTag:classifyTarget,fromCategory:'',category:s.category,reason:s.reason||'添加建议中指定的分类，请核对。'});
          seen.add(moveKey);
        }
      }
    }
    return suggestions;
  }
  function captureAliases(row, c) {
    if (state.mode==='tags_only' || !c.captured || !row || state.visited.has(identity(row))) return;
    state.visited.add(identity(row));
    const suggestions = [];
    const attached=c.currentTags(row);
    for (const {name} of attached) {
      const target = findTarget(name,c.tags);
      if (target && !attached.includes(target) && ![target.name,...(target.aliases||[])].some(n=>n.toLowerCase()===name.toLowerCase())) {
        suggestions.push({action:'alias',name,target:target.name,matchedTag:target,reason:'采集名称与库内标签拼写相近，请核对含义。'});
      }
    }
    if (suggestions.length) {
      const id=identity(row);
      state.review.results.set(id,reviewEntry(id,row.alias||row.original_name,'采集标签匹配',suggestions));
      state.review.shown=id;
    }
  }
  function pendingCount(){
    let count=0;
    for(const data of Object.values(state.reviews))
      for(const entry of data.results.values())count+=entry.suggestions.length;
    return count;
  }
  function reviewLocked(){
    return state.applying || (state.running && !state.stream);
  }
  function reviewable(){
    return [...state.review.results.values()].filter(entry=>entry.suggestions.length&&!state.waiting?.has(entry.id));
  }
  function draw() {
    const panel = host.querySelector('#ai-editor');
    if (!panel){onPending?.(pendingCount());return;}
    const {profile,model,profiles,selected,scope,running,applying} = state;
    const {results}=state.review;
    const c=context(), row=c.current;
    captureAliases(row,c);
    onPending?.(pendingCount());
    const group = Boolean(c.group || c.stagedGroup);
    if (!workbench && ((!group && scope!=='current') || (row.media_type==='group' && scope==='current'))) state.scope=group?'all':'current';
    if (!group) state.choosing=false;
    const entries = reviewable();
    const count = entries.reduce((n,e)=>n+e.suggestions.length,0);
    const badge=host.querySelector('.ai-tool-status');
    if(badge){
      badge.textContent=running?'打标中':count?'待审核 '+count:'';
      badge.hidden=!badge.textContent;
      badge.setAttribute('aria-busy',String(running));
    }
    if(workbench)workbench.update(state,entries);
    if(row.media_type==='group' && !group && !c.batchRows) {
      panel.innerHTML='<a class="button" href="#edit?ids='+Number(row.id)+'&amp;tool=ai">打开组成员打标</a>';
      return;
    }
    const label = profile ? providerIcon(profile,esc)+'<span class="ai-model-label"><strong>'+esc(model)+'</strong><small>'+esc(profile.name)+'</small></span>' : '选择连接与模型';
    const open=panel.querySelector('.ai-picker')?.open;
    const picking=Boolean(profile && state.requests.has(profile.id) && !state.requests.get(profile.id).cachedOnly);
    const picker = '<details class="ai-picker" '+(open?'open':'')+'><summary aria-label="选择连接与模型">'+label+'</summary><div class="ai-picker-list">'+profiles.map(p=>
      '<div class="ai-provider"><strong>'+esc(p.name)+'</strong><button class="button" data-model-load="'+esc(p.id)+'" '+(running||state.requests.has(p.id)?'disabled':'')+'>刷新模型</button></div>'+
      state.choices.get(p.id).map(m=>'<button class="ai-model" '+(running?'disabled':'')+' data-profile="'+esc(p.id)+'" data-model="'+esc(m)+'" aria-pressed="'+(p.id===profile?.id && m===model)+'">'+providerIcon(p,esc)+'<span>'+esc(modelLabel(m,p.model_tests))+'</span></button>').join('')
    ).join('')+'</div></details>';
    const effort=profile ? '<div class="ai-field"><label><span class="help-label">思考强度 '+hint('思考强度','aiClassification','只调整模型推理。自动偏低、适中、偏高优先选低、中、高档，无法识别时沿用服务默认。格式和分类步骤单独选择。')+'</span>'+
      '<select data-ai-effort aria-label="思考强度" '+(running||picking?'disabled':'')+'>'+
      [...new Set([...autoEfforts,'',...state.levels])].map(level=>'<option value="'+esc(level)+'" '+(state.effort===level?'selected':'')+'>'+esc(effortLabel(level))+'</option>').join('')+'</select></label>'+
      (picking?'<small>正在读取档位…</small>':!state.discovered?button('获取档位','efforts',running):!state.levels.length?'<small>此模型没有已知的可调档位</small>':'')+'</div>' : '';
    const focused=workbench?.current;
    const shown = workbench ? results.get(focused?.id) : entries.find(e=>e.id===state.review.shown) || entries[0];
    state.review.shown=shown?.suggestions.length?shown.id:null;
    const selector = '<div class="ai-field"><label>打标范围<select data-ai-scope aria-label="打标范围" '+(running?'disabled':'')+'>'+
      [['current','当前媒体'],...(workbench?[['batch','全部 '+workbench.total+' 件作品'],['selected','队列勾选（'+selected.size+'）']]:[]),...(group?[['selected','勾选成员（'+selected.size+'）'],['all','全部组成员']]:[])].map(([value,title])=>
        '<option value="'+value+'" '+(state.scope===value?'selected':'')+' '+(value==='current'&&(workbench?!focused:row.media_type==='group')?'disabled':'')+'>'+title+'</option>').join('')+'</select></label></div>';
    const modeSelector='<div class="ai-field"><label><span class="help-label">打标方式 '+hint('打标方式','tagClassification','「仅整理标签」结合标题、简介和现有标签建议分类，发送给模型的内容均为文字。')+'</span>'+
      '<select data-ai-mode aria-label="打标方式" '+(running||applying?'disabled':'')+'><option value="media">分析作品</option>'+
      '<option value="tags_only" '+(state.mode==='tags_only'?'selected':'')+'>仅整理标签</option></select></label></div>';
    const ruleSelector=profile?'<div class="ai-field"><label><span class="help-label">规则模式 '+hint('规则模式','aiRules','在设置的「AI 打标规则」中查看、修改或新增模式。分步分类最多进行三次分析，可能增加费用。')+'</span>'+
      '<select data-ai-rule aria-label="规则模式" '+(running||applying?'disabled':'')+'>'+
      state.ruleModes.map(m=>'<option value="'+esc(m.id)+'" '+(m.id===state.rule.id?'selected':'')+'>'+esc(m.name)+'</option>').join('')+
      '</select></label><small data-ai-strategy>'+strategies[state.rule.strategy]+'</small></div>':'';
    const format=profile?'<div class="ai-format-choice"><label class="check-label"><input type="checkbox" data-ai-compact '+(state.compact?'checked ':'')+(running||applying?'disabled':'')+'>节省用量格式</label>'+
      hint('节省用量格式','aiRules','勾选后用编号和分组缩短输入、回复。取消后使用完整名称和逐条理由。不会改变模型思考强度或分类步骤。')+'</div>':'';
    const idx=entries.indexOf(shown);
    const batchActions='<div class="ai-review-head"><strong>待审核 · '+count+' 条</strong>'+button('全部允许','all',applying||running||!count)+'</div>'+
        (entries.length>1?button('按相同建议处理','batch-review',applying||running):'');
    const review=state.review.shown!==null?'<section class="ai-review">'+(workbench?'':batchActions)+'<strong class="ai-review-name">'+esc(shown.label)+'</strong><small>'+esc(shown.model)+'</small>'+
        (!workbench&&entries.length>1?'<div class="ai-review-nav">'+button('上一件','prev',idx===0)+'<span>'+(idx+1)+' / '+entries.length+'</span>'+button('下一件','next',idx===entries.length-1)+'</div>':'')+
        reviewChips(shown,new Map(c.categories.map(cat=>[cat.name,cat.color])),esc,hint,habitRules(c.libraryId,'reject'))+'</section>':'';
    const noTargets=state.scope==='selected'&&!selected.size || workbench&&(!workbench.total||state.scope==='current'&&!focused);
    const setup='<div class="ai-setup">'+(profiles.length?picker:'<p class="hint">请先在「设置 → AI 连接」创建连接。</p>')+
      '<div class="ai-fields-row">'+modeSelector+selector+'</div><div class="ai-fields-row">'+effort+ruleSelector+'</div>'+format+
      (state.choosing?'<p class="ai-instruction">在上方列表勾选成员，可跨页选择。</p>':'')+
      (running?button(state.stream?'停止接收':'停止后续打标','stop'):button(state.interrupted?'继续未完成':'打标','run',applying||picking||!profile||noTargets,applying?'正在应用建议。':picking?'正在读取模型。':!profile?'请先在设置中添加并选择 AI 连接。':'请先选择本次要打标的作品。'))+
      (!running&&state.review.completed.size?button('重新分析所选范围','refresh-analysis',applying||picking||!profile||noTargets):'')+'</div>';
    const status='<p role="status" class="ai-status" aria-busy="'+running+'">'+esc(state.status)+'</p>';
    const usage=state.usage.length?'<div class="ai-usage"><strong>本轮用量</strong> '+hint('本轮用量','aiUsage','仅统计本轮成功的模型请求。输入命中率用命中输入除以总输入，全部 token 包括输入和输出。')+
       usageMarkup(state.usage,esc)+'</div>':'';
    if(workbench){
      panel.querySelector('.batch-setup').innerHTML=setup+status+usage;
      panel.querySelector('.batch-review-panel').innerHTML=batchActions+(review||'<p class="hint">'+(count?'在队列中点「待审核」，查看有建议的作品。':'当前没有待审核建议。')+'</p>');
    }else panel.innerHTML=status+(running?setup+review:review+setup)+usage;
    if (state.review.shown!==null) syncReviewSelection(panel,shown,reviewLocked());
  }
  function chooseMembers(enabled) {
    if (enabled && (state.running || locked())) return;
    if (enabled) state.scope='selected';
    state.choosing=enabled;
    renderMembers();
    draw();
  }
  host.addEventListener('toggle',event=>{
    if(event.target.id==='editor-ai-tool' && !event.target.open && state.choosing) chooseMembers(false);
  },true);
  async function* groupTargets(groupId,c,session) {
    for(let offset=0;!session.stop;) {
      const data=await api('/api/members?'+new URLSearchParams({id:groupId,offset,limit:30,details:1}));
      if (!data.items.length) break;
      for(const r of data.items)if(r.group_id===groupId)yield c.rows.find(v=>v.id===r.id)||r;
      offset+=data.items.length;
      if(offset>=data.total) break;
    }
  }
  async function* targets(c,scope,session) {
    if (scope==='current') {
      if(!workbench)yield c.current;
      else if(workbench.current){
        const row=c.rows.find(r=>r.id===c.current.id)||await api('/api/detail?id='+c.current.id);
        if(row.group_id!==c.current.group_id)throw new Error('作品的组归属已变化，请重新核对。');
        yield row;
      }
      return;
    }
    if(scope==='batch'){
      for(const r of c.batchRows){
        if(session.stop)return;
        if(r.media_type==='group')yield* groupTargets(r.id,c,session);
        else yield r;
      }
      return;
    }
    const selected=new Set(session.selected);
    if(workbench && scope==='selected'){
      for(const id of selected){
        if(session.stop)return;
        const row=c.rows.find(r=>r.id===id)||await api('/api/detail?id='+id);
        if((row.group_id||null)!==session.selectedGroups.get(id))throw new Error('勾选作品的组归属已变化，请重新核对。');
        yield row;
      }
      return;
    }
    if (!c.group) {
      for(const r of c.rows) if(scope==='all'||selected.has(identity(r))) yield r;
      return;
    }
    if (scope==='selected') {
      for(const id of selected) yield c.rows.find(r=>r.id===id) || await api('/api/detail?id='+id);
      return;
    }
    yield* groupTargets(c.group.id,c,session);
  }
  function beginRun(refresh=false, stream=null, preview=null) {
    const session=preview?{...state,...preview,review:state.reviews[preview.mode]}:state, c=context(), scope=stream?'all':session.scope, profile=session.profile, model=session.model, effort=session.effort;
    if (!profile || session.running || session.applying || session.requests.get(profile.id)?.cachedOnly===false) return;
    const {rule,compact}=session;
    session.stream=stream;
    session.waiting=stream?new Set(c.rows.map(identity)):null;
    session.running=true;session.stop=false;session.status='准备打标…';session.usage=[];
    if(!preview){
      onTagging?.(true,stream?'等待打标':'');
      if (session.choosing) chooseMembers(false); else draw();
    }
    const catalog=session.mode==='media'?tagIndex(c.tags):null;
    const seen=new Set();
    if(refresh)session.review.refreshDone=new Set();
    let done=0,skipped=0,failed=0,lastError='',interrupted=false,local=0,requests=0;
    const checks={missing:0,conflicts:0,uncertain:0,invalid:0,failed:0},examples=new Set();
    function countCheck(check){
      if(!check)return;
      for(const k of Object.keys(checks))checks[k]+=check[k];
      for(const name of check.examples)if(examples.size<3)examples.add(name.slice(0,32));
    }
    const totals={},reports={};
    const categories=c.categories.slice(0,256).map(cat=>cat.name).sort();
    const shared=new Set(catalog?.common);
    const membership=names=>Object.fromEntries(names.flatMap(name=>{
      const tag=catalog.match(name);
      return tag?[[name,tag.category_name||'']]:[];
    }));
    const batch=stream?{upload_id:c.uid,categories,common:membership([...shared]),items:[]}:null;
    const settings={profile_id:profile.id,expected_base:profile.base,expected_format:profile.format,model,
      ...(effort?{effort}:{}),compact,rule_id:rule.id,rule_version:rule.version,mode:session.mode};
    function prepare(row){
      const id=identity(row), label=row.alias||row.original_name;
      if(seen.has(id))return;
      seen.add(id);
      const attached=c.currentTags(row);
      const names=attached.map(tag=>tag.name);
      const payload={title:label.slice(0,300),description:(row.description||'').slice(0,1600),
        current:names,current_categories:Object.fromEntries(attached.map(tag=>[tag.name,tag.category_name||''])),
        reuse:session.review.refreshDone&&!session.review.refreshDone.has(id)?'refresh':'auto',
        completed:session.review.completed.get(id),
        ...(c.uid?{file:row.file}:{media_id:id,group_id:c.group?.id||row.group_id})};
      if(batch){
        // The shared vocabulary and categories travel once, even for large folders.
        if(catalog&&names.length)
          payload.tag_categories=membership(catalog.candidates(names).filter(name=>!shared.has(name)));
        batch.items.push(payload);
      }else{
        payload.categories=categories;
        if(c.uid)payload.upload_id=c.uid;
        if(catalog){
          payload.common=catalog.common;
          payload.vocabulary=catalog.candidates(names);
          payload.tag_categories=membership(payload.vocabulary);
        }
      }
      return {row,id,label,attached,payload};
    }
    function progress({id,label},position){
      const count=c.uid?(scope==='all'?c.rows.length:scope==='selected'?session.selected.size:1):0;
      const fraction=count>1?position+' / '+count:'';
      session.processing=id;session.status='正在处理 '+label+(fraction?' · '+fraction:'')+' · 已完成 '+done;draw();
      if(c.uid)onTagging?.(true,'正在打标'+(fraction?' · '+fraction:''));
    }
    function receive({row,id,label,attached,payload},data){
      session.waiting?.delete(id);
      if(data.skipped){
        skipped++;
        if(c.uid&&session.review.results.has(id))changed();
        session.review.results.delete(id);session.review.completed.delete(id);session.review.checks.delete(id);
        if(workbench)session.review.outcomes.set(id,'没有现有标签');
        return;
      }
      if(data.unchanged){countCheck(session.review.checks.get(id));local++;done++;return;}
      if(data.reused)local++;
      else{
        requests+=data.requests??1;
        for(const [k,n] of Object.entries(data.usage||{})){
          totals[k]=(totals[k]||0)+n;reports[k]=(reports[k]||0)+(data.reports?.[k]??1);
        }
      }
      const prior=session.review.results.get(id);
      const modeled=new Set(data.suggestions.map(s=>s.name));
      const matches=prior?.model==='采集标签匹配'?prior.suggestions.filter(s=>!modeled.has(s.name)):[];
      const suggestions=review([...matches,...data.suggestions],catalog,attached);
      const check=classificationStatus(data.issues,attached,suggestions);
      session.review.checks.set(id,check);countCheck(check);
      if(suggestions.length){
        const entry=reviewEntry(id,label,[profile.name,model,effortLabel(effort),rule.name,compact?'节省用量格式':'完整格式'].join(' · '),suggestions);
        entry.groupId=payload.group_id;
        if(workbench){
          const {id,alias,original_name,media_type,group_id,width,height,missing,rel_path,tags}=row;
          entry.preview={id,alias,original_name,media_type,group_id,width,height,missing,rel_path,tags};
        }
        session.review.results.set(id,entry);
        session.review.shown??=id;changed();
      }else if(session.review.results.delete(id)&&c.uid)changed();
      if(workbench)session.review.outcomes.set(id,suggestions.length?'已审核':'无新建议');
      if(data.receipt){
        session.review.completed.set(id,data.receipt);
        session.review.refreshDone?.add(id);
      }else session.review.completed.delete(id);
      done++;
    }
    function failure(error,item){
      if(item){
        if(workbench)session.review.outcomes.set(item.id,'打标失败');
        failed++;
        lastError=item.label+'：'+error.message;
        if(session===state){session.status=lastError;draw();}
      }else lastError=error.message;
      if(error.kind==='ai_connection')connectionError(session,'AI 连接失败',error);
      interrupted=!item||error.kind==='ai_connection'||/HTTP (401|403|404|429)|API 回复|无法取得 API|API 已移除/.test(error.message);
      return interrupted;
    }
    function finish(){
      session.waiting=null;session.stream=null;
      session.running=false;session.processing=null;
      const outcome=session.stop?'stopped':interrupted?'interrupted':'finished';
      const incomplete=Boolean(session.stop||interrupted||failed);
      session.interrupted=!stream&&incomplete;
      if(!incomplete)session.review.refreshDone=null;
      session.usage=stream?[]:usageRows(requests,local,totals,reports);
      session.status=(session.stop?'已停止。':interrupted?'打标中断。':'')+'完成 '+done+' 件'+(failed?'，失败 '+failed+' 件':'')+'。'+
        (skipped?'跳过 '+skipped+' 件没有现有标签的作品。':'')+
        (checks.missing?'未分类且未获建议 '+checks.missing+' 项。':'')+
        (checks.uncertain?'依据不足 '+checks.uncertain+' 项。':'')+(checks.conflicts?'分类冲突 '+checks.conflicts+' 项。':'')+
        (examples.size?'请核对「'+[...examples].join('」「')+'」。':'')+
        (checks.invalid?'已跳过 '+checks.invalid+' 条无效建议或编号。':'')+
        (checks.failed?checks.failed+' 件补查失败，已保留原建议，可重新分析。':'')+lastError;
      if(!stream)api('/api/logs/event',{phase:'ai.batch',completed:done,failed,outcome,usage:{requests,reused:local,...totals},reports}).catch(()=>{});
      if(session===state){draw();onTagging?.(false,session.status,Boolean(failed||interrupted));}
    }
    return {session,c,scope,settings,batch,prepare,progress,receive,failure,finish};
  }
  async function run(refresh=false) {
    const job=beginRun(refresh);
    if(!job)return;
    const {session,c,scope}=job;
    let position=0;
    try {
      for await(const row of targets(c,scope,session)) {
        if(session!==state||session.stop) break;
        const item=job.prepare(row);
        if(!item)continue;
        job.progress(item,++position);
        try {
          const data=await api('/api/ai/tag',{...job.settings,...item.payload});
          if(session!==state)return;
          job.receive(item,data);
        }catch(error){
          if(job.failure(error,item))break;
        }
      }
    }catch(error){job.failure(error);}
    finally{job.finish();}
  }
  async function streamImport(controller,preview=null){
    const job=beginRun(false,()=>controller.abort(),preview);
    const {session,c,batch}=job,items=[];
    try{
      for(const row of c.rows){
        if(controller.signal.aborted||(!preview&&state!==session))throw new DOMException('已停止接收','AbortError');
        items.push(job.prepare(row));
        if(items.length%200===0)await new Promise(resolve=>setTimeout(resolve,0));
      }
    }catch(error){
      if(preview)throw error;
      session.stop=controller.signal.aborted;
      if(!session.stop)job.failure(error);
      job.finish();
      throw error;
    }
    if(preview)return {settings:job.settings,batch,done:true};
    let received=0,next=0,closed=false;
    return {settings:job.settings,batch,
      progress(){if(!closed)job.progress(items[next],next+1);},
      receive(index,data){
        if(closed||state!==session||!items[index])throw new Error('批次作品编号无效或重复。');
        job.receive(items[index],data);
        items[index]=null;
        received++;
        if(received===items.length)this.finish();
        else{
          while(!items[next])next++;
          draw();
        }
      },
      finish(error,stopped=false){
        if(closed)return;
        closed=true;
        session.stop=stopped;
        if(error)job.failure(error);
        job.finish();
      },
      get done(){return closed;},
      get started(){return received>0;}
    };
  }
  async function accept(all, selected=null) {
    const session=state;
    if(reviewLocked()||(!all&&!session.review.results.get(session.review.shown)?.picked.size)) return;
    const entries=all?reviewable():[session.review.results.get(session.review.shown)];
    let accepted=0;
    session.applying=true;draw();
    try {
      const destinations=new Map();
      for(const entry of entries)for(const s of entry.suggestions) {
        if(s.action!=='move'||!(selected?selected.has(s):all||entry.picked.has(s)))continue;
        if(destinations.has(s.targetKey)&&destinations.get(s.targetKey)!==s.category)
          throw new Error('「'+s.name+'」有不同的分类建议，请先编辑或拒绝冲突项。');
        destinations.set(s.targetKey,s.category);
      }
      for(const entry of entries) {
        for(const suggestion of entry.suggestions.filter(s=>selected?selected.has(s):all||entry.picked.has(s))) {
          await apply(entry.id,suggestion,()=>session===state,entry.groupId);
          discardSuggestion(entry,suggestion);
          accepted++;
          if(accepted%30===0)await new Promise(resolve=>setTimeout(resolve,0));
        }
      }
      session.status=workbench?'已接受 '+accepted+' 条建议，点「保存标签」后生效。':'已加入编辑草稿，保存编辑页后生效。';
    } catch(error) {
      api('/api/logs/event',{phase:'ai.review_failed',accepted}).catch(()=>{});
      if(accepted) throw new Error('已接受 '+accepted+' 项，其余建议仍待审核。'+error.message);
      throw error;
    } finally {session.applying=false;if(state===session){if(accepted){refreshDraft();if(context().uid)changed();}draw();}}
  }
  host.addEventListener('keydown',e=>{
    if(!e.target.closest('.ai-review-chips') || e.isComposing || e.altKey || locked() || reviewLocked()) return;
    const entry=state.review.results.get(state.review.shown);
    if((e.ctrlKey||e.metaKey) && e.key.toLowerCase()==='a') {
      for(const s of entry.suggestions) entry.picked.add(s);
    } else if(e.key==='Escape') {
      entry.picked.clear();entry.anchor=null;
    } else return;
    e.preventDefault();e.stopPropagation();
    syncReviewSelection(e.target.closest('#ai-editor'),entry,false);
  });
  host.addEventListener('change',e=>{
    if(e.target.hasAttribute('data-ai-mode')){
      if(state.running||state.applying||locked()){e.target.value=state.mode;return;}
      selectMode(e.target.value);draw();return;
    }
    if(e.target.hasAttribute('data-ai-compact') && !state.running){
      state.compact=e.target.checked;
      writePreference(preferenceKey(state.profile,state.model)+'-format',state.compact?'compact':'full');
    }
    if(e.target.hasAttribute('data-ai-rule') && !state.running){
      state.rule=state.ruleModes.find(m=>m.id===e.target.value)||state.rule;
      writePreference(preferenceKey(state.profile,state.model)+'-rule',state.rule.id);
      host.querySelector('[data-ai-strategy]').textContent=strategies[state.rule.strategy];
    }
    if(e.target.hasAttribute('data-ai-effort') && !state.running && (['',...autoEfforts].includes(e.target.value) || state.levels.includes(e.target.value))){
      state.effort=e.target.value;
      writePreference(preferenceKey(state.profile,state.model)+'-rule',state.rule.id);
      writePreference(preferenceKey(state.profile,state.model),state.effort || '@default');
    }
    if(e.target.hasAttribute('data-ai-scope') && !state.running){
      state.scope=e.target.value;
      if(workbench)draw();else chooseMembers(state.scope==='selected');
    }
    if(workbench && e.target.hasAttribute('data-ai-work') && !state.running && !state.applying){
      const id=Number(e.target.dataset.aiWork);
      if(e.target.checked){state.selected.add(id);state.selectedGroups.set(id,workbench.groupOf(id));}
      else{state.selected.delete(id);state.selectedGroups.delete(id);}
      draw();
    }
    if(e.target.hasAttribute('data-ai-member')){
      const row=context().rows[Number(e.target.dataset.aiMember)];
      if(row && state.choosing){
        const id=identity(row);
        if(e.target.checked)state.selected.add(id);else state.selected.delete(id);
        host.querySelector('#member-selection small').textContent=state.selected.size?'已选 '+state.selected.size+' 项':'';
        draw();
      }
    }
  });
  host.addEventListener('click',async e=>{
    const panel=e.target.closest('#ai-editor'), b=e.target.closest('button');
    const summary=e.target.closest('.ai-picker summary');
    if (panel && summary && !summary.parentElement.open && !state.running && !state.discovered && !Object.keys(state.profile?.model_tests||{}).length && !locked()) {
      e.preventDefault();summary.parentElement.open=true;
      await loadModels(state.profile);
      return;
    }
    if(!panel||locked()) return;
    if(e.target.matches('.ai-review-chips') && !e.shiftKey && !e.ctrlKey && !e.metaKey && !reviewLocked()){
      const entry=state.review.results.get(state.review.shown);
      entry.picked.clear();entry.anchor=null;
      syncReviewSelection(panel,entry,false);
    }
    if(!b) return;
    const session=state, op=b.dataset.aiOp;
    const entry=session.review.results.get(session.review.shown);
    try {
      if(b.dataset.modelLoad){
        await loadModels(state.profiles.find(p=>p.id===b.dataset.modelLoad),{refresh:true});
      } else if(b.dataset.profile){
        if (session.running) return;
        panel.querySelector('.ai-picker').open=false;
        selectModel(state.profiles.find(p=>p.id===b.dataset.profile),b.dataset.model);
        rememberModel();
        await loadModels(state.profile,{cachedOnly:Boolean(Object.keys(state.profile.model_tests||{}).length)});
      } else if(op==='efforts') await loadModels(state.profile);
      else if(op==='run') await run();
      else if(op==='refresh-analysis') await run(true);
      else if(op==='stop' && state.stream)state.stream();
      else if(op==='stop') {state.stop=true;state.status='等待当前请求结束…';draw();}
      else if(b.hasAttribute('data-proposal') && entry && !reviewLocked()){
        selectSuggestion(entry,Number(b.dataset.proposal),e);
        syncReviewSelection(panel,entry,false);
      } else if(op==='batch-review') {
        batchReview([...session.review.results.values()],{esc,modal,closeModal,onApply:async(picked,reject)=>{
          if(state!==session)throw new Error('编辑页已关闭');
          if(!reject){
            try{await accept(true,picked);}catch(error){session.status=error.message;draw();}
            return;
          }
          rejected(context().libraryId,picked);
          for(const item of session.review.results.values())for(const s of item.suggestions.slice())if(picked.has(s))discardSuggestion(item,s);
          session.status='已拒绝 '+picked.size+' 项建议。';draw();
        }});
      } else if(op==='accept'||op==='all') await accept(op==='all');
      else if(op==='reject' && entry?.picked.size && !reviewLocked()){
        const n=entry.picked.size;
        rejected(context().libraryId,entry.picked);
        for(const s of entry.picked) discardSuggestion(entry,s);
        session.status='已拒绝 '+n+' 项建议。';if(context().uid)changed();draw();
      } else if(op==='edit' && entry?.picked.size && !reviewLocked()){
        editSuggestions(entry,{esc,modal,closeModal,hint,tags:context().tags,categories:context().categories,onEdit:(picked,edits)=>{
          if(state!==session || session.review.results.get(entry.id)!==entry) throw new Error('待审核建议已更新，请重新选择。');
          const tags=context().tags;
          const catalog=tagIndex(tags);
          picked.forEach((s,i)=>{
            Object.assign(s,edits[i]);
            s.matchedTag=s.targetKey?tags.find(t=>t.key===s.targetKey):catalog.match(s.name,s.category);
            if(s.action==='add' && s.matchedTag){
              s.name=s.matchedTag.name;
              s.targetKey=s.matchedTag.key;
            }
          });
          session.status='已修改 '+picked.length+' 项建议，等待接受。';changed();draw();
        }});
      }
      else if(op==='prev'||op==='next'){
        const ids=reviewable().map(v=>v.id);
        state.review.shown=ids[ids.indexOf(state.review.shown)+(op==='next'?1:-1)];draw();
      }
    } catch(error){
      if(session===state){
        state.status=error.message;draw();
        if(b.dataset.modelLoad)connectionError(session,'获取模型失败',error);
      }
    }
  });
  return {startSession, reset, draw, chooseMembers,
    draftReviews(){
      const data={mode:state.mode,visited:[...state.visited]};
      for(const [mode, review] of Object.entries(state.reviews))
        data[mode]=[...review.results.values()].filter(e=>e.suggestions.length)
          .map(({id,label,model,suggestions})=>({id,label,model,suggestions}));
      return data;
    },
    restoreReviews(data){
      const files=new Set(context().rows.map(identity));
      state.visited=new Set(data.visited.filter(id=>files.has(id)));
      for(const [mode, review] of Object.entries(state.reviews)){
        for(const {id,label,model,suggestions} of data[mode]){
          if(!files.has(id))continue;
          review.results.set(id,reviewEntry(id,label,model,suggestions));
          review.shown??=id;
        }
      }
      selectMode(data.mode);
    },
    get configuration(){return state.profile && {profile:state.profile,model:state.model,effort:state.effort,mode:state.mode,
      compact:state.compact,rule:state.rule};},
    async prepareImport(configuration,controller,estimate){
      const session=state;
      await session.ready;
      if(state!==session)return;
      if(!configuration)throw new Error(session.status||'请先在成员列选择 AI 连接与模型。');
      if(session.running||session.applying)throw new Error('当前导入正在打标或应用建议。');
      const profile=session.profiles.find(p=>p.id===configuration.profile.id && p.base===configuration.profile.base && p.format===configuration.profile.format);
      if(!profile)throw new Error(session.status||'AI 连接已变化，请重新选择。');
      if(session.requests.get(profile.id)?.cachedOnly===false)throw new Error('正在读取模型，请稍后重试。');
      if(estimate)return streamImport(controller,configuration);
      selectModel(profile,configuration.model);
      selectMode(configuration.mode);
      session.effort=configuration.effort;
      session.compact=configuration.compact;
      session.rule=configuration.rule;
      if(session.effort&&!autoEfforts.includes(session.effort)&&!session.levels.includes(session.effort))session.levels.push(session.effort);
      return streamImport(controller);
    },
    get streaming(){return !!state.stream;},
    isSelected:row=>state.selected.has(identity(row)),
    get choosingMembers(){return state.choosing;}, get selectedCount(){return state.selected.size;},
    forget(row){
      const id=identity(row);
      state.selected.delete(id);
      for(const data of Object.values(state.reviews)){
        data.results.delete(id);data.completed.delete(id);data.checks.delete(id);data.outcomes.delete(id);
      }
      onPending?.(pendingCount());
    },
    get pendingCount(){return pendingCount();},
    get running(){return state.running;},
    get applying(){return state.applying;}};
}

