import {helpTip} from '/media-meta.js';

const labels={reasoning:'思考过程',summary:'思考摘要',refusal:'服务提示',sources:'引用来源',output:'模型输出'};
const formats={chat:'Chat Completions',responses:'Responses',anthropic:'Messages',gemini:'Gemini',ollama:'Ollama'};
const effortNames={none:'关闭',minimal:'最低',low:'低',medium:'中',high:'高',xhigh:'极高',max:'最高','@on':'开启','@off':'关闭'};
const finishNames={stop:'正常结束',completed:'已完成',end_turn:'正常结束',length:'达到长度上限',max_tokens:'达到长度上限',
  max_output_tokens:'达到长度上限',tool_calls:'请求调用工具',tool_use:'请求调用工具',content_filter:'内容受限',
  insufficient_system_resource:'服务资源不足',aborted:'服务中止',safety:'安全限制',incomplete:'回复不完整'};
const toolStates={in_progress:'进行中',searching:'搜索中',completed:'已完成',failed:'失败',incomplete:'未完成',interpreting:'运行中'};
const count=n=>n.toLocaleString('zh-CN');
const deepSeek=name=>/(?:^|[^a-z0-9])deepseek(?:$|[^a-z]|r\d|v\d)/i.test(name||'');
const previewLimit=32000;

export function activityHeader(esc){
  const tip=helpTip('模型活动','aiTagActivity',esc,'只展示服务返回的内容。思考和摘要取决于模型与所选强度。工具调用可查看参数，本页不会代为执行。用量按服务报告的 token 统计，思考通常已计入输出。');
  return '<header><h2>模型活动 '+tip+'</h2><div class="org-live"><span id="org-phase" role="status">准备中</span><time id="org-clock">00:00</time></div></header>'+
    '<div class="org-scroll"><div class="org-session"><div><strong id="org-model"></strong><span id="org-format"></span></div>'+
    '<p id="org-mode"></p><p id="org-timing"></p><div id="org-usage" hidden></div></div>'+
    '<ol id="org-events" aria-label="活动记录"></ol>'+
    ['reasoning','summary','tools','refusal','sources','output'].map(kind=>
      '<details class="org-part" open hidden><summary><span id="org-'+kind+'-title">'+(labels[kind]||'工具调用')+
      '</span><small id="org-'+kind+'-count"></small></summary>'+
      (kind==='tools'?'<div id="org-tools"></div>':'<pre id="org-'+kind+'"></pre>')+'</details>').join('')+
    '<p id="org-output-status"></p></div><button id="org-latest" class="button" hidden>回到最新 ↓</button>';
}

export const waitingView='<ol id="org-progress">'+
  '<li><strong>准备标签</strong><span id="org-prepared">正在读取整理范围</span></li>'+
  '<li><strong>等待模型回复</strong><span id="org-received">收到内容后，可在「模型活动」查看详情。</span></li>'+
  '<li><strong>校验整理建议</strong><span>确认回复完整、标签有效后，才会列出可勾选的建议。</span></li></ol>';

export function createActivity($, request){
  const pane=$('activity'),scroll=pane.querySelector('.org-scroll'),progress=$('progress');
  const started=performance.now(),buffers=new Map(),calls=new Map(),dirty=new Set();
  let model=request.model,format=request.expected_format,special=deepSeek(model),frame=0,finished=false;
  const metrics={};
  let first='',effort,stream,phase='',stage=0;
  try{special||=new URL(request.expected_base).hostname==='api.deepseek.com';}catch{}
  const elapsed=()=>{
    const seconds=Math.floor((performance.now()-started)/1000);
    return [Math.floor(seconds/60),seconds%60].map(v=>String(v).padStart(2,'0')).join(':');
  };
  const clock=setInterval(()=>{$('clock').textContent=elapsed();},1000);
  const nearEnd=()=>scroll.scrollHeight-scroll.scrollTop-scroll.clientHeight<30;
  let pinned=true;
  scroll.onscroll=()=>{
    if(scroll.clientHeight)pinned=nearEnd();
    $('latest').hidden=pinned;
  };
  const resize=new ResizeObserver(()=>{
    if(pinned)scroll.scrollTop=scroll.scrollHeight;
  });
  resize.observe(scroll);
  $('latest').onclick=()=>{scroll.scrollTop=scroll.scrollHeight;};
  function follow(render){
    if(scroll.clientHeight)pinned=nearEnd();
    render();
    if(pinned)scroll.scrollTop=scroll.scrollHeight;
    $('latest').hidden=nearEnd();
  }
  function setPhase(value){
    if(phase===value)return;
    phase=$('phase').textContent=value;
  }
  function step(n){
    stage=Math.max(stage,n);
    [...progress.children].forEach((row,i)=>row.dataset.state=i<stage?'done':i===stage?'current':'next');
  }
  function connection(){
    pane.dataset.provider=special?'deepseek':'default';
    $('model').textContent=model;
    $('format').textContent=formats[format]||format;
    $('reasoning-title').textContent=special?'深度思考':'思考过程';
    const level=effortNames[effort]||effort||'服务默认';
    $('mode').textContent=[special?'DeepSeek':'',stream===false?'完整回复':'',
      stream!=null?'思考强度 · '+level:''].filter(Boolean).join('　');
  }
  function log(message,final=false){
    const item=document.createElement('li'),time=document.createElement('time');
    time.textContent=elapsed();
    item.append(time,document.createTextNode(message));
    const list=$('events');
    follow(()=>{
      if(list.children.length>=80)list.firstElementChild.remove();
      list.append(item);
      if(final&&buffers.has('output')){
        $('output-status').textContent=message+(buffers.get('output').length>previewLimit?' · 仅预览最后约 32,000 个字符':'');
      }
    });
  }
  function usage(values){
    Object.assign(metrics,values);
    const box=$('usage');
    const fields={input:'输入',output:'输出',reasoning:'其中思考',cached:special?'缓存命中':'缓存读取',
      uncached:special?'缓存未命中':'未命中',written:'写入缓存',safety_tokens:'安全审核',total_tokens:'合计',
      totalTokenCount:'合计',tool_search:'搜索次数',tool_fetch:'网页读取次数',tool_image_search:'图片搜索次数',
      web_search_requests:'搜索次数',web_fetch_requests:'网页读取次数'};
    const items=[];
    for(const [key,label] of Object.entries(fields)){
      if(!Number.isFinite(metrics[key]))continue;
      const item=document.createElement('span'),num=document.createElement('b');
      num.textContent=count(metrics[key]);
      item.append(label+' ',num);
      items.push(item);
    }
    if(special&&metrics.input>0&&metrics.cached!=null&&metrics.cached<=metrics.input){
      const rate=document.createElement('span');
      rate.className='org-hit';
      rate.textContent='输入缓存命中率 '+(100*metrics.cached/metrics.input).toFixed(1)+'%';
      items.push(rate);
    }
    box.hidden=!items.length;
    box.replaceChildren(...items);
  }
  function drawTool(call){
    const node=call.node;
    const state=toolStates[call.status]||call.status||(call.size&&!call.arguments?'接收参数':'模型请求');
    node.querySelector('strong').textContent=(call.step?'第 '+call.step+' 步 · ':'')+(call.name||'工具调用');
    node.querySelector('small').textContent=state;
    node.querySelector('p').textContent=call.id||'';
    for(const [pos,value] of [call.arguments||(call.size?'已收到 '+count(call.size)+' 个字符':''),call.result].entries()){
      const pre=node.querySelectorAll('pre')[pos];
      pre.hidden=!value;
      if(value)pre.textContent=(pos?'返回结果':'调用参数')+'\n'+value;
    }
  }
  function flush(){
    frame=0;
    follow(()=>{
      for(const kind of dirty){
        const node=$(kind);
        node.parentElement.hidden=false;
        if(kind==='tools'){
          for(const call of calls.values()){
            if(!call.node.isConnected)node.append(call.node);
            drawTool(call);
          }
          $('tools-count').textContent=calls.size+' 次';
          continue;
        }
        const buffer=buffers.get(kind);
        $(kind+'-count').textContent=count(buffer.length)+' 字';
        node.textContent=(buffer.length>previewLimit?'…（仅预览最后约 32,000 个字符）\n':'')+buffer.text;
      }
      dirty.clear();
      const stats=[first,...['reasoning','summary','output'].filter(k=>buffers.has(k)).map(k=>
        labels[k]+' '+count(buffers.get(k).length)+' 字'),calls.size?'工具调用 '+calls.size+' 次':''];
      if(first)$('received').textContent=stats.filter(Boolean).join(' · ');
    });
  }
  function receive(kind,value){
    if(kind==='status'||kind==='tool'){
      log(kind==='tool'?'工具调用 · '+value:value);
      if(kind==='tool')setPhase('工具调用');
      if(value==='模型正在思考')setPhase('正在思考');
      return;
    }
    if(kind==='connection'){
      if(stream!=null&&format!==value.format)log('已切换至 '+(formats[value.format]||value.format));
      ({format,effort,stream}=value);
      connection();
      $('prepared').textContent='已准备标签，使用 '+(formats[format]||format)+' 接口';
      if(effort==='none'||effort==='@off')
        $('received').textContent='本次请求已关闭思考。如需查看，可在下次生成时选择「服务默认」或更高档位。';
      setPhase(stream?'等待回复':'等待完整回复');
      step(1);
      return;
    }
    if(kind==='transport'){
      stream=value==='stream';
      connection();
      setPhase(stream?'等待内容':'等待完整回复');
      return;
    }
    if(kind==='model'){
      model=value;
      special||=deepSeek(value);
      follow(()=>{connection();usage({});});
      return;
    }
    if(kind==='usage'){
      follow(()=>usage(value));
      return;
    }
    if(kind==='finish'){
      log('服务结束 · '+(finishNames[value.toLowerCase()]||value));
      setPhase('等待校验');
      step(2);
      return;
    }
    if(kind!=='tool_detail'&&!Object.hasOwn(labels,kind))return;
    if(!first){
      const seconds=(performance.now()-started)/1000;
      first='首段用时 '+(seconds<0.1?'不足 0.1':seconds.toFixed(1))+' 秒';
      $('timing').textContent=first+(stream?' · 流式回复':'');
      progress.children[1].querySelector('strong').textContent='接收模型回复';
      step(1);
    }
    if(kind==='tool_detail'){
      if(!calls.has(value.key)){
        const node=document.createElement('article');
        node.innerHTML='<div><strong></strong><small></small></div><p></p><pre hidden></pre><pre hidden></pre>';
        calls.set(value.key,{node});
      }
      Object.assign(calls.get(value.key),value);
      if(stage<2)setPhase('工具调用');
      dirty.add('tools');
    }else{
      if(!value)return;
      if(stage<2)setPhase(kind==='reasoning'?(special?'深度思考中':'正在思考'):kind==='output'?'接收正文':labels[kind]);
      const buffer=buffers.get(kind)||{text:'',length:0};
      buffer.length+=value.length;
      buffer.text=(buffer.text+value).slice(-previewLimit);
      buffers.set(kind,buffer);
      dirty.add(kind);
    }
    if(!frame)frame=requestAnimationFrame(flush);
  }
  function dispose(){
    clearInterval(clock);
    cancelAnimationFrame(frame);
    resize.disconnect();
    scroll.onscroll=null;
  }
  function finish(message,values){
    if(finished)return;
    finished=true;
    clearInterval(clock);
    cancelAnimationFrame(frame);
    if(frame)flush();
    progress.hidden=true;
    $('clock').textContent=elapsed();
    pane.dataset.finished=values?'ok':'error';
    setPhase(values?'校验完成':'生成未完成');
    follow(()=>usage(values||{}));
    const {input,cached,output}=metrics;
    if(!special&&cached!=null&&output!=null&&cached<=input&&input+output>0)
      log('命中输入占全部 token '+(100*cached/(input+output)).toFixed(2)+'%');
    log(message,true);
  }
  connection();
  step(0);
  return {receive,log,finish,dispose};
}
