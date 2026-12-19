import {askConfirmation,readResponse} from '/dialog.js';
import {pagination} from '/controls.js';

const types={rename:'重命名',move:'调整分类',merge:'合并标签',split:'拆分标签'};
const escapeText=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

function wirePanes(root){
  const grid=root.querySelector('.org-panes'),bar=root.querySelector('.org-divider');
  const left=root.querySelector('#org-activity'),right=root.querySelector('#org-review');
  const toggles=[...root.querySelectorAll('[data-pane]')];
  const minLeft=260,minRight=340,barWidth=12;
  let ratio=0.43,mode='both',compactPane='activity';
  function draw(){
    const room=grid.clientWidth-barWidth;
    const single=room<minLeft+minRight&&mode==='both'?compactPane:mode;
    left.hidden=single==='review';
    right.hidden=single==='activity';
    bar.hidden=single!=='both';
    const side=Math.max(minLeft,Math.min(room-minRight,Math.round(room*ratio)));
    grid.style.gridTemplateColumns=bar.hidden?'minmax(0,1fr)':side+'px '+barWidth+'px minmax('+minRight+'px,1fr)';
    bar.setAttribute('aria-valuemin',minLeft);
    bar.setAttribute('aria-valuemax',Math.max(minLeft,room-minRight));
    bar.setAttribute('aria-valuenow',side);
    for(const button of toggles){
      const visible=button.dataset.pane==='activity'?!left.hidden:!right.hidden;
      button.setAttribute('aria-pressed',String(visible));
      button.disabled=visible&&bar.hidden;
      button.title=button.disabled?'正在显示'+button.textContent:(visible?'收起':'显示')+button.textContent;
    }
  }
  function position(value){
    const room=grid.clientWidth-barWidth;
    if(room<minLeft+minRight)return;
    ratio=Math.max(minLeft,Math.min(room-minRight,value))/room;
    draw();
  }
  bar.onpointerdown=e=>{if(e.button===0){bar.setPointerCapture(e.pointerId);e.preventDefault();bar.focus();}};
  bar.onpointermove=e=>{
    if(bar.hasPointerCapture(e.pointerId))position(e.clientX-grid.getBoundingClientRect().left-barWidth/2);
  };
  bar.onkeydown=e=>{
    const value={ArrowLeft:left.clientWidth-24,ArrowRight:left.clientWidth+24,Home:0,End:grid.clientWidth}[e.key];
    if(value!==undefined){e.preventDefault();position(value);}
  };
  for(const button of toggles)button.onclick=()=>{
    const name=button.dataset.pane,other=name==='activity'?'review':'activity';
    const compact=grid.clientWidth-barWidth<minLeft+minRight;
    compactPane=name;
    mode=compact?'both':button.getAttribute('aria-pressed')==='true'?other:'both';
    draw();
  };
  let frame=0;
  const observer=new ResizeObserver(()=>{
    cancelAnimationFrame(frame);
    frame=requestAnimationFrame(draw);
  });
  observer.observe(grid);
  draw();
  return {ready(){if(mode==='both'){compactPane='review';draw();}},dispose(){observer.disconnect();cancelAnimationFrame(frame);}};
}

function suggestionRow(entry,tags,selected,status,busy){
  const {s,i}=entry,old=tags[s.id],field=(label,value)=>
    '<div class="org-field"><dt>'+label+'</dt><dd>'+escapeText(value)+'</dd></div>';
  const category=tag=>tag.category_name||'未分类';
  const aliases=(label,tag)=>tag.aliases?.length?field(label,tag.aliases.join('、')):'';
  let fields='';
  if(s.action==='rename'){
    fields=field('当前标签名',old.name)+field('建议标签名',s.name)+field('所属分类',category(old));
  }else if(s.action==='move'){
    fields=field('标签名',old.name)+field('当前分类',category(old))+field('建议分类',s.category);
  }else if(s.action==='merge'){
    const target=tags[s.target_id];
    fields=field('待并入标签名',old.name)+field('待并入标签分类',category(old))+aliases('待并入同类名称',old)+
      field('保留标签名',target.name)+field('保留标签分类',category(target))+aliases('保留的同类名称',target);
  }else{
    fields=field('原标签名',old.name)+field('原标签分类',category(old));
    for(const [index,part] of s.parts.entries()){
      fields+=field('新标签 '+(index+1)+' 名称',part.name)+field('新标签 '+(index+1)+' 分类',part.category);
    }
  }
  if(s.action!=='merge')fields+=aliases('现有同类名称',old);
  const control=status?'<strong class="org-row-status">'+status+'</strong>':
    '<input type="checkbox" data-org-row="'+i+'" aria-label="'+escapeText('选择'+types[s.action]+'建议，'+old.name)+'" '+(selected?'checked ':'')+(busy?'disabled':'')+'>';
  return '<article class="org-row"><dl>'+fields+'</dl>'+control+
    '<p class="org-reason"><strong>建议理由</strong><span>'+escapeText(s.reason)+'</span></p>'+
    (s.action==='split'?'<small>创建新标签，原标签及作品关联保留。</small>':'')+'</article>';
}

function setupReview(root,result){
  const {suggestions,tags,expected}=result,picked=new Set();
  const groups=new Map(Object.keys(types).map(key=>[key,[]]));
  suggestions.forEach((s,i)=>groups.get(s.action).push({s,i}));
  const sorted=[...groups.values()].flat(),rows=root.querySelector('#org-rows'),pages=root.querySelector('#org-pages');
  const all=root.querySelector('#org-all'),save=root.querySelector('#org-save');
  const status=new Map(),remaining=()=>suggestions.length-status.size;
  let page=0,busy=false;
  function sync(){
    all.checked=picked.size>0&&picked.size===remaining();
    all.indeterminate=picked.size>0&&!all.checked;
    all.disabled=busy||!remaining();
    save.disabled=busy||!picked.size;
    save.dataset.disabledReason=busy?'正在保存勾选的建议。':remaining()?'请先勾选待保存的建议。':'本轮没有待保存的建议。';
    root.querySelector('#org-selection').textContent='已选 '+picked.size+' / '+remaining()+' 条待审核建议';
  }
  function draw(){
    let last='';
    rows.innerHTML=sorted.slice(page*60,(page+1)*60).map(entry=>{
      const action=entry.s.action,heading=last!==action?'<h3>'+types[action]+' <span>'+groups.get(action).length+' 条</span></h3>':'';
      last=action;
      return heading+suggestionRow(entry,tags,picked.has(entry.i),status.get(entry.i),busy);
    }).join('');
    pages.innerHTML=sorted.length>60?pagination(page,Math.ceil(sorted.length/60),'data-review-page','整理建议'):'';
    sync();
  }
  all.parentElement.hidden=!suggestions.length;
  all.onchange=()=>{picked.clear();if(all.checked)sorted.forEach(({i})=>{if(!status.has(i))picked.add(i);});draw();};
  rows.onchange=e=>{
    if(!e.target.matches('[data-org-row]'))return;
    const i=Number(e.target.dataset.orgRow);
    if(e.target.checked)picked.add(i);else picked.delete(i);
    sync();
  };
  pages.onclick=e=>{
    const b=e.target.closest('[data-review-page]');
    if(b){page=Number(b.dataset.page);draw();rows.parentElement.scrollTop=0;}
  };
  draw();
  function affectedBySelection(){
    const changed=new Set();
    for(const i of picked){
      const s=suggestions[i];
      changed.add(s.id);
      if(s.action==='merge')changed.add(s.target_id);
    }
    return s=>changed.has(s.id)||changed.has(s.target_id);
  }
  return {picked,remaining,setBusy(value){busy=value;draw();},expire(){
    for(const {i} of sorted)if(!status.has(i))status.set(i,'请重新整理');
    picked.clear();busy=false;draw();
  },saved(){
    const affected=affectedBySelection();
    for(const i of picked)status.set(i,'已保存');
    for(const {i,s} of sorted){
      if(!status.has(i)&&affected(s))status.set(i,'标签已变更，请重新整理');
    }
    picked.clear();
    busy=false;
    draw();
  },request(){
    const chosen=suggestions.filter((_,i)=>picked.has(i)).map(({reason,...operation})=>operation);
    const versions={};
    for(const s of chosen){
      versions[s.id]=expected[s.id];
      if(s.action==='merge')versions[s.target_id]=expected[s.target_id];
    }
    const affected=affectedBySelection();
    return {suggestions:chosen,expected:versions,continue_review:sorted.some(({i,s})=>!status.has(i)&&!affected(s))};
  }};
}

async function consume(response,receive){
  if(!response.ok)await readResponse(response);
  const reader=response.body.getReader(),decoder=new TextDecoder();
  const fragments=[];
  try{
    for(;;){
      const {value,done}=await reader.read();
      const lines=decoder.decode(value,{stream:!done}).split('\n');
      const tail=lines.pop();
      for(const line of lines){
        fragments.push(line);
        const packet=fragments.join('');
        fragments.length=0;
        if(packet)receive(JSON.parse(packet));
      }
      if(tail)fragments.push(tail);
      if(done)break;
    }
  }finally{reader.releaseLock();}
}

export function startTagReview(root,launch,{pageId,id,close,notice,onSaved}){
  root.innerHTML='<header class="org-header"><div><h1>AI 标签整理</h1><p id="org-context"></p></div>'+
    '<nav aria-label="显示分栏"><button class="button" data-pane="activity" aria-controls="org-activity">模型活动</button>'+
    '<button class="button" data-pane="review" aria-controls="org-review">整理建议</button></nav></header>'+
    '<div class="org-panes"><section id="org-activity"><header><h2>模型活动</h2></header><div class="org-scroll">'+
    '<ol id="org-events" aria-label="活动记录"></ol><section hidden><h3>思考摘要</h3><pre id="org-summary"></pre></section>'+
    '<section hidden><h3>模型输出</h3><pre id="org-output"></pre><p id="org-output-status"></p></section></div></section>'+
    '<div class="org-divider" tabindex="0" role="separator" aria-label="调整分栏宽度" aria-orientation="vertical" aria-controls="org-activity"></div>'+
    '<section id="org-review"><header><h2>整理建议</h2><label hidden><input type="checkbox" id="org-all">选择全部</label></header>'+
    '<p id="org-receipt" role="status" hidden></p><div class="org-scroll"><p id="org-note">模型回复完整并校验后，建议会按类型列在这里。</p><div id="org-rows"></div><div id="org-pages"></div></div></section></div>'+
    '<footer class="org-footer"><div><strong id="org-state" role="status">正在生成建议…</strong><span id="org-selection"></span></div>'+
    '<button class="button" id="org-exit">结束整理</button><button class="button primary" id="org-save" disabled>确认保存勾选项</button></footer>';
  const $=id=>root.querySelector('#org-'+id),panes=wirePanes(root);
  $('context').textContent=launch.scopeLabel+' · '+launch.profile+' · '+launch.request.model;
  const controller=new AbortController();
  const headers={'Content-Type':'application/json','X-Library-Token':launch.token,'X-Library-Page':pageId};
  let review,running=true,saving=false,closed=false,frame=0;
  let visible=true,complete=false;
  const buffers={},limit=32000;
  const scroll=$('activity').querySelector('.org-scroll');
  function updateActivity(render){
    // Validation can finish before the last animation frame paints the model text.
    const follow=scroll.scrollHeight-scroll.scrollTop-scroll.clientHeight<30;
    render();
    if(follow)scroll.scrollTop=scroll.scrollHeight;
  }
  function release(){
    return fetch('/api/ai/review-release',{method:'POST',headers,body:JSON.stringify({review_id:id}),keepalive:true}).catch(()=>{});
  }
  function log(message,final=false){
    const item=document.createElement('li');
    item.textContent=message;
    const list=$('events');
    updateActivity(()=>{
      if(list.children.length>=80)list.firstElementChild.remove();
      list.append(item);
      if(final&&buffers.output){
        $('output-status').textContent=message+(buffers.output.clipped?' · 仅预览最后约 32,000 个字符':'');
      }
    });
  }
  function flush(){
    frame=0;
    updateActivity(()=>{
      for(const [kind,buffer] of Object.entries(buffers)){
        const node=$(kind);
        node.parentElement.hidden=false;
        node.textContent=(buffer.clipped?'…（仅预览最后约 32,000 个字符）\n':'')+buffer.text;
      }
    });
  }
  function receive({kind,value}){
    if(kind==='error')throw new Error(value);
    if(kind==='status'||kind==='tool'){
      log(kind==='tool'?'模型报告工具调用 · '+value:value);
    }else if(kind==='summary'||kind==='output'){
      const buffer=buffers[kind]??={text:'',clipped:false};
      const text=buffer.text+value;
      buffer.clipped||=text.length>limit;
      buffer.text=text.slice(-limit);
      if(!frame)frame=requestAnimationFrame(flush);
    }else if(kind==='result'){
      review=setupReview(root,value);
      running=false;
      const count=value.suggestions.length;
      $('state').textContent=count?'请审核整理建议':'整理完成';
      $('note').textContent=count?'改名、移动和合并会影响所有使用该标签的作品。':'所选范围没有需要修改的标签。';
      const {input,cached,output,reasoning}=value.usage||{};
      if(input!=null || output!=null){
        log('总输入 '+(input??'未报告')+' · 缓存读取 '+(cached??'未报告')+' · 总输出 '+(output??'未报告')+' · 其中推理 '+(reasoning??'未报告'));
        if(cached!=null && output!=null && cached<=input && input+output>0)
          log('命中输入占全部 token '+(100*cached/(input+output)).toFixed(2)+'%');
      }
      log('已完成校验，生成 '+count+' 条建议',true);
      panes.ready();
      reportReview(count?'待审核 '+count+' 条':'整理完成，未发现需要修改的标签',count);
    }
  }
  function dispose(){
    if(closed)return;
    closed=true;
    controller.abort();
    cancelAnimationFrame(frame);
    panes.dispose();
    window.removeEventListener('pagehide',dispose);
    window.removeEventListener('beforeunload',warn);
    return release();
  }
  function finishIfAway(){
    if(visible||!complete||closed)return;
    dispose();
    close();
  }
  function reportReview(message,remaining){
    complete=remaining===0;
    if(complete)$('state').textContent+=' · 离开此页会自动结束整理';
    notice(message,!complete);
    finishIfAway();
  }
  function warn(event){
    if(running||saving||review?.remaining()){event.preventDefault();event.returnValue='';}
  }
  async function exit(){
    if(saving||closed)return;
    if((running||review?.remaining())&&!await askConfirmation(running?'停止本次标签整理？':'结束整理并放弃尚未保存的建议？'))return;
    await dispose();
    close();
  }
  $('exit').onclick=exit;
  window.addEventListener('pagehide',dispose);
  window.addEventListener('beforeunload',warn);
  $('save').onclick=async()=>{
    if(saving||!review?.picked.size)return;
    saving=true;
    $('save').disabled=$('exit').disabled=true;
    review.setBusy(true);
    $('state').textContent='正在保存…';
    try{
      const response=await fetch('/api/tags/apply-review',{method:'POST',headers,body:JSON.stringify({...review.request(),review_id:id})});
      const result=await readResponse(response);
      const count=review.picked.size;
      review.saved();
      saving=false;
      $('exit').disabled=false;
      const left=review.remaining(),message='已保存 '+count+' 条建议'+(left?'，还有 '+left+' 条待审核':'');
      $('state').textContent=message;
      $('receipt').hidden=false;
      $('receipt').textContent=message;
      log(message);
      if(closed)return;
      onSaved(result);
      reportReview(message,left);
    }catch(error){
      if(closed)return;
      saving=false;
      $('save').disabled=$('exit').disabled=false;
      review.setBusy(false);
      notice('保存失败：'+error.message,true);
      $('state').textContent=error.message;
    }
  };
  (async()=>{
    try{
      const response=await fetch('/api/ai/organize-tags/stream',{method:'POST',headers,body:JSON.stringify({...launch.request,review_id:id}),signal:controller.signal});
      await consume(response,receive);
      if(!review)throw new Error('连接已中断，模型回复不完整。');
    }catch(error){
      if(closed)return;
      running=false;
      await release();
      if(closed)return;
      log(error.message,true);
      $('state').textContent='生成未完成';
      $('save').dataset.disabledReason='生成未完成，本轮没有可保存的建议。';
      $('note').textContent=error.message;
      notice('生成未完成：'+error.message,false);
      panes.ready();
    }
  })();
  function expire(){
    if(closed||running||saving||!review?.remaining())return;
    review.expire();
    const message='本次整理已过期，请结束后重新生成建议。';
    $('state').textContent=$('note').textContent=message;
    notice(message,false);
  }
  return {expire,setVisible(value){visible=value;finishIfAway();}};
}

