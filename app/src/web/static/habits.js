// Explicit opt-in, scoped to this browser and library. Suggestions never write library data.
const kinds={publisher:'发布者常用标签',merge:'标签合并方向',reject:'经常拒绝的 AI 建议',pack:'自定义导出'};
const operations={add:'添加',move:'调分类',alias:'别名',primary:'主名称',remove:'移除'};
const folders={author:'按发布者',group:'按组',type:'按类型',flat:'不分文件夹'};
const naming={number:'按顺序编号',original:'原文件名',alias:'优先使用别名'};
const key=id=>'mfm-habits-v1:'+id;
const valid=r=>r&&Object.hasOwn(kinds,r.type)&&typeof r.when==='string'&&typeof r.value==='string'&&Number.isSafeInteger(r.count);
function read(id){
  try{
    const saved=JSON.parse(localStorage.getItem(key(id)));
    if(Array.isArray(saved?.rules))return {enabled:saved.enabled===true,rules:saved.rules.filter(valid).slice(0,120)};
  }catch{}
  return {enabled:false,rules:[]};
}
function save(id,data){
  try{localStorage.setItem(key(id),JSON.stringify(data));return true;}catch{return false;}
}
export function learn(id,events){
  const data=read(id);
  if(!data.enabled)return;
  for(const [type,when,value] of events){
    if(!when||!value||when.length>300||value.length>300)continue;
    const pos=data.rules.findIndex(r=>r.type===type&&r.when===when&&r.value===value);
    if(pos>=0&&data.rules[pos].paused)continue;
    const rule=pos<0?{type,when,value,count:0}:data.rules.splice(pos,1)[0];
    rule.count++;
    data.rules.unshift(rule);
    if(data.rules.length>120)data.rules.pop();
  }
  save(id,data);
}
export function learnMerges(meta,map){
  const events=[];
  for(const [from,to] of Object.entries(map||{})){
    if(!to||Number(from)===to)continue;
    events.push(['merge',meta.tags.find(t=>t.id===Number(from))?.name,meta.tags.find(t=>t.id===to)?.name]);
  }
  if(events.length)learn(meta.library_id,events);
}
export function learnAssignments(meta,rows,baseline,tags,authors,importing){
  if(!read(meta.library_id).enabled)return;
  const events=[],byTag=new Map(tags.map(t=>[t.key,t.name])),byAuthor=new Map(authors.map(a=>[a.key,a.name]));
  for(const [i,row] of rows.entries()){
    for(const a of row.authors||[])for(const t of row.tags||[]){
      if(!importing&&baseline[i]?.authors?.includes(a)&&baseline[i]?.tags?.includes(t))continue;
      events.push(['publisher',byAuthor.get(a),byTag.get(t)]);
      if(events.length>=2000)return learn(meta.library_id,events);
    }
  }
  learn(meta.library_id,events);
}
export function rules(id,type){
  const data=read(id);
  return data.enabled?data.rules.filter(r=>r.type===type&&!r.paused&&r.count>=2).sort((a,b)=>b.count-a.count):[];
}
export function publisherHints(id,row,tags,authors,esc){
  const names=new Set(authors.filter(a=>row.authors.includes(a.key)).map(a=>a.name));
  const options=new Set(rules(id,'publisher').filter(r=>names.has(r.when)).map(r=>r.value));
  if(!options.size)return '';
  const choices=tags.filter(t=>options.has(t.name)&&!row.tags.includes(t.key)).slice(0,6);
  return choices.length?'<div class="compact-toolbar">常用标签建议 '+choices.map(t=>
    '<button type="button" class="tag-chip" data-pick-tag="'+esc(t.key)+'">＋ '+esc([t.name,t.category_name].filter(Boolean).join(' · '))+'</button>').join('')+'</div>':'';
}
export function rejected(id,suggestions){
  learn(id,Array.from(suggestions,s=>['reject',s.action||'add',s.name]));
}
export function packHint(id,form,esc){
  const rule=rules(id,'pack')[0];
  if(!rule)return;
  const [folder,method,metadata]=rule.value.split('/');
  if(!Object.hasOwn(folders,folder)||!Object.hasOwn(naming,method)||!['yes','no'].includes(metadata))return;
  form.insertAdjacentHTML('afterbegin','<p><button type="button" class="button" data-pack-hint>套用常用选项 · '+esc(label(rule))+'</button></p>');
  form.querySelector('[data-pack-hint]').onclick=()=>{
    for(const [k,v] of Object.entries({folder,naming:method,metadata})){
      form.elements[k].value=v;
      form.elements[k].dispatchEvent(new Event('change',{bubbles:true}));
    }
  };
}
function label(r){
  if(r.type==='pack'){
    const [folder,method,metadata]=r.value.split('/');
    return [folders[folder],naming[method],metadata==='yes'?'附带资料':'仅媒体'].join(' · ');
  }
  return (r.type==='reject'?operations[r.when]||'建议':r.when)+' → '+r.value;
}
export function habitPanel(host,{meta,esc,hint,toast}){
  const id=meta.library_id;
  function render(index=-1){
    const data=read(id),r=data.rules[index];
    const opts=(values,pick)=>Object.entries(values).map(([k,v])=>'<option value="'+k+'" '+(k===pick?'selected':'')+'>'+esc(v)+'</option>').join('');
    const pack=r?.value.split('/')||[];
    host.innerHTML='<details class="habit-box" '+(data.enabled||data.rules.length?'open':'')+'><summary>本机整理建议</summary>'+
      '<div class="version-bar"><label><input type="checkbox" data-learn '+(data.enabled?'checked':'')+'> 记录常用操作并提示</label>'+
      hint('本机整理建议','habits','仅保留本机当前库最近 120 条规律。相同行为累计两次后提示，暂停后不再记录和提示。')+'</div>'+
      '<small>记录新保存的发布者与标签搭配、标签合并、拒绝的打标建议和导出选项。仅供参考，应用前请核对。</small>'+
      (r?'<form class="version-bar"><b>'+kinds[r.type]+'</b>'+
        (r.type==='pack'?'<select name="folder" aria-label="目录">'+opts(folders,pack[0])+'</select><select name="method" aria-label="文件名">'+opts(naming,pack[1])+'</select><select name="metadata" aria-label="附带资料">'+opts({no:'仅媒体',yes:'附带资料'},pack[2])+'</select>':
          (r.type==='reject'?'<select name="when" aria-label="操作">'+opts(operations,r.when)+'</select>':'<input required name="when" maxlength="300" aria-label="匹配名称" value="'+esc(r.when)+'">')+
          '<input required name="value" maxlength="300" aria-label="标签名" value="'+esc(r.value)+'">')+
        '<button type="submit" class="button primary">保存建议</button><button type="button" class="button" data-cancel>取消</button></form>':'')+
      '<div class="habit-rows">'+data.rules.map((rule,i)=>'<div class="version-bar"><span><b>'+kinds[rule.type]+'</b> · '+esc(label(rule))+
        '<small> · '+(rule.paused?'已暂停':rule.count+' 次')+'</small></span>'+
        '<button class="button" type="button" data-adjust="'+i+'">修改</button><button class="button" type="button" data-pause="'+i+'">'+(rule.paused?'恢复':'暂停')+
        '</button><button type="button" class="button" data-forget="'+i+'">删除</button></div>').join('')+'</div></details>';
    function commit(){
      if(!save(id,data))toast('无法保存本机建议，请检查浏览器存储。',true);
      render();
    }
    host.querySelector('[data-learn]').onchange=e=>{data.enabled=e.target.checked;commit();};
    host.onclick=e=>{
      const d=e.target.closest('button')?.dataset;
      if(!d)return;
      if('cancel' in d)render();
      if('adjust' in d)render(Number(d.adjust));
      if('pause' in d){const rule=data.rules[d.pause];rule.paused=!rule.paused;commit();}
      if('forget' in d){data.rules.splice(Number(d.forget),1);commit();}
    };
    if(r)host.querySelector('form').onsubmit=e=>{
      e.preventDefault();
      const values=Object.fromEntries(new FormData(e.target));
      if(r.type==='pack')r.value=[values.folder,values.method,values.metadata].join('/');
      else{
        if(!values.when.trim()||!values.value.trim())return toast('请填完整名称。',true);
        r.when=values.when.trim();r.value=values.value.trim();
      }
      r.count=Math.max(2,r.count);
      commit();
    };
  }
  render();
}
